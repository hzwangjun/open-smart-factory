"""系统运维采集层：硬件资源 / 本服务 / 数据库 / 进程。

## 边界（读代码前先看，不然一定会加错东西）

1. **只读**。这里不写库、不建表、不留历史 —— 每次刷新都是现采现算。
   历史趋势（曲线）需要"采样表 + 定时任务 + 保留期 + 清理任务"，
   在一台应用机的规模上是纯负担，留到 v2（见 docs/ops_module.md）。
2. **不做集群/容器/APM**。这是「单机运维面板」（宝塔/1Panel 那一类），
   不是 Zabbix。没有网络设备台账，所以也没有 SNMP。
3. **外部依赖的地址不写死**，从「开放平台」的配置里取：
   · `Gateway.host/port`      → TCP 连通性（南向采集网关）
   · `NorthboundSystem.base_url` → HTTP 探测（北向 WMS/ERP/TMS）
   这是用户明确要求的口径："外部系统的地址要从开放平台 API 配置获取"。
4. **缺依赖抛 DependencyUnavailable**（见 common/deps.py），
   由统一处理器回 503 —— 不许退化成"服务器内部错误"。

## 两个"必须求差"的指标

磁盘/网络的吞吐量是**速率**，不是累计值：`disk_io_counters()` 给的是开机以来的
总字节数，直接显示没有意义。所以第一次调用只记录基准并显示"—（采样中）"，
第二次（10 秒后刷新）才有数。**不要**为了"第一屏就有数"去 sleep 1 秒 ——
那会让每次刷新都阻塞 1 秒，而面板本来每 10 秒就刷一次。

## 进程 CPU% 的口径

`Process.cpu_percent()` 在新建的 Process 对象上恒为 0（它算的是"距上次调用"）。
每次刷新都新建对象 ⇒ 永远是 0，看起来很"安静"，其实在骗人。
所以这里自己记 `cpu_times()` 前后差：两次刷新之间的 CPU 秒数 / 间隔秒数。
第一次刷新没有基准 ⇒ 显示 None（界面显示 —），**不编 0**。
"""

import glob
import logging
import os
import platform as _platform
import socket
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.db import connection

from common.deps import require_module

logger = logging.getLogger(__name__)

PSUTIL_INSTALL = 'pip install "psutil==7.2.2"'

# 外部探测结果的缓存秒数。
# 为什么必须缓存：页面每 10 秒刷一次，而每个探测都有 1~3 秒超时；
# 不缓存的话，5 个靶子全不可达时每个刷新周期要等 4 秒（还是并发之后的），
# 面板会一直卡在"加载中"。
# 为什么是 60 秒而不是 20 秒（2026-10-26 实测调整）：
#   探测回答的是"对方现在通不通"，这个判断 1 分钟的粒度完全够用；
#   而一次重探实测要 1.8 秒（5 个靶子全不可达时），20 秒 TTL 意味着
#   **每两次刷新就有一次慢 1.8 秒** —— 面板的可信度会被这种间歇性卡顿毁掉。
PROBE_TTL_SEC = 60.0
# 外部探测的**总**时限（并发执行，超时未完成的标 timeout，不拖住响应）
PROBE_TOTAL_TIMEOUT = 4.0
PROBE_WORKERS = 6

# 进程扫描的缓存秒数（Windows 上 700+ 进程扫一遍内存要 2~6 秒，见 top_processes）。
# 取 30 秒是为了**对齐前端"进程表 30 秒刷一次"的节奏**：
# 缓存比这个短，每次刷新都会重扫（白等）；比这个长，用户点刷新会拿到旧数据。
PROC_SWEEP_TTL_SEC = 30.0

# 进程排行只取前 N 个：面板是"看谁在吃资源"，不是进程管理器全文
TOP_PROCESS_LIMIT = 12

_lock = threading.Lock()
_io_cache = {"ts": 0.0, "disk": None, "net": None}
_proc_cache = {"ts": 0.0, "cpu": {}}
_probe_cache = {"ts": 0.0, "items": []}
# 迁移状态单独缓存 60 秒（理由见 pending_migrations 的 docstring）
_mig_cache = {"ts": 0.0, "value": None}
# 进程扫描结果（只有 pid/name/user/rss）缓存 15 秒，见 top_processes
_proc_sweep = {"ts": 0.0, "rows": [], "total": 0}


