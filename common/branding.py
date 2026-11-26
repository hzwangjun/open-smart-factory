"""品牌配置（SiteConfig）的读取、进程内缓存、logo 地址与 ETag 计算。

这一层只做三件事，都跟"品牌信息怎么给到页面"有关：

1. **一次查询拿到整份品牌信息**（`get_site_config()` / `site_context()`）；
2. **进程内缓存**，避免每个 HTML 渲染都查一次库；
3. **logo 的对外地址**（`logo_url()`）与**缓存校验值**（`logo_etag()`）。

## 为什么要有缓存

品牌信息在**每一次模板渲染**里都会被读到：`/app/` 的标题、侧边栏、页脚，
`/login/`、`/licenses/fonts/`，还有 `/admin/` 的每一页（context processor 对所有
模板渲染都生效，哪怕那个模板不读 `site`）。也就是说一次页面加载就是一次
`SELECT ... WHERE id = 1`。单看一次不到 0.2ms，但它是**每个请求都付**的固定成本，
而且是纯重复劳动 —— 这行数据一天改不了一次。

## 为什么缓存还要配一个 TTL（而不能只靠信号）

信号只能清掉**保存它的那个进程**里的缓存。生产上 gunicorn 会起多个 worker，
管理员在后台改了系统名称，只有处理那次请求的 worker 知道自己该刷新，
其余 worker 的模块级变量还揣着旧名字 —— 用户看到的现象是
"后台明明改了，前台刷新几次偶尔变一下，重启服务才全好"。
这是最难排查的一类 bug，因为它的表现依赖"你被负载均衡分到了哪个 worker"。

TTL 把这件事从"不确定什么时候生效"降级成"最多 N 秒后生效"，
代价是每 N 秒（每个 worker）多一次查询 —— 可以忽略。
`settings.SITE_CONFIG_CACHE_TTL = 0` 表示关掉缓存（每次都查库，测试时可这么配）。

## ⚠ 测试里要主动清缓存

`TestCase` 的每个用例结束是**事务回滚**，回滚不会触发 post_save 信号，
所以"某个用例把品牌名改成 X"留下的缓存会活到下一个用例里。
测试代码在 `setUp` 里调 `invalidate_site_brand()` 就能回到干净状态
（`common/test_brand_config.py` 就是这么做的）。
"""

import os
import time

from django.conf import settings
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.urls import reverse

from common.models import SiteConfig

# 缓存格式：{"value": 已渲染好的 dict, "expire_at": monotonic 时间点}
# 存**渲染好的 dict** 而不是 model 实例：模板只会读它，
# 存实例的话一旦有人改了实例属性又没存库，页面会显示出一个"库里没有"的品牌名。
_CACHE = {"value": None, "expire_at": 0.0}


def _cache_ttl():
    """缓存有效期（秒）。0 = 不缓存。"""
    try:
        return float(getattr(settings, "SITE_CONFIG_CACHE_TTL", 10) or 0)
    except (TypeError, ValueError):
        return 10.0


def invalidate_site_brand():
    """清掉缓存。写 SiteConfig（含上传新 logo）后必须调用 —— 见本模块末尾的信号。"""
    _CACHE["value"] = None
    _CACHE["expire_at"] = 0.0


def get_site_config():
    """取品牌配置实例（**不**走缓存，每次真查库）。

    为什么这里不缓存：调用方拿实例是为了**改**它（保存后要落库），
    给它一份缓存里的副本会造成"改了没生效"的假象。
    真正怕查库的是"每次渲染读一遍"的模板注入路径 —— 那条走 `site_context()`。

    ⚠ 只想读就优先用 `site_context()`；这里每次都查库。
    """
    return SiteConfig.load()


# ==================== logo 地址与 ETag ====================
# 允许当 logo 的扩展名 → 返回给浏览器的 Content-Type。
# **必须白名单**：这个端点是公开、无鉴权的。不白名单的话，
# 有人上传一个 .html 就能让 /brand/logo/ 在本站域下渲染任意页面（存储型 XSS）。
LOGO_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def logo_extension(name):
    """取 logo 文件扩展名（小写，带点）。取不到返回空串。"""
    return os.path.splitext(str(name or ""))[1].lower()


