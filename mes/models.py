"""制造执行（MES）：生产工单 / 工序报工 / 质量记录。

状态机（单一权威，禁止散落的 if-else）：
    not_started → running ⇄ paused → done
"""

from decimal import Decimal, ROUND_CEILING

from django.conf import settings
from django.db import models
from django.db.models import F, Sum
from django.utils import timezone

from common.enums import workshop_label
from common.models import TimestampMixin, OperatorMixin
from mdm.models import Workshop


def _qty(value):
    """把数量/批次格式化成**给人看的**字符串（去掉无意义的尾零）。

    为什么需要它：`DecimalField(decimal_places=2)` 读出来是 `Decimal("30.5000")`，
    直接拼进报错文案就成了"每 30.5000 抽 1 次"—— 用户截图报过这条。
    而 `float` 又会把 305.00 显示成 305.0，同样别扭。

    ⚠ 绝不能直接用 `str(x).rstrip("0")`：那会把 40 变成 "4"、100 变成 "1"
    （本项目在 `om/services.py::_fmt` 上踩过一次，报错文案看起来像系统算错了）。
    所以这里**先判断是不是整数**，是整数走 int，否则只去掉小数部分的尾零。
    """
    try:
        d = Decimal(str(value))
    except Exception:            # noqa: BLE001 —— 非数字原样返回，绝不吞成 0
        return str(value)
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), "f")


class WoStatus(models.TextChoices):
    NOT_STARTED = "not_started", "未开始"
    RUNNING = "running", "进行中"
    PAUSED = "paused", "暂停"
    DONE = "done", "已完成"


class ScheduleMode(models.TextChoices):
    """这张工单**该怎么排**：人工排产 / 自动排产。

    用户原话（2026-10-19）："在生产工单增加【排产方式】字段，
    值域为 人工排产、自动排产 两个。"

    为什么要有这个字段，而不是"所有工单都让算法排"
    ------------------------------------------
    车间里总有一批单**不能被算法碰**：
      · 客户指定机台/指定产线的（合同里写了）；
      · 试模、打样、返工这类"只有老师傅知道怎么排"的活；
      · 已经跟班组口头说好时间、算法再改会让人白跑。
    如果没有这个标记，自动排产会把它们一起排掉 —— 而且没有报错，
    只是"计划悄悄变了"，等现场发现时已经按旧计划备好料了。

    默认取 AUTO 而不是 MANUAL：
    绝大多数工单本来就该被算法排，MANUAL 是**例外标记**。
    反过来（默认 MANUAL）会让排产功能看起来"没有数据可用"，
    用户得先把 60 张单挨个改成自动排产才能用一次 —— 那不叫安全，那叫难用。
    而且排产结果默认只预览、确认才写库，默认 AUTO 的风险是可控的。
    """

    MANUAL = "manual", "人工排产"
    AUTO = "auto", "自动排产"


class InspectionMode(models.TextChoices):
    """工单的检验方式（**怎么检**）。

    注意它与 QualityRecord.qc_type（**什么时候检**）是两个正交的维度：
        检验方式：免检 / 全检 / 抽检 / 巡检      ← 本枚举，挂在工单上
        检验阶段：首检 / 巡检 / 终检 / 出货检    ← QualityRecord.qc_type
    一张工单可以是"抽检 + 终检"，也可以是"全检 + 终检"。
    把它们合成一个字段，就没法表达"抽检的首检要做几次"这类现场问题。

    为什么默认是免检（NONE）而不是抽检
    --------------------------------
    存量 66 张工单都是在本字段之前建的。默认给抽检，它们会在下一次报工时
    全部被门禁挡住 —— 而现场并没有"补质检记录"的入口（那要走一段线下流程）。
    默认免检 = 存量行为零变化；新建工单时前端默认选"抽检"，
    由人明确勾选后才开始约束。安全边界要**显式授予**，不能靠默认值悄悄收紧。
    """

    NONE = "none", "免检"
    FULL = "full", "全检"
    SAMPLING = "sampling", "抽检"
    PATROL = "patrol", "巡检"


# 合法流转表：整个系统只有这一处定义工单状态流转
_TRANSITIONS = {
    WoStatus.NOT_STARTED: {WoStatus.RUNNING},
    WoStatus.RUNNING: {WoStatus.PAUSED, WoStatus.DONE},
    WoStatus.PAUSED: {WoStatus.RUNNING, WoStatus.DONE},
    WoStatus.DONE: set(),
}


class DispatchStatus(models.TextChoices):
    """派工单状态"""

    PENDING = "pending", "待派工"
    ASSIGNED = "assigned", "已派工"
    RUNNING = "running", "执行中"
    PAUSED = "paused", "暂停"
    DONE = "done", "已完工"


class DispatchRedReason(models.TextChoices):
    """红单/黑单原因码（TOC M2a 红单归因，六选一）。

    枚举口径对齐规划 §1.3 / §3 与 `toc_metrics_framework.md` §5.3.4 的
    「停机原因码」六类：缺料 / 故障 / 换型 / 待料 / 无单 / 计划停机。
    为什么挂在派工单而不是停机事件表：M2a 的「单」粒度就是派工单
    （`dashboard/toc_buffer.py` 一行一张派工单），红单归因要能直接按行填；
    停机事件模型是后续 P1 数据前提，届时可复用同一套枚举码。
    码值用英文（稳定、可入库/可统计），中文标签随 `TextChoices` 下发，
    前端不维护第二份映射。
    """

    MATERIAL_SHORTAGE = "material_shortage", "缺料"
    EQUIPMENT_FAILURE = "equipment_failure", "故障"
    CHANGEOVER = "changeover", "换型"
    WAITING_MATERIAL = "waiting_material", "待料"
    NO_ORDER = "no_order", "无单"
    PLANNED_DOWNTIME = "planned_downtime", "计划停机"


# 派工单合法流转表。
# 与工单 _TRANSITIONS 的差别有两处，都是业务真实存在的差异：
#   1. 多一个 PENDING → ASSIGNED：派工单刚建出来时还没到机台（待派工），
#      工单没有这个状态（工单建出来就是"未开始"）。
#   2. 多一个 ASSIGNED → RUNNING：机台/班组"认领"后才开工。
#      工单不需要认领 —— 它由计划员直接开始生产。
_DISPATCH_TRANSITIONS = {
    DispatchStatus.PENDING: {DispatchStatus.ASSIGNED},
    # ⚠️ ASSIGNED **不能**直接到 DONE。
    # "尾数不足计划量时强制收尾"只适用于**已经开工**的单（running/paused），
    # 因为"收尾"的前提是确实生产过。若一张单还停在 assigned（actual_start 为空，
    # 说明机台根本没动手），却能被标成"已完工"，就会把
    # "派了工但一件没生产"合法地掩盖成完工 —— 产量统计、绩效、计件工资全都对不上，
    # 而且没有任何接口能把它改回来（DONE 是终态）。
    # 这种单的正确处置是**取消/删除派工**，不是完工。
    DispatchStatus.ASSIGNED: {DispatchStatus.RUNNING, DispatchStatus.PAUSED},
    DispatchStatus.RUNNING: {DispatchStatus.PAUSED, DispatchStatus.DONE},
    DispatchStatus.PAUSED: {DispatchStatus.RUNNING, DispatchStatus.DONE},
    DispatchStatus.DONE: set(),
}


class IllegalTransition(Exception):
    """非法状态流转"""


