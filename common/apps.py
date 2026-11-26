from django.apps import AppConfig


class commonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "common"
    verbose_name = "公共层：请求上下文、仓储基类、通用枚举"

    def ready(self):
        """做两件"必须 import 才生效"的登记：

          1. 品牌配置的"写操作后清缓存"信号（`common/branding.py`）；
          2. 启动自检——可选依赖探测（`common/checks.py`）。

        为什么必须在这里 import 一次 `common.branding`：
        `common/branding.py` 里的信号接收函数是用 `@receiver(...)` **装饰器**
        注册的，而装饰器只有在模块被 import 时才执行。没有这一行，
        那个模块可能永远没人 import —— 缓存就永远清不掉，
        表现为"后台改了系统名称，前台一直是旧名字"。
        （这类 bug 的经典形态就是"代码写了、没接上"，而且不报任何错。）

        为什么信号不写在 apps.py 里：清缓存和缓存本身放在同一个模块，
        改缓存实现时不用再去另一个文件确认"还有谁在动它"。
        放在 ready() 里只是因为这里是 Django 保证"启动时一定执行一次"的钩子。

        为什么在 ready() 里 import 模型是安全的：ready() 在所有 app 的模型
        都加载完之后才调用，此时 AppRegistry 已就绪（在模块顶层直接 import
        模型才会触发 AppRegistryNotReady）。
        """
        from common import branding  # noqa: F401  （import 即注册信号）

        # 启动自检（Django system checks）同理：`@register()` 也是装饰器，
        # 模块不被 import 就永远不会注册 —— 而"检查没生效"不会有任何症状，
        # 直到下次缺依赖时又只看到一句"服务器内部错误"（2026-10-26 事故）。
        from common import checks  # noqa: F401  （import 即注册检查）

        # 上面两行都是"import 为了副作用"，不是想用里面的名字 ——
        # 所以挂 noqa: F401，否则 lint 会把它当无用导入删掉，
        # 删掉之后功能静默消失（正是这类 bug 的经典形态）。
