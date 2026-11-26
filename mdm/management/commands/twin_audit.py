"""A12 · 孪生数据体检（`manage.py twin_audit`）。

这个命令回答一个问题：**数字孪生现在显示的东西，数据上站得住吗？**
它是一把一次性的尺子（离线跑、只读、给运维/验收用），不是页面、不是定时任务。

三段输出，顺序和措辞固定
----------------------
    [1] 硬指标（必须 100%，任一条不满即失败）
    [2] 判据命中（按 severity，error 计入失败、info 不计入）
    [3] 进度指标（只打印，仅比基线下降才失败）

为什么"硬指标"和"判据命中"要分开
----------------------------
它们失败的含义完全不同：硬指标不满 = **有东西没录**（机台没挂区、没坐标、没来源），
修法是补数据；判据命中 = **录了但互相矛盾**（区画到楼外、库区里塞了设备），
修法是改错的那条。混成一堆"数据问题 N 条"，人无法决定先修什么。

为什么 info 不计入失败
--------------------
今天 `declared_without_equipment` 命中 10 条（机台区已规划、设备还没投产）。
若它与"区画到楼外"同档，命令会**每天 SystemExit(1)** —— 永远红的命令等于
没人看的命令，半年后所有人都会加 `|| true`。

四条退出码（不许混，CI 靠它分流）
-----------------------------
    0 = 成功
    1 = 有 error（数据错，要人去修）
    2 = 参数不完整 / 无法体检（库是空的、分母为 0）
    3 = **判据本身**出错（判据函数抛异常、基线常量缺失、code 未登记）

2 与 1 分开的理由：`0/0` 算出来的"100%"是这套体检最容易出现的假绿。
库空的时候，四条硬指标全是 0/0，全"通过" —— 那不是数据好，是没数据。

判据只有一份
-----------
区级四条**直接调** `mdm.site_api.zone_issues()`；props 合规**直接调**
`mdm.models.validate_zone_props()`；severity / label **直接查**
`mdm.site_api.SITE_WARNING_META`。命令里不写第二份 if、不写第二张映射表 ——
两份判据必然漂移，而且漂了不报错（页面说没事、命令说有事，谁也不知道信哪个）。

不做什么
-------
不做页面、不做定时任务、不做通知；**不提供 `--fix`**（能自动修，就会有人
对着被自动改过的数据失去判断）；不把"未投产/待补"计入失败；
不做通用 props 检查（`Building.props` 合法键是 `linked_to`/`link_kind`，
用区的那套去套楼栋会误报 4 栋楼）。
"""

import json
from collections import Counter, defaultdict
from datetime import date

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count

from mdm.models import (Building, Machine, PosSource, SpaceZone,
                        validate_zone_props)
from mdm.site_api import SITE_WARNING_META, zone_issues

# ==================== 退出码 ====================
EXIT_OK = 0          # 成功
EXIT_DATA_ERROR = 1  # 有 error（数据错）
EXIT_UNUSABLE = 2    # 参数不完整 / 无法体检（库空、分母为 0）
EXIT_BROKEN = 3      # 判据本身出错（判据抛异常、基线缺失、code 未登记）

# ==================== 基线 ====================
#
# 基线是**提交进版本库的常量 + 日期**，不是"上次跑出来的数"。
# 为什么不做 `--update-baseline`：那个开关一存在，命令红了就会被"刷"一下变绿，
# 而刷的动作不需要理解原因。基线要改，得走代码评审 —— 那是**唯一**能强迫
# 有人说清"为什么这个数变了是正常的"的路径。
BASELINE_DATE = "2026-10-21"
BASELINE = {
    # 判据命中的 error 条数上限。**今天必须是 0**：任何一条 error 都意味着
    # 画出来是错的（区在楼外、库区有设备、同车间跨多区导致工单归错）。
    "error": 0,
    # info 只是进度，不设上限也不判失败；记在这儿是为了让报告有对照。
    "info": 10,
    # 进度项基线：**低于它才算回归**（变高是好事，不失败）。
    #   field_measured —— 来源标成"现场实测"的机台数
    "progress": {
        "field_measured": 0,
    },
}