class WorkOrder(TimestampMixin, OperatorMixin):
    """生产工单"""

    wo_no = models.CharField("工单号", max_length=64, unique=True)
    sales_order = models.ForeignKey("om.SalesOrder", on_delete=models.PROTECT,
                                    verbose_name="关联订单",
                                    related_name="work_orders")
    product = models.ForeignKey("mdm.Product", on_delete=models.PROTECT,
                                verbose_name="产品", related_name="work_orders")
    route = models.ForeignKey("mdm.ProcessRoute", on_delete=models.SET_NULL,
                              verbose_name="工艺路线", null=True, blank=True,
                              related_name="work_orders")
    # ⚠ 工单**没有**车间、没有机台 —— 这是业务层级决定的，不是漏了：
    #
    #     销售订单    销售部门，无车间
    #       ↓ 转工单（只是把单据从销售部门转给生产部门）
    #     生产工单    生产部门，无车间、无机台
    #       ↓ 派工（这一步才指定车间 + 机台）
    #     派工单      车间 + 机台
    #
    # 用户原话：「销售订单转工单时是不能指定到具体车间的；只是业务单据的转换…
    # 派工单才能指派到车间、机台。」
    #
    # 为什么这条不是"少了个字段"，而是**层级的纠正**：
    # 工单上留着 workshop 时，工单页对车间主任的可见性、完工入库的仓位、
    # 车间产量统计全都建立在"工单知道自己在哪个车间"上。而工单在派工之前
    # **不可能知道** —— 于是那些值只能靠人填或靠猜，一旦填错，错的那一格
    # 会顺着入库/统计一路传下去，且不报错。
    #
    # 车间信息的唯一来源是 `DispatchList.workshop`（派工时才产生）。
    # 需要"工单属于哪个车间"时，走 `mes/scoping.py` 的封装，不要自己 join。
    team = models.CharField("班组", max_length=64, blank=True)

    plan_qty = models.DecimalField("计划数量", max_digits=12, decimal_places=2)
    finished_qty = models.DecimalField("已完工数量", max_digits=12,
                                       decimal_places=2, default=0)
    good_qty = models.DecimalField("良品数量", max_digits=12,
                                   decimal_places=2, default=0)
    scrap_qty = models.DecimalField("报废数量", max_digits=12,
                                    decimal_places=2, default=0)
    # 超交允收率(%)：**工单级**。0 = 不表态，沿用订单 → 产品的值。
    # 工单为什么要单独一层：卷材行业按卷/按万个生产，单张工单的实际产出
    # 很容易略高于计划，需要临时放宽允收；这种特批不该污染到产品档案。
    over_delivery_rate = models.DecimalField(
        "超交允收率(%)", max_digits=5, decimal_places=2, default=0,
        help_text="工单级超交允收率，0 表示不表态（沿用订单/产品的值）")

    # ---------- 排产方式（2026-10-19）----------
    # 与"检验方式"并列，都是**工单级的策略标记**：
    # 一个说"这活该怎么排"，一个说"这活该怎么检"。
    schedule_mode = models.CharField(
        "排产方式", max_length=16, choices=ScheduleMode.choices,
        default=ScheduleMode.AUTO, db_index=True,
        help_text="人工排产 = 算法不碰它（客户指定机台/试模/已口头约定）；"
                  "自动排产 = 允许被自动排产覆盖计划")

    # ---------- 检验方式（质检方案）----------
    # 在**工单**上设，不在产品上设：同一款袋子，客户 A 要求全检、
    # 客户 B 接受抽检 —— 检验强度是订单属性，跟着产品走一定会错。
    inspection_mode = models.CharField(
        "检验方式", max_length=16, choices=InspectionMode.choices,
        default=InspectionMode.NONE, db_index=True,
        help_text="免检 / 全检 / 抽检 / 巡检；留默认(免检)则报工不做质检门禁")
    sample_ratio = models.DecimalField(
        "抽检比例(%)", max_digits=5, decimal_places=2, default=0,
        help_text="抽检时每批抽多少（按计划产量百分比）；0 = 沿用系统默认 10%")
    patrol_interval_min = models.IntegerField(
        "巡检间隔(分钟)", default=120,
        help_text="巡检方式下两次巡检的最大间隔；超时则要求先巡检再报工")

    # ---------- 质检豁免（2026-10-31）----------
    # 质检方案是后上线的：**上线前开工的历史单不可能事后补质检**。
    # 用户在质量管理页面点一次「按开工日打豁免标记」，就把这批单落到这个位上。
    #
    # 为什么落库成字段，而不是每次按"开工日 < 上线日"现算：
    #   现算会让判据散在门禁 / 待检清单 / 完工 / 报表四处，漏掉一处就是
    #   "历史单又被要求补质检"（本项目反复踩过的"两处各算一遍"）。
    #   落库之后门禁只读这一个位，四处同源；而且**可审计**：
    #   谁因为什么被豁免，行上有字段可查；要取消也只改这一行。
    #
    # 为什么默认 False（历史单也要"显式打标记"）：默认 True 会让新建的
    # 工单一出生就豁免，质检永远不生效 —— 而界面上看不出来。
    qc_exempt = models.BooleanField(
        "豁免质检", default=False, db_index=True,
        help_text="质检上线前开工的历史单：不参与质检门禁、不进待检清单")
    # ⚠ 必须有 default=""：没有默认值的 CharField(blank=True) 会被
    # `common.tests.CreateReachabilityTests` 当成"模型上必填但创建态不可写"
    # 挡下来（闸门判据是 `null or has_default()`）。而这个字段本来就是
    # "服务端在打标时写"，客户端不该传 —— 给它一个空串默认值，
    # 语义正确（默认没有原因），也就不用往闸门的 ALLOWED 里塞例外。
    qc_exempt_reason = models.CharField("豁免原因", max_length=120,
                                        blank=True, default="")

    plan_start = models.DateTimeField("计划开始", null=True, blank=True)
    plan_end = models.DateTimeField("计划结束", null=True, blank=True)
    actual_start = models.DateTimeField("实际开始", null=True, blank=True)
    actual_end = models.DateTimeField("实际完工", null=True, blank=True)

    status = models.CharField("状态", max_length=32,
                              choices=WoStatus.choices,
                              default=WoStatus.NOT_STARTED, db_index=True)
    priority = models.IntegerField("优先级", default=5)
    production_plan = models.ForeignKey('mdm.ProductionPlan', null=True, blank=True,
                                  on_delete=models.PROTECT, related_name='work_orders',
                                  verbose_name='生产方案')
    production_plan_snapshot = models.JSONField('生产方案快照', default=dict, blank=True)
    bom_header = models.ForeignKey('mdm.BomHeader', null=True, blank=True,
                                  on_delete=models.PROTECT, related_name='production_orders',
                                  verbose_name='冻结BOM版本')
    frozen_terminal_step = models.ForeignKey('mdm.ProcessStep', null=True, blank=True,
                                  on_delete=models.PROTECT, related_name='+',
                                  verbose_name='首次派工时的末道工序')
    route_snapshot = models.JSONField('首次派工的工艺快照', default=dict, blank=True)
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "生产工单"
        verbose_name_plural = "生产工单"
        ordering = ["-plan_start", "-id"]
        # 索引里原来有 workshop（已删）。车间维度的查询改走派工单，
        # 索引建在 DispatchList 上（见那个模型的 Meta）。
        indexes = [models.Index(fields=["status", "plan_end"])]

    def __str__(self):
        return self.wo_no

    # ---------- 状态机 ----------
    def _move(self, target):
        if target not in _TRANSITIONS[self.status]:
            raise IllegalTransition(
                f"{self.get_status_display()} → {target.label} 非法流转")
        self.status = target

    def release(self):
        """开始生产"""
        self._move(WoStatus.RUNNING)
        if not self.actual_start:
            self.actual_start = timezone.now()

    def pause(self, reason=""):
        self._move(WoStatus.PAUSED)
        if reason:
            self.remark = (self.remark + f"\n[暂停] {reason}").strip()

    def resume(self):
        """恢复生产（暂停 → 进行中）。

        为什么这里要额外校验，不能只靠 _TRANSITIONS
        ------------------------------------------
        工单的 NOT_STARTED → RUNNING 是**合法**流转，但那是 release()（开工）
        的语义。resume() 的语义是"把暂停的活继续干"——
        对一张还没开工的工单谈"恢复"是没有意义的，调度员点错了应该报错，
        而不是静默变成开工（那样 actual_start 也被记上，等于伪造了开工时间）。

        同一张流转表被 release / resume 共用，所以这里必须显式区分入口。
        """
        if self.status != WoStatus.PAUSED:
            raise IllegalTransition(
                f"{self.get_status_display()} 的工单不能恢复生产"
                f"（仅暂停中的工单可恢复）")
        self._move(WoStatus.RUNNING)

    def finish(self):
        """完工。

        ⚠ 完工前必须把质检缺口清零（2026-10-30 新增，用户报的那条）
        ---------------------------------------------------------
        报工门禁只拦"报工"。如果完工不设卡，就能**带着质检缺口直接收尾**：
        完工后这张单再也不会报工，于是它的质检要求**凭空消失**，
        待检清单里也不会再有它 —— 不报错、不告警，只是"要求没了"。

        判据直接复用 `qc_gate_error(0)`（即"按当前累计完工量检够了吗"），
        不另写一套。自动完工（`report()` 达标时）走的是同一条路：
        报工门禁已经按"报工后的量"放行过一次，这里再判必然也放行，
        所以不会出现"报工成功但自动完工失败"的半截状态。
        """
        gate = self.qc_gate_error(0)
        if gate:
            raise IllegalTransition("完工前请先补齐质检：" + gate)
        self._move(WoStatus.DONE)
        self.actual_end = timezone.now()

    # ---------- 报工 ----------
    def report(self, qty, good=None, scrap=0, operator=""):
        """报工：累加数量，达标自动完工"""
        if self.status == WoStatus.DONE:
            raise IllegalTransition("工单已完工，不能继续报工。")
        qty = float(qty or 0)
        good = float(qty if good is None else good)
        scrap = float(scrap or 0)
        if qty < 0 or good < 0 or scrap < 0:
            raise ValueError("报工数量不能为负")
        if qty == 0:
            raise ValueError("报工数量必须大于 0。")
        if good + scrap > qty:
            raise ValueError("良品 + 报废 不能大于报工数量")

        self.finished_qty = float(self.finished_qty) + qty
        self.good_qty = float(self.good_qty) + good
        self.scrap_qty = float(self.scrap_qty) + scrap
        if self.status == WoStatus.NOT_STARTED:
            self.release()
        if float(self.finished_qty) >= float(self.plan_qty):
            self.finish()
        self.save()
        return self

    # ---------- 质检门禁（A8）----------
    def inspection_requirement(self):
        """本工单的质检要求（给界面显示用）。免检返回 None。

        返回 {"mode", "label", "qty", "times"}：
          full     qty=计划产量          （全检：检完的量必须覆盖完工量）
          sampling times=应检次数        （抽检：每 plan×ratio% 就要 1 次）
          patrol   times=0 interval_min  （巡检：按时钟，不按数量）
        """
        mode = self.inspection_mode or InspectionMode.NONE
        if mode == InspectionMode.NONE:
            return None
        if mode == InspectionMode.FULL:
            return {"mode": mode, "label": "全检",
                    "qty": Decimal(str(self.plan_qty or 0)), "times": 0}
        if mode == InspectionMode.SAMPLING:
            ratio = Decimal(str(self.sample_ratio or 0)) or Decimal("10")
            plan = Decimal(str(self.plan_qty or 0))
            lot = (plan * ratio / Decimal("100")) or Decimal("1")
            return {"mode": mode, "label": "抽检", "lot": lot, "times": 0}
        return {"mode": mode, "label": "巡检",
                "interval_min": int(self.patrol_interval_min or 0), "times": 0}

    def _qc_passed(self, mode):
        """本单**算数**的合格质检记录 —— 门禁与进度共用这**唯一**一份判据。

        抽检和全检只认至少一件非不良品的合格记录。

        为什么必须有这道过滤（2026-10-30，实测事故）
        ------------------------------------------
        抽检的"1 次"指的是**抽了实物去检**，但质检录入允许"检验数量"留空
        （默认 0）。于是一条 `qty_checked=0` 的 pass 记录也能凑成"1 次"。
        实测某工单 7 条合格记录里有 **5 条数量为 0**，其中 3 条是在 **4 秒内**
        连着录的 —— 那种记录证明不了任何货被检过，而门禁的全部意义就是
        "能不能证明检过"。**输入可伪造 = 门禁不存在**（与
        `QualityRecord.create_quality_record` 的注释同一条道理）。

        全检同样排除全部不良的记录；巡检按时钟判，不看数量。
        """
        qs = self.qc_records.filter(result="pass")
        if mode in (InspectionMode.SAMPLING, InspectionMode.FULL):
            from django.db.models import F
            qs = qs.filter(qty_checked__gt=F("qty_defect"))
        return qs

    def qc_gate_detail(self, adding_qty=0, adding_good=None):
        """报工前的质检门禁 —— **结构化结果**，返回 dict（永不抛异常）。

        为什么要有它、而 `qc_gate_error` 只是它的薄包装
        ----------------------------------------------
        门禁有**两个**使用方，判据必须同一份：
          1. 报工（服务层）：只需要一句中文原因 → `qc_gate_error()`；
          2. 报工弹窗的**提交前预检**（`GET work-orders/<id>/qc-gate/?qty=`）：
             要在用户填数量时就把"本次报工会要求几次、你还差几次"显示出来。
        如果预检在前端自己算一遍，就会出现"弹窗说够了、提交被拒"——
        这正是本轮用户遇到的那类体验（清单说缺 0 次，报工却要求 +2 次）。
        所以两边都调这一个方法，前端只负责显示。

        返回字段：
          allowed             True = 放行
          mode / label        检验方式
          after_qty           本次报工后的累计完工量（full/sampling 用）
          need_qty/done_qty/gap_qty       全检：按数量
          lot/need_times/done_times/gap_times  抽检：按次数
          interval_min/minutes_ago        巡检：按时钟
          message             不允许时的中文原因；允许时为 None
        """
        req = self.inspection_requirement()
        if not req:
            return {"allowed": True, "mode": InspectionMode.NONE, "label": "免检",
                    "exempt": False, "message": None}

        # 豁免（2026-10-31）：质检上线前开工的历史单**永不追溯**。
        # 判据只看这一个位（由质量管理页面的「按开工日打豁免标记」写入），
        # 不在这里现算日期 —— 见 WorkOrder.qc_exempt 的注释。
        if self.qc_exempt:
            return {"allowed": True, "mode": req["mode"], "label": req["label"],
                    "exempt": True, "message": None,
                    "exempt_reason": self.qc_exempt_reason,
                    # 给前端一句能显示的话：不是"没要求"，是"这单被豁免了"
                    "note": f"历史单据，已豁免质检"
                            f"（{self.qc_exempt_reason or '质检上线前开工'}）"}

        mode = req["mode"]
        passed = self._qc_passed(mode)
        finished = Decimal(str(self.finished_qty or 0))
        after = finished + Decimal(str(adding_qty or 0))
        out = {"allowed": True, "mode": mode, "label": req["label"],
               "exempt": False,
               "after_qty": after, "adding_qty": Decimal(str(adding_qty or 0)),
               "message": None}

        if mode == InspectionMode.FULL:
            checked, done_times = self._full_inspection_totals(passed)
            good_before = Decimal(str(self.good_qty or 0))
            good_added = Decimal(str(adding_qty if adding_good is None else adding_good))
            after = good_before + good_added
            out["after_qty"] = after
            need = Decimal(str(req["qty"]))
            out.update({"need_qty": need, "done_qty": checked,
                        "done_times": done_times,
                        "gap_qty": need - checked})
            from mes.quality_batches import terminal_batches, terminal_unbatched_reports
            from common.dicts import label_of
            batches = terminal_batches(self)
            if batches.exists() and terminal_unbatched_reports(self).exists():
                out.update(allowed=False, message="成品报工同时存在有批次和无批次记录，请先核对历史报工。")
                return out
            if batches.exclude(unit=label_of("uom", self.product.unit)).exists():
                out.update(allowed=False, message="成品质检批次单位与产品单位不一致，请先核对批次。")
                return out
            # 全检的判据看的是**报工后要覆盖的量**（after），不是计划量：
            # 计划量只是"最终要检完"，报工这一步该问的是"这些货检了吗"。
            if checked < after:
                out["allowed"] = False
                out["message"] = (
                    f"本工单要求【全检】：本次报工良品 {_qty(good_added)} 后"
                    f"累计良品 {_qty(after)}，合格检验量 {_qty(checked)}，"
                    f"还差 {_qty(after - checked)}。请先补录质检记录再报工。")

        elif mode == InspectionMode.SAMPLING:
            lot = Decimal(str(req["lot"]))
            need = int((after / lot).to_integral_value(rounding=ROUND_CEILING))
            have = passed.count()
            out.update({"lot": lot, "need_times": need, "done_times": have,
                        "gap_times": need - have})
            if have < need:
                out["allowed"] = False
                out["message"] = (
                    f"本工单要求【抽检】每 {_qty(lot)} 抽 1 次："
                    f"本次报工 {_qty(after - finished)} 后累计完工 {_qty(after)}，"
                    f"应有 {need} 次合格抽检记录，当前只有 {have} 次"
                    f"（还差 {need - have} 次）。请先补录质检记录再报工。")

        else:  # PATROL 巡检：按时钟判
            minutes = req["interval_min"]
            last = passed.order_by("-inspected_at") \
                .values_list("inspected_at", flat=True).first()
            ago = (int((timezone.now() - last).total_seconds() / 60)
                   if last else None)
            out.update({"interval_min": minutes, "minutes_ago": ago,
                        "done_times": passed.count()})
            if minutes > 0:
                if last is None:
                    out["allowed"] = False
                    out["message"] = (
                        f"本工单要求【巡检】每 {minutes} 分钟一次："
                        f"本工单还没有任何合格巡检记录，请先巡检。")
                elif ago > minutes:
                    out["allowed"] = False
                    out["message"] = (
                        f"本工单要求【巡检】每 {minutes} 分钟一次："
                        f"距上次巡检已过 {ago} 分钟，请先巡检再报工。")
        return out

    def _full_inspection_totals(self, passed):
        from mes.quality_batches import terminal_batches
        batches = terminal_batches(self)
        if batches.exists():
            events = QualityBatchEvent.objects.filter(batch__in=batches, kind__in=["inspect", "reinspect"])
            return Decimal(str(events.aggregate(s=Sum("good_qty"))["s"] or 0)), events.count()
        value = passed.aggregate(s=Sum(F("qty_checked") - F("qty_defect")))["s"] or 0
        return Decimal(str(value)), passed.count()

    def qc_gate_error(self, adding_qty=0, adding_good=None):
        """报工前的质检门禁。返回错误文案；None 表示放行。

        门禁只对**显式设置过检验方式**的工单生效（默认免检）——
        见 InspectionMode 的类注释：默认免检是为了让存量工单行为零变化，
        收紧要由人明确勾选，不能靠默认值悄悄发生。

        为什么门禁看的是 QualityRecord 而不是别的：
        质检记录是**唯一**能证明"检过"的凭证，且创建入口已收口在
        create_quality_record（不能随手造一条 pass）。所以"够不够检"
        只能、也必须由它回答。

        三种方式的判据各自不同，因为它们约束的东西不同：
          · 全检：约束**数量**（检过的量 >= 完工量）
          · 抽检：约束**次数**（每抽一个批量就要 1 条记录）
          · 巡检：约束**时间**（距上次巡检超过间隔就要先巡检）

        判据本体在 `qc_gate_detail()`（预检端点也调它），这里只取那句话。
        """
        return self.qc_gate_detail(adding_qty, adding_good).get("message")

    # ---------- 质检执行进度（A8 的"要求 vs 实际"）----------
    def qc_progress(self):
        """质检执行进度：把「本单要求」和「实际做了多少」并排算出来。

        为什么这段计算要放在**模型**上，而不是只写在序列化器里
        ----------------------------------------------------
        现在有两个地方要用它：
          1. `WorkOrderSerializer.qc_progress` —— 工单列表/详情页显示"还差几次"；
          2. `GET /api/v1/mes/quality/pending/` —— 质检员的**待检清单**，
             要靠它判断"这张工单到底缺不缺检"。
        同一件事写两遍，就一定会有一天两边口径不一样（比如一边按计划量算
        应检次数、另一边按完工量算），而症状是"清单里有它，进去看缺口是 0"，
        最难查。所以口径只留这一处，两边都调它。

        三种方式各自回答不同的问题（与 qc_gate_error 的判据一一对应）：
          full     → 检过的量（合格记录的检验数量合计）vs 计划产量
          sampling → 已检次数（pass 记录条数）vs 应检次数
          patrol   → 上次合格巡检距今多久，够不够由时间窗判
        免检返回 None —— 调用方用 `if not progress` 就能判断"这单不用检"。

        为什么只数 result="pass" 的记录：不合格/让步接收也要录，但它们
        不能证明"这部分货检过了"。门禁是同一个口径，否则会出现
        "清单说检够了、报工却被门禁挡住"的矛盾。
        """
        req = self.inspection_requirement()
        if not req:
            return None
        # 豁免的历史单**没有质检义务**，所以进度也是"没有要求"（None）。
        # 为什么不是返回一个 gap=0 的字典：那会让它在待检清单里以"已满足"
        # 的形态出现 —— 清单是"要干的活"，历史单永远不该出现在那里。
        # 界面要知道"这单被豁免了"，读 `qc_exempt` / `qc_exempt_reason`
        # 两个字段（那才是这件事的真相），而不是靠 qc_progress 猜。
        if self.qc_exempt:
            return None

        mode = req["mode"]
        # 与门禁共用同一份"算数"判据（抽检只认检过实物的记录，见 _qc_passed）
        passed = self._qc_passed(mode)
        out = {"mode": mode, "label": req["label"]}

        if mode == InspectionMode.FULL:
            checked, done_times = self._full_inspection_totals(passed)
            need = Decimal(str(req["qty"]))
            out.update({
                "need_qty": need, "done_qty": checked,
                # gap 是负数时表示"已多检"，照实给，不夹成 0 ——
                # 夹成 0 会让"刚好检够"和"超检了一倍"长得一模一样。
                "gap_qty": need - checked,
                "done_times": done_times,
            })
        elif mode == InspectionMode.SAMPLING:
            lot = Decimal(str(req["lot"]))
            # 应检次数按**当前完工量**算（不是计划量）：一件没做时要求 0 次
            # 才是合理的；按计划量算会让所有还没开工的工单都显示"欠检 10 次"。
            #
            # ⚠ 与 `qc_gate_detail()` 的差别（**故意的，不是不一致**）：
            #   这里答的是"已产出的这些货检够了吗"（用 finished）；
            #   门禁答的是"加上本次报工量之后够吗"（用 finished+adding）。
            #   两个问题不同，所以数字可能不同 —— 报工弹窗的预检
            #   （`qc-gate` 端点）用的是门禁那个口径，别再各写一遍。
            finished = Decimal(str(self.finished_qty or 0))
            need = int((finished / lot).to_integral_value(
                rounding=ROUND_CEILING))
            done = passed.count()
            out.update({
                "lot": lot, "need_times": need, "done_times": done,
                "gap_times": need - done,
            })
        else:  # PATROL 巡检：按时钟，不按数量
            last = (passed.order_by("-inspected_at")
                    .values_list("inspected_at", flat=True).first())
            out.update({
                "interval_min": req["interval_min"],
                "done_times": passed.count(),
                # last_at 给原始时间（前端要显示"上次 14:32"），
                # minutes_ago 给分钟数（前端自己减时钟会和服务器不一致）。
                "last_at": last,
                "minutes_ago": (int((timezone.now() - last).total_seconds() / 60)
                                if last else None),
            })
        return out

    # ---------- 派生指标 ----------
    @property
    def progress_pct(self):
        if not self.plan_qty:
            return 0
        return round(float(self.finished_qty) / float(self.plan_qty) * 100, 1)

    @property
    def good_rate(self):
        if not self.finished_qty:
            return 0
        return round(float(self.good_qty) / float(self.finished_qty) * 100, 1)

    @property
    def achievement_rate(self):
        """达成率 = 良品 / 计划"""
        if not self.plan_qty:
            return 0
        return round(float(self.good_qty) / float(self.plan_qty) * 100, 1)

    @property
    def remaining_qty(self):
        return max(0, float(self.plan_qty) - float(self.finished_qty))

    @property
    def effective_over_delivery_rate(self):
        """**生效中**的超交允收率(%)：工单为 0 时依次继承订单 → 产品。

        和 SalesOrder.effective_over_delivery_rate 指向同一个函数
        （common.models.effective_over_delivery_rate），
        所以三层口径永远一致，不会出现"排产按 5%、发货按 0%"这种对不上的情况。
        """
        from common.models import effective_over_delivery_rate

        return effective_over_delivery_rate(self)

    @property
    def max_plan_qty(self):
        """允许完工/入库上限 = 计划数量 × (1 + 生效超交允收率/100)

        为什么单独有这个：产能紧张时经常"多干一点"（如计划 1000 卷实产 1020 卷），
        允收上限就是给这种情况留的口子。超出则属于超产，应该先走产品变更单。
        """
        from decimal import Decimal

        plan = self.plan_qty or Decimal("0")
        rate = self.effective_over_delivery_rate
        return plan * (1 + rate / Decimal("100"))

    @classmethod
    def next_no(cls):
        """生成下一个工单号：WO-20261016-0001（并发安全，见 om/models.py 说明）"""
        from common.models import next_no

        return next_no("WO")