def _ps():
    """取 psutil（缺了抛 DependencyUnavailable，由统一处理器回 503）。"""
    return require_module("psutil", feature="系统运维页的硬件资源采集",
                          install=PSUTIL_INSTALL)


def _bytes(value):
    return int(value or 0)


def _mb(value):
    return round(_bytes(value) / 1024 / 1024, 1)


def _gb(value):
    return round(_bytes(value) / 1024 / 1024 / 1024, 2)


def _pct(part, whole):
    if not whole:
        return 0.0
    return round(part * 100.0 / whole, 1)


def _per_sec(cur, prev, seconds):
    """两次累计值的差 / 间隔秒 = 每秒速率（取不到就 None，不填 0）。"""
    if prev is None or seconds <= 0:
        return None
    return round(max(0, cur - prev) / seconds, 1)


# ============================================================
# 1. 硬件资源
# ============================================================
def host_snapshot(ps=None):
    """CPU / 内存 / 磁盘容量 / 磁盘 IO 速率 / 网络 / 系统信息。

    一次调用会算一遍速率（与上一次调用的时间差），所以**同一秒内重复调用**
    速率会是 0 —— 调用方（视图）每 10 秒一次，不会踩到。
    """
    ps = ps or _ps()
    now = time.time()

    # ---- CPU ----
    # interval=0.1：不加间隔拿到的是"距上次调用"，第一次调用会给出
    # 开机以来的平均值（一个看起来正常、实际没意义的数）。
    # 0.1 秒足够准，而面板 10 秒才刷一次，这 100ms 完全可接受。
    try:
        per_core = ps.cpu_percent(interval=0.1, percpu=True) or []
    except Exception:                      # pragma: no cover - 极端平台差异
        per_core = []
    cpu_pct = round(sum(per_core) / len(per_core), 1) if per_core else None

    # 负载均值：Linux/macOS 有；**Windows 上一律按"不支持"处理**。
    # 为什么不是 try 到成功就行：psutil 在 Windows 上会返回 [0.0, 0.0, 0.0]
    # （它没有等价概念，只能给 0），而 0 的含义是"完全空闲"——
    # 那比不显示更糟：值班的人看到 0 会跳过"机器是不是卡了"这条判断。
    import sys as _sys
    load = None
    if _sys.platform != "win32":
        try:
            load = [round(v, 2) for v in ps.getloadavg()]
        except (AttributeError, NotImplementedError, OSError):
            load = None

    # ---- 内存 ----
    vm = ps.virtual_memory()
    sm = ps.swap_memory()

    # ---- 磁盘容量 ----
    disks = []
    for part in ps.disk_partitions(all=False):
        # 光驱/未插卡的读卡器会抛 PermissionError/OSError，跳过即可。
        # 这类设备在面板上显示成"0 容量 0%"比不显示更让人困惑。
        try:
            usage = ps.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        disks.append({
            "mount": part.mountpoint,
            "fs": part.fstype,
            "total_gb": _gb(usage.total),
            "used_gb": _gb(usage.used),
            "free_gb": _gb(usage.free),
            "percent": round(usage.percent, 1),
        })
    disks.sort(key=lambda d: d["percent"], reverse=True)

    # ---- 磁盘 / 网络 速率（求差）----
    disk_read = disk_write = net_sent = net_recv = None
    with _lock:
        prev_ts = _io_cache["ts"]
        prev_disk = _io_cache["disk"]
        prev_net = _io_cache["net"]
        cur_disk = ps.disk_io_counters()
        cur_net = ps.net_io_counters()
        if prev_ts:
            seconds = now - prev_ts
            if cur_disk is not None and prev_disk is not None:
                disk_read = _per_sec(cur_disk.read_bytes, prev_disk.read_bytes, seconds)
                disk_write = _per_sec(cur_disk.write_bytes, prev_disk.write_bytes, seconds)
            if cur_net is not None and prev_net is not None:
                net_sent = _per_sec(cur_net.bytes_sent, prev_net.bytes_sent, seconds)
                net_recv = _per_sec(cur_net.bytes_recv, prev_net.bytes_recv, seconds)
        _io_cache.update({"ts": now, "disk": cur_disk, "net": cur_net})

    # ---- 连接与监听端口 ----
    # ⚠ 取全量连接需要权限（Linux 非 root 只能看到自己的进程）。
    # 拿不到时**如实说**，不要静默变成 0 —— "0 个连接"和"看不到"是两回事。
    conns = None
    conn_note = ""
    try:
        conns = ps.net_connections(kind="inet")
    except (ps.AccessDenied, PermissionError):
        conn_note = "没有权限读取全部连接（Linux 非 root 只能看自己的进程）"
    except Exception as exc:               # pragma: no cover
        conn_note = f"读取连接失败：{exc}"

    by_status = {}
    listening = []
    if conns is not None:
        for c in conns:
            by_status[c.status] = by_status.get(c.status, 0) + 1
            if c.status == ps.CONN_LISTEN and c.laddr:
                listening.append(c.laddr.port)
        listening = sorted(set(listening))

    return {        "system": {
            "hostname": socket.gethostname(),
            # ⚠ 不要用 `os.name`：它在 Windows 上返回 `"nt"`、在 Linux 上返回 `"posix"`，
            # 面板上显示 "nt · DESKTOP-XXX" 谁都读不懂（本次实测踩到）。
            # `platform.system()` 给的是人话：Windows / Linux / Darwin。
            "platform": _platform.system() or os.name,
            "release": _platform.release(),
            "python": "%d.%d.%d" % _py_version(),
            "boot_at": _iso(ps.boot_time()),
            "uptime_sec": int(now - ps.boot_time()),
        },
        "cpu": {
            "cores_physical": ps.cpu_count(logical=False),
            "cores_logical": ps.cpu_count(logical=True),
            "percent": cpu_pct,
            "per_core": [round(v, 1) for v in per_core],
            "load": load,
            "load_note": "" if load else "该平台不提供负载均值（Linux 才有）",
        },
        "memory": {
            "total_gb": _gb(vm.total),
            "used_gb": _gb(vm.used),
            "available_gb": _gb(vm.available),
            "percent": round(vm.percent, 1),
            "swap_total_gb": _gb(sm.total),
            "swap_used_gb": _gb(sm.used),
            "swap_percent": round(sm.percent, 1),
        },
        "disks": disks,
        "disk_io": {"read_bps": disk_read, "write_bps": disk_write},
        "net_io": {"sent_bps": net_sent, "recv_bps": net_recv},
        "connections": {
            "available": conns is not None,
            "note": conn_note,
            "total": len(conns) if conns is not None else None,
            "by_status": by_status,
            # 只列前 40 个端口：实测这台机器有 128 个监听端口（IDE/容器/各种服务），
            # 全列出来是一堵数字墙，而面板上真正要看的是"有没有意外的端口对外"。
            # 总数单独给，避免"只看到 40 个"被读成"只有 40 个"。
            "listening_ports": listening[:40],
            "listening_total": len(listening),
        },
    }