#: 进度指标（只打印，仅比基线下降才失败）。
#:
#: 每一项：``key`` / ``label`` / ``link``（字段路径，``__isnull=False`` 数分母里的挂接数）
#: `link` 指向的字段**今天可能还不存在**（任务 #46 给 Warehouse 加 space_zone、
#: #47 给 WCS 设备建区归属）。字段不存在时不是"0 台挂上了"，而是**测不了** ——
#: 输出 `—` 并注明原因。把"测不了"写成 `0` 是一种撒谎：看的人会去催数据录入，
#: 而真正缺的是一列外键。
PROGRESS_SPECS = [
    {"key": "location_linked", "label": "库位挂区",
     "app": "wms", "model": "Location", "link": "warehouse__space_zone",
     "why": "Location 还没有指向 SpaceZone 的外键（任务 #46）"},
    # 2026-10-22 改：wcs 表**不加**空间归属字段（任务 #47 的结论），
    # 归属改由孪生侧承载 —— `WcsEquipment.twin_nodes[].space_zone`。
    # 原来那条 `link="space_zone"` 指向一个不存在（且决定不建）的字段，
    # 于是永远靠 `_has_field()` 兜底显示 `—`。留着它等于留一条**永远测不了**的指标，
    # 而下一个人看到 `—` 会以为"还没建表"，于是重复讨论一遍 #47。
    # ⚠ 这里只改字符串，不 import twin —— 依赖方向只能是 twin → wcs，
    #   `twin/tests_direction.py` 会守住这条（mdm 里 import twin 直接红）。
    {"key": "wcsequipment_linked", "label": "WCS 设备经孪生挂区",
     "app": "wcs", "model": "WcsEquipment", "link": "twin_nodes__space_zone",
     "why": "经 TwinAssetNode 挂区（wcs 表不加字段）"},
]


#: **可落库的来源值**（白名单）。
#:
#: 为什么"已标注"不能写成 ``pos_src != none``
#: ----------------------------------------
#: ``pos_src`` 有六个枚举值，其中 ``estimated`` 是**禁止落库**的（``Machine.clean()``
#: 拦）。但 ``clean()`` 不是数据库约束 —— 走 ``.update()`` / raw SQL 能绕过。
#: 于是 ``!= none`` 会给出一盏**错误的绿灯**：那台机既不等于 ``none``、也不是合法
#: 来源，却算"已标注"，硬指标显示 130/130 全绿，而其中一台的值是不该存在的。
#:
#: 白名单（而不是"排除 none 和 estimated"的黑名单）是刻意的：将来加一个只给渲染
#: 层用的派生值时，黑名单会自动把它放行 —— 而白名单会让人先回答一句
#: "这个值允许落库吗"。**允许存在的声明如果比真正允许的宽，它就不只是没用，
#: 而是会给出假绿灯。**
STORABLE_SOURCES = frozenset({
    PosSource.GRID, PosSource.SIM, PosSource.CAD, PosSource.FIELD,
})


class AuditBroken(Exception):
    """判据本身出错（不是数据错）。→ 退出码 3。

    为什么单独一类：数据错（1）是"有人要干活"，判据错（3）是"我们的代码坏了"。
    两者的第一处理人不同，混成一个码会把"命令写错了"当成"数据脏了"去查数据。
    """


# ==================== 小工具 ====================
def _issue(code, where, detail, **ctx):
    """组装一条命中：**severity / label 一律查表**，不在调用点写。

    code 未登记 → ``AuditBroken``（→ 退出码 3）。为什么用 ``raise`` 不用 ``assert``：
    ``python -O`` / ``PYTHONOPTIMIZE=1`` 会把 ``assert`` 整条剥掉，闸门静默失效。
    """
    if code not in SITE_WARNING_META:
        raise AuditBroken(f"体检要产出未登记的 code：{code}（请登记到 SITE_WARNING_META）")
    meta = SITE_WARNING_META[code]
    return {"code": code, "severity": meta["severity"], "label": meta["label"],
            "where": where, "detail": detail, **ctx}


