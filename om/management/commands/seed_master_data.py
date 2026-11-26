"""补齐演示主数据与业务单据（可反复执行）。

为什么需要这个命令
------------------
上游系统里有上千条真实数据，但本项目库里只有 seed_demo 造的一点点
（产品 7 / 工单 6 / 物料搬运 0），页面上一眼就看得出"空"。
在真实数据导入之前，先用一个**结构真实、业务自洽**的数据集把界面撑起来。

三条原则
--------
1. **走业务路径，不裸插库。**
   派工单必须过 `DispatchList.dispatch_from_work_order`（防超派校验、
   单号发号、车间校验都在里面）；领料必须过 `mds.services.create_issue_request`。
   裸插库能造出"已派 120 / 计划 100"这种永远不该存在的状态，而且不报错。
2. **幂等。** 全部用 `get_or_create` 按编码/单号去重，跑第二遍不会翻倍。
3. **不碰已有数据。** seed_demo 造的那批单号保持不变，只在后面追加。

⚠️ 已知缺口（本命令顺带暴露出来的真实问题）
--------------------------------------------
`mds` 只有**领料(issue)** 有服务入口（`create_issue_request`）。
完工入库(receipt) / 销售发货(delivery) / 生产退料(return) 三种业务类型的
`MaterialDispatch` **没有任何代码会创建它**——也就是说上游系统 → MDS 的
"完工入库 / 发货 / 退料"三条链路还没接通。
本命令为了演示会直接建这三类单据，但**它们不代表链路已经通了**。

用法：
    python manage.py seed_mom --dry-run
    python manage.py seed_mom
"""

from datetime import date, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from common.enums import Workshop
from mdm.models import Product
from mes.models import DispatchList, WorkOrder
from om.models import Customer, OrderStatus, SalesOrder

# ---------------- 产品（无纺布袋行业） ----------------
# (编码后缀, 名称, 分类, 规格, 单位, 主车间, 单价)
PRODUCTS = [
    ("BX", "背心购物袋-小号", "vest", "260×420mm 60g", "wan_piece", Workshop.BAG, "680"),
    ("BX", "背心购物袋-大号", "vest", "300×500mm 70g", "wan_piece", Workshop.BAG, "820"),
    ("BX", "背心购物袋-加厚", "vest", "320×520mm 90g", "wan_piece", Workshop.BAG, "1050"),
    ("BQ", "保鲜袋-中号", "freshness", "250×350mm", "wan_piece", Workshop.BAG, "560"),
    ("BQ", "保鲜袋-大号", "freshness", "300×400mm", "wan_piece", Workshop.BAG, "620"),
    ("LT", "立体阀口袋", "composite", "500×700mm 100g", "piece", Workshop.BAG, "2.4"),
    ("RH", "复合手提袋", "composite", "350×400mm 覆膜", "wan_piece", Workshop.COATING, "1380"),
    ("RH", "复合手提袋-亚光", "composite", "380×450mm 亚光膜", "wan_piece", Workshop.COATING, "1520"),
    ("DD", "吊带吨袋", "hanging", "900×900×1100mm", "piece", Workshop.BAG, "36"),
    ("DD", "吊带吨袋-防潮", "hanging", "950×950×1150mm 内衬", "piece", Workshop.BAG, "42"),
    ("LJ", "连卷保鲜袋", "roll", "300mm×30m", "roll", Workshop.BAG, "18"),
    ("LJ", "连卷垃圾袋", "roll", "450mm×30m", "roll", Workshop.BAG, "22"),
    ("ZF", "自封袋-小号", "ziplock", "140×200mm", "wan_piece", Workshop.BAG, "420"),
    ("ZF", "魔术贴袋", "ziplock", "320×420mm 带魔术贴", "wan_piece", Workshop.BAG, "1260"),
    ("ZF", "魔术贴袋-双贴", "ziplock", "350×460mm 双贴", "wan_piece", Workshop.BAG, "1480"),
    ("MJ", "灭菌袋-医用", "sterilization", "200×350mm 医用级", "wan_piece", Workshop.PRINT, "2100"),
    ("MJ", "灭菌袋-自封", "sterilization", "250×380mm 自封", "wan_piece", Workshop.PRINT, "2350"),
    ("YT", "凹印彩袋-单色", "composite", "400×500mm", "wan_piece", Workshop.PRINT, "1680"),
    ("YT", "凹印彩袋-四色", "composite", "420×520mm", "wan_piece", Workshop.PRINT, "2280"),
    ("JB", "酒瓶包装袋", "composite", "120×350mm", "wan_piece", Workshop.COATING, "960"),
    ("JB", "酒瓶包装袋-加厚", "composite", "130×380mm 加厚", "wan_piece", Workshop.COATING, "1120"),
    ("WB", "围布-普通", "roll", "1000mm×50m", "meter", Workshop.FABRIC, "3.2"),
    ("WB", "围布-覆膜", "roll", "1200mm×50m 覆膜", "meter", Workshop.COATING, "5.6"),
    ("FB", "防尘罩", "composite", "1200×800mm", "piece", Workshop.FABRIC, "8.5"),
    ("FB", "家具防尘罩", "composite", "2000×1500mm", "piece", Workshop.FABRIC, "15"),
    ("SP", "食品包装袋", "freshness", "180×280mm 食品级", "wan_piece", Workshop.BAG, "720"),
    ("SP", "茶叶包装袋", "composite", "120×200mm 铝箔", "wan_piece", Workshop.COATING, "1560"),
    ("HC", "环保购物袋", "vest", "340×550mm 可降解", "wan_piece", Workshop.BAG, "1240"),
]

