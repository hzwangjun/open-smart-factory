"""一键灌入演示数据 + 角色授权。

用法：
    python manage.py seed_demo            # 灌数据（幂等）
    python manage.py seed_demo --flush    # 先清空业务数据再灌
"""

from datetime import datetime
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from common.models import UserWorkshop
from dashboard import roles
from mes.models import (DispatchList, QualityRecord, ReportRecord, WorkOrder)
from mes.services import WorkOrderService
from mdm.models import (Bom, Machine, MachineStatus, Operation, ProcessRoute,
                        ProcessStep, Product, WorkCenter, Workshop)
from om.models import (Customer, OrderStatus, Priority, SalesOrder,
                       Supplier)
from wms.models import Inventory, Location, StockMovement, Warehouse
from wms.services import wms_service


# (用户名, 角色, 密码, 额外可见车间)
USERS = [
    ("admin",    "系统管理员", "admin123", None),
    ("zhuguan",  "生产主管",   "demo1234", None),
    ("jihua",    "计划员",     "demo1234", None),
    ("xiaoshou", "销售员",     "demo1234", None),
    ("cang",     "仓管员",     "demo1234", None),
    ("guest",    "只读访客",   "demo1234", None),
    # 车间维度角色：可见车间**必须是有数据的那个**。
    # ⚠ 这里原来是 ["flexo"]，而本种子的工艺路线/工单几乎不落在柔印车间 ——
    #   实测（2026-10-21 现网）74 张派工单：bag 78 / fabric 29 / print 10 /
    #   coating 8 / '' 2，**没有一张 flexo**。于是 chejian 登录后：排产概览 0 条、
    #   工单页 0 条 —— 不报错、只表现为空列表，演示时一定会被当成"数据丢了"。
    # 改归制袋车间（bag）也不是为了好看：`mdm/.../seed_org.py` 里 chejian 对应
    # 「唐志刚 / T-BAG / 车间主任」、jitai 对应「曾小军 / T-BAG / 班组长」——
    # **组织主数据早就说是制袋，与这里写的 flexo 本来就矛盾**，这才是根因。
    # 不造 flexo 数据（那要同时动工单/派工/报工三张表，为一个演示账号不值）。
    ("chejian",  "车间主任",   "demo1234", ["bag"]),
    ("jitai",    "机台长",     "demo1234", ["bag"]),
]


def workshop_scope_gaps(users=None):
    """演示账号的车间归属里，**没有任何派工单**的那些 → ``[(用户名, 车间码)]``。

    为什么需要这个检查：``resolve_workshops()`` 只看 ``UserWorkshop`` 表，
    车间码写错 / 写成一个没有数据的车间**不会报错** —— 账号登录后所有按车间
    过滤的页面都是空的，看起来像"数据丢了"，而日志里一个字都没有。
    实测（2026-10-21）：``chejian`` 授在 ``flexo``，而现网 74 张派工单里没有
    flexo，排产概览与工单页都是 0 条。

    判据用"该车间至少有 1 张派工单"，因为**派工单是车间归属的唯一事实来源**
    （``WorkOrder`` 上已经没有 workshop 字段，见 ``mes/scoping.py`` 的说明）。
    """
    from mes.models import DispatchList

    gaps = []
    for username, _role, _pwd, shops in (USERS if users is None else users):
        for code in (shops or []):
            if not DispatchList.objects.filter(workshop=code).exists():
                gaps.append((username, code))
    return gaps


