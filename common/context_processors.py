"""模板上下文处理器：静态资源版本戳 + 品牌信息。

为什么需要 asset_version
------------------------
浏览器会自己缓存 SVG / CSS。我们把品牌从旧名称改成当前品牌后，
磁盘上已经没有旧名称了，登录页却还显示旧 logo —— 就是浏览器拿的缓存。

Django 自带的 `django.template.context_processors.static` 只给 `STATIC_URL`，
不带版本号，所以这里补一个最小的处理器：在模板里写

    <img src="{% static 'img/logo-mes.svg' %}?v={{ STATIC_VERSION }}">

模板里就永远带上版本戳。改素材后只要把 settings.STATIC_VERSION 加 1，
所有页面自动失效旧缓存，不需要去挨个文件里改。

为什么需要 site_brand
--------------------
品牌名 / 副标题 / 版权行原本硬编码在 `app/base.html` 的三处（标题、侧边栏、页脚）。
硬编码的后果不是"改起来麻烦"，是**漏改**：2026 年那次换品牌就漏掉了页脚，
旧品牌名在页脚里留了整整一轮，直到这次才被发现 —— 因为没有任何测试盯着"页脚该显示什么"，
而人眼在满屏文字里看不见"少改了一行"。
现在这三处都读 `{{ site.* }}`，值来自数据库里的 SiteConfig（后台可改），
`dashboard/tests.py` 里还有一条"页面不得出现旧品牌字面量"的回归断言兜底。

⚠️ 这个文件是 common 的一部分，属于"与业务无关的横切件"。
   业务代码不要 import 它。
"""

from django.conf import settings


def asset_version(request):
    """给模板注入 STATIC_VERSION（与 asset_url 一起用）。

    ## 为什么不是直接返回 ``settings.STATIC_VERSION``

    `settings.STATIC_VERSION` 是**模块级常量** —— 在进程启动那一刻算一次，之后就冻住了。
    于是"改了静态文件但不重启后端"，页面吐出的 `?v=` 还是旧的，浏览器继续用缓存里的
    旧 JS。症状是"我明明改了代码，页面上没变化"，而排查方向通常是往模板缓存、
    浏览器强刷、构建链上找 —— 这三轮里因为这个坑重启过 3 次 8000，每次都要先怀疑一遍
    是不是别的原因。

    现在改成**每次渲染时现算**（见 `common/static_version.py`，带 1 秒 TTL）：
    改完静态文件刷新页面就生效。代价是每个请求多一次 `os.walk(static/)` ——
    实测 232 个文件约 1~2ms，且 1 秒内的重复请求走缓存。

    生产环境（DEBUG=False）仍用 env 里写死的值：构建产物应该由构建系统注入固定版本，
    不该按服务器上文件的 mtime 走（多台机器 mtime 不同会让 CDN 缓存各自为政）。
    """
    from common.static_version import current_static_version

    return {"STATIC_VERSION": current_static_version()}


def site_brand(request):
    """给模板注入 `site`（品牌名 / 副标题 / 版权行 / logo 地址）。

    为什么放在 context processor 里而不是每个视图手动传：
    需要它的模板有 5 个以上（/app、/login、/already_in、/licenses/fonts、/admin 的每页），
    手动传等于"每加一个页面就要记得传一次"—— 忘传不会报错，
    只会让那个页面的标题变成空白（Django 模板对不存在的变量静默置空）。
    这种"静默失败"正是我们要避免的失败方式。

    实现放在 common/branding.py（带进程内缓存 + 信号失效），这里只做转发，
    让模板层的入口保持极薄 —— 也方便测试直接 import 那个模块验证缓存行为。
    """
    from common.branding import site_context

    return site_context()