def logo_content_type(name):
    """logo 的 Content-Type；不在白名单里返回 None（调用方据此拒绝服务）。"""
    return LOGO_TYPES.get(logo_extension(name))


def logo_stamp(cfg):
    """logo 的"版本戳"：上传文件的 mtime+大小，没有上传文件则为 0。

    为什么用文件 mtime 而不是 `updated_at`：
    管理员可能直接把一个同名文件拷进去覆盖（运维习惯），没走 save()，
    `updated_at` 就不变 —— 但浏览器该刷新了。mtime 一定变。
    两者都取不到（文件被删等）时退回 updated_at 的时间戳，绝不返回空。
    """
    if not cfg.logo:
        return 0
    try:
        st = os.stat(cfg.logo.path)
        return int(st.st_mtime * 1000) + int(st.st_size)
    except (OSError, ValueError, NotImplementedError):
        pass
    if cfg.updated_at:
        return int(cfg.updated_at.timestamp() * 1000)
    return 0


def logo_etag(cfg):
    """HTTP ETag（带引号，符合 RFC 的 strong validator 形式）。没有上传文件则空串。"""
    stamp = logo_stamp(cfg)
    return f'"{stamp}"' if stamp else ""


def logo_url(cfg):
    """页面上该用的 logo 地址。

    - 有上传文件 → `/brand/logo/?v=<mtime>`（走公开端点，见 common/views.py）
    - 没有上传文件 → 直接指内置静态图 + `?v=STATIC_VERSION`

    为什么没上传时**不**也走 /brand/logo/ 再让它 302：
    多一次往返，而登录页恰恰是最该快的那一页。端点自身仍然保留 302 兜底，
    是为了"以后有人把 <img> 硬编码成 /brand/logo/"这种情况下不会 500。
    """
    if cfg.logo:
        stamp = logo_stamp(cfg)
        base = reverse("brand-logo")
        return f"{base}?v={stamp}" if stamp else base

    static_path = (cfg.logo_static or "").strip() or "/static/img/logo-mes.svg"
    sep = "&" if "?" in static_path else "?"
    version = getattr(settings, "STATIC_VERSION", "")
    return f"{static_path}{sep}v={version}" if version else static_path


def build_site_context(cfg):
    """把配置对象摊平成模板直接用的一层 dict。"""
    return {
        "brand_name": cfg.brand_name,
        "brand_subtitle": cfg.brand_subtitle,
        "title": cfg.title,
        "copyright_text": cfg.copyright_text,
        "logo_url": logo_url(cfg),
    }


def site_context():
    """模板用的 `{"site": {...}}`（带缓存）。

    返回前**复制一份** dict：这份缓存是进程内共享的，万一某个模板/中间件
    往里面塞了东西（Django 的 Context 是可变的），下个请求就会看到别人的脏数据。
    """
    ttl = _cache_ttl()
    now = time.monotonic()
    cached = _CACHE["value"]
    if ttl > 0 and cached is not None and now < _CACHE["expire_at"]:
        return {"site": dict(cached)}

    cfg = SiteConfig.load()
    value = build_site_context(cfg)
    if ttl > 0:
        _CACHE["value"] = value
        _CACHE["expire_at"] = now + ttl
    return {"site": dict(value)}


# ==================== 写操作后清缓存 ====================
# 为什么信号挂在这里而不是 common/apps.py：清缓存的动作和缓存本身放在同一个
# 模块里，改缓存实现时不用去另一个文件找"还有谁在动它"。
# 注册时机由 common/apps.py::ready() 里 `import common.branding` 触发。
@receiver(post_save, sender=SiteConfig, dispatch_uid="common.siteconfig_saved")
@receiver(post_delete, sender=SiteConfig, dispatch_uid="common.siteconfig_deleted")
def _invalidate_on_write(**kwargs):
    invalidate_site_brand()