# ==================== 工艺路线定义 ====================
# 2026-12-16 用户拍板「方案 A 根治」：7 条 demo 路线从塑料薄膜袋（吹膜/柔印/热切…）
# 改成**无纺布袋真实工艺**，并与 `Operation` 主数据（制布/分切/凹印/淋膜/制袋/
# 质检入库）挂钩 —— 与数据迁移 `mdm/0053_nonwoven_demo_routes.py` 同一份目标表。
# 改之前两处必须一起改：只改迁移不改 seed，重跑 seed_demo 会把路线又写回塑料薄膜袋。
#
# 用户确认的无纺布袋工艺（不可改）：
#   粒子料 → 制布 → 无纺布卷料
#   制布半成品 → 分切 → 提手卷料（提手在制袋工序使用）
#   外采膜 → 凹印 → 凹印半成品
#   凹印膜 + 布卷料 → 淋膜 → 制袋 → 质检入库
#
# 每条工序：
#   (工序名, 车间code, 工作中心名, 标准工时h, 标准节拍件/h, Operation码, 备注)
# 约定：
#   · workshop 按**工序**定：制布/分切=fabric、凹印=print、淋膜=coating、
#     制袋/质检入库=bag；
#   · 只有最后一道「质检入库」的 qc_required=True；
#   · 被合并进「制袋」的子工序（热切/冲孔/缝合/提手…）写进 remark，不单独建行；
#     合并后的制袋工时/节拍置 0 并标「工时/节拍待标定」（不编数，等 calibrate 标定）；
#   · 1:1 改名的工序（吹膜→制布 等）沿用旧标定值；
#   · 工作中心名同样用无纺布袋工艺名（制布机组 / 凹印机组N# / 淋膜机组N# / 制袋机组N#，
#     质检入库=包装台），与迁移 `mdm/0054_nonwoven_workcenter_names` 同一套；重跑本命令时
#     `get_or_create(name=...)` 会复用已改名的 WorkCenter，不会再造出「吹膜机组」。
ROUTE_SPECS = {
    "P-BQ-003": [           # 制布 → 分切(支线) → 凹印 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.0, 6500, "FABRIC", ""),
        ("分切", "fabric", None, 0.0, 0, "SPLIT",
         "制布半成品经分切得到提手卷料；提手在制袋工序使用；工时/节拍待标定"),
        ("凹印", "print", None, 0.0, 0, "PRINT",
         "外采膜（白膜/镀铝膜）凹印；工时/节拍待标定"),
        ("制袋", "bag", "制袋机组1#", 0.0, 0, "BAG",
         "并入：分切制袋；工时/节拍待标定"),
        ("质检入库", "bag", "包装台", 0.6, 15000, "QC", ""),
    ],
    "P-BX-002": [           # 制布 → 凹印 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.0, 6000, "FABRIC", ""),
        ("凹印", "print", "凹印机组1#", 1.5, 8000, "PRINT", ""),
        ("制袋", "bag", "制袋机组2#", 0.0, 0, "BAG",
         "并入：热切背心；工时/节拍待标定"),
        ("质检入库", "bag", "包装台", 0.8, 15000, "QC", ""),
    ],
    "P-DD-005": [           # 制布 → 凹印 → 淋膜 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.5, 5500, "FABRIC", ""),
        ("凹印", "print", "凹印机组2#", 1.5, 7000, "PRINT", ""),
        ("淋膜", "coating", "淋膜机组1#", 2.0, 6000, "COATING", ""),
        ("制袋", "bag", "制袋机组3#", 0.0, 0, "BAG",
         "并入：提手缝合（提手料见 BOM）；工时/节拍待标定"),
        ("质检入库", "bag", "包装台", 1.2, 5000, "QC", ""),
    ],
    "P-LJ-006": [           # 制布 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.0, 6500, "FABRIC", ""),
        ("制袋", "bag", "制袋机组4#", 0.0, 0, "BAG",
         "并入：分切卷筒；工时/节拍待标定"),
        ("质检入库", "bag", "卷筒包装台", 0.5, 15000, "QC", ""),
    ],
    "P-LT-001": [           # 制布 → 凹印 → 淋膜 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.0, 6000, "FABRIC", ""),
        ("凹印", "print", "凹印机组1#", 1.5, 8000, "PRINT", ""),
        ("淋膜", "coating", "淋膜机组1#", 1.5, 7000, "COATING", ""),
        ("制袋", "bag", "制袋机组2#", 0.0, 0, "BAG",
         "并入：热切制袋、冲孔；工时/节拍待标定"),
        ("质检入库", "bag", "包装台", 1.0, 10000, "QC", ""),
    ],
    "P-RH-004": [           # 制布 → 凹印 → 淋膜 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.0, 6000, "FABRIC", ""),
        ("凹印", "print", "凹印机组2#", 1.5, 7500, "PRINT", ""),
        ("淋膜", "coating", "淋膜机组2#", 1.2, 6000, "COATING", ""),
        ("制袋", "bag", "制袋机组5#", 0.0, 0, "BAG",
         "并入：缝合制袋；工时/节拍待标定"),
        ("质检入库", "bag", "包装台", 1.0, 9500, "QC", ""),
    ],
    "P-ZF-007": [           # 制布 → 凹印 → 淋膜 → 制袋 → 质检入库
        ("制布", "fabric", "制布机组", 2.0, 6200, "FABRIC", ""),
        ("凹印", "print", "凹印机组1#", 1.5, 8000, "PRINT", ""),
        ("淋膜", "coating", "淋膜机组1#", 1.3, 7000, "COATING", ""),
        ("制袋", "bag", "制袋机组6#", 0.0, 0, "BAG",
         "并入：切袋封口；工时/节拍待标定"),
        ("质检入库", "bag", "包装台", 0.8, 15000, "QC", ""),
    ],
}