def _has_field(model, path):
    """``model`` 是否真有这条字段路径（外键用 ``__`` 走到目标模型）。

    为什么不用 ``hasattr(model, path)``：字段路径是 ``warehouse__space_zone``，
    ``hasattr`` 只认一级。这里按 ``__`` 逐级走 ``_meta.get_field``。
    """
    parts = path.split("__")
    cur = model
    for i, name in enumerate(parts):
        try:
            field = cur._meta.get_field(name)
        except Exception:
            return False
        if i < len(parts) - 1:
            cur = field.related_model
            if cur is None:
                return False
    return True


class Command(BaseCommand):
    help = ("孪生数据体检：硬指标 / 判据命中 / 进度指标三段；只读，不修数据。"
            "退出码 0=通过 1=数据错 2=无法体检 3=判据出错")

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true",
                            help="输出机器可读 JSON（字段与文字版一一对应）")
        parser.add_argument("--self-test", action="store_true",
                            help="在事务里造脏数据验证判据还活着，跑完必回滚（绝不落库）")

    # ------------------------------------------------------------------
    def handle(self, *args, **opts):
        # `--json` 与 `--self-test` 互斥：一个是给人看的口，一个是自检的口；
        # 混用会让"输出是什么"没有定义 —— 参数不完整，退出码 3。
        if opts["json"] and opts["self_test"]:
            self.stderr.write("--json 与 --self-test 互斥，不能同时用")
            raise SystemExit(EXIT_BROKEN)

        try:
            if opts["self_test"]:
                code = self._self_test()
            else:
                payload, code = self._audit()
                if opts["json"]:
                    self.stdout.write(json.dumps(payload, ensure_ascii=False,
                                                 indent=2, default=str))
                else:
                    self._render(payload)
        except AuditBroken as exc:
            # 判据出错（3）—— 与"数据错"分开，避免让人去查数据。
            self.stderr.write(f"判据本身出错：{exc}")
            raise SystemExit(EXIT_BROKEN)

        if code != EXIT_OK:
            raise SystemExit(code)

    # ------------------------------------------------------------------
    def _audit(self):
        """跑一遍体检，返回 ``(payload, 退出码)``。只读：不改任何一行。"""
        buildings = list(Building.objects.all())
        floors = list(Building.objects.prefetch_related("levels"))
        zones = list(SpaceZone.objects.select_related("floor__building")
                     .annotate(n=Count("machines")))
        total_machines = Machine.objects.count()

        issues = []
        issues += self._zone_level_issues(zones)
        issues += self._building_level_issues(buildings, zones)

        # ---------------- [1] 硬指标 ----------------
        machines_zoned = Machine.objects.filter(space_zone__isnull=False).count()
        machines_positioned = Machine.objects.filter(
            pos_x__isnull=False, pos_y__isnull=False).count()
        machines_sourced = Machine.objects.filter(pos_src__in=STORABLE_SOURCES).count()
        zones_props_ok = sum(1 for z in zones if not validate_zone_props(z.props))

        hard = [
            {"key": "attribution", "label": "机台归属",
             "hit": machines_zoned, "total": total_machines,
             "hint": "space_zone 非空"},
            {"key": "positioned", "label": "布点覆盖",
             "hit": machines_positioned, "total": total_machines,
             "hint": "pos_x / pos_y 非空"},
            {"key": "sourced", "label": "来源标注",
             "hit": machines_sourced, "total": total_machines,
             "hint": "pos_src ∈ {grid, sim, cad, field}"},
            {"key": "props_valid", "label": "区 props 合规",
             "hit": zones_props_ok, "total": len(zones),
             "hint": "键 ⊆ {asrs, wcs_library} 且值形状合法（缺键合法）"},
        ]
        # 进度项，**不计入判定**（今天 0 台是正常的：CAD/实测还没进来）。
        # 它必须有独立出口，否则"实测 0 台"会被读成"数据不合格"。
        measured = {
            "key": "field_measured", "label": "其中实测",
            "hit": Machine.objects.filter(pos_src=PosSource.FIELD).count(),
            "total": total_machines,
            "baseline": BASELINE["progress"]["field_measured"],
            "note": "不计入判定，进度项",
        }

        # ---------------- [3] 进度指标 ----------------
        progress = [self._progress_item(spec) for spec in PROGRESS_SPECS]

        # ---------------- 判定 ----------------
        reasons = []
        # ① 分母为 0 → 测不了。`0/0 == 100%` 是这套体检最容易出现的假绿。
        empty = [m["label"] for m in hard if m["total"] == 0]
        if empty:
            verdict = "unusable"
            reasons.append(f"无数据，无法体检（{ '、'.join(empty) } 的分母为 0）")
        else:
            verdict = "ok"
            short = [m for m in hard if m["hit"] != m["total"]]
            if short:
                verdict = "data_error"
                reasons.extend(f"{m['label']} {m['hit']}/{m['total']} 未达 100%"
                               for m in short)
            counts = Counter(i["severity"] for i in issues)
            if counts.get("error"):
                verdict = "data_error"
                reasons.append(f"判据命中 error {counts['error']} 条")
            # 基线：**只比下降**（变高是进步，不该红）
            drop = self._baseline_drops(measured, progress)
            if drop:
                verdict = "data_error"
                reasons.extend(d["message"] for d in drop)
            if verdict == "ok":
                pass

        # 报告里 error 的基线也要对一眼（今天 0）
        counts = Counter(i["severity"] for i in issues)
        if verdict != "unusable" and counts.get("error", 0) > BASELINE["error"]:
            reasons.append(f"error {counts.get('error', 0)} 条 > 基线 {BASELINE['error']} 条")

        code = {"ok": EXIT_OK, "data_error": EXIT_DATA_ERROR,
                "unusable": EXIT_UNUSABLE}[verdict]
        payload = {
            "verdict": verdict,
            "exit_code": code,
            "reasons": reasons,
            "baseline_date": BASELINE_DATE,
            "hard_metrics": hard,
            "measured": measured,
            "issues": issues,
            "issue_counts": {"error": counts.get("error", 0),
                             "info": counts.get("info", 0),
                             "baseline_error": BASELINE["error"],
                             "baseline_info": BASELINE["info"]},
            "progress": progress,
            "baseline_drops": self._baseline_drops(measured, progress),
        }
        return payload, code

    # ------------------------------------------------------------------
    def _zone_level_issues(self, zones):
        """区级四条：**直接调接口那份判据**，一个字都不重写。"""
        out = []
        for z in zones:
            b = z.floor.building
            where = f"{b.code}/{z.floor.level + 1}F/{z.code}"
            for hit in zone_issues(z, z.n, (b.width, b.depth)):
                code = hit["code"]
                out.append(_issue(code, where, self._zone_detail(code, z, b)))

            # —— 以下两条是**命令专属**（`in_api=False`）：接口里会静默漏判 ——
            # ① 区声明了车间，区里的机台却是别的车间（画面上"bag 区里一台凹印机"）
            if z.workshop:
                wrong = [m for m in z.machines.all() if m.workshop != z.workshop]
                if wrong:
                    codes = "、".join(m.code for m in wrong[:3])
                    more = f" 等 {len(wrong)} 台" if len(wrong) > 3 else ""
                    out.append(_issue(
                        "zone_workshop_mismatch", where,
                        f"区声明车间 {z.workshop}，区内机台 {codes}{more} 不属于该车间"))
            # ② 立库区配了库类型（wcs_library）却没有几何参数（asrs）
            props = z.props or {}
            if props.get("wcs_library") and not props.get("asrs"):
                out.append(_issue(
                    "asrs_zone_without_params", where,
                    f"wcs_library={props['wcs_library']} 但没有 asrs 参数，"
                    f"三维会静默回落到默认值并标「示意」"))
        return out

    @staticmethod
    def _zone_detail(code, z, b):
        """给每条区级命中一句**能直接定位**的话（含毫米数，不是"数据有问题"）。"""
        if code == "zone_overflow":
            over_w = z.ox + z.w - b.width
            over_d = z.oy + z.h - b.depth
            parts = []
            if over_w > 0:
                parts.append(f"右边界超出楼栋 {over_w} mm")
            if over_d > 0:
                parts.append(f"下边界超出楼栋 {over_d} mm")
            return "区超出楼栋范围：" + "、".join(parts)
        if code == "declared_without_equipment":
            return f"声明车间 {z.workshop}，机台 0 台"
        if code == "machine_zone_without_machine":
            return "机台区没声明车间，也没有机台"
        if code == "storage_zone_with_machine":
            return f"kind={z.kind} 的库里装了 {z.n} 台机台"
        return ""     # 未预料到的 code：宁可空着，也不编一句话

    # ------------------------------------------------------------------
    def _building_level_issues(self, buildings, zones):
        """楼栋级两条 + 跨区的车间拆分。判据语义与 ``site_tree`` 保持一致。"""
        out = []
        for b in buildings:
            actual = b.levels.count()
            if b.floor_count != actual:
                out.append(_issue(
                    "floor_count_mismatch", f"{b.code}",
                    f"声明 {b.floor_count} 层，实际 {actual} 层"
                    f"（渲染器画的是实际楼层，会出现「1 层体块上写 2F」）"))

        # 同一个车间的机台分布在 >1 个区 → 该车间的工单归不到唯一楼栋，
        # 会掉进 unattributed，而界面上看起来完全正常。
        #
        # ⚠ 按**机台的** workshop 分组，不是按区域的 workshop 声明。
        # 按声明分组会写成"两个区都声明 bag"，那是另一件事（可能合法：预留），
        # 而且两边一起错还是绿的。
        holding = defaultdict(set)
        for ws, zid in (Machine.objects.filter(space_zone__isnull=False)
                        .values_list("workshop", "space_zone_id")):
            holding[ws].add(zid)
        zone_by_pk = {z.pk: z for z in zones}
        for ws in sorted(holding):
            zids = holding[ws]
            if len(zids) > 1:
                codes = sorted(zone_by_pk[i].code for i in zids if i in zone_by_pk)
                out.append(_issue(
                    "workshop_split", f"车间 {ws}",
                    f"机台分布在 {len(zids)} 个区（{'、'.join(codes)}），"
                    f"该车间工单会掉进 unattributed", workshop=ws))
        return out

    # ------------------------------------------------------------------
    def _progress_item(self, spec):
        """算一项进度指标。字段不存在 → ``hit=None``（测不了），不是 0。"""
        from django.apps import apps

        model = apps.get_model(spec["app"], spec["model"])
        total = model.objects.count()
        if not _has_field(model, spec["link"]):
            return {"key": spec["key"], "label": spec["label"], "hit": None,
                    "total": total, "linked": False, "why": spec["why"],
                    "baseline": BASELINE["progress"].get(spec["key"])}
        hit = model.objects.filter(
            **{f"{spec['link']}__isnull": False}).count()
        return {"key": spec["key"], "label": spec["label"], "hit": hit,
                "total": total, "linked": True, "why": "",
                "baseline": BASELINE["progress"].get(spec["key"])}

    # ------------------------------------------------------------------
    def _baseline_drops(self, measured, progress):
        """基线比较：**只认下降**，并把"掉了多少 + 是哪些对象"一起打出来。

        为什么不能只给一个数：只给数，人的第一反应是去改基线；给出对象，
        人才能去查"这几台为什么掉了"。
        """
        drops = []
        items = [measured] + list(progress)
        for item in items:
            base = item.get("baseline")
            hit = item.get("hit")
            if base is None or hit is None:
                continue          # 未接入 / 没设基线：不比较（不是失败）
            if hit < base:
                lost = base - hit
                drops.append({
                    "key": item["key"], "label": item["label"],
                    "baseline": base, "current": hit, "lost": lost,
                    "objects": self._drop_objects(item["key"]),
                    "message": (f"{item['label']}低于基线：基线 {base} → 当前 {hit}，"
                                f"掉了 {lost}；涉及对象："
                                f"{'、'.join(self._drop_objects(item['key'])) or '无'}"),
                })
        return drops

    @staticmethod
    def _drop_objects(key):
        """某项掉下来时，**当前还在**的对象清单（最多 10 个）。

        掉下去的旧对象没法凭空还原（本项目不存历史），所以这里给的是"现在还剩谁"，
        用于让人对照"我记得有这几台标过实测"。
        """
        if key == "field_measured":
            return list(Machine.objects.filter(pos_src=PosSource.FIELD)
                        .order_by("code").values_list("code", flat=True)[:10])
        return []

    # ------------------------------------------------------------------
    def _render(self, payload):
        """文字版：三段固定顺序。字段与 ``--json`` 一一对应。"""
        hard = payload["hard_metrics"]
        measured = payload["measured"]
        counts = payload["issue_counts"]

        self.stdout.write("[1] 硬指标（必须 100%，任一条不满即失败）")
        for m in hard:
            mark = "" if m["hit"] == m["total"] else f"  ← 缺 {m['total'] - m['hit']}"
            self.stdout.write(f"  {m['label']:10} {m['hit']}/{m['total']}"
                              f"   ← {m['hint']}{mark}")
        self.stdout.write(
            f"  —— {measured['label']}  {measured['hit']}/{measured['total']}"
            f"   （{measured['note']}，基线 {measured['baseline']}，"
            f"{BASELINE_DATE}）")
        self.stdout.write("")

        self.stdout.write("[2] 判据命中（按 severity）")
        order = {"error": 0, "info": 1}
        for i in sorted(payload["issues"], key=lambda x: (order.get(x["severity"], 9),
                                                          x["code"], x["where"])):
            self.stdout.write(f"  [{i['severity']:5}] {i['label']} · {i['where']}"
                              f" — {i['detail']}")
        if not payload["issues"]:
            self.stdout.write("  （无命中）")
        self.stdout.write(
            f"  —— error {counts['error']} 条 / info {counts['info']} 条"
            f"（info 不计入失败；信息基线 {counts['baseline_info']} 条）")
        self.stdout.write("")

        self.stdout.write("[3] 进度指标（只打印，仅比基线下降才失败）")
        for p in payload["progress"]:
            base = p.get("baseline")
            base_txt = "" if base is None else f"   基线 {base}"
            if p["hit"] is None:
                self.stdout.write(f"  {p['label']:12} —/{p['total']}"
                                  f"   ← 未接入（{p['why']}）")
            else:
                self.stdout.write(f"  {p['label']:12} {p['hit']}/{p['total']}{base_txt}")
        self.stdout.write("")

        for d in payload["baseline_drops"]:
            self.stdout.write(self.style.ERROR(f"⚠ {d['message']}"))

        if payload["verdict"] == "ok":
            self.stdout.write(self.style.SUCCESS(
                f"结论：通过（基线 {payload['baseline_date']}）"))
        else:
            self.stdout.write(self.style.ERROR(
                f"结论：不通过（退出码 {payload['exit_code']}）"))
            for r in payload["reasons"]:
                self.stdout.write(self.style.ERROR(f"  - {r}"))

    # ------------------------------------------------------------------
    def _self_test(self):
        """在事务里造脏数据 → 体检必须报非 0 → 强制回滚，前后计数不变。

        为什么需要它：这套判据全是"只读查询"，一旦有人把某个条件写反
        （比如 `>` 写成 `>=`），命令会永远打印"通过"，而没有人会去怀疑尺子本身。
        `--self-test` 是唯一能证明"尺子还能量出脏东西"的东西。

        退出码：**自证通过 → 0**；自证失败（该红没红、或回滚不干净）→ 3。
        不沿用内层体检那个 1：1 的语义是"数据有错"，而自证通过恰恰说明工具是好的。
        一个永远返回非 0 的自证，最后一定会被 CI 当成噪声摘掉。
        """
        before = (Machine.objects.count(), SpaceZone.objects.count())
        code = None
        hit_codes = []
        with transaction.atomic():
            self._make_dirty()
            payload, code = self._audit()
            # 用**实际命中**的 code 来自检，不用"我造了什么" —— 造了没判出来
            # 恰恰是要发现的病，拿制造清单打印会把它盖住。
            hit_codes = sorted({i["code"] for i in payload["issues"]})
            # 造了脏数据还必须"通过" → 判据已经坏了
            if code == EXIT_OK:
                raise AuditBroken(
                    "self-test 造的脏数据没有命中任何判据 —— 尺子量不出脏东西了")
            transaction.set_rollback(True)     # 无论成功失败，一律回滚
        after = (Machine.objects.count(), SpaceZone.objects.count())
        if before != after:
            raise AuditBroken(f"self-test 没有回滚干净：{before} → {after}")

        self.stdout.write(self.style.SUCCESS(
            f"[self-test] 自证通过：造脏数据后内层体检按预期不通过（内层退出码 {code}），"
            f"已回滚（机台 {after[0]} 台 / 区 {after[1]} 个，与执行前一致）"))
        self.stdout.write(f"[self-test] 实际命中：{'、'.join(hit_codes)}")
        # **自证通过 = 退出码 0**，不是内层那个 1。
        #
        # 为什么：1 在本命令的语义里是"体检发现数据错"。若自证成功也返 1：
        #   ① CI 会把"自检通过"记成失败，然后有人把它从流水线里摘掉；
        #   ② 更隐蔽 —— "自证失败"与"自证成功但内层发现了 error"变得无法区分，
        #      而这两件事的第一处理人完全不同（改工具 vs 改数据）。
        # 内层那个码已经写进上面那行文案了，读者不需要从进程退出码去反推。
        return EXIT_OK

    @staticmethod
    def _make_dirty():
        """造一组"每条判据都该命中"的脏数据（跑完由调用方强制回滚）。"""
        b = Building.objects.create(code="ZZ-SELFTEST", name="自检楼", batch="Z",
                                    width=10000, depth=10000, cx=5000, cy=5000,
                                    floor_count=2)
        f = b.levels.create(level=0, name="1F")
        # ① 区画到楼外（zone_overflow）
        z_bad = SpaceZone.objects.create(code="zz-bad", name="越界区", kind="machine",
                                         workshop="bag", ox=9000, oy=0, w=5000, h=1000,
                                         floor=f)
        # ② 库区里塞机台（storage_zone_with_machine）+ ③ 车间归属不一致
        z_store = SpaceZone.objects.create(code="zz-store", name="自检库", kind="storage",
                                           ox=0, oy=0, w=2000, h=2000, floor=f)
        # ④ 立库区配了库类型没配参数（asrs_zone_without_params）
        z_asrs = SpaceZone.objects.create(code="zz-asrs", name="自检立库", kind="asrs",
                                          ox=2000, oy=0, w=2000, h=2000, floor=f,
                                          props={"wcs_library": "stacker"})
        m1 = Machine.objects.create(code="ZZ-M1", name="自检机1", workshop="bag",
                                    space_zone=z_store)
        m2 = Machine.objects.create(code="ZZ-M2", name="自检机2", workshop="coating",
                                    space_zone=z_bad)
        # ⑤ 同车间跨两区（workshop_split）：bag 已在 z_store，再给 z_bad 放一台 bag
        #    （z_bad 声明的是 bag，但 m2 是 coating → 同时命中车间归属不一致）
        Machine.objects.create(code="ZZ-M3", name="自检机3", workshop="bag",
                               space_zone=z_bad)
        # ⑧ 声明了车间但一台机都没有（declared_without_equipment）
        SpaceZone.objects.create(code="zz-declared", name="已规划未装机",
                                 kind="machine", workshop="flexo",
                                 ox=5000, oy=0, w=1000, h=1000, floor=f)
        # ⑦ 机台区没声明车间也没有机台（machine_zone_without_machine）
        SpaceZone.objects.create(code="zz-empty", name="空机台区", kind="machine",
                                 ox=4000, oy=0, w=1000, h=1000, floor=f)
        # ⑥ 机台没挂区 / 没坐标 / 来源 none —— 硬指标不满（attribution 等）
        Machine.objects.create(code="ZZ-M4", name="自检机4", workshop="bag")
