"""设备实时位置：可切换数据库最新值或进程内缓存，不保存历史轨迹。

数据库模式每台设备只保留一条最新值，多进程共享；不是历史轨迹表。
进程内模式保留给迁移期间回退与单进程测试，不支持多进程共享。

## TTL = 120 秒

超过 120 秒没上报 → **不再返回**（界面上小车消失）。
为什么不是"永远返回最后一次位置"：一台掉线的车停在最后一格，会被读成
"它还在那儿作业" —— 这是最典型的"没有数据却看起来有数据"。

SQLite 的并发写入能力有限；高频或大量设备需测量负载并调整采集频率、
部署共享数据库或位置服务。当前实现不承诺高频生产吞吐。

## 为什么用锁

上报来自采集端（多线程/多请求），读来自前端轮询，两边并发改同一个 dict。
CPython 的 dict 单次读写是原子的，但"读-改-写"不是；这里操作足够简单，
加一把模块级锁最省心，代价可忽略（每秒几十次）。
"""

import threading
import time
from datetime import datetime, timezone as _tz
from django.conf import settings

TTL_SECONDS = 120

_LOCK = threading.Lock()
_POS = {}          # code -> {"x","y","z","ts","source"}


def _database_enabled():
    return bool(getattr(settings, 'WCS_POSITION_DATABASE_ENABLED', False))


def put(code, x, y, z=0, source="", ts=None):
    """记录一台设备的最新位置（覆盖写）。

    ``source`` 用来区分数据来源：``agv_rcs`` / ``wifi_rfid`` / ``sim`` / ``manual``。
    界面据此标注"这是真实上报还是演示数据"——**不标就会被当成实盘**。
    """
    entry = {
        "x": float(x), "y": float(y), "z": float(z or 0),
        "ts": float(ts if ts is not None else time.time()),
        "source": (source or "").strip() or "unknown",
    }
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition
        EquipmentLatestPosition.objects.update_or_create(code=str(code), defaults={
            'x': entry['x'], 'y': entry['y'], 'z': entry['z'],
            'timestamp': entry['ts'], 'source': entry['source'],
        })
        return entry
    with _LOCK:
        _POS[str(code)] = entry
    return entry


def get(code):
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition
        row = EquipmentLatestPosition.objects.filter(code=str(code)).values('x', 'y', 'z', 'timestamp', 'source').first()
        return dict(x=row['x'], y=row['y'], z=row['z'], ts=row['timestamp'], source=row['source']) if row else None
    with _LOCK:
        return dict(_POS[str(code)]) if str(code) in _POS else None


def snapshot(max_age=TTL_SECONDS, now=None):
    """还没过期的位置（列表）。过期的**不删**也**不返回**：

    不删是因为清理交给下一次写入覆盖即可（一台车会持续上报）；
    但过期的一定不返回 —— 返回了就等于"假装它还在"。
    """
    now = now if now is not None else time.time()
    out = []
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition
        rows = EquipmentLatestPosition.objects.filter(timestamp__gte=now-max_age).values('code', 'x', 'y', 'z', 'timestamp', 'source')
        for row in rows:
            age = now - row['timestamp']
            out.append({'code': row['code'], 'x': row['x'], 'y': row['y'], 'z': row['z'],
                        'age_seconds': round(age, 1), 'source': row['source'],
                        'ts': datetime.fromtimestamp(row['timestamp'], _tz.utc).isoformat()})
        return sorted(out, key=lambda r: r['code'])
    with _LOCK:
        for code, e in _POS.items():
            age = now - e["ts"]
            if age > max_age:
                continue
            out.append({
                "code": code,
                "x": e["x"], "y": e["y"], "z": e["z"],
                "age_seconds": round(age, 1),
                "source": e["source"],
                "ts": datetime.fromtimestamp(e["ts"], _tz.utc).isoformat(),
            })
    out.sort(key=lambda r: r["code"])
    return out


def clear():
    """清空（测试用；也可给运维做"忘掉所有位置"）。"""
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition
        EquipmentLatestPosition.objects.all().delete()
        return
    with _LOCK:
        _POS.clear()