class FrozenRouteStep(models.Model):
    """保留工单固定工艺中的工序身份，防止尚未派工的工序被删除。"""

    work_order = models.ForeignKey(WorkOrder, on_delete=models.CASCADE,
                                   related_name='frozen_route_steps')
    step = models.ForeignKey('mdm.ProcessStep', on_delete=models.PROTECT,
                             related_name='frozen_work_orders')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['work_order', 'step'],
                                               name='mes_frozen_route_step_unique')]


class DispatchList(TimestampMixin, OperatorMixin):
    """派工单 —— 生产工单的子单，工单到机台之间的执行单元。

    为什么需要派工单（工单直接挂机台不行吗）
    ----------------------------------------
    一张生产工单在软包装厂通常要跨 4~6 道工序、2~3 个车间流转：
    吹膜 → 印刷 → 复合 → 制袋 → 质检。
    如果只有"工单"这一个层级，计划员只有两个选择，都很糟：
      1. 整个工单只挂一台机台 → 那印刷/制袋根本没人记产量；
      2. 一个工单拆成若干"假工单" → 单号体系被污染，
         "这张工单完工了多少" 要靠 N 个假工单加总才看得出来，
         而且每造一个假工单就多一次超交/入库判断的出错机会。

    派工单就是把这个"拆"显式建模：工单是**计划**，
    派工单是**执行单元**，报工挂在派工单上，工单的数量由派工单聚合而来。
    这样"工单进度"和"机台实绩"两个视角都有独立、可信的数据来源。

    关键约束：派工单是工单的**子单**，不能反过来脱离工单存在
    （work_order 是必填外键，且 CASCADE 删除）。
    """

    dispatch_no = models.CharField("派工单号", max_length=64, unique=True)
    # PROTECT（不是 CASCADE）：派工单是"曾经派过工"的事实记录。
    # 删工单时把它一起删掉，等于（1）抹掉"这批活派给过哪个机台"的痕迹，
    # （2）削掉 B 组"dispatched_qty 可以重算"的前提 —— 可重算会静默变成不可重算。
    # 要撤销派工请走「取消派工」，不要删工单。
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT,
                                   verbose_name="生产工单",
                                   related_name="dispatches")
    # PROTECT（A5b）：SET_NULL 会在"换版删旧工序"时把历史派工单的工序归属
    # 静默变成 NULL —— NULL 不可反推、无法事后修复，追溯链断在中间。
    # ProcessStep 永不硬删，工艺换版走"停用"。
    step = models.ForeignKey("mdm.ProcessStep", null=True, blank=True,
                             on_delete=models.PROTECT,
                             related_name="dispatches", verbose_name="对应工序")
    workshop = models.CharField("车间", max_length=32,
                                choices=Workshop.choices, db_index=True)
    # ⚠ on_delete 是 **PROTECT，不是 SET_NULL**（2026-10-22 改）。
    # 原因不是"更严格一点"，而是 SET_NULL 与本表的 CHECK 约束
    # `dispatch_machine_required_after_assigned` **直接对立**：
    #   约束要求「已派工及之后必须有机器」，
    #   而 SET_NULL 在删机台时会把 machine 置 NULL —— 那条 UPDATE 自己就违反约束，
    #   于是删一台挂着在途派工单的机台会 IntegrityError 500，报错还看不出原因。
    # 为什么不把约束放宽：删机台就把凭证上的"哪台机做的"抹掉，
    #   等于用"删得掉"换"查不到"；而生产凭证恰恰是要长期可查的东西。
    # 所以选择的顺序是：**凭证不丢信息** > 主数据删得痛快。
    # 机台不用了走「停用」（MachineStatus.RETIRED），不删。
    machine = models.ForeignKey("mdm.Machine", null=True, blank=True,
                                on_delete=models.PROTECT,
                                related_name="dispatches", verbose_name="指派机台")
    team = models.CharField("班组", max_length=64, blank=True)
    operator_name = models.CharField("认领人/机长", max_length=64, blank=True)

    plan_qty = models.DecimalField("计划数量", max_digits=12,
                                   decimal_places=2, default=0)
    done_qty = models.DecimalField("完成数量", max_digits=12,
                                   decimal_places=2, default=0)
    good_qty = models.DecimalField("良品数量", max_digits=12,
                                   decimal_places=2, default=0)
    scrap_qty = models.DecimalField("报废数量", max_digits=12,
                                    decimal_places=2, default=0)

    plan_start = models.DateTimeField("计划开始", null=True, blank=True)
    plan_end = models.DateTimeField("计划结束", null=True, blank=True)
    actual_start = models.DateTimeField("实际开始", null=True, blank=True)
    actual_end = models.DateTimeField("实际完工", null=True, blank=True)
    # 放行时刻 = 「确认派工」（待派工 → 已派工）那一刻的独立时间戳。
    #
    # 为什么必须是独立字段、不许用代理值（TOC 规划 §9.7 静默失真口径）：
    #   · 不能用 `created_at`：把钟拨早会让按单缓冲（PB）的穿透率虚高、假红、天天催办；
    #   · 不能用 `actual_start`（或首次报工）：把钟拨晚会漏红，且 `actual_start`
    #     在撤回派工时会被清空 —— 放行这件事会被静默抹掉/前移。
    #   两者都属于"不对不会报错，只让穿透色悄悄变成假的"。
    # 写入点（只认"确认派工"事件，见 assign() 与 _dispatch_locked()）：
    #   · `assign()`：待派工 → 已派工（POST /dispatches/{id}/assign/，
    #     以及报工时对 pending 的自动补齐）；
    #   · `_dispatch_locked()`：批量派工时就指定了机台的派工单，建单即已派工。
    # 撤回语义：放行是一次"决定"，撤回即收回这次决定 —— `withdraw()` 清空它，
    # 重新确认派工时由 `assign()` 写入新的时刻（见 withdraw() 内注释）。
    # 老数据与直接 create(status=assigned) 的行保持 NULL：**不回填**，
    # 任何代理值回填都是造价（迁移里也刻意没有 RunPython）。
    released_at = models.DateTimeField(
        "放行时刻", null=True, blank=True,
        help_text="确认派工（待派工→已派工）的时刻；撤回派工清空，待重新确认")

    status = models.CharField("状态", max_length=32,
                              choices=DispatchStatus.choices,
                              default=DispatchStatus.PENDING, db_index=True)
    remark = models.TextField("备注", blank=True)

    # TOC M2a 写回落点：派工排序（优先序）。
    #
    # 语义（2026-12-16）：这是「按单缓冲 PB」算出的优先序**写回值**，不是
    # `WorkOrder.priority` 那套「数值越大越优先」的人工优先级 —— 两者方向相反：
    #   · `toc_priority` = 1 表示**最先做**（与 /api/v1/dashboard/toc-buffer 的
    #     `priority_rank` 同值，越小越先）；NULL = 尚未被 TOC 写回或被人工清空；
    #   · `WorkOrder.priority` 默认 5、`order_by("-priority")`（越大越优先），
    #     而且它是工单级的计划优先级 —— 不能把派工序位混进去，会把方向搅反。
    # 为什么落在派工单而不是工单：
    #   ① 一张工单拆多张派工单（每道工序一张），PB 按派工单的放行时刻与完工
    #      状态算，优先序必须落回同一个「单」才改得动现场顺序；
    #   ② 规划 §3 M2a 原话：「派工单没有优先级/排序字段」—— 缺的就是这一列。
    # 写入来路（只有两条，写进同一个字段）：
    #   · POST /api/v1/dashboard/toc-buffer/apply/ —— 把本次「被计入」派工单的
    #     `priority_rank` 写进 `toc_priority`，同时记 `toc_priority_applied_at`；
    #     未计入（已完工/未放行/缺交期）的行**不动**（保留旧值，见 toc_buffer.py）；
    #   · PATCH /api/v1/mes/dispatches/{id}/ 传 `toc_priority`（整数或 null）——
    #     人工手调 / 清空；序列化器更新时把 `toc_priority_applied_at` 清零，
    #     表示"这个值已不是 TOC 写回的结果"。
    toc_priority = models.IntegerField(
        "TOC 派工优先序", null=True, blank=True,
        help_text="按单缓冲 PB 写回的优先序：1 = 最先做（越小越先）；"
                  "NULL = 未写回/已清空（注意与工单 priority 越大越优先相反）")
    toc_priority_applied_at = models.DateTimeField(
        "TOC 优先序写回时刻", null=True, blank=True,
        help_text="最近一次由 /api/v1/dashboard/toc-buffer/apply/ 写入的时刻；"
                  "人工手调/清空时清零")

    # TOC M2a 红单原因码（2026-12-16）：红单/黑单为什么红 —— 六选一 + 备注。
    #
    # 为什么允许「任何单都能填」而不是只允许红单填：
    #   · 「红/黑」是随时间变化的派生状态（穿透比随当前时刻推进），今天不红的
    #     单明天可能变红，也可能提前发现风险先记原因；
    #   · 填了但当前不红**不拦、不报错**（记录的是实际，不是拿字段做门禁）；
    #     统计口径只把红单（含黑单）纳入「红单原因分布 / 填写率」，
    #     避免非红单的原因把红单归因冲淡；
    #   · UI 引导只在红单上提示填写，不靠后端硬拦。
    # 写入来路：PATCH /api/v1/mes/dispatches/{id}/（沿用派工单编辑口），
    # `red_reason_by` / `red_reason_at` 由序列化器按当前登录人与时刻自动写，
    # 不接受客户端直接伪造；清空原因时两者一并清零。
    red_reason = models.CharField(
        "红单原因", max_length=32, choices=DispatchRedReason.choices,
        null=True, blank=True,
        help_text="红单/黑单原因码（六选一：缺料/故障/换型/待料/无单/计划停机）；"
                  "任何派工单都可填写，未红时填写不拦截")
    red_reason_note = models.CharField(
        "红单原因说明", max_length=256, blank=True,
        help_text="可选补充说明（具体缺什么料、等哪台设备等）")
    red_reason_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="红单原因填写人",
        help_text="最近一次填写/修改原因码或说明的人")
    red_reason_at = models.DateTimeField(
        "红单原因填写时间", null=True, blank=True,
        help_text="最近一次填写/修改原因码或说明的时刻")

    # 排产来源：非空 = 这张派工单的机台与计划时间**来自那次自动排产**。
    #
    # 为什么需要这个字段（用户原话："自动排产的工单、派工单都加一个标签能识别"）
    # --------------------------------------------------------------------
    # `WorkOrder.schedule_mode` 是"**允许**自动排吗"（配置），
    # 而这里要回答的是"这张单的计划**实际**是不是算法排的"（事实）。
    # 两者不同：一张标了"自动排产"的工单，可能因为缺工时一直没被排过，
    # 它的派工单仍然是人工派的。只看配置会在界面上骗人。
    #
    # SET_NULL 而不是 PROTECT：排产记录是"决策留痕"，可以清理；
    # 派工单是生产事实，不能因为留痕被删而一起消失。
    # 删了记录后角标消失是可接受的（"来源不可考"），丢派工单不可接受。
    schedule_run = models.ForeignKey(
        "ScheduleRun", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="dispatches", verbose_name="排产来源",
        help_text="非空 = 机台与计划时间来自那次自动排产（界面显示 AUTO 角标）")

    class Meta:
        verbose_name = "派工单"
        verbose_name_plural = "派工单"
        ordering = ["-id"]
        # 车间维度查询现在**全部**落在本表上（工单已无 workshop 字段），
        # 所以这个索引从"顺手加的"变成了热路径索引，不要删。
        indexes = [models.Index(fields=["workshop", "status"])]

        # 「已派工之后必须有机台」—— 2026-10-22 业务方裁定后补的**数据库级**约束
        # ====================================================================
        # 业务口径（用户原话）："生产工单按工序分配到设备才能成功生成派工单"。
        # 即：派工单一旦越过 pending，就必须知道它在哪台机器上。
        #
        # 为什么必须写在数据库上，而不是只加一个 clean() 或序列化器校验：
        #   1. 本项目的 `save()` **不调 `clean()`**（Django 默认行为）——
        #      模型层校验只在表单/DRF 的 full_clean 路径上生效；
        #   2. 批量建单走 `bulk_create`，它连 save() 都不走，
        #      任何 Python 侧校验都被整条绕过；
        #   3. `.update()` / raw SQL / 导入脚本 / 一次性清洗命令都能直接改行。
        # 也就是说：写在代码里的"规矩"只能拦住走那条代码的人，
        # 写在数据库上的规矩才拦得住"所有写入口"。本次 BUG 就是这么漏出来的 ——
        # models 层两处口径打架（字段允许 NULL + 批量建单无条件 assigned），
        # 谁都没报错，账面上也看不出异常。
        #
        # 用 `condition=`（Django 6.1 的写法）：`check=` 在 5.1 起被弃用、6.0 起被移除。
        # 约束读作："状态不在 [已派工/执行中/暂停/已完工] 之中，或者 机台不为空"，
        # 等价于"状态一旦进入已派工及其后续，机台就必须有值"。
        constraints = [
            models.CheckConstraint(
                condition=(~models.Q(status__in=[DispatchStatus.ASSIGNED.value,
                                                 DispatchStatus.RUNNING.value,
                                                 DispatchStatus.PAUSED.value,
                                                 DispatchStatus.DONE.value])
                           | models.Q(machine__isnull=False)),
                name="dispatch_machine_required_after_assigned",
                # 这条文案只在 full_clean()/表单校验路径上显示；
                # 走数据库时 SQLite 抛的是 IntegrityError + 约束名，
                # 所以视图层/命令层仍要自己把错误翻译成中文（见 views 的 400 映射）。
                violation_error_message=(
                    "已派工及之后的派工单必须指定机台：没有机台的单只能停在「待派工」"),
            ),
            # TOC 派工优先序只允许「正整数（1 = 最先）或 NULL」：
            # 0/负数不是合法序位（写回从 1 起、人工手调也不该造出"第 0 名"）。
            # 放 DB 层是因为 `.update()` / 批量写会绕过序列化器校验，
            # 而排序字段脏一个 0 就会悄悄插到所有单前面。
            models.CheckConstraint(
                condition=(models.Q(toc_priority__isnull=True)
                           | models.Q(toc_priority__gte=1)),
                name="dispatch_toc_priority_null_or_positive",
                violation_error_message=(
                    "TOC 派工优先序必须是 ≥1 的整数（1 = 最先做）或留空"),
            ),
            # 红单原因只能是六类枚举之一或留空（NULL）。
            # 空串不是合法原因 —— 清空必须显式写 NULL，别让 "" 混进统计。
            # 放 DB 层是因为 .update() / 批量写会绕过序列化器校验。
            models.CheckConstraint(
                condition=(models.Q(red_reason__isnull=True)
                           | models.Q(red_reason__in=[
                               c.value for c in DispatchRedReason])),
                name="dispatch_red_reason_valid",
                violation_error_message=(
                    "红单原因只能是：缺料 / 故障 / 换型 / 待料 / 无单 / 计划停机"),
            ),
        ]

    def __str__(self):
        return self.dispatch_no

    # ---------- 状态机 ----------
    # 刻意复用 WorkOrder._move 的写法与 mes.models.IllegalTransition：
    # 同一类业务异常不要造两个异常类，否则视图层的 except 会漏掉一半。
    def _move(self, target):
        if target not in _DISPATCH_TRANSITIONS[self.status]:
            raise IllegalTransition(
                f"{self.get_status_display()} → {target.label} 非法流转")
        self.status = target

    def assign(self):
        """派工到位（待派工 → 已派工）。

        这张单从"计划存在"变成"某个机台明确接下了"。
        计划员派工时自动调，所以正常流程下用户看不到 pending 状态；
        保留 pending 是为了让"还没落实到机台"的单能被筛出来。

        ⚠ 2026-10-22 口径变更（业务方裁定）：
           旧口径：已派工 = 活有主了（可以只到班组，机台稍后落实到具体设备）。
           新口径：**已派工必须有设备** —— "生产工单按工序分配到设备才能成功生成派工单"。
           变更原因：旧口径会让"不知道在哪台机器上"的单进入已派工，而领料/报工/入库
           全部可以挂在它上面，账面看不出异常（本次就出现了一条 id=407 的实例）。

        ⚠ 这段**故意保留、改成变更记录而不是删掉**：
           旧口径不是笔误，当年是有人想清楚才写下来的（"派到班组"确实是现场常见做法）。
           直接删掉，下一个读到这段代码的人会以为"从来就不允许"，于是再次
           把某个批量入口写成无条件 assigned 时，没人知道这里出过事。
           留下"为什么改"比留下"现在是什么"更有价值。

        现在：没有机台的单只能停在 pending —— pending 这个状态本来就是为
              "还没落实到机台"准备的（见 DispatchStatus 定义处的注释）；
              数据库层有 CheckConstraint 兜底（见 Meta.constraints），
              所以即使有人绕过这里（.update() / raw SQL / bulk_create），
              也写不进一条"已派工 + 无机台"的行。

        与 `claim()` 的分工也随之变化：
          * `assign()` = 活派到**具体机台**了（必须有 machine）
          * `claim()`  = 机器动起来了（机台还必须在**本车间**，见那里的守卫）
        """
        if not self.machine_id:
            # 模型层先给一句人话。不指望它兜底（兜底的是数据库约束），
            # 但用户看到的应该是"请选机台"，而不是一句 IntegrityError。
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 没有指定机台，不能派工。"
                f"已派工必须有设备（生产工单按工序分配到设备才能生成派工单）："
                f"请先选择机台再派工；暂时定不到机台的单应停在「待派工」。")
        self._move(DispatchStatus.ASSIGNED)
        # 放行时刻（TOC 规划 §9.7）：确认派工这一刻才是"允许投放"的事件。
        # 唯一合法来路是 PENDING（见 _DISPATCH_TRANSITIONS），而 PENDING 只可能是
        # 从未派过工、或撤回后已重置 released_at 的单 —— 所以这里写 now
        # 就是"最近一次确认派工"的时刻，不是任何代理值。
        self.released_at = timezone.now()
        # 绳 A1 交期锚（首版只提示不硬拦）：放行时刻写完后立刻检查是否早于
        # 「承诺交期 − PB」。结果只挂在实例上供 HTTP 层放进响应（_rope_a1_result），
        # 不改 assign() 的返回/异常语义 —— 报工自动补齐、批量派工忽略返回值，照常工作。
        # 无 PB 参数时结果为 pb_missing，不提示也不拦（不编阈值）。
        from mes.toc_rope import evaluate_dispatch
        self._rope_a1_result = evaluate_dispatch(self, release_at=self.released_at)

    def claim(self, operator_name=""):
        """机台/班组认领（已派工 → 执行中），记实际开始时间。

        为什么认领才算真正开始：工单上的"实际开始"是计划员口径，
        而派工单的实际开始是**机台自己动手的时刻**。
        两个口径可能差几小时（班组上午接单、下午才开机），
        做工时统计/OEE 时必须用后者。

        两道守卫（2026-10-19 补，缺一层就还有后门）：
          1. **没有机台不能开工**：用户规则是"派工单绑机台才有生产动作"。
             不拦的话，一张无机台的派工单能一路开工、领料、报工、入库，
             全都发生在一个"不知道在哪台机器上"的单上，而账面看不出异常。
          2. **机台必须属于本单车间**：跨车间开工会让工时/产量记到别的车间，
             而车间是数据隔离的钥匙 —— 记错了之后，那个车间的人看不到，
             这个车间的人又以为不是自己的活。
        """
        if not self.machine_id:
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 还没指定机台，不能开工。"
                f"请先在派工单上选择机台，再点开工。")
        machine = self.machine
        # 理论上 SET_NULL 已经保证 machine_id 有值时对象存在，这里再挡一层：
        # 如果哪天有人把上面那条守卫删了/改了顺序，这里应该报**业务错误**，
        # 而不是让 `machine.workshop` 抛 AttributeError（用户看到 500）。
        if machine is None:
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 关联的机台已不存在，请重新选择机台。")
        if machine.workshop != self.workshop:
            # 用 workshop_label 翻中文：把 fabric/print 这种码甩给用户，
            # 他得去查表才知道是哪两个车间不一样
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 属于「{workshop_label(self.workshop)}」，"
                f"但机台 {machine.code}（{machine.name}）在"
                f"「{workshop_label(machine.workshop)}」——不能跨车间开工。"
                f"请换一台本车间的机台，或改派到机台所属车间的派工单。")
        self._move(DispatchStatus.RUNNING)
        if operator_name:
            self.operator_name = operator_name
        if not self.actual_start:
            self.actual_start = timezone.now()

    def pause(self, reason=""):
        self._move(DispatchStatus.PAUSED)
        if reason:
            self.remark = (self.remark + f"\n[暂停] {reason}").strip()

    def resume(self):
        """恢复执行（暂停 → 执行中）。

        与 WorkOrder.resume 同一个理由：PENDING/ASSIGNED → RUNNING 虽然在流转表里
        合法，但那是 claim()（认领）的语义；未认领的单谈"恢复"是误操作，
        应该报错而不是静默开工。
        """
        if self.status != DispatchStatus.PAUSED:
            raise IllegalTransition(
                f"{self.get_status_display()} 的派工单不能恢复生产"
                f"（仅暂停中的派工单可恢复）")
        self._move(DispatchStatus.RUNNING)

    def finish(self):
        """完工（running / paused → done），记实际完工时间。

        注意 assigned **不能**直接完工（见 _DISPATCH_TRANSITIONS 的注释）：
        没开工的单标成完工会掩盖"派了工但一件没生产"。

        **另加一道数量守卫**（本轮补的）：状态机挡住了 assigned→done，
        但没挡 running/paused→done 且``done_qty = 0`` —— 那就等于留了个后门：
        先认领开工、再点完工，得到的是一张"0 产量的已完工派工单"。
        它比 assigned→done 更隐蔽，因为 actual_start 有值、看起来真开过工。
        """
        if float(self.done_qty or 0) <= 0:
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 一件都没报工，不能完工。"
                f"这个工序如果不做了，请删除该派工单；如果确实做过，请先报工。")
        self._move(DispatchStatus.DONE)
        self.actual_end = timezone.now()

    # ---------- 撤回（2026-10-26 用户要求）----------
    def withdraw(self, reason=""):
        """撤回：把这张派工单**从机台退回车间**，回到「待派工」。

        用户口径原话：「撤回指的是'取消'，状态回退到上一步：
        派工单从设备上撤回车间，处于待分配状态」。

        所以这里做三件事，缺一不可：
          1. 状态回 `pending`（待派工 = 还没分配到机台）；
          2. **清空 machine** —— 不清的话，单子回到"待派工"却还挂着机台，
             界面上会出现"待派工 · 3#制袋机"这种自相矛盾的组合，
             而且重新排产时会误以为这台机已经被占用；
          3. 清空 `actual_start` —— 它记的是"这一轮开工的时间"，
             撤回后要重新开工，留着旧值会让开工时长/绩效算错。

        ⚠ 允许从 running/paused 撤回，但那意味着**报工要冲销**
          （由 `mes/services.py::withdraw_dispatch` 负责，模型层不管账）。
          这里只管状态与机台，不碰任何数量 —— 单一职责。
        ⚠ `done` 不允许撤回：那是既成事实（已完工、可能已入库）。
          要重做应当新建派工单，而不是把一条已完工的凭证改回未开工。
        """
        if self.status == DispatchStatus.DONE:
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 已完工，不能撤回。"
                f"要重新安排请新建派工单；已完工的凭证不能改回未开工。")
        if self.status == DispatchStatus.PENDING:
            raise IllegalTransition(
                f"派工单 {self.dispatch_no} 已经是「待派工」，无需撤回")
        prev = self.get_status_display()
        self.status = DispatchStatus.PENDING
        self.machine = None
        self.actual_start = None
        # 撤回 = 撤销这次放行（单回到「待派工」，还没被允许投放）。
        # 不清空的话，这张单在待派工期间仍带着旧放行时刻参与 PB 计算 ——
        # 放行是一次决定，撤回就是把决定收回；重新确认派工时 assign() 写新时刻。
        # 若业务最终要的是「保留首次放行」，只需删掉这一行（口径待 team-lead 裁定）。
        self.released_at = None
        # 备注留痕：谁在什么时候把哪张单从什么状态撤回来的。
        # 不写的话，"这张单为什么突然回到待派工"永远查不到。
        tag = f" [撤回 {prev}→待派工"
        if reason:
            tag += f"：{reason[:60]}"
        tag += "]"
        self.remark = ((self.remark or "")[:200] + tag)[:400]

    # ---------- 报工 ----------
    def report(self, qty, good=None, scrap=0):
        """报工：累加数量，达标自动完工。

        校验规则与 WorkOrder.report 完全一致（数量非负、良品+报废 ≤ 报工量），
        理由也一样：这两者是同一份物理事实（"干出了多少、其中多少合格"），
        允许两套规则就一定会出现"工单说合格、派工单说不合格"的对不上账。
        """
        qty = float(qty or 0)
        good = float(qty if good is None else good)
        scrap = float(scrap or 0)
        if qty < 0 or good < 0 or scrap < 0:
            raise ValueError("报工数量不能为负")
        if qty == 0:
            raise ValueError("报工数量必须大于 0。")
        if good + scrap > qty:
            raise ValueError("良品 + 报废 不能大于报工数量")
        # 已完工不再接收报工：否则 done_qty 会超过 plan_qty，
        # 出现"进度 125% 但状态已完工"这种自相矛盾、且无法回退的组合。
        # 口径与 WorkOrder.report 一致（已完工工单不可再报工）。
        if self.status == DispatchStatus.DONE:
            raise IllegalTransition("派工单已完工，不能继续报工")

        self.done_qty = float(self.done_qty) + qty
        self.good_qty = float(self.good_qty) + good
        self.scrap_qty = float(self.scrap_qty) + scrap
        # 没被认领过就报工（现场先干起来了才补录派工单）——按状态机顺序补齐流转，
        # 而不是直接置 running。理由与 WorkOrder.report 里"未开始则自动 release"
        # 一致：让已经发生的生产事实能补录进来，不逼用户先走一遍状态机。
        if self.status == DispatchStatus.PENDING:
            self.assign()
        if self.status == DispatchStatus.ASSIGNED:
            self.claim(self.operator_name)
        # 达标自决完工：与 WorkOrder.report 同思路 —— 数量是客观事实，
        # 不因为没人点"完工"按钮就不算数，否则进度条永远停在 99%。
        if float(self.done_qty) >= float(self.plan_qty or 0):
            self.finish()
        self.save()
        return self

    # ---------- 派生指标 ----------
    @property
    def progress_pct(self):
        if not self.plan_qty:
            return 0
        return round(float(self.done_qty) / float(self.plan_qty) * 100, 1)

    @property
    def good_rate(self):
        if not self.done_qty:
            return 0
        return round(float(self.good_qty) / float(self.done_qty) * 100, 1)

    @property
    def remaining_qty(self):
        return max(0, float(self.plan_qty) - float(self.done_qty))

    @classmethod
    def _next_seq(cls, prefix):
        """该前缀下已用到的最大序号 + 1。"""
        mx = 0
        for no in (cls.objects.filter(dispatch_no__startswith=prefix)
                   .values_list("dispatch_no", flat=True)):
            tail = no[len(prefix):]
            if tail.isdigit():
                mx = max(mx, int(tail))
        return mx + 1

    @classmethod
    def next_no(cls, work_order):
        """派工单号 = **工单号 + 两位序号**，如 `WO-20261017-0001-01`。

        为什么要带父单号（2026-10-17 改）
        --------------------------------
        老格式是 `DP-20261016-0001`，跟工单**毫无关系**。后果是：
        车间拿到一张纸质派工单，看不出它是哪张工单的活；系统里也要靠
        关联列去查。编号直接带出父单号，"这是哪张单的"看一眼就知道，
        打印出来脱离系统也不会丢归属。

        为什么不改历史单号
        -----------------
        编码是已发生事实的锚点：报工流水、库存流水的 `ref_no` 都按它匹配。
        改老单号等于把追溯链断开，而且**不会报错**。所以只对新单生效，
        库里同时存在 `DP-…` 和 `WO-…-01` 两种格式是正常的。
        """
        return cls._no_series(work_order, 1)[0]

    @classmethod
    def _no_series(cls, work_order, count):
        """一次性生成 count 个**连续不重号**的派工单号。

        为什么不能循环调 next_no()
        -------------------------
        这批新单要到最后 bulk_create 才落库。如果在循环里连续查"已用的最大
        序号"，每次查到的都是同一个值，会生成一串**完全相同的单号**，
        然后 bulk_create 时撞 unique 约束整批失败。
        所以这里先算一次起点，再在本地递增加序号。

        注意序号是**工单内**连续（-01/-02/-03），不是全局连续。
        这样同一张工单下的派工单一眼能数出有几道活。
        """
        prefix = f"{work_order.wo_no}-"
        start = cls._next_seq(prefix)
        return [f"{prefix}{start + i:02d}" for i in range(count)]

    # ---------- 派工 ----------
    @classmethod
    def freeze_terminal_for_first_dispatch(cls, work_order):
        """在工单事务内记录首次派工路线；已有执行记录不猜测。"""
        if (work_order.route_id and not work_order.frozen_terminal_step_id
                and not cls.objects.filter(work_order=work_order).exists()
                and not ReportRecord.objects.filter(work_order=work_order).exists()):
            from .route_signature import snapshot_steps
            steps = list(work_order.route.steps.order_by('seq', 'pk'))
            if steps:
                work_order.frozen_terminal_step_id = steps[-1].pk
                work_order.route_snapshot = {
                    'version': 1,
                    'route_id': work_order.route_id,
                    'code': work_order.route.code,
                    'name': work_order.route.name,
                    'route_version': work_order.route.version,
                    'steps': snapshot_steps(steps),
                }
                work_order.save(update_fields=['frozen_terminal_step', 'route_snapshot'])
                FrozenRouteStep.objects.bulk_create([
                    FrozenRouteStep(work_order=work_order, step=step) for step in steps
                ])

    @classmethod
    def dispatch_from_work_order(cls, work_order, plans, actor=""):
        """从工单批量派工。plans 为 [{step_id?, workshop, machine_id?, team?, plan_qty}]。

        防超派规则：``**同一道工序**已派合计 + 本次 <= 工单 plan_qty``。
        ------------------------------------------------------------
        注意是"同一道工序"而不是"整张工单"（2026-10-18 修正）：工序是串行的，
        每道都要做完整批，跨工序求和会把"三道各做 80"算成"三道共做 80"。
        同一道工序上重复派工仍被这张卡拦住 —— 上限没放宽，只是不再跨桶相加。
        为什么不引超交率：工单层已经有一层"超交允收率"的继承逻辑，
        派工单再加一层会让口径变成"工单允收 × 派工允收"两个维度相乘，
        现场根本解释不清。这里刻意保持**简单且严格**：
        派工总量不得超过工单计划量，多干的部分留给工单的超交允收机制处理。

        并发安全（派工是高频多人协作场景，必须处理）
        ----------------------------------------------
        防超派是典型的 **check-then-act**：读"已派总量" → 比对 → 写入。
        两个调度员同时给一张工单派工，会同时读到同一个"已派总量"，
        都判定通过，于是**合计超派**（工单计划 1000，两人各派 600，都成功）。
        单线程测试永远复现不了，一上线多人同时用就必炸。

        修法：对**工单行**加 select_for_update。
        为什么锁工单而不是锁派工单表
        ------------------------------
        防超派的**判据存在工单上**（"这张工单总共能派多少"），
        所以工单行才是正确的锁粒度。锁派工单表则锁不住：
        新派的那几行还不存在（没有行可锁），间隙锁在 SQLite 上更是没有。
        锁工单行 = 把"同一张工单的派工"串行化，不同工单之间仍可并行。

        注意 select_for_update 必须在 transaction.atomic() 里才有意义，
        嵌套 atomic 是安全的 savepoint。

        :return: 新建的 DispatchList 列表
        :raise ValueError: 参数非法 / 超派
        """
        if not plans:
            raise ValueError("派工计划不能为空")

        from django.db import transaction

        with transaction.atomic():
            # 锁住工单行：同一张工单的并发派工会在这里排队，
            # 后到者拿到锁时读到的"已派总量"已包含先到者派的那部分。
            locked_wo = (WorkOrder.objects.select_for_update()
                         .get(pk=work_order.pk))
            cls.freeze_terminal_for_first_dispatch(locked_wo)
            return cls._dispatch_locked(locked_wo, plans, actor)

    @classmethod
    def _dispatch_locked(cls, work_order, plans, actor=""):
        """派工主体。**必须在持有工单行锁的事务里调用**（见上一处注释）。"""
        # 一次聚合查出**同一道工序**的已派总量，不要逐条累加（N+1 且并发下不可靠）
        #
        # ⚠ 2026-10-18 改了统计范围：从"这张工单的全部派工"改成"同一道工序的派工"。
        #
        # 为什么必须改（不是放宽，是修正）
        # ------------------------------
        # 转单会自动按工序逐道生成派工单，一道工序一张、**每张都是完整批量**
        # （工序是串行的，每道都要做完整批）。若仍按"整张工单合计"卡，
        # 3 道工序 × 80 件 = 240 > 工单计划 80 → 转单时第二张派工单就报"超派"。
        #
        # 这不是把上限抬高：同一道工序（比如"制袋"）上重复派工、合计超过
        # 工单计划量，仍然会被下面那条拦住。改的只是"不该跨工序求和"这件事 ——
        # 跨工序求和等于把"每道都要做 80"理解成"三道加起来只能做 80"。
        plan_total = float(work_order.plan_qty or 0)

        # 每个"工序桶"当前已派多少。一次调用里可能同时派多道工序，
        # 所以按 step_id 分桶，**不能用一个全局变量累加**（那正是旧实现的错）。
        # 缓存是为了同一次调用里同一道工序派两行时不去重复查库。
        buckets = {}

        def dispatched_of(step_id):
            if step_id not in buckets:
                qs = cls.objects.filter(work_order=work_order)
                qs = (qs.filter(step_id=step_id) if step_id
                      else qs.filter(step__isnull=True))
                buckets[step_id] = float(
                    qs.aggregate(total=models.Sum("plan_qty"))["total"] or 0)
            return buckets[step_id]

        rows = []
        # 单号一次性备好，见 _no_series 的注释
        numbers = cls._no_series(work_order, len(plans))
        # 本批「确认派工」的时刻只取一次：同一批派工单应是同一个事件时刻。
        released_at = timezone.now()
        # created_by 是指向 auth.User 的外键，不是字符串字段。
        # 这里传进来的是 username（视图层拿到的就是用户名），要转成 User 实例。
        # 为什么要容忍"转不到"：后台脚本/定时任务可能没有登录用户，
        # 找不到就置空（字段是 null=True），而不是让整个派工失败。
        creator = None
        if actor:
            from django.contrib.auth.models import User

            creator = User.objects.filter(username=actor).first()
        for idx, p in enumerate(plans):
            qty = float(p.get("plan_qty") or 0)
            if qty <= 0:
                raise ValueError("派工数量必须大于 0")
            bucket = p.get("step_id")
            if work_order.route_snapshot and not bucket:
                raise ValueError('请选择工单固定工艺中的工序后再派工。')
            if bucket and work_order.route_snapshot and not any(
                    str(step['id']) == str(bucket)
                    for step in work_order.route_snapshot.get('steps', [])):
                raise ValueError('所选工序不在工单已固定的工艺路线中，请选择原工序或新建工单。')
            already = dispatched_of(bucket)
            if already + qty > plan_total:
                raise ValueError(
                    f"超出工单计划数量：工单计划 {plan_total:g}，"
                    f"本工序已派 {already:g}，本次要派 {qty:g}")
            buckets[bucket] = already + qty

            # 车间**只能**从派工请求里来：工单已经不再持有车间，
            # 没有任何可回退的默认值。缺了就报错，而不是猜一个。
            # 这条正好落实了用户那句「只有派工单才能指派到车间、机台」。
            workshop = p.get("workshop") or ""
            if not workshop:
                raise ValueError("派工必须指定车间：工单本身不再带车间")
            if workshop not in Workshop.values:
                raise ValueError(f"无效的车间：{workshop}")

            # 机台先归一化到一个变量里：下面"状态"要按**同一个值**判断。
            # 两处各写一遍 `p.get("machine_id")` 是这类 BUG 的经典温床 ——
            # 一处 `or None`、另一处忘了，判断口径就和落库口径分叉了。
            machine_id = p.get("machine_id") or None
            if machine_id:
                from mdm.models import Machine
                machine = Machine.objects.filter(pk=machine_id).first()
                if machine is None:
                    raise ValueError("所选机台不存在，请重新选择。")
                if machine.workshop != workshop:
                    raise ValueError("所选机台不属于派工车间，请选择该车间的机台。")

            rows.append(cls(
                dispatch_no=numbers[idx],
                work_order=work_order,
                step_id=p.get("step_id") or None,
                workshop=workshop,
                machine_id=machine_id,
                team=p.get("team") or work_order.team or "",
                plan_qty=qty,
                # 状态**随设备而定**（2026-10-22 口径变更，用户原话：
                # "生产工单按工序分配到设备才能成功生成派工单"）：
                #   · 有设备 → 直接落「已派工」：调度员点确认的那一刻机台已经知道了，
                #     不需要再多点一次"派工"按钮；
                #   · 没设备 → **不许**落「已派工」，留「待派工」。
                #     pending 这个状态本来就是为"还没落实到机台"准备的
                #     （见 DispatchStatus 定义处的注释），不是给"派了工但没机器"准备的。
                #
                # 原来这里是无条件 `status=DispatchStatus.ASSIGNED`，
                # 注释写的是"派出去的单默认就是已派工"—— 于是 plans 里不带
                # machine_id 时就产生了"已派工 + 无机台"的行（本次 BUG：
                # id=407 / WO-20261021-0001-01）。那种行能一路领料、报工、入库，
                # 全都发生在"不知道在哪台机器上"的单上，而账面看不出异常。
                status=(DispatchStatus.ASSIGNED if machine_id
                        else DispatchStatus.PENDING),
                # 建单即已派工（给定了机台）= 这一刻就是确认派工；没机台的
                # 单停在待派工，还没放行，released_at 留空。
                released_at=(released_at if machine_id else None),
                plan_start=p.get("plan_start") or work_order.plan_start,
                plan_end=p.get("plan_end") or work_order.plan_end,
                remark=p.get("remark") or "",
                created_by=creator,
            ))

        # bulk_create 一次插入：逐条 save() 会发 N 条 INSERT，
        # 一次派 10 张单就是 10 次往返。
        return cls.objects.bulk_create(rows)


