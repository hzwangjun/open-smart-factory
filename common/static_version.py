"""静态资源版本戳的**运行时**取值 —— 让"改完静态文件不用重启后端"。

## 要解决的问题

`settings.STATIC_VERSION` 是模块级常量，进程启动时算一次就冻住了。开发时改
`static/js/xxx.js` 之后，页面吐出的 `?v=` 还是旧值，浏览器继续吃缓存里的旧脚本。
症状是"我明明改了，页面没变"，而人会先怀疑模板缓存、浏览器强刷、构建链 ——
这一轮里因为这个坑重启过 3 次开发服务器，每次都要先排除一遍别的原因。

## 为什么不直接改 settings.STATIC_VERSION 的算法

因为那是**模块级**的：`settings` 只在进程启动时求值一次，函数写得再动态也没用。
要做到"改了就变"，只能在**每次渲染时**去问一次。

## 代价

每个请求一次 `os.walk(static/)`。实测 232 个文件约 1~2ms，加 1 秒 TTL 后，
同一个页面里的多次渲染（以及短时间内的并发请求）共用一次结果。

## 为什么 TTL 是 1 秒而不是更长

这个值的用途是"改了要立刻看见"。TTL 越长越接近原来的坑；
1 秒足够合并"一个页面里几十个 {% static %}"这种高频调用，又短到人感觉不到延迟。
如果有人改成 60 秒，就会重新出现"改了要等一下才生效"，而且**看起来像随机故障**
（有时能看见有时看不见）—— 那比原来的"必须重启"更难查，因为"必须重启"至少是确定的。

## 生产环境

DEBUG=False 时一律用 `settings.STATIC_VERSION`（来自 env，构建系统注入的固定值）。
理由：多台服务器上文件的 mtime 各不相同，让版本戳跟着 mtime 走会让 CDN 与各节点
各自为政，缓存命中率崩掉；而线上本来就不该在服务器上改静态文件。
"""

from __future__ import annotations

import os
import time

#: 上一次 walk 的结果与时刻。进程内单份，够用 —— 多线程下最坏是重复算一次，
#: 结果相同，没有一致性问题（不像累加计数器那样需要锁）。
_cache: dict[str, object] = {"at": 0.0, "value": None}

#: 缓存有效期（秒）。见文件头"为什么 TTL 是 1 秒"。
TTL_SECONDS = 1.0


def _derive_from_mtime() -> str | None:
    """扫 `static/` 取最大 mtime，格式化成 `YYYYMMDD-HHMMSS`；扫不到返回 None。"""
    from django.conf import settings

    root = os.path.join(str(settings.BASE_DIR), "static")
    newest = 0.0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(dirpath, name)))
            except OSError:
                continue          # 文件正好被删/无权限：跳过，不让它拖垮整个页面
    if not newest:
        return None
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(newest))


def current_static_version() -> str:
    """当前该用的版本戳。DEBUG 下按静态文件 mtime 现算（带 1 秒缓存），否则用配置值。"""
    from django.conf import settings

    if not settings.DEBUG:
        return settings.STATIC_VERSION

    now = time.monotonic()
    if _cache["value"] is not None and (now - float(_cache["at"])) < TTL_SECONDS:
        return str(_cache["value"])

    value = _derive_from_mtime() or settings.STATIC_VERSION
    _cache["at"] = now
    _cache["value"] = value
    return value


def reset_cache() -> None:
    """清掉缓存。

    给测试用：同一秒内连续断言"改了文件 → 戳变了"时，TTL 会把第二次请求命中旧值。
    生产代码里不需要调它（也**不要**有人在视图里调它来"强制刷新"—— 那等于把
    TTL 关掉，每个请求都 walk 一遍，还掩盖了"到底是谁在频繁改文件"这个信息）。
    """
    _cache["at"] = 0.0
    _cache["value"] = None