def _py_version():
    import sys
    return sys.version_info[:3]


def _iso(epoch):
    from datetime import datetime
    try:
        return datetime.fromtimestamp(epoch).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


# ============================================================
# 2. 本服务进程
# ============================================================
def self_process(ps=None):
    """跑这个 Django 的进程本身：PID / 运行时长 / CPU / 内存 / 线程 / 句柄。

    为什么用"自己这个进程"代表"服务"：本项目是单进程部署（dev 用 runserver，
    生产用 gunicorn 单 worker 也能跑），"服务活着"= "这个进程活着"。
    多 worker 之后这里要改成"读 PID 文件 + 汇总"，届时再改（不要提前抽象）。
    """
    ps = ps or _ps()
    proc = ps.Process(os.getpid())
    now = time.time()
    with proc.oneshot():
        started = proc.create_time()
        mem = proc.memory_info()
        try:
            cpu = proc.cpu_percent(interval=None)
        except Exception:                  # pragma: no cover
            cpu = None
        info = {
            "pid": proc.pid,
            "name": proc.name(),
            "started_at": _iso(started),
            "uptime_sec": int(now - started),
            "cpu_percent": round(cpu, 1) if cpu is not None else None,
            "rss_mb": _mb(mem.rss),
            "vms_mb": _mb(getattr(mem, "vms", 0)),
            "threads": _safe(proc.num_threads),
            # 句柄（Windows）/ 文件描述符（Linux）—— 泄漏时这个数会一直涨。
            # ⚠ 两个 API 名字不同且各自只在对应平台存在，所以都要 hasattr 探。
            # 不探的后果：Windows 上抛 AttributeError，整页 500（本次实测踩到）。
            "handles": (_safe(proc.num_handles) if hasattr(proc, "num_handles")
                        else _safe(proc.num_fds) if hasattr(proc, "num_fds")
                        else None),
        }
    return info