class BackflushFailure(TimestampMixin):
    """扣料前配置异常的待处理记录；不自动追填历史派工。"""
    dispatch = models.OneToOneField('DispatchList', on_delete=models.PROTECT,
                                    related_name='backflush_failure')
    reported_qty = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=1000)


class BackflushPlan(TimestampMixin):
    """工序完成时固定的自动扣料依据，与计划领料单分开。"""
    dispatch = models.OneToOneField('DispatchList', on_delete=models.PROTECT,
                                    related_name='backflush_plan')
    reported_qty = models.DecimalField(max_digits=12, decimal_places=2)
    product_unit = models.CharField(max_length=16)
    bom_header = models.ForeignKey('mdm.BomHeader', on_delete=models.PROTECT)
    operation = models.ForeignKey('mdm.Operation', on_delete=models.PROTECT)


class BackflushPlanLine(TimestampMixin):
    """固定应耗和本计划已扣量；库存流水仍是库存变动凭证。"""
    plan = models.ForeignKey(BackflushPlan, on_delete=models.PROTECT, related_name='lines')
    bom_line = models.ForeignKey('mdm.Bom', null=True, on_delete=models.SET_NULL)
    material_code = models.CharField(max_length=64)
    material_name = models.CharField(max_length=128, blank=True)
    unit = models.CharField(max_length=16, blank=True)
    required_qty = models.DecimalField(max_digits=12, decimal_places=3)
    deducted_qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(required_qty__gte=0), name='bf_line_required_nonnegative'),
            models.CheckConstraint(condition=models.Q(deducted_qty__gte=0), name='bf_line_deducted_nonnegative'),
            models.CheckConstraint(condition=models.Q(deducted_qty__lte=models.F('required_qty')), name='bf_line_not_overdeducted'),
        ]