class Command(BaseCommand):
    help = "灌入演示数据并完成角色/车间授权"

    def add_arguments(self, parser):
        parser.add_argument(
            "--ship-state", choices=["all", "partial", "none"], default="partial",
            help="演示用的发货状态：all=全部交满 / partial=一半单部分交付 / "
                 "none=全部未交。**状态由参数表达，不靠重复执行**（重复执行是幂等的）")
        parser.add_argument("--flush", action="store_true",
                            help="先清空业务数据")

    @transaction.atomic
    def handle(self, *args, **options):
        self._ship_state = options.get("ship_state", "partial")
        if options["flush"]:
            self._flush()
        roles.sync_roles()
        self._users()
        # 自动排产的内置策略（2026-11-26 用户报障「自动排产功能没了」）。
        # 为什么挂在这里：seed_demo 是 README 快速开始的第一步，而策略表为空时
        # overview 的 can_run=false、优化目标下拉空白、预览按钮灰 —— 页面看着像
        # 功能被删了，实际只是没数据。原来只靠一条独立命令 seed_scheduling_policies，
        # README 没提，按文档装环境的人必然踩。挂进来后按 README 走完就有策略。
        # 该命令幂等（按 name get_or_create，且不动已有 is_default），重复跑安全。
        call_command('seed_scheduling_policies', verbosity=0)
        self._master_data()
        self._partners()
        orders = self._orders()
        # 发货必须放在**所有数据建好之后**：它依赖成品仓的库存，
        # 而库存是报工入库产生的、仓库是 _warehouse() 建的。
        # 放在 _orders() 内部会和建库/建库存抢时序。
        self._ship(orders)
        self._check_workshop_scopes()
        self._summary()

    def _check_workshop_scopes(self):
        """账号的车间归属必须落在**有派工单**的车间上（在数据建完之后查）。

        为什么放在最后而不是 ``_users()`` 里：这个判据要看派工单，
        而派工单是在 ``_orders()`` 里造的。在 ``_users()`` 时查，永远是 0 张，
        检查会变成"每次 seed 都报错"，然后被人删掉。
        """
        gaps = workshop_scope_gaps()
        if not gaps:
            return
        detail = "、".join(f"{u}→{c}" for u, c in gaps)
        raise CommandError(
            "这些演示账号的车间归属里没有任何派工单：%s\n"
            "登录后按车间过滤的页面会全部为空，且不报错（看起来像数据丢了）。\n"
            "改 USERS 里对应的车间码（必须是有派工单的那个），不要造数据来凑。" % detail)

    # ---------- 工艺路线 ----------
    def _route_for(self, product):
        """为产品建/更新一条工艺路线，并**同步**工序（幂等且可自愈）。

        为什么必须是"同步"而不是"不存在才建"
        ------------------------------------
        早先的实现是 ``if not r.steps.exists():`` 才灌工序 ——
        只在空表时生效。结果是：库里已经有那 3 条错误路线（工序完全相同）时，
        再跑多少次seed 都不会纠正它们，用户的"数据还是空的"永远修不好。
        改成"按序号逐条对齐"后：
          - 工序内容/工时变了会被 update 掉；
          - 多余的旧工序会被删掉；
          - 重复跑不会产生重复行（靠 seq 的唯一约束 + get_or_create）。

        删多余工序要注意外键：ProcessStep 被派工单以 SET_NULL 引用，
        删掉只会把派工单的工序置空，不会连带删数据，可接受。
        """
        spec = ROUTE_SPECS.get(product.code)
        if not spec:
            # 没有定义的品类：仍建一条只有质检入库的最小路线，
            # 保证"每个产品都有路线"这条业务底线不破。
            spec = [("质检入库", "bag", "包装台", 0.8, 12000, "QC", "")]

        route, _ = ProcessRoute.objects.get_or_create(
            code=f"PR-{product.code}",
            defaults={"name": f"{product.name}标准工艺", "product": product,
                      "version": "v1.0",
                      "remark": f"{product.name}的默认生产工艺路线"})

        last = len(spec)
        op_by_code = {o.code: o for o in Operation.objects.all()}
        for seq, (nm, w, wc, sh, rate, op_code, rm) in enumerate(spec, start=1):
            op = op_by_code.get(op_code)
            if op is None:
                raise CommandError(
                    f"工序主数据缺少 {op_code}（{nm}）—— 先跑 migrate 建 Operation")
            # work_center 2026-11-20 起是 FK：按名字取/建主数据，不把字符串
            # 直接赋给 FK（那会写成非法 pk）。seed 里的机组名（热切/冲孔等）
            # 可能比迁移初值表多，get_or_create 自动补齐，幂等。
            # 2026-12-16 起个别新工序（如 BQ-003 的凹印）不指定工作中心 → None。
            center = None
            if wc:
                center, _ = WorkCenter.objects.get_or_create(
                    name=wc, defaults={"code": f"WC-{wc}"})
            ProcessStep.objects.update_or_create(
                route=route, seq=seq,
                defaults={"name": nm, "workshop": w, "work_center": center,
                          "std_hours": sh, "std_rate": rate,
                          "operation": op, "remark": rm,
                          # 只有最后一道「质检入库」需质检
                          "qc_required": (seq == last and op_code == "QC")})
        # 删掉超出新工序数的旧行（路线缩短时的残留）
        route.steps.filter(seq__gt=last).delete()
        return route

    # ---------- 主数据：产品 / BOM / 工艺 / 机台 ----------
    def _master_data(self):
        products = []
        for code, name, cat, unit, w in [
            ("P-LT-001", "立体阀口袋", "sterilization", "wan_piece", "bag"),
            ("P-BX-002", "背心购物袋", "vest", "wan_piece", "bag"),
            ("P-BQ-003", "保鲜袋", "freshness", "wan_piece", "bag"),
            ("P-RH-004", "复合手提袋", "composite", "piece", "composite"),
            ("P-DD-005", "吊带吨袋", "hanging", "piece", "fabric"),
            ("P-LJ-006", "连卷保鲜袋", "roll", "wan_piece", "bag"),
            ("P-ZF-007", "自封骨袋", "ziplock", "wan_piece", "bag"),
        ]:
            p, _ = Product.objects.get_or_create(
                code=code, defaults={"name": name, "category": cat,
                                     "unit": unit, "workshop": w})
            products.append(p)
        self.products = products

        p0 = products[0]
        if not Bom.objects.filter(product=p0).exists():
            root = Bom.objects.create(product=p0, level=1, quantity=1,
                                      unit="个")
            for mc, mn, q, loss in [("M-FILM-01", "PE薄膜", 3.2, 2.0),
                                    ("M-INK-02", "凹版油墨", 0.05, 5.0),
                                    ("M-GLUE-03", "复合胶水", 0.12, 3.0)]:
                Bom.objects.create(product=p0, parent=root, material_code=mc,
                                   material_name=mn, quantity=q,
                                   loss_rate=loss, unit="kg", level=2)

        routes = []
        # 遍历**库里所有**产品，而不只是本次新建的这7 个。
        # 为什么：业务底线是"每个产品都至少有 1 条工艺路线"，
        # 否则排产时挑不出路线，工单只能手工挂错别的产品的工艺。
        # 库里可能存在本命令之外建出来的产品（历史数据、调试期建的），
        # 一样要补上兜底路线；没在 ROUTE_SPECS 里的走最小路线。
        for p in Product.objects.all():
            r = self._route_for(p)
            routes.append(r)
        self.routes = routes
        self.route_by_product = {r.product_id: r for r in routes}

        machines = []
        n = 0
        # 车间码 → 机台编码前缀。
        # 为什么不能直接用 `wcode[:2].upper()`：`coating` 与 `composite` 前两位
        # 都是 `co`，两个车间会生成同一批 `MC-CO-01/02`。`get_or_create` 按 code
        # 匹配，于是**复合车间拿回来的是淋膜车间的机台对象**（workshop='coating'），
        # 派工时的跨车间校验（DispatchList._dispatch_locked）就会报
        # "所选机台不属于派工车间" —— 报错信息指的是派工，根因却在取码重复。
        # 其余前缀与历史一致（BA / BL / FL / FA / CO / PR），只给 composite 单独取 CM，
        # 这样既有数据与 settings、sim_machine_layout 里引用的 `MC-BA-01` 等不受影响。
        ws_abbr = {"composite": "CM"}
        for wcode, wname in Workshop.choices:
            for k in range(1, 3):
                n += 1
                m, _ = Machine.objects.get_or_create(
                    code=f"MC-{ws_abbr.get(wcode, wcode[:2].upper())}-{k:02d}",
                    defaults={
                        "name": f"{wname}-{k:02d}号机",
                        "workshop": wcode,
                        "machine_type": ["柔印机", "复合机", "制袋机",
                                         "圆织机", "吹膜机"][n % 5],
                        "rated_speed": [8000, 6000, 12000][n % 3],
                        "status": (MachineStatus.RUNNING if n % 3
                                   else MachineStatus.STANDBY),
                    })
                machines.append(m)
        self.machines = machines

    # ---------- 客户 / 供应商主数据 ----------
    def _partners(self):
        """客户与供应商。

        为什么种子必须先建主数据再建订单
        --------------------------------
        客户从 V1.1 起是外键。原来直接把客户名写成字符串，于是同一个客户
        在订单里会出现"华南零食集团 / 华南零食 / 华南零食集团有限公司"三种写法，
        按客户统计销售额直接算错，而且不报错。种子数据如果继续写字符串，
        就是在复制这个坏习惯。

        联系方式/地址都填上：建单时收货信息要**从客户主档自动带出**，
        客户是空地址的话，演示时"选客户自动带出收货地址"这个能力就看不出来。
        """
        # 使用独立的演示编码，避免占用已有业务客户的编码。
        rows = [(f"DEMO-C{i:04d}", f"演示客户{i:02d}", f"演示客户{i:02d}",
                 "演示联系人", "", f"演示地址{i:02d}", 30, "0")
                for i in range(1, 6)]
        customers = []
        for code, name, short, contact, phone, addr, days, credit in rows:
            # 仅复用同名演示记录，不覆盖已有客户资料。
            info = {"short_name": short, "contact": contact, "phone": phone,
                    "address": addr, "payment_days": days,
                    "credit_limit": Decimal(credit)}
            c, created = Customer.objects.get_or_create(
                name=name, defaults={"code": code, **info})
            customers.append(c)

        sup_rows = [(f"DEMO-S{i:04d}", f"演示供应商{i:02d}", f"演示供应商{i:02d}",
                     "演示联系人", "", f"演示地址{i:02d}", kind)
                    for i, kind in enumerate(("film", "fabric", "ink", "outsource"), 1)]
        suppliers = []
        for code, name, short, contact, phone, addr, stype in sup_rows:
            info = {"short_name": short, "contact": contact, "phone": phone,
                    "address": addr, "supply_type": stype}
            s, created = Supplier.objects.get_or_create(
                name=name, defaults={"code": code, **info})
            suppliers.append(s)

        self.customers = customers
        self.suppliers = suppliers

    # ---------- 销售订单 ----------
    def _orders(self):
        products, machines = self.products, self.machines
        customers, suppliers = self.customers, self.suppliers
        orders = []
        for i in range(1, 11):
            p = products[i % len(products)]
            # 状态与交付量都不写死：由下面的"发货"推出来（造过程不造结果）。
            # 写死的话会出现"status=DONE 但只交付一半"这种模型自己不允许的组合。
            total = 20 + i * 5
            # 每 3 张订单指定一次供应商（模拟"客户指定膜供应商"）；
            # 其余不指定，走通用 BOM。空 vs 有值两种情形都要在演示数据里出现，
            # 否则"指定供应商"这个字段在页面上永远是空的。
            supplier = suppliers[i % len(suppliers)] if i % 3 == 0 else None
            o, created = SalesOrder.objects.get_or_create(
                order_no=f"SO-20261016-{i:04d}",
                defaults={
                    "customer": customers[i % len(customers)],
                    "supplier": supplier,
                    "product": p, "total_qty": total,
                    "unit": p.unit,
                    "price": round(0.5 + i * 0.1, 2),
                    "delivery_date": "2026-10-25",
                    "priority": [Priority.NORMAL, Priority.HIGH,
                                 Priority.URGENT][i % 3],
                    "salesperson": ["演示销售01", "演示销售02", "演示销售03"][i % 3],
                })
            # 订单已经存在（重复执行种子）时，get_or_create 会整段跳过，
            # 于是 supplier 永远是空的 —— 演示时"客户指定供应商"这一列
            # 全空，看不出这个能力。这里只补**空值**，不覆盖已有值：
            # 已指定过的订单不因为重跑种子而改供应商（那是在改业务数据）。
            if not created and supplier and o.supplier_id is None:
                o.supplier = supplier
                o.save(update_fields=["supplier", "updated_at"])

            # 收货信息同理：老订单是"加字段之前"建的，ship_to_* 全空。
            # 演示数据里补上（取客户主档当前值），否则"选客户自动带出收货
            # 地址"这个能力在列表/详情里完全看不出来。
            # 注意：这**只是演示数据的便利**，不是数据正确性声明 ——
            # 真实历史订单的收货地址无法事后得知，不该这样回填。
            if not created and not (o.ship_to_address or o.ship_to_contact):
                filled = SalesOrder.ship_to_defaults_from(o.customer)
                if filled["ship_to_address"]:
                    for k, v in filled.items():
                        setattr(o, k, v)
                    o.save(update_fields=["ship_to_address",
                                          "ship_to_contact", "ship_to_phone",
                                          "updated_at"])
            orders.append(o)

        # ---------- 生产工单（造"过程"，不造"结果"） ----------
        #
        # 为什么数量从 0 开始、由派工+报工累加出来
        # ----------------------------------------
        # 原来这里把 finished_qty 直接赋成 done、报工用 ReportRecord.objects.create()
        # 凭空造一条 —— 于是"报工累加 / F() 双向同步 / 达标自动完工 / 防超派"
        # 这些**过程性能力在演示数据里零痕迹**：派工表 0 条、报工全未挂派工，
        # 点开派工单页是空列表，追溯链在数据层就是断的。
        # 种子数据的价值是"能演示过程"，不是"凑出漂亮的终态"。
        for i, o in enumerate(orders[:6], start=1):
            p = o.product
            w = p.workshop or Workshop.BAG
            plan = float(o.total_qty)
            # 产量独立设定：订单交付量现在由"发货"产生，不能再拿它当产量 ——
            # 否则 delivered=0 → 不生产 → 没库存 → 发不了货，死循环。
            done = round(plan * [1.0, 0.5, 0.0, 0.8, 1.0, 0.3][i % 6], 2)
            # 工艺路线必须按**本工单的产品**取，不能统一用 routes[0]：
            # 10 个产品现在各有各的工序链，统一取第一条会让 6 张工单里有 5 张
            # 挂错路线，工艺路线可视化与工单实绩就对不上了。
            route = self.route_by_product.get(p.id)

            wo, _ = WorkOrder.objects.get_or_create(
                wo_no=f"WO-20261016-{i:04d}",
                defaults={
                    "sales_order": o, "product": p,
                    "route": route,
                    # 这里**故意不传 machine / workshop**：这两个字段已经从
                    # WorkOrder 上删了（见 mes/models.py 第 168 行注释 ——
                    # 车间信息的唯一来源是 DispatchList.workshop，工单阶段
                    # 还没有派工，谈"哪个车间哪台机"是提前假设）。
                    # 2026-11-26 之前这里传了旧字段名，导致 seed_demo 在
                    # 第一次 get_or_create 就抛 FieldError（'machine',
                    # 'workshop' 不是 WorkOrder 的字段），README 的快速开始
                    # 第 4 步直接崩 —— 属模型演进后没回头同步种子命令。
                    "team": ["甲班", "乙班", "丙班"][i % 3],
                    "plan_qty": plan,
                    # 数量与状态都从 0 / not_started 起步，由下面的派工+报工推出来
                    "finished_qty": 0, "good_qty": 0, "scrap_qty": 0,
                    "plan_start": timezone.make_aware(
                        datetime(2026, 10, 17, 8, 0)),
                    "plan_end": timezone.make_aware(
                        datetime(2026, 10, 20, 18, 0)),
                })

            # ① 派工：走 service 方法（防超派校验 / NoSequence 取号 /
            #    ASSIGNED 初始状态都真的走一遍），不要直接 objects.create()
            if not wo.dispatches.exists() and done > 0:
                # 派工必须带 step_id：不带的话派工单的"工序归属"是 NULL，
                # 而这正是"派工丢工序归属"——追溯时不知道这张单做的是哪道工序。
                last_step = (route.steps.order_by("seq").last()
                             if route and route.steps.exists() else None)
                # 机台必须**取自本车间**：`machines` 是所有车间的机台混在一起，
                # 早年按 `i % len(machines)` 取，取到"柔印车间的机台派给制袋车间"，
                # 被 DispatchList._dispatch_locked 的跨车间校验挡住
                # （"所选机台不属于派工车间"）。演示数据如果绕过这条校验去直接
                # create，就会掩盖真实业务约束 —— 所以这里挑同车间的机台，
                # 而不是让校验失效。
                ws_machines = [m for m in machines if m.workshop == w] or machines
                machine = ws_machines[i % len(ws_machines)]
                DispatchList.dispatch_from_work_order(
                    wo,
                    [{"workshop": w, "plan_qty": plan,
                      "machine_id": machine.pk,
                      "team": wo.team,
                      "step_id": last_step.pk if last_step else None}],
                    actor="")
                d = wo.dispatches.order_by("pk").last()

                # ② 认领：assigned → running（记 actual_start）
                #
                # 操作人一律写「演示员工 NN」，不写看起来像真人的姓名。
                # 理由：演示数据会进到公开仓库的截图与文档里，"赵强""孙丽"
                # 这类常见姓名无法自证虚构，读者会当成真实员工；而
                # `tests_open_source_data` 的黑名单只列得出已知的几个名字，
                # 挡不住"新写的种子数据随手编个名字"。约定成句式就杜绝了这件事。
                operator = f"演示员工 {i:02d}"
                if d and d.status == "assigned":
                    d.claim(operator_name=operator)
                    d.save()

                # ③ 报工：挂派工单 → 工单与派工两侧同步累加、达标自动完工
                if d and not wo.reports.exists():
                    WorkOrderService.report_progress(
                        wo.pk, done,
                        good=round(done * 0.97, 2),
                        scrap=round(done * 0.03, 2),
                        operator=operator,
                        dispatch_id=d.pk)

            if i == 1 and not QualityRecord.objects.filter(
                    work_order=wo, qc_type="fai").exists():
                # 走唯一入口（校验不良数、首检唯一），不直接 objects.create
                QualityRecord.create_quality_record(
                    work_order=wo, qc_type="fai", result="pass",
                    qty_checked=100, qty_defect=2, inspector="质检员-周")
        self._warehouse()
        return orders

    # ---------- 发货（走 SalesOrderService.ship） ----------
    def _ship(self, orders):
        """给部分订单发货：扣库存 + 记出库流水 + 回写 delivered_qty 同源。

        为什么不能直接给 delivered_qty 赋值
        ----------------------------------
        那样订单说"已交付 259"、出库流水只有 30 —— **账实不符**，
        而且"发货扣库存 + 回写已交付量"这个能力在演示数据里从没走过。
        订单状态也由交付量自动推进（交够即 DONE），不再写死。
        """
        from om.services import SalesOrderService
        from wms.models import Location

        loc = Location.objects.filter(warehouse__code="WH-FIN").first()
        if not loc:
            return
        # ⚠ **幂等**：这一单已经有出库流水就跳过。
        #
        # 为什么必须幂等（原来的行为是"每跑一次再发一半"）：
        #   第一遍 300 → 273，第二遍 273 → 259 …
        #   于是"重跑 seed 之后的那个数"**谁也说不清是跑了几遍的结果**。
        #   而它同时造成过"库存累一次、流水记两次"（库存按行存在与否幂等，
        #   流水执行就记）—— 两个幂等粒度不一致，账实核对必然不平。
        #
        # 状态改用**参数**表达（`--ship-state`），不要用"重复执行次数"表达状态：
        #   用次数表达状态，等于让"跑几遍"变成一个看不见的输入。
        from wms.models import MovementType, StockMovement

        # 计数器必须**穷尽**：每个订单落到且只落到一个桶里。
        #
        # ⚠ 第一版只记了 计划/实发/跳过 三个数，实跑发现三个数加起来是 3，
        #   而订单有 10 张 —— 7 张走了"无货可发"分支却没被计数。
        #   这正是"看起来有汇总、其实对不上账"的那类输出：数字都在、都像对的，
        #   但没人会去加一遍，于是"发了 3 单"和"只处理了 3 单"混为一谈。
        orders_total = len(orders)
        shipped = already = no_stock = failed = 0
        print("发货步骤：")
        for idx, o in enumerate(orders, start=1):
            o.refresh_from_db()
            if StockMovement.objects.filter(
                    ref_type="sales_order", ref_no=o.order_no,
                    mtype=MovementType.OUTBOUND).exists():
                already += 1
                print(f"  跳过 {o.order_no}：已有出库流水（幂等）")
                continue                     # 已发过 → 幂等跳过
            avail = SalesOrderService.shippable_qty(o.pk)
            want = self._ship_amount(avail, idx)
            if want <= 0:
                no_stock += 1
                print(f"  不发 {o.order_no}：可用 {avail}，按 "
                      f"--ship-state={self._ship_state} 本次发 0")
                continue
            try:
                SalesOrderService.ship(o.pk, want, loc.pk, actor="")
                shipped += 1
                o.refresh_from_db()
                print(f"  发货 {o.order_no}：{want}（已交付 {o.delivered_qty}"
                      f" / 订单 {o.total_qty}）")
            except Exception as e:      # 库存不足等：跳过，不影响其余订单
                # 这里**不再**用"跳过"两个字：它和上面那个"已发过（幂等）"
                # 是两件事（一个是设计、一个是失败），用同一个词会让人以为
                # 重跑一次就能补上。
                failed += 1
                print(f"  失败 {o.order_no} 发货：{e}")
        # ⚠ 汇总行不是装饰：**"完成"与"什么都没做"在输出上必须可区分**。
        # 这一轮就吃过亏 —— 重跑 seed 把库存从 300 发到 259，
        # 而输出只有一句"完成"，没人知道数据变了、变了多少。
        print(f"  小计：订单 {orders_total} 单 / 已发过 {already} / 无货可发 "
              f"{no_stock} / 本次发 {shipped}"
              + (f" / 失败 {failed}" if failed else ""))
        accounted = shipped + already + no_stock + failed
        if accounted != orders_total:
            print(f"  ⚠ 数字对不上：{accounted} ≠ {orders_total}"
                  f" —— 有分支没被计数，上面这行汇总不可信")

    def _ship_amount(self, avail, idx):
        """本次发多少 —— 由 `--ship-state` 参数决定，不由"跑第几遍"决定。

        all     ：一次交满（演示"已交付"）
        partial ：奇数单交一半、偶数单不交（演示"部分交付 + 未交"）
        none    ：不发（演示"全部未交"）
        """
        state = getattr(self, "_ship_state", "partial")
        if state == "all":
            return avail
        if state == "none":
            return 0
        return avail // 2 if idx % 2 else 0

    # ---------- 仓库 / 库位 / 库存（走 WmsService，自动记流水） ----------
    def _warehouse(self):
        wh, _ = Warehouse.objects.get_or_create(
            code="WH-RAW", defaults={"name": "原料仓", "wtype": "raw"})
        whf, _ = Warehouse.objects.get_or_create(
            code="WH-FIN", defaults={"name": "成品仓", "wtype": "finished"})
        locs = []
        for warehouse, zones in [(wh, "ABC"), (whf, "AB")]:
            for z in zones:
                for r in range(1, 4):
                    l, _ = Location.objects.get_or_create(
                        warehouse=warehouse, code=f"{z}-{r:02d}",
                        defaults={"zone": z})
                    locs.append(l)

        # ---------- 线边仓：一个车间一个仓，仓内按物料大类分区 ----------
        #
        # 为什么不按物料建仓（每个物料一个线边仓）：
        #   ① 无纺布袋要用的料有几十种，那样会变成几十个仓，仓库档案先崩；
        #   ② 线边仓的物理边界本来就是"一块地/一排货架"，不是"一种料一个房间"。
        # 所以：仓 = 车间，区 = 物料大类。机台终端定位到"淋膜线边仓·无纺布区"，
        # 已经足够指导操作工去哪拿，不需要精确到货位（线边仓也做不到）。
        #
        # stock_owner 保持默认 local：这些仓由**本系统自管**（本系统自带 WMS 能力）。
        # 立库那类仓要配成 external + external_code，本演示没有接真实 WMS，
        # 所以不建 —— 建了也只会显示"未配置适配器"，演示时反而看不懂。
        line_zone_names = ["无纺布区", "膜区", "油墨区"]
        # 车间取 Workshop 枚举里的真实值（fabric/coating/flexo/bag），
        # 不要自己编 code —— 存进去的值没有 choices 校验，界面上会显示成空白。
        for ws_code, ws_label in (
                (Workshop.FABRIC, "制布车间"),
                (Workshop.COATING, "淋膜车间"),
                (Workshop.FLEXO, "柔印车间"),
                (Workshop.BAG, "制袋车间")):
            wh_ls, _ = Warehouse.objects.get_or_create(
                code=f"WH-LS-{ws_code[:4].upper()}",
                defaults={"name": f"{ws_label}线边仓", "wtype": "line_side",
                          "workshop": ws_code,
                          "remark": "本系统自管；按物料大类分区"})
            for z in line_zone_names:
                Location.objects.get_or_create(
                    warehouse=wh_ls, code=f"{z[:2]}-01", defaults={"zone": z})

        # ⚠ 这里原来写的是 `locs[i]` —— 把"物料列表的第 i 个"和"库位列表的第 i 个"
        # 当成了同一个序列。而 `locs` 是**先 append 原料仓(9 个)、再 append 成品仓(6 个)**，
        # 所以 i=0..3 全部落在**原料仓**：
        #   `P-LT-001`（立体阀口袋，成品）被放进了 `WH-RAW/B-01`（原料仓）。
        #
        # 为什么这个错比"选错一个仓"严重：
        #   **谁往物料列表里插一行，后面所有物料集体错位到别的仓，而且不报错。**
        #   它与"两个同名定义，后一个覆盖前一个"是同一族：
        #   结构上看起来对，实际对不上，且没有任何信号。
        #
        # 改法：**去掉下标配对**，按"物料是成品还是原料"显式选仓，
        # 再在仓内按库位编码取第一个。不要"把 indices 调对" ——
        # 调对是修症状，下次有人插一行又错。
        # 每条库存**显式写清"进哪个仓、哪个库位"**，不按下标配对，也不"按仓取第一个"。
        #
        # 为什么不用"按仓取第一个"：那样四种物料全挤在 A-01，
        # 把"原料仓按 A/B/C 分三区、油墨在 A-02、胶水在 A-03"这个演示点抹掉了
        # —— 而那正是领料按区取货要演示的东西（见 mds/adapters._pick_location）。
        #
        # 显式写死的另一个好处：**加一行不会让其他行错位**。
        # 原来 `locs[i]` 是"物料列表第 i 个 ↔ 库位列表第 i 个"，插一行就集体错位，
        # 且不报错 —— 成品 `P-LT-001` 因此被放进了原料仓 `WH-RAW/B-01`。
        SEED_STOCK = [
            # (物料, 名称, 数量, 单位, 仓库, 库位)
            ("M-FILM-01", "PE薄膜", 1200, "kg", "WH-RAW", "A-01"),
            ("M-INK-02", "凹版油墨", 85, "kg", "WH-RAW", "A-02"),
            ("M-GLUE-03", "复合胶水", 240, "kg", "WH-RAW", "A-03"),
            ("P-LT-001", "立体阀口袋", 300, "wan_piece", "WH-FIN", "A-01"),
        ]

        for i, (mc, mn, qty, unit, wh_code, loc_code) in enumerate(SEED_STOCK):
            if Inventory.objects.filter(material_code=mc).exists():
                continue
            loc = (Warehouse.objects.get(code=wh_code).locations
                   .filter(code=loc_code).first())
            if loc is None:
                raise RuntimeError(
                    f"库位 {wh_code}/{loc_code} 不存在，无法初始化库存 {mc}")
            wms_service.inbound(
                material_code=mc, location=loc, quantity=qty,
                batch_no=f"B{20261001 + i}", material_name=mn,
                unit=unit, operator="seed", remark="初始化库存",
                # ⚠ 必须标 ref_type='seed'：留空的话，"来源未知"与"来源是造数"
                # 在流水里**同形**（都是空串）。而"未知"要有人去查、
                # "造数"是已知且不用查的 —— 混在一起就会有人去查一件不该查的事。
                ref_type="seed")

    def _users(self):
        from common.models import UserWorkshop

        for username, role, pwd, shops in USERS:
            user, is_new = User.objects.get_or_create(
                username=username,
                defaults={"is_staff": True,
                          "is_superuser": username == "admin",
                          "first_name": role})
            # 演示账号的密码必须**每次都重设**。
            # 原来写成 `if is_new: set_password(...)`，导致：只要这个用户已经存在
            # （比如先用 createsuperuser 建过、或上次 seed 之后改过密码），
            # 再跑 seed_demo 就不会更新密码 —— 文档上写的 admin123 实际登不进去，
            # 而登录页还把 admin123 印在演示账号速填里，形成"按提示输反而错"的死局。
            # 演示库就该是可复现的，所以这里无条件重设。
            user.set_password(pwd)
            user.is_staff = True
            if username == "admin":
                user.is_superuser = True
            user.save()
            user.groups.set([Group.objects.get(name=role)])

            # 车间维度授权：只保留 USERS 里声明的车间（幂等）
            UserWorkshop.objects.filter(user=user).delete()
            for code in (shops or []):
                UserWorkshop.objects.create(user=user, workshop=code)
            if shops:
                self.stdout.write(
                    f"  {username:<9} 车间授权: {'、'.join(shops)}")

    def _flush(self):
        # 顺序很重要：先删子表再删父表，否则外键约束会拦下来。
        # DispatchList 挂在 WorkOrder 下（工单的子单），必须排在工单前面删。
        for m in (QualityRecord, ReportRecord, DispatchList, WorkOrder,
                  SalesOrder,
                  Bom, ProcessStep, ProcessRoute, Machine, Product,
                  StockMovement, Inventory, Location, Warehouse):
            m.objects.all().delete()
        self.stdout.write(self.style.WARNING("已清空业务数据"))

    def _summary(self):
        self.stdout.write(self.style.SUCCESS("\n".join([
            "=" * 56,
            "演示数据就绪",
            "  产品 %d / 机台 %d / 订单 %d / 工单 %d" % (
                Product.objects.count(), Machine.objects.count(),
                SalesOrder.objects.count(), WorkOrder.objects.count()),
            "  库存 %d / 流水 %d" % (Inventory.objects.count(),
                                    StockMovement.objects.count()),
            "  工艺路线 %d / 工序 %d" % (ProcessRoute.objects.count(),
                                       ProcessStep.objects.count()),
            "=" * 56,
            "各产品工艺路线（每条按品类差异化）：",
        ] + [
            f"  {p.code:<11}{' → '.join(s.name for s in p.routes.first().steps.all())}"
            for p in Product.objects.all()
            if p.routes.exists()
        ] + [
            "=" * 56,
            "账号：",
        ] + [f"  {u:<10} {r:<8} {p}" for u, r, p, _ in USERS] + [
            "=" * 56,
            "车间维度授权：chejian / jitai 只看【制袋车间】"
            "（必须是有派工单的车间，见 USERS 上方的说明）",
            "=" * 56,
        ])))