def _safe(fn):
    try:
        return int(fn())
    except Exception:
        return None


# ============================================================
# 3. 进程 TOP（按内存）
# ============================================================
def top_processes(limit=TOP_PROCESS_LIMIT, ps=None):
    """内存占用最高的 N 个进程 + 两次刷新之间的 CPU% 变化。

    ## 为什么是"两段式"（2026-10-26 实测后重写）

    一开始是一段式：`process_iter([pid,name,username,memory_info,num_threads,cpu_times])`
    一次把所有进程的全套字段读出来。实测**单次 15.5 秒**（本机 730 个进程），
    而面板每 10 秒刷一次 —— 等于永远在采集。

    逐字段测出来的单价（Windows，730 个进程）：

        pid,name        21ms
        username        72ms
        memory_info   2219ms
        cpu_times     3833ms
        num_threads  16023ms   ← 元凶：每读一个进程都要枚举它的线程

    所以改成：
      · 第一段：只读 `pid/name/username/memory_info`（约 2.3 秒），按内存排序；
      · 第二段：**只对排进前 N 的进程**补 `num_threads` 与 `cpu_times`
        （12 个 ≈ 300ms）。
    总开销从 15.5 秒降到 ~2.6 秒，而面板上要看的东西一点没少 ——
    因为"线程数最多的进程"本来就不在"内存最多的进程"这个表里。

    CPU% 仍然用 `cpu_times()` 前后差算（理由见模块头）。第一次刷新没有基准，
    返回 None（界面显示 —），**不填 0** —— 填 0 会让人以为"系统很闲"。
    """
    ps = ps or _ps()
    started = time.time()
    now = time.time()

    # ---- 第一段：廉价字段全量扫（结果缓存 15 秒）----
    # 为什么缓存：Windows 上 700+ 进程扫一遍内存要 2~4 秒，
    # 而"谁在吃内存"在 15 秒内的变化对值班判断没有意义。
    # 缓存的是**扫描结果**，不是最终响应 —— 第二段（线程数 / CPU%）
    # 每次照样重算，所以 CPU% 仍然是"距上一次调用的真实变化"。
    with _lock:
        rows = _proc_sweep["rows"] if (now - _proc_sweep["ts"] < PROC_SWEEP_TTL_SEC) else None
        total = _proc_sweep["total"]
    if rows is None:
        rows = []
        for p in ps.process_iter(["pid", "name", "username", "memory_info"]):
            info = p.info
            mem = info.get("memory_info")
            rows.append({
                "pid": info["pid"],
                "name": (info.get("name") or "")[:40],
                "user": (info.get("username") or "")[:40],
                "rss_mb": _mb(getattr(mem, "rss", 0)),
                "threads": None,          # 第二段补
                "cpu_percent": None,      # 第二段补
                "is_self": info["pid"] == os.getpid(),
            })
        total = len(rows)
        rows.sort(key=lambda r: r["rss_mb"], reverse=True)
        with _lock:
            _proc_sweep.update({"ts": now, "rows": rows, "total": total})

    # 每次都拷一份再改：缓存里的 dict 直接改会让"上一拍的线程数"被下一拍读到
    top = [dict(r) for r in rows[:limit]]

    # ---- 第二段：只补前 N 个 ----
    with _lock:
        prev = dict(_proc_cache["cpu"])
        prev_ts = _proc_cache["ts"]
    seconds = (now - prev_ts) if prev_ts else 0
    current = {}
    for row in top:
        try:
            proc = ps.Process(row["pid"])
            row["threads"] = int(proc.num_threads())
            times = proc.cpu_times()
            used = times.user + times.system
            current[row["pid"]] = used
            if seconds > 0 and row["pid"] in prev:
                # 除以 CPU 核数：与任务管理器口径一致（8 核跑满 = 100%，不是 800%）
                row["cpu_percent"] = round(
                    (used - prev[row["pid"]]) / seconds * 100.0 / (ps.cpu_count() or 1), 1)
        except (ps.NoSuchProcess, ps.AccessDenied, ps.ZombieProcess):
            # 进程在两次刷新之间退出了 —— 正常现象，跳过而不是整页报错
            continue
        except Exception:                  # pragma: no cover - 其它平台差异
            continue

    with _lock:
        _proc_cache["cpu"] = current
        _proc_cache["ts"] = now

    return {
        "items": top,
        "total": total,
        # 采集耗时如实回传：这类"慢接口"如果不报耗时，
        # 用户只会觉得"页面卡"，而说不出卡在哪一块。
        "elapsed_ms": int((time.time() - started) * 1000),
    }