class ReportRecord(TimestampMixin):
    """报工记录（每条报工一行，可追溯）"""

    # PROTECT：报工流水是产量/良品/计件工资的**原始凭证**，
    # 不该被父单带走。删工单顺手删掉报工 = 抹掉工时与工资依据。
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT,
                                   verbose_name="生产工单", related_name="reports")
    # 关联派工单：**可空**。
    # 为什么可空而不是必填：这张表里已经有大量历史数据（改造前报工时
    # 还没有派工单的概念），设成必填会导致迁移直接失败；而且现实中
    # 也存在"整批一次性报工、不细分工位"的场景。
    # 为空表示"这笔报工没细分到派工单"，前端与统计需按工单口径归集。
    dispatch = models.ForeignKey(DispatchList, null=True, blank=True,
                                 on_delete=models.SET_NULL,
                                 verbose_name="关联派工单",
                                 related_name="reports")
    quality_batch = models.ForeignKey("QualityBatch", null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="reports", verbose_name="质检批次")
    seq = models.PositiveSmallIntegerField("工序序号", null=True, blank=True)
    step_name = models.CharField("工序名称", max_length=128, blank=True)
    qty = models.DecimalField("报工数量", max_digits=12, decimal_places=2)
    # 报工数量的计量单位。没有它，qty 就是个**无量纲的数**：
    # 同一张表里 300 可能是 300 kg、300 个、300 米 —— 一汇总就会把
    # 不同单位的数直接相加，而"不跨单位求和"是本项目的硬约束。
    #
    # 为什么用**自由文本**而不是 `Uom` 枚举：
    #   `Uom` 只有 个/万个/米/万米/吨/卷，**没有 kg**，
    #   而布卷、膜最常见的就是按 kg 报工。用枚举会把最需要的那一个挡在门外。
    #   （同一个坑在产品档案上已经踩过：半成品的 Product.unit 也只能留空。）
    #
    # 留空的语义：**沿用产品单位**（`Product.unit`），不是"无单位"。
    # 现有历史报工全部留空 —— 迁移不回填，"未知"不能被写成"确定"。
    unit = models.CharField(
        "单位", max_length=16, blank=True,
        help_text="报工数量的计量单位（如 kg / 米 / 个 / 万个）；"
                  "留空 = 沿用产品单位，不是「无单位」")
    good_qty = models.DecimalField("良品数量", max_digits=12,
                                   decimal_places=2, default=0)
    scrap_qty = models.DecimalField("报废数量", max_digits=12,
                                    decimal_places=2, default=0)
    operator = models.CharField("报工人", max_length=64, blank=True)
    reported_at = models.DateTimeField("报工时间", default=timezone.now)
    remark = models.CharField("备注", max_length=256, blank=True)

    # ---------- 冲销（2026-10-26 撤回派工单时产生）----------
    # **不删行**：报工流水是产量/计件工资的原始凭证（见本类顶部的 PROTECT 注释），
    # 撤回派工单要"把账退回去"，但凭证必须留着 —— 删掉就查不到"当时谁报了多少"。
    # 所以用"打标记 + 回减工单累计"的方式冲销：
    #   reversed_at 非空 = 这条报工已作废，不再计入任何统计。
    reversed_at = models.DateTimeField("冲销时间", null=True, blank=True)
    reversed_by = models.CharField("冲销人", max_length=64, blank=True)
    reverse_reason = models.CharField("冲销原因", max_length=128, blank=True)

    # ---------- 派生 ----------
    @property
    def is_reversed(self):
        """这条报工是否已被冲销（撤回派工单时）。"""
        return self.reversed_at is not None

    @property
    def effective_unit(self):
        """**生效单位** = 本条报工自己填的 unit，否则沿用产品单位。

        为什么回落规则写在模型上而不是序列化器里：
        前端要显示、报表要汇总、导出要带单位 —— 三处都需要同一个答案。
        写在序列化器里，等于只有 API 一处有这个规则，别处各写一遍就会漂移。
        """
        if self.unit:
            return self.unit
        if self.work_order_id:
            return self.work_order.product.unit or ""
        return ""

    class Meta:
        verbose_name = "报工记录"
        verbose_name_plural = "报工记录"
        ordering = ["-reported_at"]

    def __str__(self):
        return f"{self.work_order.wo_no} +{self.qty}"