# ---------------- 客户 ----------------
CUSTOMERS = [
    ("KH", f"演示客户{i:02d}", f"演示客户{i:02d}", "演示联系人", 30)
    for i in range(1, 16)
]

# 工单数量的目标值：分布到 4 个已布点的车间
ORDER_COUNT = 30
WORKSHOP_MIX = [Workshop.BAG, Workshop.BAG, Workshop.BAG, Workshop.COATING,
                Workshop.PRINT, Workshop.FABRIC]


class Command(BaseCommand):
    help = "补齐演示数据（产品/客户/订单/工单/派工单/物料搬运），幂等"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    @transaction.atomic
    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        report = []

        # ---------- 1. 产品 ----------
        made_p = 0
        for i, (sfx, name, cat, spec, unit, ws, price) in enumerate(PRODUCTS, start=1):
            code = f"P-{sfx}-{100 + i:03d}"
            if Product.objects.filter(code=code).exists():
                continue
            made_p += 1
            if not dry:
                Product.objects.create(
                    code=code, name=name, category=cat, spec=spec, unit=unit,
                    workshop=ws, over_delivery_rate=Decimal("5.00"))
        report.append(("产品档案", made_p, Product.objects.count()))

        # ---------- 2. 客户 ----------
        made_c = 0
        for i, (sfx, name, short, contact, days) in enumerate(CUSTOMERS, start=1):
            code = f"C-{sfx}-{100 + i:03d}"
            if Customer.objects.filter(code=code).exists():
                continue
            made_c += 1
            if not dry:
                Customer.objects.create(
                    code=code, name=name, short_name=short,
                    contact=contact, phone=f"138{1000 + i:04d}0000",
                    payment_days=days,
                    credit_limit=Decimal("500000") + i * 100000)
        report.append(("客户", made_c, Customer.objects.count()))

        # ---------- 3. 销售订单 ----------
        products = list(Product.objects.filter(code__startswith="P-").order_by("code"))
        customers = list(Customer.objects.filter(code__startswith="C-").order_by("code"))
        made_o = 0
        if products and customers:
            today = date.today()
            for i in range(ORDER_COUNT):
                p = products[i % len(products)]
                c = customers[i % len(customers)]
                no = f"SO-{today:%Y%m%d}-{i + 1:04d}"
                if SalesOrder.objects.filter(order_no=no).exists():
                    continue
                made_o += 1
                if not dry:
                    qty = Decimal(str(50 + (i * 17) % 450))
                    # status 一律从 pending 起：**done 不许直接给**。
                    # 原来按下标轮着给 done，造出的订单既没发货也没工单，
                    # 界面上就是"已完成但进度 0%"，而账面不报错。
                    # 真正的 producing/done 在下面两处派生（有工单 → producing；
                    # 发货满量 → done，由发货流程自己置）。
                    SalesOrder.objects.create(
                        order_no=no, customer=c, product=p, total_qty=qty,
                        unit=p.unit, price=Decimal(p.code[-1] or "1") * 100,
                        delivery_date=today + timedelta(days=10 + i % 30),
                        status=OrderStatus.PENDING,
                        # priority 是**整数**（工单里用来排序，5 常规 / 8 加急 / 10 特急），
                        # 不是枚举字符串 —— 第一次写 "urgent" 直接报 ValueError。
                        priority=[5, 8, 5, 10][i % 4],
                        salesperson="内销一组")
        report.append(("销售订单", made_o, SalesOrder.objects.count()))

        # ---------- 4. 工单 ----------
        orders = list(SalesOrder.objects.order_by("order_no"))
        made_w = 0
        for i, so in enumerate(orders):
            if WorkOrder.objects.filter(sales_order=so).exists():
                continue
            # **每 4 张订单留 1 张不建工单**，让"待排产"这一档有真实样本可看。
            #
            # 为什么不是去改派生规则：规则是"有工单 → 生产中"，它是对的。
            # 但 seed 给每张订单都建了工单，于是派生后 72 张全是 producing，
            # 界面上"待排产"一档没有样本 —— 和"心跳没有 ok 样本"是同一类问题
            # （没有样本 → 那一档功能看起来不存在 → 没人发现它坏了）。
            #
            # 留下的这些订单是**真实可操作**的：点"转工单"能正常走通，不是死数据。
            if i % 4 == 3:
                continue
            made_w += 1
            if dry:
                continue
            ws = WORKSHOP_MIX[i % len(WORKSHOP_MIX)]
            route = so.product.routes.first() if hasattr(so.product, "routes") else None
            WorkOrder.objects.create(
                # 工单已**没有** workshop 字段（单据层级：车间归派工单），
                # 原来这里还传 workshop= 会直接 TypeError —— 造数命令整个跑不动。
                # 车间归属在下面 dispatch_from_work_order 里落到派工单上。
                wo_no=WorkOrder.next_no(), sales_order=so, product=so.product,
                route=route, team=f"班组{(i % 4) + 1}",
                plan_qty=so.total_qty,
                plan_start=date.today() + timedelta(days=i % 20),
                plan_end=date.today() + timedelta(days=20 + i % 20),
                # ⚠ 2026-10-19 修：这里原来是
                #   status=["not_started", "running", "running", "done"][i % 4]
                # —— 按数组下标轮着造状态，跟派工单、完工量**毫无关系**。
                # 后果：1/4 的工单造出来就是 done，但它的派工单全是 pending/assigned、
                # finished_qty 是 0。全库 42 张里有 11 张这种自相矛盾的工单。
                # 而 done 会让"改计划数量"被永久锁死（提示"请先撤回派工"，
                # 可那操作根本不存在），用户在界面上无从下手。
                #
                # 现在只造 not_started / running：
                # **done 必须由真实报工产生，造数不许直接给** ——
                # 否则"已完工"是凭空来的事实，且它自己就违反 check_seed 的
                # 「未达标却已完工」「已完工却无入库」两条不变量。
                status=["not_started", "running", "running"][i % 3],
                priority=so.priority)
        report.append(("工单", made_w, WorkOrder.objects.count()))

        # 任务1 的后半段：**订单状态由事实派生** —— 已生成工单的订单置 producing。
        # 不做这一步的话，上面"一律 pending"会让 42 张单一律停在待排产，
        # 而它们明明已经有工单在生产（另一种"状态与事实不符"）。
        if not dry:
            derived = (SalesOrder.objects
                       .exclude(status=OrderStatus.CANCELLED)
                       .exclude(status=OrderStatus.DONE)
                       .filter(work_orders__isnull=False)
                       .distinct())
            n_prod = 0
            for so in derived:
                if so.status != OrderStatus.PRODUCING:
                    so.status = OrderStatus.PRODUCING
                    so.save(update_fields=["status", "updated_at"])
                    n_prod += 1
            if n_prod:
                self.stdout.write(f"  订单派生：{n_prod} 张因已有工单置为「生产中」")

        # ---------- 5. 派工单（走业务路径，防超派） ----------
        made_d = 0
        for i, wo in enumerate(WorkOrder.objects.order_by("wo_no")):
            if wo.dispatches.exists():
                continue
            if dry:
                made_d += 1
                continue
            plan = float(wo.plan_qty)
            # 拆成 1~3 张，合计不超过计划量（服务层会校验，这里主动守规矩）
            parts = [plan] if i % 3 == 0 else (
                [plan * 0.6, plan * 0.4] if i % 3 == 1 else
                [plan * 0.4, plan * 0.3, plan * 0.3])
            machines = list(wo.product.__class__.objects.none())
            try:
                # 车间从**路线第一道工序**取（工单自己没有 workshop 了）；
                # 没路线的工单按 WORKSHOP_MIX 轮着给，保证派工单上一定有车间，
                # 否则工单完工入库时推不出归属，会落到全厂共用成品仓。
                first_step = (wo.route.steps.order_by("seq").first()
                              if wo.route_id else None)
                ws = (first_step.workshop if first_step else
                      WORKSHOP_MIX[i % len(WORKSHOP_MIX)])
                rows = DispatchList.dispatch_from_work_order(
                    wo,
                    [{"workshop": ws, "plan_qty": round(x, 2),
                      "team": wo.team} for x in parts],
                    actor="seed_mom")
                made_d += len(rows)
            except Exception as e:  # noqa: BLE001 - 造数据时单条失败不该中断全部
                self.stderr.write(f"  跳过 {wo.wo_no}：{e}")
        report.append(("派工单", made_d, DispatchList.objects.count()))

        # ---------- 6. 物料搬运 ----------
        # 领料走服务层（会真实扣减库存）；其余三类没有服务入口，直接建并标注
        made_m = 0
        if not dry:
            from mds.models import MaterialDispatch
            from mds.services import create_issue_request, submit
            from wms.models import Warehouse

            # 车间 → 线边仓；没有线边仓的车间（如印刷）落到原料仓。
            # warehouse 在模型上是 NOT NULL，不指定会 IntegrityError。
            LS = {"fabric": "WH-LS-FABR", "coating": "WH-LS-COAT",
                  "bag": "WH-LS-BAG", "flexo": "WH-LS-FLEX"}
            wh_by_code = {w.code: w for w in Warehouse.objects.all()}
            fallback_wh = wh_by_code.get("WH-RAW") or Warehouse.objects.first()

            dispatches = list(DispatchList.objects.order_by("dispatch_no")[:60])
            for i, d in enumerate(dispatches):
                # 幂等：**不能**用自算的 request_no 判断 —— request_no 是
                # 服务内部用 LA 序列生成的，我算的那个号库里永远不会存在，
                # 于是每次重跑都会再发一遍领料申请（重复扣料）。
                # 正确判据是"这张派工单是否已经有过领料单"。
                if MaterialDispatch.objects.filter(
                        source_no=d.dispatch_no,
                        biz_type="issue").exists():
                    continue
                try:
                    # create_issue_request 返回 **dict**：
                    #   {request_no, dispatches(按仓库拆成 1~N 条), shortage, warnings}
                    # 不是单条对象 —— 第一次这里当成对象用，直接 AttributeError。
                    res = create_issue_request(
                        source_no=d.dispatch_no,
                        material_code=f"RM-{i % 12:02d}",
                        qty=Decimal(str(round(float(d.plan_qty) * 1.02, 2))),
                        workshop=d.workshop, actor="seed_mom")
                    got = res["dispatches"]
                    made_m += len(got)
                    if res.get("shortage"):
                        self.stderr.write(
                            f"  缺料 {d.dispatch_no}：还差 {res['shortage']}")
                    if i % 3 == 0:
                        for one in got:
                            submit(one, actor="seed_mom")
                except Exception as e:  # noqa: BLE001
                    self.stderr.write(f"  领料跳过 {d.dispatch_no}：{e}")

            # 完工入库 / 销售发货 / 生产退料：**没有服务入口**（见文件头说明）
            for i, d in enumerate(dispatches[:30]):
                for biz, direction in (("receipt", "in"), ("delivery", "out"),
                                       ("return", "in")):
                    no = f"MR-{biz[:2].upper()}-{date.today():%Y%m%d}-{i + 1:03d}"
                    if MaterialDispatch.objects.filter(request_no=no).exists():
                        continue
                    qty = Decimal(str(round(float(d.plan_qty) * 0.98, 2)))
                    # 已执行量：偶数下标当作"已执行完"，奇数当作"还没执行"。
                    # 状态由它派生（见下），保证 done ⇔ executed_qty 足额 ——
                    # 这两个值必须来自同一个变量，否则又会造出"done 但 0 执行"。
                    executed_qty_seed = qty if i % 2 == 0 else Decimal("0")
                    MaterialDispatch.objects.create(
                        dispatch_no=MaterialDispatch.next_no(),
                        request_no=no, biz_type=biz, direction=direction,
                        source_type="dispatch", source_no=d.dispatch_no,
                        workshop=d.workshop,
                        warehouse=wh_by_code.get(LS.get(d.workshop, ""), fallback_wh),
                        material_code=d.work_order.product.code,
                        material_name=d.work_order.product.name,
                        unit=d.work_order.product.unit, qty=qty,
                        executed_qty=executed_qty_seed,
                        # 同理：**done 由 executed_qty 派生，不直接给**。
                        # 注：这里是 mds.MaterialDispatch（物料搬运），不是派工单；
                        # 派工单全部走 dispatch_from_work_order，天然是 pending。
                        status=("done" if executed_qty_seed >= qty else
                                ("executing" if executed_qty_seed > 0 else "pending")),
                        remark="演示数据：该业务类型当前无服务入口，由 seed_mom 直接创建")
                    made_m += 1
        report.append(("物料搬运", made_m, 0 if dry else _count_mds()))

        self.stdout.write("")
        for name, made, total in report:
            tag = "[dry-run] " if dry else ""
            self.stdout.write(f"{tag}{name:8} 新建 {made:4} 条，现有 {total:4} 条")
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"{'[dry-run] 预演完成' if dry else '完成'}"))


def _count_mds():
    from mds.models import MaterialDispatch

    return MaterialDispatch.objects.count()