# ============================================================
# 4. 数据库（SQLite 适配器）
# ============================================================
class SQLiteProbe:
    """SQLite 的运维口径。

    ⚠ 必须诚实：SQLite **没有**连接池、**没有**慢查询日志、**没有**
    `pg_stat_activity`。所以这块的指标（页、碎片、文件大小、完整性）
    与 MySQL/PG 面板不能照搬 —— 照搬会得到一堆恒为 0 或恒为"—"的行。
    换库时新增一个同接口的 PostgresProbe 即可（视图不认实现）。
    """

    engine = "sqlite"

    def snapshot(self):
        with connection.cursor() as cur:
            page_size = self._pragma(cur, "page_size")
            page_count = self._pragma(cur, "page_count")
            freelist = self._pragma(cur, "freelist_count")
            journal = self._pragma(cur, "journal_mode")
            cur.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'")
            tables = cur.fetchone()[0]

        # Django 6.1 起 `NAME` 是 **Path 对象**（不是 str），
        # 直接 `path + "-wal"` 会 TypeError（本次实测踩到）。
        # 统一转成 str 再用：后面全是 os.path / glob 的字符串接口。
        path = str(connection.settings_dict.get("NAME") or "")
        size = os.path.getsize(path) if path and os.path.exists(path) else 0
        wal = path + "-wal"
        shm = path + "-shm"

        # 本项目实际就是这么备份的：`db.sqlite3.bak_*`（见仓库根目录一堆备份）
        backups = sorted(glob.glob(path + ".bak*"), key=os.path.getmtime)
        newest = backups[-1] if backups else ""

        free_pages = freelist or 0
        return {
            "supported": True,
            "engine": "SQLite（单文件库：无连接池、无慢查询日志）",
            "path": path,
            "size_mb": round(size / 1024 / 1024, 2),
            "page_size": page_size,
            "page_count": page_count,
            "freelist_pages": free_pages,
            # 碎片率 = 空闲页 / 总页。高 → 该 VACUUM（只提示，不自动做：
            # VACUUM 会独占库并重写整个文件，不能挂在"刷新一次页面"上）
            "fragmentation_percent": _pct(free_pages, page_count or 0),
            "journal_mode": journal or "",
            "wal_mb": round(os.path.getsize(wal) / 1024 / 1024, 2)
                       if os.path.exists(wal) else 0.0,
            "shm_mb": round(os.path.getsize(shm) / 1024 / 1024, 2)
                       if os.path.exists(shm) else 0.0,
            "tables": tables,
            "backup_count": len(backups),
            "backup_newest": os.path.basename(newest) if newest else "",
            "backup_newest_at": _iso(os.path.getmtime(newest)) if newest else "",
            "pending_migrations": pending_migrations(),
        }

    @staticmethod
    def _pragma(cur, name):
        cur.execute(f"PRAGMA {name}")
        row = cur.fetchone()
        return row[0] if row else None

    def integrity_check(self):
        """`PRAGMA integrity_check` —— **只手动触发**。

        为什么不放进刷新里：这会把整个库从头扫一遍，几十 MB 的库要几秒，
        几百 MB 要几十秒。挂在 10 秒一次的刷新上 = 页面永久转圈。
        """
        started = time.time()
        with connection.cursor() as cur:
            cur.execute("PRAGMA integrity_check")
            rows = [r[0] for r in cur.fetchall()]
        elapsed = int((time.time() - started) * 1000)
        ok = rows == ["ok"]
        return {
            "ok": ok,
            "elapsed_ms": elapsed,
            "messages": rows[:20],
            "verdict": "完整性检查通过" if ok else "发现损坏，请立即备份并修复",
        }