class QualityRecord(TimestampMixin):
    """质量检验记录"""

    QC_TYPE = [("fai", "首检"), ("ipqc", "巡检"),
               ("fqc", "终检"), ("oqc", "出货检")]
    QC_RESULT = [("pass", "合格"), ("fail", "不合格"),
                 ("concession", "让步接收")]

    # PROTECT：质检记录是质量事故追责的凭证，不该被父单带走。
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT,
                                   verbose_name="生产工单",
                                   related_name="qc_records")
    # 这条质检是给**哪张派工单**做的。
    #
    # 三个设计决定，每个都有代价，所以写清理由：
    #
    # ① 为什么可空（null=True）
    #    质检有两个层级，业务上都真实存在：
    #      · 派工单级：机台上正在做的那批活，质检员走过去抽几件（现场主要场景）；
    #      · 工单级：货还没派工/整批终检，只挂工单。
    #    强制非空会逼用户为了录一条整批终检去随便挑一张派工单 —— 那就是**假数据**，
    #    而假数据比空值危险得多（空值能被识别，假值不能）。
    #
    # ② 为什么 on_delete=PROTECT
    #    质检记录是出了质量事故时追责的凭证。如果随派工单删除而消失，
    #    等于"删掉派工单就能让不合格记录一起不见" —— 而且**不报错**。
    #    要撤销派工请走「取消派工」，不要删。
    #
    # ③ 为什么必须有 related_name="qc_records"
    #    "同步至派工单"这个需求，落地就是派工单上能查到自己的质检记录
    #    （`dispatch.qc_records.all()`）。没有这个反向名，前端只能靠
    #    `?work_order=` 拉全部再自己筛，等于把关联关系放到前端算。
    dispatch = models.ForeignKey(
        "DispatchList", on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="派工单", related_name="qc_records",
        help_text="这条质检是给哪张派工单做的；留空=只挂工单的整批质检")
    qc_type = models.CharField("检验类型", max_length=8, choices=QC_TYPE)
    result = models.CharField("检验结果", max_length=12, choices=QC_RESULT)
    defect_code = models.CharField("不良代码", max_length=64, blank=True)
    defect_desc = models.CharField("不良描述", max_length=256, blank=True)
    qty_checked = models.DecimalField("检验数量", max_digits=12,
                                      decimal_places=2, default=0)
    qty_defect = models.DecimalField("不良数量", max_digits=12,
                                     decimal_places=2, default=0)
    inspector = models.CharField("检验员", max_length=64, blank=True)
    inspected_at = models.DateTimeField("检验时间", default=timezone.now)

    class Meta:
        verbose_name = "质量记录"
        verbose_name_plural = "质量记录"
        ordering = ["-inspected_at"]

    def __str__(self):
        return f"{self.work_order.wo_no} {self.get_qc_type_display()}"

    @staticmethod
    def validate_quantities(checked, defect):
        if not checked.is_finite() or not defect.is_finite() or checked < 0 or defect < 0:
            raise ValueError("检验数量和不良数量必须为大于或等于 0 的有效数字")
        if defect > checked:
            raise ValueError(f"不良数 {defect} 不能大于检验数 {checked}")

    @staticmethod
    def validate_pass_quantity(work_order, result, checked, defect=0):
        if (result == "pass" and checked <= 0
                and work_order.inspection_mode in (InspectionMode.SAMPLING, InspectionMode.FULL)):
            label = work_order.get_inspection_mode_display()
            raise ValueError(f"本工单是【{label}】，合格的质检必须填写大于 0 的检验数量")
        if (result == "pass" and checked > 0 and defect >= checked
                and work_order.inspection_mode in (InspectionMode.SAMPLING, InspectionMode.FULL)):
            raise ValueError("合格的质检至少需要一件合格品，请核对检验数量、不良数量和检验结果")

    @classmethod
    def create_quality_record(cls, *, work_order, qc_type, result,
                              qty_checked=0, qty_defect=0, inspector="",
                              defect_code="", defect_desc="", dispatch=None):
        """质检记录的**唯一创建入口**。

        为什么必须收口
        --------------
        QualityRecord 是 A8 质检门禁（can_report）的**输入源**：
        门禁判断"这道工序检过没有"，靠的就是这里有没有 pass 记录。
        如果谁都能直接 create 一条 result="pass"，门禁判的就是
        **可伪造的数据** —— 输入可伪造，等于门禁不存在。

        所以校验集中在这一个方法里，视图 / 种子 / 将来的工位机采集都调它。
        分散在各处重复，就一定会漏（本项目已实证多次）。

        当前校验：
          1. 不良数 ≤ 检验数（物理约束，不可能反过来）
          2. 首检（fai）同一工单只能一次 —— 首检的定义就是"第一次"
          3. 传了 dispatch 时，它必须属于传入的 work_order（本轮新增，
             见下面那条注释）

        :param dispatch: 可选。挂到哪张派工单上；None = 只挂工单的整批质检。

        遗留（未做，别当成已做）：工序级 `ProcessStep.qc_required` 还没有参与
        这里的校验 —— 也就是说，可以给一道"不需要质检"的工序录质检记录。
        这不影响门禁的正确性（门禁只看"够不够"，不看"该不该"），
        只是少了一层"别录错工序"的提示。
        """
        from decimal import Decimal

        checked = Decimal(str(qty_checked or 0))
        defect = Decimal(str(qty_defect or 0))
        cls.validate_quantities(checked, defect)
        # "质检记录不能挂到别的工单的派工单上"
        # ----------------------------------
        # 为什么这条必须在服务端拦，不能指望前端把下拉框过滤好：
        # work_order 和 dispatch 是两个**独立字段**，两者之间没有数据库约束
        # （Django 表达不了"外键 A 的父单必须等于外键 B"）。
        # 一旦对不上，这条质检会同时出现在两张工单的账上：
        #   · 工单 A 的 qc_gate_error 把它算成"检过了" → 放行了一批没检的货；
        #   · 派工单 B 的 qc_records 里又有一条"别的工单的质检"。
        # 两个方向都不报错，只有对着数据库才看得出来。所以在这里显式挡。
        if dispatch is not None and dispatch.work_order_id != work_order.pk:
            raise ValueError(
                f"质检记录不能挂到别的工单的派工单上："
                f"派工单 {dispatch.dispatch_no} 属于工单"
                f" {dispatch.work_order.wo_no}，"
                f"而本次质检挂的是工单 {work_order.wo_no}")
        if qc_type == "fai" and cls.objects.filter(
                work_order=work_order, qc_type="fai").exists():
            raise ValueError("该工单已有首检记录，首检只能做一次")
        # "合格的抽检/全检不能是 0 件"（2026-10-30 新增）
        # ------------------------------------------------
        # 抽检门禁按**记录条数**计数，全检按 `qty_checked` 合计。检验数量留空时
        # 默认 0，于是"连点 7 次质检、数量全留空"就能把抽检门禁刷过去 ——
        # 实测某工单 7 条合格记录里 5 条数量为 0，3 条是 4 秒内连着录的。
        # 那种记录证明不了任何货被检过，而门禁的全部意义就是"能不能证明检过"。
        # 所以在**唯一入口**上拒掉，而不是等门禁去过滤（入口拦得住未来，
        # 门禁过滤只能少算、不能阻止假数据继续产生）。
        #
        # 巡检不拦：巡检按时钟判，现场"走一圈看一眼"本来就未必记数量。
        cls.validate_pass_quantity(work_order, result, checked, defect)
        return cls.objects.create(
            work_order=work_order, dispatch=dispatch,
            qc_type=qc_type, result=result,
            qty_checked=checked, qty_defect=defect,
            inspector=inspector, defect_code=defect_code,
            defect_desc=defect_desc)



class QualityBatch(TimestampMixin):
    """一批待检实物。批次编码是业务标识，不假定等于工单号。"""
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="quality_batches")
    dispatch = models.ForeignKey(DispatchList, on_delete=models.PROTECT, related_name="quality_batches")
    batch_no = models.CharField("批次号", max_length=64)
    quantity = models.DecimalField("批次数量", max_digits=12, decimal_places=2)
    unit = models.CharField("单位", max_length=16)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["dispatch", "batch_no"], name="mes_qbatch_dp_no_uniq")]
        ordering = ["id"]


class QualityBatchSource(TimestampMixin):
    """下道批次对上道批次的实际投入；数量使用来源批次单位。"""
    source = models.ForeignKey(QualityBatch, on_delete=models.PROTECT, related_name="downstream_links")
    target = models.ForeignKey(QualityBatch, on_delete=models.PROTECT, related_name="source_links")
    quantity = models.DecimalField("投入数量", max_digits=12, decimal_places=2)
    actor = models.CharField("操作人", max_length=128, blank=True)
    revoked_at = models.DateTimeField("撤销时间", null=True, blank=True)
    revoked_by = models.CharField("撤销人", max_length=128, blank=True)
    revoke_reason = models.CharField("撤销原因", max_length=256, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "target"], condition=models.Q(revoked_at__isnull=True), name="mes_qbatch_source_target_active_uniq")]


class QualityBatchEvent(TimestampMixin):
    """批次检验和不良品处置的事实记录；不直接代表库存流水。"""
    INSPECT = "inspect"
    REWORK = "rework"
    REINSPECT = "reinspect"
    SCRAP = "scrap"
    batch = models.ForeignKey(QualityBatch, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField("处理类型", max_length=16,
        choices=[(INSPECT, "首次检验"), (REWORK, "返工完成"), (REINSPECT, "返工复检"), (SCRAP, "报废")])
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="dispositions")
    quantity = models.DecimalField("处理数量", max_digits=12, decimal_places=2)
    good_qty = models.DecimalField("合格数量", max_digits=12, decimal_places=2, default=0)
    actor = models.CharField("操作人", max_length=128, blank=True)
    remark = models.CharField("处理说明", max_length=256, blank=True)
    request_key = models.CharField("请求标识", max_length=64)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "request_key"], name="mes_qevent_batch_key_uniq")]
        ordering = ["id"]

# ============================================================
# 自动排产：策略与排产结果（2026-10-19）
# ============================================================
# 用户拍板的两个口径：
#   ① **先预览、再确认** —— 求解结果先落成一条 ScheduleRun(preview)，
#      不碰任何派工单；用户看着行再点"应用"，那时才写库。
#   ② **优化目标可配置** —— 不同企业/不同季节诉求不同
#      （旺季保交期、淡季补产能），所以做成可命名、可存多套的策略。
class ScheduleObjective(models.TextChoices):
    """排产的优化目标。

    这些都是"排得好不好"的**可量化定义**，不是界面选项的装修。
    换目标会得到**完全不同**的排产结果，所以必须能被记录下来
    （事后要能说清"当时按什么目标排的"）。

    每个目标回答的业务问题不同：
      · 总拖期最小   —— 交期导向：所有订单的延误总和最小（订单型企业最常用）
      · 总完工最短   —— 产能导向：最后一件越早下线越好（补库存/赶展期）
      · 拖期工单最少 —— 客户关系导向：宁可一张单晚 10 天，也不要十张各晚 1 天
      · 最大拖期最小 —— 最坏情况导向：保证"没有一张单晚得特别离谱"
      · 总流程最短   —— 在制导向：物料在车间里待的总时间最少（省钱）
    """

    TOTAL_TARDINESS = "total_tardiness", "总拖期最小（交期优先）"
    MAKESPAN = "makespan", "总完工时间最短（产能优先）"
    NUM_TARDY = "num_tardy", "拖期工单最少（客户导向）"
    MAX_TARDINESS = "max_tardiness", "最大拖期最小（最坏情况）"
    TOTAL_FLOW_TIME = "total_flow_time", "总流程时间最短（在制最少）"


