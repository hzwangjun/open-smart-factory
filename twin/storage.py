"""数字孪生模型文件的落盘层 —— **全项目唯一一份**。

一句话职责：把"一个 .glb 模型文件"安全地存进磁盘、并能按内容找回它。

────────────────────────────────────────────────────────────────────
为什么不用 Django 的 FileField / ImageField？
────────────────────────────────────────────────────────────────────
FileField 解决的是"每个数据库行各挂一个自己的文件"，它默认用
`上传文件名` 做磁盘文件名。这对孪生场景是错的方向，因为：

1. **同一个模型会被多方引用**。一台设备的 .glb 可能同时被"设备页""产线视图"
   "报警回放"引用。FileField 的做法是每行一份，于是同一个 20MB 的文件
   在磁盘上出现 3 次 —— 磁盘翻倍，且哪天要替换模型，得记得改 3 处。
2. **原始文件名不可信**。浏览器传来的 `../../svg.glb`、`C:\\evil.glb`、
   `CON.glb`（Windows 保留名）都真实出现过。FileField 会做一部分清洗，
   但它把"安全"藏在存储后端的实现细节里；这里我们要的是**显式拒绝**。
3. **导入/批量入库没有"上传"这个动作**。300 台设备的模型往往是运维把
   一个 U 盘目录拷进来的，走不上 HTTP 上传那条路。
   所以需要的是"给一个磁盘路径，存进去"，而不是"给一个 UploadedFile"。

于是本模块的设计是 **内容寻址（content-addressed）**：
    文件名 = 内容 sha256 的前 12 位 + 扩展名
    同一份内容 → 同一个文件名 → 永远只有一份文件（天然去重、天然幂等）

────────────────────────────────────────────────────────────────────
四条硬要求（每条都有对应测试，见 twin/tests_storage.py）
────────────────────────────────────────────────────────────────────
① 幂等：同一份内容重复保存，key 相同，不产生第二个文件。
② 防穿越：`../x.glb`、`C:/x.glb`、`a/../../x.glb` 一律抛异常，**不许静默**。
③ 原子：写一半失败，不允许留下半个文件（否则下次会被当成"已存在"读到坏模型）。
④ 不带 HTTP 口：本阶段只做落盘，下载能力将来走带鉴权的接口，不挂 MEDIA_URL。

⚠ 关于 sha256 前 12 位够不够
   12 个十六进制字符 = 48 bit。对 300 台设备的模型库来说，
   随机撞车概率远低于磁盘本身出错的概率。这里**不追求密码学不可碰撞**，
   追求的是"同一份内容稳定映射到同一个名字"。真出碰撞时 save_file 会报错
   （它会比对已存在文件的内容，不会静默覆盖），不会悄悄弄坏数据。
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath

from django.conf import settings

# 分块大小：1 MB。
# 为什么不直接 `Path.read_bytes()` 算 sha256：
#   一个车间级的 .glb 可能几百 MB，`read_bytes()` 会一次性把它读进内存。
#   服务跑在 4G 内存的工控机上，几个并发导入就能把进程打挂。
# 为什么是 1MB 而不是 4KB：4KB 是磁盘块大小，对我们的场景太小 ——
#   几百 MB 的文件会变成十几万次 syscall，慢；1MB 是"内存占用小 + 调用次数少"的平衡点。
CHUNK_SIZE = 1024 * 1024

# 扩展名白名单的格式：一个点 + 1~10 位小写字母数字。
# 为什么用白名单而不是"过滤掉 .. 和 /"：
#   黑名单永远漏 —— 反斜杠、盘符、NUL 字节、URL 编码的 %2e%2e，堵不完。
#   白名单只认"正常扩展名长什么样"，别的一律拒绝。
_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")

# sha256 的十六进制表示：必须是 64 位。
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def base_dir() -> Path:
    """模型文件根目录（base）：`<MEDIA_ROOT>/twin/`。

    为什么写成**函数**，而不是模块顶层的 `BASE = settings.BASE_DIR / "media" / "twin"`：

        模块顶层那行只在"第一次 import 时"求值一次。测试用
        `override_settings(MEDIA_ROOT=临时目录)` 换目录时，模块顶层的 BASE
        还是旧值 —— 于是测试照样往**真实 media/** 里写，而测试还是绿的
        （它只校验自己造的那个 key 能不能读回来）。

        这种"测试绿了但污染了真实目录"是最坏的一种假绿：CI 上看不出问题，
        等真跑起来才发现某台机器的 media/ 里堆了几百个测试垃圾。

    每次调用都读一次 settings，代价是一次属性访问（settings 对象有缓存），
    换来的是"测试换目录，代码就换目录"，无需 mock 任何东西。
    """
    return Path(settings.MEDIA_ROOT) / "twin"


def sha256_of(path) -> str:
    """算文件的 sha256（分块读，不把整个文件塞进内存）。

    用法：
        digest = sha256_of("/path/to/model.glb")

    返回 64 位小写十六进制字符串。同样的内容，算多少次都一样 ——
    这是"内容寻址"能成立的前提，也是 tests_storage 里第一条断言。
    """
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        # iter(callable, sentinel) 的写法 = "一直读到读到空 bytes 为止"。
        # 为什么不写 `while True: chunk = fh.read(); if not chunk: break`：
        #   效果一样，但下面这行更短、也不会漏掉 break 之外的退出路径。
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


def object_key_for(digest: str, ext: str = ".glb") -> str:
    """把内容摘要变成存储 key（相对路径）：`f"{digest[:12]}.glb"`。

    key 是**相对路径**，不含 base 目录 —— 这样以后想整体搬家
    （换 MEDIA_ROOT、换机器）只改配置，库里存的 key 不用动。
    **库里绝不存绝对路径**：绝对路径一定会随着部署环境变化而失效，
    而且"失效"出来的表现是"文件读不到"，不是报错。

    参数校验为什么这么严：
        ext 来自调用方（将来可能来自上传请求），如果不过白名单，
        `object_key_for(d, "../../evil")` 就能把文件写到 base 之外 ——
        防穿越必须**在写之前**做，不能只靠 abs_path 兜底。
    """
    d = (digest or "").strip().lower()
    if not _SHA256_RE.match(d):
        raise ValueError(f"digest 必须是 64 位十六进制 sha256，收到：{digest!r}")

    e = (ext or "").strip().lower()
    if not e.startswith("."):
        # 允许调用方传 "glb"（不带头点），补上；但补完仍要过白名单
        e = "." + e
    if not _EXT_RE.match(e):
        raise ValueError(f"扩展名不合法（只允许 .加1~10位字母数字）：{ext!r}")

    return f"{d[:12]}{e}"


def abs_path(object_key: str) -> Path:
    r"""把存储 key 变成真实磁盘绝对路径 —— **这里是安全边界**。

    拒绝三类输入（全部抛 ValueError，绝不"清洗后继续"）：
        · 绝对路径 / 盘符 / UNC：
              "C:/x.glb"、"C:x.glb"、"/etc/passwd"、\\server\share\x.glb
        · 路径穿越：  "../x.glb"、"a/../../x.glb"、"a/./../../x.glb"
        · 奇怪字符：  空字符串、NUL 字节、反斜杠

    为什么要**显式抛异常**而不是静默纠正成安全路径：
        静默纠正会让调用方以为"我传的 key 就是这个"，而实际存到了别处。
        将来排查"为什么这个模型读不到"，会发现库里记的 key 和磁盘上的路径
        对不上，而**没有任何一处日志说过为什么**。
        要错就当场错，错在写入的那一刻。

    为什么最后还要再比一次"是否在 base 之内"：
        前面几条检查是"按规则拒绝"，最后这一步是"按结果验证"。
        规则可能被将来的改动绕过（比如有人来加一行 `key = key.replace("..", "")`），
        但"最终路径必须在 base 里面"这一步是结果级的，绕不过去。
        这种"规则检查 + 结果校验"两层，是处理路径拼接的通行做法。
    """
    if not isinstance(object_key, str) or not object_key.strip():
        raise ValueError("object_key 不能为空")
    if "\x00" in object_key:
        raise ValueError("object_key 含 NUL 字节，拒绝")
    if "\\" in object_key:
        # 统一用 / 做分隔符。反斜杠在 Windows 上是分隔符、在 Linux 上是普通字符，
        # 同一个 key 在两套系统上会指向不同位置 —— 这种"跨平台不一致"是隐患，
        # 直接拒掉最省事。
        raise ValueError(f"object_key 不允许反斜杠，请统一用 /：{object_key!r}")

    # 先按 Windows 的规则看一遍：盘符（C:）和根（/、\\server\share）在这里就能拦住。
    # 为什么在 Windows 机器上判 Windows、又要多判一个 PurePosixPath：
    #   本项目部署在 Windows，但"路径拼接"这个坑必须两套规则都过，
    #   否则同一个 key 换台 Linux 机器就跑到别处去了。
    win = PureWindowsPath(object_key)
    if win.drive or win.root or win.is_absolute():
        raise ValueError(f"object_key 不允许绝对路径或盘符：{object_key!r}")

    posix = PurePosixPath(object_key)
    if posix.is_absolute():
        raise ValueError(f"object_key 不允许以 / 开头：{object_key!r}")
    if any(part == ".." for part in posix.parts):
        raise ValueError(f"object_key 不允许出现 ..（路径穿越）：{object_key!r}")

    root = base_dir().resolve()
    # resolve() 在这里有第二个作用：把符号链接解开。
    # 如果 base 下面有人放了一个指向 C:\Windows 的软链接，
    # resolve 之后 target 就不在 root 里了，下面这一步会拦住。
    target = (root / posix).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"object_key 解析后跑出了 base 目录：{object_key!r} -> {target}")
    return target


def exists(object_key: str) -> bool:
    """这个 key 对应的文件在不在。

    注意：key 非法时**抛异常**，不返回 False ——
    "key 不合法"和"文件不存在"是两件事，混成一个 False 会让调用方
    永远发现不了自己传错了 key（它只会觉得"文件还没存"）。
    """
    return abs_path(object_key).is_file()


def _stream_copy(src: Path, out_fh) -> tuple[str, int]:
    """把 src 分块抄进 out_fh，顺便算 sha256。返回 (digest, size)。

    为什么"抄"和"算"放在一起：文件只需要读一遍。
    分两次（先算一次、再抄一次）对大文件就是双倍 IO，而 IO 才是这里的瓶颈。
    """
    h = hashlib.sha256()
    size = 0
    with open(src, "rb") as fin:
        for chunk in iter(lambda: fin.read(CHUNK_SIZE), b""):
            h.update(chunk)
            out_fh.write(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def save_file(src_path, object_key: str) -> dict:
    """把一个已存在的磁盘文件存进模型库。返回 {key, size, sha256, existed}。

    用法：
        digest = sha256_of(src)
        key = object_key_for(digest, ".glb")
        info = save_file(src, key)

    ── 幂等是怎么做到的 ──────────────────────────────────────────
    key 由内容摘要算出来，所以同一份内容第二次进来时 key 完全相同。
    此时本函数会发现目标文件已存在，**比对内容后直接返回，磁盘一个字节都不动**。
    返回里的 `existed=True` 就是给调用方看的："这份内容之前就有了"。
    这不是错误、不需要报警 —— 300 台设备里同一款设备共用同一个模型是常态。

    ── 原子性是怎么做到的 ────────────────────────────────────────
    先写到同目录下的临时文件（`.twin-xxxx.part`），写完 flush + fsync，
    最后用 os.replace() 一次性换名。
    为什么必须先写临时文件：
        直接 open(target, "wb") 的话，写到一半进程被杀/磁盘满，
        磁盘上就留下一个**长度不对但文件名正确**的文件。
        下次再导入，本函数看到"目标已存在"，若不做内容比对就会直接返回成功 ——
        结果是一个永远渲染不出来的模型，而且没人报错。
        这就是"静默丢弃"的变种，必须从写入口就断掉。
    为什么临时文件要放在**同一个目录**：
        os.replace 只有在同一个文件系统内才是原子的（跨盘会退化成"复制+删除"）。
        放在系统临时目录（可能在 C 盘，而实例在 D 盘）就失去了原子性。
    """
    src = Path(src_path)
    if not src.is_file():
        # 明确区分"源不存在"和"写失败"：源不存在是调用方的错，
        # 报 FileNotFoundError 比报一个写盘异常好排查得多。
        raise FileNotFoundError(f"源文件不存在或不是文件：{src}")

    target = abs_path(object_key)  # ← 安全边界，非法 key 在这里就炸
    target.parent.mkdir(parents=True, exist_ok=True)
    src_size = src.stat().st_size

    # ---- 幂等分支：已经有同名文件了 ----
    if target.is_file():
        if target.stat().st_size == src_size:
            existing_digest = sha256_of(target)
            if existing_digest == sha256_of(src):
                # 同一份内容，磁盘不动。这是最常见的情况（批量导入时重复文件极多）。
                return {
                    "key": object_key,
                    "size": src_size,
                    "sha256": existing_digest,
                    "existed": True,
                }
        # 同名但内容不同 —— 这只可能是以下两种情况之一：
        #   ① key 不是由内容算出来的（调用方用错了 API）；
        #   ② sha256 前 12 位真的撞了。
        # 两种都必须报错：静默覆盖会把别处的模型换成错的，而且是"无声"的。
        raise ValueError(
            f"object_key 已存在但内容不同，拒绝覆盖：{object_key}"
            f"（key 必须由内容 sha256 推导，见 object_key_for）"
        )

    # ---- 正常写入分支：临时文件 → fsync → 原子换名 ----
    tmp_path = None
    try:
        # mkstemp 保证临时文件名唯一（并发导入时不会互相踩）。
        # prefix 用 "." 开头：万一真有残留，ls 默认看不见，也不会被当成模型去扫。
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=".twin-", suffix=".part"
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as out:
            digest, size = _stream_copy(src, out)
            out.flush()
            # fsync：把内核缓冲区刷到磁盘。不刷的话，机器断电可能得到一个
            # "rename 成功但内容还在缓存里丢了"的空文件。
            # 模型文件不大（几十 MB），刷一次的成本可以接受。
            os.fsync(out.fileno())
        os.replace(tmp_path, target)
        tmp_path = None  # 换名成功，临时文件已经不存在了，别再删
        return {"key": object_key, "size": size, "sha256": digest, "existed": False}
    finally:
        # 任何异常路径（磁盘满、权限不足、CRC 错）都要把半成品清掉。
        # 用 finally 而不是 except：连 KeyboardInterrupt 这种"进程被人按了 Ctrl+C"
        # 的情况也要清理 —— 那恰好是最容易留下垃圾文件的场景。
        if tmp_path is not None and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                # 清理失败不能再抛：原来那个异常才是真正要报给用户的，
                # 这里再抛一个 OSError 会把它盖掉，根因就丢了。
                pass


def delete(object_key: str) -> None:
    """删掉一个模型文件。文件本来就不存在时不报错（幂等删除）。

    为什么删除要幂等：清理任务会按"库里还有没有引用"反复扫，
    同一个 key 被扫到两次是正常的；第二次报 FileNotFoundError 只会
    让清理任务整个中断。

    ⚠ 这里**只删磁盘文件，不碰任何业务数据**。
      谁在引用这个模型、删了会不会让某个场景变空，是上层服务（service 层）的事 ——
      它们要查引用表、要么拒绝删除、要么同时清理引用。留在这里的职责只有一句：
      "把这个 key 对应的文件从磁盘上拿掉"。

    ⚠ 只删文件，不删空目录：base 下的子目录结构将来可能承载语义
      （比如按资产 id 分目录），删目录不该由这里决定。
    """
    abs_path(object_key).unlink(missing_ok=True)