class UnsupportedProbe:
    """非 SQLite 的占位实现：**如实说"这一版没做"**，不要假装有数据。"""

    def __init__(self, engine):
        self.engine = engine

    def snapshot(self):
        return {
            "supported": False,
            "engine": self.engine,
            "note": (f"当前数据库是 {self.engine}，运维页这一版只实现了 SQLite 口径"
                     f"（页/碎片/完整性）。换库后需要补一个对应的 Probe 实现："
                     f"Postgres 用 pg_stat_database / pg_stat_user_tables，"
                     f"MySQL 用 information_schema + performance_schema。"),
            "path": "", "size_mb": 0, "page_size": None, "page_count": None,
            "freelist_pages": None, "fragmentation_percent": None,
            "journal_mode": "", "wal_mb": 0.0, "shm_mb": 0.0, "tables": None,
            "backup_count": 0, "backup_newest": "", "backup_newest_at": "",
            "pending_migrations": pending_migrations(),
        }

    def integrity_check(self):
        return {"ok": None, "elapsed_ms": 0, "messages": [],
                "verdict": "该数据库引擎暂不支持完整性检查"}


def db_probe():
    engine = connection.settings_dict.get("ENGINE", "").rsplit(".", 1)[-1]
    if engine == "sqlite3":
        return SQLiteProbe()
    return UnsupportedProbe(engine)


def pending_migrations():
    """还没跑过的迁移数 —— 值夜班时最想知道"库和代码对不对得上"。

    实现取巧但准确：`django_migrations` 里已应用的名字集合，
    与磁盘上迁移文件的集合做差。比 `showmigrations` 便宜得多（不渲染输出）。

    ⚠ 仍然要缓存：这个函数每次会**扫一遍全部迁移文件**（本项目 150+ 个模块），
    实测单次要 200~400ms，而它每 10 秒被调一次、结果却几乎从不变
    （只有 migrate 之后才变）。60 秒缓存把这块开销从"每次刷新"降到"每分钟一次"。
    缓存代价：刚 migrate 完的 60 秒内面板可能仍显示旧值 —— 可接受，
    因为 migrate 完重启服务就会清空（进程内缓存）。
    """
    now = time.time()
    with _lock:
        if _mig_cache["value"] is not None and now - _mig_cache["ts"] < 60:
            return _mig_cache["value"]
    try:
        from django.db.migrations.loader import MigrationLoader

        loader = MigrationLoader(connection, ignore_no_migrations=True)
        with connection.cursor() as cur:
            cur.execute("SELECT app, name FROM django_migrations")
            applied = set(cur.fetchall())
        value = len([k for k in loader.disk_migrations if k not in applied])
    except Exception as exc:               # pragma: no cover - 迁移目录异常
        logger.warning("统计待跑迁移失败：%s", exc)
        return None
    with _lock:
        _mig_cache.update({"ts": now, "value": value})
    return value


# ============================================================
# 5. 外部依赖探测（地址来自开放平台配置）
# ============================================================
def external_targets():
    """从开放平台配置里取需要探测的靶子。

    用户口径（原话）：**外部系统的地址要从开放平台 API 配置获取**。
    所以这里**不写死任何地址**，只读两处配置：
      · `Gateway.host` + `port`      → TCP 连通（南向采集网关）
      · `NorthboundSystem.base_url`  → HTTP 探测（北向 WMS/ERP/TMS）
    演示库里这两个恰好都是内网/示例地址（192.168.10.x / example.com），
    所以本机跑出来**全部显示离线是预期的** —— 界面会把这句话原样标出来。
    """
    from openplatform.models import Gateway, NorthboundSystem

    targets = []
    for g in Gateway.objects.exclude(host="").order_by("code")[:10]:
        if not g.port:
            continue
        targets.append({
            "key": f"gw:{g.code}", "kind": "tcp", "label": g.name,
            "target": f"{g.host}:{g.port}", "host": g.host, "port": g.port,
            "timeout": 1.2, "source": "开放平台 · 网关",
        })
    for s in NorthboundSystem.objects.filter(is_active=True).order_by("code")[:10]:
        if not s.base_url:
            continue
        targets.append({
            "key": f"nb:{s.code}", "kind": "http", "label": s.name,
            "target": s.base_url,
            # 对端配置的 timeout 可能很长（默认 5 秒）；探测要按"面板能等多久"截断，
            # 否则一个挂掉的对端就能把整次刷新拖住。
            "timeout": min(float(s.timeout_seconds or 5), 3.0),
            "source": "开放平台 · 北向系统",
        })
    return targets