class SchedulingPolicy(models.Model):
    """排产策略：一套可复用的"怎么排"的配置。

    为什么不是一个页面上的下拉框
    ----------------------------
    单一默认值满足不了"不同企业不同需求"（用户明确要求可配置）：
      · 订单型企业（本项目）：旺季天天盯交期，用「总拖期最小」；
      · 备库存型企业：用「总完工最短」把产能榨满；
      · 大客户导向：用「拖期工单最少」——宁可得罪一张单，也别得罪十家客户。
    做成**多套可命名策略**而不是每次手选，是因为：
      1) "我们厂就是交期优先"该被系统记住，不该每天重选一次；
      2) 排产结果要与当时的策略绑定存档，事后能复盘（见 ScheduleRun.policy）；
      3) 将来要加换型时间、机台偏好、班次日历这些约束时，
         它们都挂在策略上，加一次覆盖所有排产。

    is_default 只允许一条为 True（在 save() 里保证）：
    没指定策略时必须有一个确定的默认，否则"排产"这个动作本身就没有语义。
    """

    name = models.CharField("策略名称", max_length=64, unique=True)
    objective = models.CharField(
        "优化目标", max_length=32, choices=ScheduleObjective.choices,
        default=ScheduleObjective.TOTAL_TARDINESS,
        help_text="换目标会得到完全不同的排产结果，排产记录会记住用的是哪一个")
    is_default = models.BooleanField("默认策略", default=False)
    time_limit_sec = models.PositiveIntegerField(
        "求解时限(秒)", default=10,
        help_text="CP-SAT 是**带时限的精确求解**：到时间没证到最优就返回当前最好解。"
                  "60 张工单通常在 10 秒内能达到最优或接近最优")
    remark = models.CharField("说明", max_length=256, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "排产策略"
        verbose_name_plural = "排产策略"
        ordering = ["-is_default", "name"]

    def __str__(self):
        return f"{self.name}（{self.get_objective_display()}）"

    def save(self, *args, **kwargs):
        """保证"默认策略"全局唯一。

        为什么在 save 里做而不是加数据库约束：
        SQLite 不支持 partial unique index 的常规写法（要靠 UniqueConstraint
        with condition，Django 到 4.x 才支持，且这里改动成本大于收益）。
        业务上这是"只能有一个默认"，用一次 update 把别的清掉最简单，
        而且**同事务内完成**，不会出现"两个默认"的中间态。
        """
        super().save(*args, **kwargs)
        if self.is_default:
            (SchedulingPolicy.objects
             .exclude(pk=self.pk).filter(is_default=True)
             .update(is_default=False))


class ScheduleRun(models.Model):
    """一次排产的结果（**预览态，不碰派工单**）。

    用户拍板"先预览、再确认"，这个模型就是那个"预览"的载体。

    为什么不直接把结果写进派工单
    --------------------------
    排产结果不满意是常态（约束没配全、机台临时检修、插单）。
    如果求完解就改派工单的开工/完工时间，用户看到结果不满意时，
    现场计划**已经被改掉了**，而且没有任何"撤销"路径 ——
    只能再排一次，越排越乱。所以：
      · 求解只写 ScheduleRun（status=preview），派工单一个字段都不动；
      · 用户点"应用"才由 apply() 落库（并且是一条可重放的记录）；
      · 不满意就 discard，什么都不影响。

    result 存 JSON 而不是建明细表：它是**一次性的计算结果快照**，
    不会被逐行查询/关联，建表只是多一层 join 成本。
    但应用之后要能追溯"这批派工单是按哪次排产来的"，所以保留整份快照。
    """

    STATUS = [("preview", "待确认"), ("applied", "已应用"),
              ("discarded", "已放弃")]

    policy = models.ForeignKey(
        SchedulingPolicy, on_delete=models.PROTECT, verbose_name="排产策略",
        related_name="runs",
        help_text="换目标会得到不同结果，所以每次排产都必须记下用的是哪套策略")
    status = models.CharField("状态", max_length=16, choices=STATUS,
                              default="preview", db_index=True)
    objective = models.CharField("本次优化目标", max_length=32)
    objective_value = models.FloatField(
        "目标值", default=0,
        help_text="按 objective 的量纲：拖期类=分钟、makespan=分钟、"
                  "num_tardy=张数、flow_time=分钟")
    solver_status = models.CharField(
        "求解状态", max_length=16, default="",
        help_text="OPTIMAL 已证最优 / FEASIBLE 有时限内最好解 / INFEASIBLE 无解")
    solve_ms = models.IntegerField("求解耗时(毫秒)", default=0)
    wo_count = models.IntegerField("工单数", default=0)
    op_count = models.IntegerField("工序任务数", default=0)
    # [{wo_id, wo_no, step_seq, step_name, machine_id, machine_code,
    #   workshop, start, end, minutes}]
    result = models.JSONField("排产方案", default=list, blank=True)
    # 机台等价性快照（2026-10-24）：这次求解"为什么选这台机"的依据等级。
    #
    # {machine_assignment_basis, workshop_ambiguous, capacity_truncated}
    # 口径见 mes/scheduling.py::machine_assignment_basis / workshop_ambiguity。
    #
    # 为什么单独一列，而不是塞进上面的 result：
    #   `result` 是**行数组**（一行 = 一道工序），有明确的消费契约 ——
    #   `_run_wo_ids()` 逐行读 wo_id 判数据范围、`apply()` 逐行找 (工单, 工序)、
    #   前端甘特图逐行画。往数组里塞一个元信息 dict，等于让每个消费方
    #   都得先判断"这一行是不是真的工序"。这类"看起来兼容、其实每处都要改"的
    #   形状变化，正是静默出错的高发地（apply 少建一张派工单不会有报错）。
    #
    # 为什么必须落库而不是只在响应里给：
    #   这是**求解当时的**事实。主数据事后被补了节拍/换了机型，重算就会给出
    #   另一个答案 —— 三个月后翻这条 run 问"当时为什么排到这台机"，
    #   只能在快照里找，不能靠现在重算。
    #
    # 默认 dict（不是 None、不是 list）：老记录（89 条历史）没有这个字段，
    # 读出来是 {}，`dict.get()` 拿得到空值，消费方不用写 `if x is None` 分支。
    equivalence = models.JSONField("机台等价性快照", default=dict, blank=True)
    # TOC M4 ③：本次排产结果的「约束段 + 冻结区」时间基准（供 M2b 缓冲穿透使用）。
    # 口径见 mes/scheduling.py::build_toc_basis：
    #   {available, reason, constraint, base_time, time_basis,
    #    segment:[{wo_id, wo_no, step_seq, start, end, start_at, end_at, ...}],
    #    freeze:{shifts, shift_minutes, freeze_minutes, locked:[...], ...}}
    # 默认 dict（不是 None）：老记录读出来是 {}，下游不用写 None 分支。
    toc_basis = models.JSONField("TOC 约束排程基准", default=dict, blank=True)
    note = models.CharField("说明", max_length=256, blank=True)
    created_by = models.CharField("发起人", max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    applied_at = models.DateTimeField("应用时间", null=True, blank=True)

    class Meta:
        verbose_name = "排产记录"
        verbose_name_plural = "排产记录"
        ordering = ["-created_at"]

    def __str__(self):
        return f"排产#{self.pk} {self.get_status_display()} {self.created_at:%m-%d %H:%M}"


class SchedulingPolicySeed:
    """内置策略的定义（seed 命令用；不建表，纯常量）。

    为什么内置两条而不是让用户从零建：
    第一次进"自动排产"页时如果没有任何策略，用户得先想清楚"什么优化目标"
    才能排产 —— 而大多数人并不知道 total_tardiness 和 makespan 的区别。
    给两条命名直白的默认策略（交期优先 / 产能优先），他用默认的就能跑，
    需要时再建自己的。
    """

    BUILTIN = [
        {
            "name": "交期优先",
            "objective": ScheduleObjective.TOTAL_TARDINESS,
            "is_default": True,
            "remark": "所有订单的延误时间总和最小。订单型企业（按单生产）的常规选择。",
        },
        {
            "name": "产能优先",
            "objective": ScheduleObjective.MAKESPAN,
            "is_default": False,
            "remark": "最后一件完工得越早越好。适合备库存、赶展期。",
        },
    ]


class ProductionTurnoverLabel(models.Model):
    """每个实体周转单元唯一对应一张标签。"""
    label_no = models.CharField("标签号", max_length=64, unique=True)
    request_key = models.CharField("制签请求标识", max_length=64, unique=True, null=True, blank=True)
    created_by = models.CharField("创建人", max_length=64, blank=True)
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="turnover_labels")
    dispatch = models.ForeignKey(DispatchList, on_delete=models.PROTECT, null=True, blank=True, related_name="turnover_labels")
    quality_batch = models.ForeignKey(QualityBatch, on_delete=models.PROTECT, null=True, blank=True, related_name="turnover_labels")
    material_code = models.CharField("物料编码", max_length=64)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    unit = models.CharField("单位", max_length=16)
    quantity = models.DecimalField("数量", max_digits=14, decimal_places=3)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "生产周转标签"
        verbose_name_plural = verbose_name
        constraints = [models.CheckConstraint(condition=models.Q(quantity__gt=0), name="mes_turnover_label_qty_positive")]


class ProductionReceiptRequest(models.Model):
    """一个幂等申请对应一张仓库入库单。"""
    request_key = models.CharField(max_length=64, unique=True)
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="receipt_requests")
    inbound_order = models.OneToOneField("wms.InboundOrder", on_delete=models.PROTECT, related_name="production_request", null=True, blank=True)
    transfer_order = models.OneToOneField("wms.TransferOrder", on_delete=models.PROTECT, related_name="production_request", null=True, blank=True)
    source_station = models.CharField("取货点", max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "生产入库申请"
        verbose_name_plural = verbose_name
        constraints = [models.CheckConstraint(condition=(models.Q(inbound_order__isnull=False, transfer_order__isnull=True) | models.Q(inbound_order__isnull=True, transfer_order__isnull=False)), name="mes_receipt_request_one_order")]


class ProductionReceiptClaim(models.Model):
    """入库单明细占用的具体生产产出；不同入口共用同一额度。"""
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="receipt_claims")
    dispatch = models.ForeignKey(DispatchList, on_delete=models.PROTECT, null=True, blank=True, related_name="receipt_claims")
    quality_batch = models.ForeignKey(QualityBatch, on_delete=models.PROTECT, null=True, blank=True, related_name="receipt_claims")
    inbound_line = models.OneToOneField("wms.InboundOrderLine", on_delete=models.PROTECT, related_name="production_claim", null=True, blank=True)
    transfer_line = models.OneToOneField("wms.TransferOrderLine", on_delete=models.PROTECT, related_name="production_claim", null=True, blank=True)
    turnover_label = models.ForeignKey(ProductionTurnoverLabel, on_delete=models.PROTECT, null=True, blank=True, related_name="receipt_claims")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "生产入库申请来源"
        verbose_name_plural = verbose_name
        indexes = [models.Index(fields=["work_order", "dispatch"], name="mes_receipt_claim_source_idx")]
        constraints = [models.CheckConstraint(condition=(models.Q(inbound_line__isnull=False, transfer_line__isnull=True) | models.Q(inbound_line__isnull=True, transfer_line__isnull=False)), name="mes_receipt_claim_one_line")]


class TocPbSource(models.TextChoices):
    """TOC 绳 A1 用 PB 参数的来源（规划 §3 M2a：初值取该路线实测周期中位数）。"""

    ROUTE_MEDIAN_3M = "route_median_3m", "路线近 3 个月实测周期中位数"
    GLOBAL_DEFAULT = "global_default", "全局默认（业务设定）"
    MANUAL = "manual", "人工设定"


class TocPbParameter(models.Model):
    """TOC 绳 A1（交期锚）用的 PB 参数 —— 每条路线至多一条 + 至多一条全局默认。

    为什么单独一张小表，而不是复用 `dashboard/toc_buffer.py` 的 PB：
      · M2a 的 PB = 「承诺交期 − 放行时刻」，是**放行之后**才有的实际值；
      · 绳 A1 要的是**放行之前**的阈值：放行日 = 承诺交期 − PB。
        两者不是同一个量，拿事后值当事前阈值会永远算不出放行日。
      所以 PB 阈值单独配置：优先该工单所属路线，无则回落全局默认。
      规划要求按路线分层（初值 = 该路线近 3 个月实际「放行→完工」周期中位数），
      当前库里没有 3 个月历史 —— **表里没数据 = 没配 PB**，绳 A1 未生效，
      不提示也不拦，绝不编一个默认阈值（toc_metrics_framework §0）。
    """

    route = models.OneToOneField(
        "mdm.ProcessRoute", null=True, blank=True,
        on_delete=models.CASCADE, related_name="toc_pb_parameter",
        verbose_name="工艺路线",
        help_text="空 = 全局默认（有且仅有一条）")
    is_global = models.BooleanField(
        "全局默认", default=False,
        help_text="True = 所有未单独配置路线的工单都回落到这一条")
    pb_hours = models.DecimalField(
        "PB（小时）", max_digits=8, decimal_places=2,
        help_text="生产缓冲时长（自然小时，1 天 = 24 小时）")
    source = models.CharField(
        "来源", max_length=32, choices=TocPbSource.choices,
        default=TocPbSource.MANUAL)
    set_at = models.DateTimeField("设定时间", default=timezone.now)
    remark = models.CharField("说明", max_length=256, blank=True)
    created_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="设定人")

    class Meta:
        verbose_name = "TOC 生产缓冲（PB）参数"
        verbose_name_plural = verbose_name
        constraints = [
            models.CheckConstraint(
                condition=models.Q(pb_hours__gt=0),
                name="mes_tocpbparam_pb_hours_positive"),
            # 路线参数挂路线；全局参数不挂路线。缺了这条会出现
            # "is_global=True 却绑了某条路线"这种说不清归谁的行。
            models.CheckConstraint(
                condition=(models.Q(is_global=True, route__isnull=True)
                           | models.Q(is_global=False, route__isnull=False)),
                name="mes_tocpbparam_scope_matches_route"),
            # 全局默认只能有一条：两条时"回落哪个"取决于查询顺序 = 静默随机。
            models.UniqueConstraint(
                fields=["is_global"], condition=models.Q(is_global=True),
                name="mes_tocpbparam_one_global"),
        ]

    def __str__(self):
        scope = "全局" if self.is_global else (
            self.route.code if self.route_id else "?")
        return f"{scope} PB={self.pb_hours}h"


# ============================================================
# TOC M1 · 约束档案（Constraint Registry）
# ============================================================
# 规划：docs/toc_product_roadmap.md §3 M1 / §2.1 / §2.3 / §6。
# 「约束」必须是一条**有起止、有依据、有参数**的记录：
#   · 对象四类：机台 / 工位（人工） / 班组 / 规则（政策）—— 允许人工工位是硬要求；
#   · 类型必填四选一：产能 / 投料 / 政策 / 市场 —— 未判类型不得立项、不得安排加班；
#   · **禁止自动生效**：默认 draft；生效必须由人确认（confirmed_by/confirmed_at），
#     且有判定依据（rationale）与复核日（review_on）；
#     **禁止把大屏「排队最长」自动写成约束**（上一轮已裁定队列不是负荷率）；
#   · 允许并行多条生效，但**有且只有一条主约束**（DB 部分唯一索引保证「至多一条」，
#     切换走 `POST .../{id}/primary/` 的事务：先降旧主、再升新主）；
#   · 缓冲初值 1.5 个班次、下限 1 个班次（1 班次 = WORK_CALENDAR.hours_per_shift，
#     当前 8h）；4 周后按实测校准；
#   · 有起止：status ∈ draft / active / closed；**关闭必须写原因**（M6 转移时关旧档开新档）。

#: 1 个班次的有效工时（与 dashboard 大屏/日历同一口径：settings.WORK_CALENDAR）
TOC_SHIFT_HOURS = Decimal(str(settings.WORK_CALENDAR.get("hours_per_shift", 8.0)))
#: 缓冲下限 = 1 个班次
TOC_BUFFER_MIN_HOURS = TOC_SHIFT_HOURS
#: 缓冲初值 = 1.5 个班次（规划 §3 M1）
TOC_BUFFER_DEFAULT_HOURS = TOC_SHIFT_HOURS * Decimal("1.5")


class TocObjectType(models.TextChoices):
    """约束对象四类（规划 §3 M1：允许人工工位是硬要求，不能只认机台）。"""

    MACHINE = "machine", "机台"
    WORKSTATION = "workstation", "工位（人工）"
    TEAM = "team", "班组"
    POLICY = "policy", "规则（政策）"


