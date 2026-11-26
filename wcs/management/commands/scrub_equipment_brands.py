"""把仓储设备台账的「品牌」换成示例品牌 —— 开源/对外演示前的清理动作。

## 为什么需要这个命令

设备台账是从现场设备清单（.xls）导入的（见 `import_storage_equipment`），
品牌列里写的是**真实厂商名**。这份数据留在演示库里，会让三件事出问题：

1. 截图、录屏、演示时把第三方厂商名带出去；
2. 别人 clone 我们的库、照 README 跑起来，看到的默认数据里有别人的品牌；
3. 开源对外时，仓库说明写着"演示数据均为虚构"，而页面上一眼能看到真实厂商 —— 说明与事实不符。

**这不是"本地脏数据"，是产品的默认展示数据。**

## 为什么不认名字

命令里**不写任何真实厂商名**。写了，它自己就成了泄漏源 —— 一个专门用来清理
敏感信息的文件，反过来把敏感信息固化进了仓库。所以判据只按"范围"来：

- 默认：只处理 `seed_wcs_devices` 造的那几条演示样本（code 固定，安全）；
- `--all`：处理全表（含历史上从 .xls 导入的设备）。

## 幂等

只改 `brand != 示例品牌` 的行。重复跑等于什么都没做。

## 型号（model_no）不动

型号通常是"CV-100"这类，不含厂商名；真含厂商名时命令会在输出里列出来，
由人判断。**命令不替人决定**，只把机器能判的那部分判掉。
"""

from django.core.management.base import BaseCommand

from wcs.management.commands.seed_wcs_devices import DEMO_BRAND, DEVICES
from wcs.models import WcsEquipment


class Command(BaseCommand):
    help = "把仓储设备台账的「品牌」换成示例品牌（发布前清理，幂等）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--all", action="store_true",
            help="处理全表（含历史导入设备）；默认只处理演示样本那几条")
        parser.add_argument(
            "--apply", action="store_true",
            help="真正写库；不加这个参数只打印将要改什么")

    def handle(self, *args, **opts):
        qs = WcsEquipment.objects.exclude(brand="").exclude(brand=DEMO_BRAND)
        if not opts["all"]:
            qs = qs.filter(code__in=[d[0] for d in DEVICES])

        rows = list(qs.order_by("code").values_list("code", "name", "brand", "model_no"))
        scope = "全表" if opts["all"] else "仅演示样本"
        if not rows:
            self.stdout.write(self.style.SUCCESS(
                f"（{scope}）没有需要清理的品牌，已是示例品牌或为空。"))
            return

        self.stdout.write(f"（{scope}）将把 {len(rows)} 条记录的品牌改为「{DEMO_BRAND}」：")
        for code, name, brand, model_no in rows:
            self.stdout.write(
                f"  {code:<12} {name[:16]:<18} 品牌 {brand!r}"
                + (f"  型号 {model_no!r}（型号未改动，含厂商名请人工确认）" if model_no else ""))

        if not opts["apply"]:
            self.stdout.write(self.style.WARNING(
                "\n未写库。确认无误后加 --apply 再跑一次。"))
            return

        affected = qs.update(brand=DEMO_BRAND)
        self.stdout.write(self.style.SUCCESS(f"\n已更新 {affected} 条。"))