def _probe_one(target):
    started = time.time()
    ok, detail = False, ""
    try:
        if target["kind"] == "tcp":
            with socket.create_connection((target["host"], target["port"]),
                                          timeout=target["timeout"]):
                ok, detail = True, "端口可连接"
        else:
            # 只探 base_url 本身（HEAD）。**不调具体业务接口**：
            # 运维面板不该产生业务副作用（下单一类），HEAD 足够判断"通不通"。
            req = urllib.request.Request(target["target"], method="HEAD")
            with urllib.request.urlopen(req, timeout=target["timeout"]) as resp:
                ok, detail = True, f"HTTP {resp.status}"
    except socket.timeout:
        detail = "连接超时"
    except ConnectionRefusedError:
        detail = "端口拒绝连接（服务没起）"
    except socket.gaierror:
        detail = "域名解析失败"
    except urllib.error.HTTPError as exc:
        # 有响应就算"网络通"，4xx/5xx 是**对端业务状态**，不是运维要判的
        ok, detail = True, f"HTTP {exc.code}（地址可达）"
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"[:80]
    return {
        "key": target["key"], "kind": target["kind"], "label": target["label"],
        "target": target["target"], "source": target["source"],
        "ok": ok, "detail": detail,
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def external_checks(force=False):
    """并发探测外部依赖，结果缓存 PROBE_TTL_SEC 秒。

    并发是必须的：5 个靶子各 1~3 秒超时，串行最坏 15 秒 —— 页面早超时了。
    总时限 PROBE_TOTAL_TIMEOUT 之外的靶子标 `timeout`（**不是离线**：
    我们没等到答案，不能说对方挂了）。
    """
    now = time.time()
    with _lock:
        age = now - _probe_cache["ts"]
        if not force and _probe_cache["ts"] and age < PROBE_TTL_SEC:
            return {"items": _probe_cache["items"], "cached": True,
                    "age_sec": int(age), "ttl_sec": int(PROBE_TTL_SEC)}

    targets = external_targets()
    if not targets:
        items = []
    else:
        items = []
        done = {}
        with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
            futures = {pool.submit(_probe_one, t): t for t in targets}
            deadline = now + PROBE_TOTAL_TIMEOUT
            for fut in as_completed(futures, timeout=None):
                t = futures[fut]
                if time.time() > deadline:
                    break
                try:
                    done[t["key"]] = fut.result()
                except Exception as exc:   # pragma: no cover
                    done[t["key"]] = {"key": t["key"], "kind": t["kind"],
                                      "label": t["label"], "target": t["target"],
                                      "source": t["source"], "ok": False,
                                      "elapsed_ms": 0,
                                      "detail": f"探测异常：{exc}"[:80]}
        for t in targets:
            items.append(done.get(t["key"], {
                "key": t["key"], "kind": t["kind"], "label": t["label"],
                "target": t["target"], "source": t["source"], "ok": False,
                "elapsed_ms": int(PROBE_TOTAL_TIMEOUT * 1000),
                "detail": "未在总时限内返回（不算离线，只是没等到）",
            }))

    with _lock:
        _probe_cache.update({"ts": now, "items": items})
    return {"items": items, "cached": False, "age_sec": 0,
            "ttl_sec": int(PROBE_TTL_SEC)}


# ============================================================
# 6. 汇总
# ============================================================
def overview(ps=None):
    """四个面板的汇总（进程 TOP 单独一个接口，因为要按需限制条数）。"""
    ps = ps or _ps()
    started = time.time()
    host = host_snapshot(ps)
    self_info = self_process(ps)
    db = db_probe().snapshot()
    checks = service_checks(host, self_info, db)
    # 外部依赖的**明细**要单独带出来：`checks` 里那条只有一句汇总
    #（"3/5 不可达：xxx"），而运维真正要的是"哪个地址、什么错、多少毫秒"。
    # 汇总进 checks（给红绿）、明细进 external（给排查），两个都要。
    ext = external_checks()
    return {
        "generated_at": _iso(time.time()),
        "elapsed_ms": int((time.time() - started) * 1000),
        "host": host,
        "self": self_info,
        "db": db,
        "checks": checks,
        "external": ext["items"],
        "external_cached": ext["cached"],
        "notes": scan_notes(host, db, checks),
    }


def service_checks(host, self_info, db):
    """体检四项：本服务 / 数据库 / 外部依赖 / 磁盘余量。

    每条都是 `{key,label,ok,detail}`，前端按 ok 上色 —— **不给"健康度评分"**：
    一个把所有东西揉成一个分数的面板，出问题时没人知道该修哪一项。
    """
    items = [{
        "key": "self", "label": "本服务进程", "ok": True,
        "detail": f"PID {self_info['pid']} · 已运行 {_human_sec(self_info['uptime_sec'])}"
                  f" · 内存 {self_info['rss_mb']} MB",
    }]

    # 数据库往返（SELECT 1）：> 500ms 就标黄 —— 单机 SQLite 正常是个位数毫秒
    db_ok, db_detail = True, ""
    t0 = time.time()
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        ms = int((time.time() - t0) * 1000)
        db_ok = ms <= 500
        db_detail = f"SELECT 1 往返 {ms} ms"
    except Exception as exc:
        db_ok, db_detail = False, f"数据库不可用：{exc}"[:80]
    items.append({"key": "db", "label": "数据库", "ok": db_ok, "detail": db_detail})

    # 磁盘余量：任一盘 > 90% 即告警（这是运维最常被叫起来的原因）
    worst = None
    for d in host["disks"]:
        if worst is None or d["percent"] > worst["percent"]:
            worst = d
    if worst:
        items.append({
            "key": "disk", "label": "磁盘余量", "ok": worst["percent"] < 90,
            "detail": f"{worst['mount']} 已用 {worst['percent']}%"
                      f"（剩 {worst['free_gb']} GB）",
        })

    ext = external_checks()
    if ext["items"]:
        bad = [i for i in ext["items"] if not i["ok"]]
        items.append({
            "key": "external", "label": "外部依赖",
            "ok": not bad,
            "detail": (f"全部可达（{len(ext['items'])} 个）" if not bad
                       else f"{len(bad)}/{len(ext['items'])} 不可达："
                            + "、".join(i["label"] for i in bad[:3])),
        })
    return items


def scan_notes(host, db, checks):
    """把"这张表为什么长这样"写清楚 —— 面板的每一处异常都要有解释。"""
    notes = []
    if host["cpu"]["load"] is None:
        notes.append("负载均值在本平台不提供（该指标只有 Linux/Unix 有），显示为 —。")
    if not host["connections"]["available"]:
        notes.append(f"连接明细不可读：{host['connections']['note']}。"
                     f"这不是 0 个连接，是看不到。")
    if db.get("supported") and (db.get("fragmentation_percent") or 0) >= 10:
        notes.append(f"库文件碎片率 {db['fragmentation_percent']}%，"
                     f"建议在停机窗口执行 VACUUM（会独占数据库，不要在线跑）。")
    if db.get("pending_migrations"):
        notes.append(f"有 {db['pending_migrations']} 条迁移未执行 —— "
                     f"代码与库结构不一致，重启前先 migrate。")
    if db.get("backup_count") == 0:
        notes.append("没有找到任何 db.sqlite3.bak_* 备份文件。")
    ext = [c for c in checks if c["key"] == "external"]
    if ext and not ext[0]["ok"]:
        notes.append("外部依赖地址取自「开放平台」配置；演示库里是内网/示例地址"
                     "（192.168.10.x / example.com），本机探测显示离线属预期。")
    return notes


def _human_sec(seconds):
    seconds = int(seconds or 0)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分"
    return f"{minutes} 分钟"