class TocConstraintType(models.TextChoices):
    """约束类型四选一（规划 §3 M1；未判类型不得触发改善立项/加班）。"""

    CAPACITY = "capacity", "产能约束"
    FEEDING = "feeding", "投料约束"
    POLICY = "policy", "政策约束"
    MARKET = "market", "市场约束"


class TocConstraintStatus(models.TextChoices):
    """档案生命周期：草稿（未确认） → 生效 → 已关闭（必须写明关闭原因）。"""

    DRAFT = "draft", "草稿"
    ACTIVE = "active", "生效"
    CLOSED = "closed", "已关闭"


class TocConstraint(models.Model):
    """TOC 约束档案：一条有起止、有依据、有参数的「约束」记录。

    为什么挂在 `mes` 而不是新建 app（先摸过现有边界）：
      · 同批 TOC 参数 `TocPbParameter`、放行时刻 `DispatchList.released_at`、
        绳 A1 计算 `mes/toc_rope.py` 都在 `mes`；
      · 约束对象（机台/工位/班组/规则）是执行层概念，改善单（M5）与约束转移（M6）
        后面也挂 `mes`，放一起不新增跨 app 依赖。
    表里**没有种子数据**：空库 = 还没人确认过约束（如实空态，不编一条默认约束）。
    """

    workshop = models.CharField(
        "车间", max_length=32, choices=Workshop.choices, db_index=True,
        help_text="约束所属车间；必填（车间隔离与 toc-buffer 同一套可见性）")
    object_type = models.CharField(
        "约束对象类型", max_length=16, choices=TocObjectType.choices)
    object_ref = models.CharField(
        "约束对象", max_length=128,
        help_text="机台编号 / 工位名 / 班组名 / 规则名（与现场口径一致的原文）")
    constraint_type = models.CharField(
        "约束类型", max_length=16, choices=TocConstraintType.choices,
        db_index=True,
        help_text="必填四选一：产能 / 投料 / 政策 / 市场")
    status = models.CharField(
        "状态", max_length=16, choices=TocConstraintStatus.choices,
        default=TocConstraintStatus.DRAFT, db_index=True,
        help_text="默认草稿；生效需人工确认；关闭必须写关闭原因")
    is_primary = models.BooleanField(
        "主约束", default=False,
        help_text="同一时点全厂只允许一条生效的主约束（DB 唯一索引保证）")
    rationale = models.TextField(
        "判定依据",
        help_text="负荷读数或队列读数（写明来源与数值）；不得把大屏「排队最长」自动当约束")
    review_on = models.DateField(
        "复核日", help_text="到期未复核应显示「约束档案已过期」")
    buffer_hours = models.DecimalField(
        "缓冲标准工时（小时）", max_digits=8, decimal_places=2,
        default=TOC_BUFFER_DEFAULT_HOURS,
        help_text="初值 1.5 个班次（12h），下限 1 个班次（8h）；运行 4 周后按实测校准")
    remark = models.TextField("备注", blank=True)
    created_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="创建人")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    confirmed_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="确认人",
        help_text="人工确认其生效的人（禁止自动生效）")
    confirmed_at = models.DateTimeField(
        "确认时间", null=True, blank=True)
    activated_on = models.DateField(
        "生效日", null=True, blank=True,
        help_text="确认生效当日（起）；关闭后保留")
    closed_at = models.DateTimeField("关闭时间", null=True, blank=True)
    closed_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="关闭人")
    close_reason = models.TextField(
        "关闭原因", blank=True,
        help_text="status=closed 时必填：被打破 / 转移 / 重判 / 数据修正等")

    class Meta:
        verbose_name = "TOC 约束档案"
        verbose_name_plural = verbose_name
        ordering = ["-id"]
        constraints = [
            # ---- 必填枚举 / 非空（DB 层，不只靠表单）----
            models.CheckConstraint(
                condition=models.Q(object_type__in=[c.value for c in TocObjectType]),
                name="mes_tocconstraint_object_type_valid"),
            models.CheckConstraint(
                condition=models.Q(constraint_type__in=[c.value for c in TocConstraintType]),
                name="mes_tocconstraint_type_valid"),
            models.CheckConstraint(
                condition=models.Q(status__in=[c.value for c in TocConstraintStatus]),
                name="mes_tocconstraint_status_valid"),
            models.CheckConstraint(
                condition=~models.Q(workshop=""),
                name="mes_tocconstraint_workshop_required"),
            models.CheckConstraint(
                condition=~models.Q(object_ref=""),
                name="mes_tocconstraint_object_ref_required"),
            models.CheckConstraint(
                condition=~models.Q(rationale=""),
                name="mes_tocconstraint_rationale_required"),
            # ---- 缓冲下限：1 个班次 ----
            models.CheckConstraint(
                condition=models.Q(buffer_hours__gte=TOC_BUFFER_MIN_HOURS),
                name="mes_tocconstraint_buffer_min_one_shift"),
            # ---- 禁止自动生效：active 必须有人确认过 ----
            models.CheckConstraint(
                condition=(~models.Q(status=TocConstraintStatus.ACTIVE)
                           | models.Q(confirmed_at__isnull=False)),
                name="mes_tocconstraint_active_requires_confirmation"),
            # ---- 主约束只能是生效档案（草稿/关闭不得挂主）----
            models.CheckConstraint(
                condition=(~models.Q(is_primary=True)
                           | models.Q(status=TocConstraintStatus.ACTIVE)),
                name="mes_tocconstraint_primary_only_active"),
            # ---- 至多一条主约束（DB 部分唯一索引；切换见 primary 事务）----
            models.UniqueConstraint(
                fields=["is_primary"], condition=models.Q(is_primary=True),
                name="mes_tocconstraint_one_primary"),
            # ---- 关闭必须写原因（M6：没有原因的关闭不允许）----
            models.CheckConstraint(
                condition=(~models.Q(status=TocConstraintStatus.CLOSED)
                           | ~models.Q(close_reason="")),
                name="mes_tocconstraint_closed_requires_reason"),
        ]

    def __str__(self):
        mark = "·主" if self.is_primary else ""
        return (f"{self.workshop} {self.object_type}:{self.object_ref}"
                f"（{self.constraint_type}，{self.status}{mark}）")


# ============================================================
# TOC M3 · 绳 A1 提前放行记录（放行提示留痕）
# ============================================================
# 规划：docs/toc_product_roadmap.md §3 M3「绳 A1 · 交期锚」/ §9.5 / §9.6。
# 首版只提示不硬拦：`DispatchList.assign()` 照常放行，早于「承诺交期 − PB」
# 且提前量 > PB 的 20% 时，响应 `rope_a1.warning` 带提示文案。
# 但响应只存在于那一次 HTTP 请求里 —— 主管看不到「谁在什么时候提前放行过」。
# 本表把那次提示落成可查的审计记录（只记 warning 非空的情况；≤20% 不记）。


class TocRopeWarningEvent(models.TextChoices):
    """绳 A1 提前放行记录的触发事件类型（当前只有「确认派工」）。"""

    ASSIGN = "assign", "确认派工"


class TocRopeWarning(models.Model):
    """绳 A1 提前放行记录：一次「提前量 > PB 的 20%」的确认派工留痕。

    为什么是独立小表而不是 `DispatchList` 上几个字段：
      · 同一张派工单可以「撤回 → 重新确认派工」多次，每一次都是一次独立的
        放行决定（`released_at` 会被刷新）—— 字段只能留最后一次，历史会被覆盖；
      · 本表按事件一行，才能回答「谁在什么时候提前放行过、当时提前了多少」。
    为什么 `dispatch` 用 **PROTECT** 而不是 SET_NULL：
      · 这是「谁提前放行过」的审计凭证，与 `DispatchList.work_order` /
        `ProductionReceiptClaim.dispatch` 的 PROTECT 同口径；
      · SET_NULL 会让记录失去归属单号（车间范围也无从沿 dispatch 过滤），
        等于删一张派工单就把提前放行痕迹静默抹掉 —— 正是 §9.7 要防的静默失真。
    写入口只有一处：`mes/views.py::DispatchListViewSet._transition` 的 assign
    成功保存后，且仅当 `rope_a1.status == "early_release"` 且 `warning` 非空。
    不拦派工、不重算：`warning_text` / 数值都存「当时的原文与当时的值」。
    """

    dispatch = models.ForeignKey(
        DispatchList, on_delete=models.PROTECT,
        related_name="rope_warnings", verbose_name="派工单")
    event_type = models.CharField(
        "事件类型", max_length=16, choices=TocRopeWarningEvent.choices,
        default=TocRopeWarningEvent.ASSIGN)
    released_at = models.DateTimeField(
        "放行时刻", help_text="该次确认派工写入的 released_at")
    earliest_release_at = models.DateTimeField(
        "最早可放行时刻", help_text="承诺交期 − PB（当时的阈值）")
    pb_hours = models.DecimalField(
        "PB（小时）", max_digits=10, decimal_places=2,
        help_text="当时生效的 PB 参数（路线优先 → 全局默认）")
    early_hours = models.DecimalField(
        "提前量（小时）", max_digits=10, decimal_places=2,
        help_text="放行时刻比最早可放行时刻早了多少小时")
    early_ratio_of_pb = models.DecimalField(
        "提前量占 PB 比例", max_digits=8, decimal_places=4,
        help_text="early_hours ÷ pb_hours；记录时严格大于 0.2")
    warning_text = models.TextField(
        "当时提示文案", help_text="assign 响应 rope_a1.warning 当时的原文（给人看的话）")
    created_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="操作人",
        help_text="执行该次确认派工（触发提前放行）的登录用户")
    created_at = models.DateTimeField(
        "记录时间", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "TOC 绳 A1 提前放行记录"
        verbose_name_plural = verbose_name
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["dispatch", "-created_at"],
                         name="mes_tocropewarn_dispatch_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(event_type__in=[
                    c.value for c in TocRopeWarningEvent]),
                name="mes_tocropewarning_event_type_valid"),
        ]

    def __str__(self):
        return (f"{self.dispatch.dispatch_no} "
                f"提前 {self.early_hours}h（PB {self.pb_hours}h）")


# ============================================================
# TOC M5 · 改善闭环（POOGI / 约束改善单）
# ============================================================
# 规划：docs/toc_product_roadmap.md §3 M5「改善闭环（POOGI / 约束改善单）」。
# 轻记录：问题（哪条约束 + 什么现象）→ 假设（根因）→ 两难（冲突）→ 动作 →
# 验收指标 → 复查日 → 结论。**必须挂到某条约束档案上**（FK constraint 必填、
# PROTECT），挂不上的改善不属于 TOC 改善（规划 §3 M5 硬口径）。
# Thinking Processes（CRT/EC/FRT/PRT）不建独立工作台，压缩成两个字段：
#   hypothesis（根因/假设） + dilemma（两难，选填）。
# **验收口径（首期规则 44）**：验收看「约束是否变化」（约束负荷率、约束前在制、
# 约束等待中位数、超期占比四项中 ≥3 项改善），**不看效率提升 X%**。
# 因此本表不设「效率提升百分比」字段，acceptance_metric 是文本、必须写可验证的
# 约束变化读数（例如「约束工序排队天数下降」）；API 层拒绝「效率提升 X%」写法。
# 本表同样没有种子数据：空库 = 还没有人立过改善单（如实空态）。


class TocImprovementStatus(models.TextChoices):
    """改善单生命周期：进行中（open）→ 待复查（done）→ 已关闭（closed，结论必填）。"""

    OPEN = "open", "进行中"
    DONE = "done", "待复查"
    CLOSED = "closed", "已关闭"


class TocImprovement(models.Model):
    """TOC 改善单：一条挂在约束档案上的「问题 → 假设 → 动作 → 验收 → 复查」。

    M6 约束转移时，旧档下仍未关闭（status=open）的改善单随新档重挂
    （`constraint` FK 是可变的外键；关闭的改善单留在旧档做历史）。
    `constraint` 用 PROTECT：改善单是约束的改进历史，不能因删档被静默抹掉。
    """

    constraint = models.ForeignKey(
        TocConstraint, on_delete=models.PROTECT, related_name="improvements",
        verbose_name="约束档案",
        help_text="必填：改善单必须挂到某条约束档案上（M6 转移时 open 单随新档重挂）")
    title = models.CharField(
        "问题（标题）", max_length=128,
        help_text="一句话说清问题/改善题目（挂在哪条约束上由 constraint 表达）")
    problem = models.TextField(
        "问题现象", blank=True,
        help_text="可选：现场看到的现象/数据（哪条工序、什么读数）")
    hypothesis = models.TextField(
        "根因 / 假设", help_text="Thinking Processes 压缩字段之一：为什么（根因/假设）")
    dilemma = models.TextField(
        "两难（冲突）", blank=True,
        help_text="Thinking Processes 压缩字段之二（可选）：这个动作会撞上哪条冲突/政策")
    action = models.TextField("动作", help_text="谁在什么时候做什么（可验证的动作）")
    acceptance_metric = models.TextField(
        "验收指标",
        help_text="必须写「约束是否变化」的可验证读数（规则 44）：如「约束工序排队天数下降」"
                  "「约束负荷率从 104% 降到 90% 以下」；不得写成「效率提升 X%」")
    owner = models.CharField("责任人", max_length=64)
    review_on = models.DateField(
        "复查日", help_text="到期未复查（未关闭且过复查日）自动标「逾期未验收」")
    status = models.CharField(
        "状态", max_length=16, choices=TocImprovementStatus.choices,
        default=TocImprovementStatus.OPEN, db_index=True)
    conclusion = models.TextField(
        "结论", blank=True,
        help_text="关闭时必填：有效 / 无效 / 约束已转移等（须回到「约束是否变化」）")
    closed_at = models.DateTimeField("关闭时间", null=True, blank=True)
    closed_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="关闭人")
    created_by = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="创建人")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "TOC 改善单"
        verbose_name_plural = verbose_name
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["constraint", "status"],
                         name="mes_tocimprov_constraint_idx"),
            models.Index(fields=["status", "review_on"],
                         name="mes_tocimprov_review_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=[c.value for c in TocImprovementStatus]),
                name="mes_tocimprovement_status_valid"),
            models.CheckConstraint(
                condition=~models.Q(title=""),
                name="mes_tocimprovement_title_required"),
            models.CheckConstraint(
                condition=~models.Q(hypothesis=""),
                name="mes_tocimprovement_hypothesis_required"),
            models.CheckConstraint(
                condition=~models.Q(action=""),
                name="mes_tocimprovement_action_required"),
            models.CheckConstraint(
                condition=~models.Q(acceptance_metric=""),
                name="mes_tocimprovement_metric_required"),
            models.CheckConstraint(
                condition=~models.Q(owner=""),
                name="mes_tocimprovement_owner_required"),
            # 关闭必须有结论 + 关闭时刻（规则 44：结论要回答约束是否变化）
            models.CheckConstraint(
                condition=(~models.Q(status=TocImprovementStatus.CLOSED)
                           | (~models.Q(conclusion="")
                              & models.Q(closed_at__isnull=False))),
                name="mes_tocimprovement_closed_requires_conclusion"),
        ]

    def __str__(self):
        return f"改善单 #{self.pk}（{self.constraint_id}）{self.title}"
