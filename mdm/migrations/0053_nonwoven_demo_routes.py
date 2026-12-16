"""7 条 demo 工艺路线：塑料薄膜袋 → 无纺布袋真实工艺，并把工序挂上 Operation（2026-12-16 用户拍板"方案 A 根治"）。

## 迁移前（实测 db.sqlite3，7 条路线 / 31 道工序，operation **0/31 全空**）

路线全部是**塑料薄膜袋** demo 工艺（吹膜 / 柔印 / 印刷 / 复合 / 热切 / 冲孔 …），
与 `Operation` 主数据（`0052` 之后已是无纺布袋的 6 道：制布/分切/凹印/淋膜/制袋/质检入库）
完全对不上 —— 31 道工序的 `operation` 一道都挂不上，`toc.flow` 只能降级按 `workshop` 出流程条。

## 迁移后（照 `mes_demo` 的无纺布袋真实路线；用户给定工艺，不可改）

    粒子料 → 制布 → 无纺布卷料
    制布半成品（大布卷）→ 分切 → 提手卷料（提手在**制袋**工序使用）
    外采膜（白膜/镀铝膜）→ 凹印 → 凹印半成品
    凹印膜 + 布卷料 → 淋膜（复合）→ 制袋 → 质检入库

主流程线性：制布 → 凹印 → 淋膜 → 制袋 → 质检入库；分切是制布之后的支线（只在
PR-P-BQ-003 里出现，与 `mes_demo` 一致）。

### 逐条映射（旧 → 新；车间按工序定：制布/分切=fabric、凹印=print、淋膜=coating、制袋/质检入库=bag）

| 路线 | 旧工序（seq） | 新工序（seq） | Operation |
|---|---|---|---|
| PR-P-BQ-003 | 吹膜(1) | 制布(1) | FABRIC |
|  | —（新增） | 分切(2) | SPLIT |
|  | —（新增） | 凹印(3) | PRINT |
|  | 分切制袋(2) | 制袋(4) | BAG |
|  | 质检包装(3) | 质检入库(5) | QC |
| PR-P-BX-002 | 吹膜(1) | 制布(1) | FABRIC |
|  | 柔印(2) | 凹印(2) | PRINT |
|  | 热切背心(3) | 制袋(3) | BAG |
|  | 质检包装(4) | 质检入库(4) | QC |
| PR-P-DD-005 | 吹膜(1) | 制布(1) | FABRIC |
|  | 淋膜(2) | 淋膜(3) | COATING |
|  | 印刷(3) | 凹印(2) | PRINT |
|  | 提手缝合(4) | 制袋(4) | BAG |
|  | 质检包装(5) | 质检入库(5) | QC |
| PR-P-LJ-006 | 吹膜(1) | 制布(1) | FABRIC |
|  | 分切卷筒(2) | 制袋(2) | BAG |
|  | 质检包装(3) | 质检入库(3) | QC |
| PR-P-LT-001 | 吹膜(1) | 制布(1) | FABRIC |
|  | 淋膜(2) | 淋膜(3) | COATING |
|  | 柔印(3) | 凹印(2) | PRINT |
|  | 热切制袋(4) | 制袋(4) | BAG |
|  | 冲孔(5) | （并入制袋，删行） | — |
|  | 质检包装(6) | 质检入库(5) | QC |
| PR-P-RH-004 | 吹膜(1) | 制布(1) | FABRIC |
|  | 复合(2) | 淋膜(3) | COATING |
|  | 印刷(3) | 凹印(2) | PRINT |
|  | 缝合制袋(4) | 制袋(4) | BAG |
|  | 质检包装(5) | 质检入库(5) | QC |
| PR-P-ZF-007 | 吹膜(1) | 制布(1) | FABRIC |
|  | 柔印(2) | 凹印(2) | PRINT |
|  | 淋膜(3) | 淋膜(3) | COATING |
|  | 切袋封口(4) | 制袋(4) | BAG |
|  | 质检包装(5) | 质检入库(5) | QC |

## 三条关键取舍

1. **原地改（保留 ProcessStep 主键）**：工单的 `frozen_terminal_step`、`FrozenRouteStep.step`、
   `DispatchList.step` 全按主键引用工序。除两条**从无引用**的路线（BQ-003 无工单、LT-001 无工单）
   外，其余 5 条路线的每一步都保留原行、只改字段，引用不断；被合并进「制袋」的
   原行（热切背心/提手缝合/切袋封口/…）也不删，改成「制袋」——它仍是被派工/冻结引用的那一行。
   唯一删掉的行是 LT-001 的「冲孔」（无任何引用；并入「制袋」并写进 remark）。

2. **std_hours / std_rate 不编数**：
   · 一对一改名（吹膜→制布、柔印/印刷→凹印、淋膜/复合→淋膜、质检包装→质检入库）：
     **保留原值**（与 `mes_demo` 一致；它们是旧 demo 的标定值，属于"沿用"而非新编）；
   · 被合并的「制袋」7 行：工序范围变了（原来只是一道子工序，现在合并了热切/冲孔/缝合/提手…），
     原值不再可比 → **std_hours=0、std_rate=0**，并在 remark 写「工时/节拍待标定」；
   · 新增的 2 行（BQ-003 的分切、凹印）：同样 **0/0 + 「待标定」**，不照抄 `mes_demo` 里
     无标定留痕的数字（`mes_demo` 的 制袋 BQ=2/500、BX=1/10000 也未抄）。
     0 节拍会被 `toc` 的「缺节拍」分组如实暴露（找工艺补），`calibrate_step_rates` 以此为待标定清单。

3. **可逆 + 幂等**：每条路线先判「当前是否已是目标态」（是→跳过）再判「是否仍是旧态」
   （不是→抛错，不猜不改）；正/反向共用一份映射表，`seq` 两段写（先挪 5000+ 再落最终序号，
   避开 `unique_together(route, seq)`）。反向会把删掉的 LT-001「冲孔」按原主键（若空）重建。

## 不在本迁移范围（已上报）

* `WorkOrder.route_snapshot`（4 张工单）与 `ReportRecord.step_name`（5 条）是**历史快照**，
  仍记着旧 demo 名（吹膜/质检包装），不回写 —— 那是"当时派的工艺"；
* `DispatchList.workshop` / `machine` 保留原值（其中 2 张 demo 派工单本就与工序车间不一致，
  属既有 demo 数据），迁移不替它们改派工；
* `WorkCenter` 主数据名仍是塑料薄膜袋机组（吹膜机组/柔印机组/印刷机组…），未改名（另案）。
"""
from decimal import Decimal

from django.db import connections, migrations

# ── 旧态（迁移前实测）：(seq, name, workshop, work_center_name, hours, rate, qc, src_bwd)
#    src_bwd = 反向时从目标态的哪一行改回来（None = 反向新建；legacy_pk = 尽量恢复原主键）
_OLD = {
    "PR-P-BQ-003": [
        (1, "吹膜", "blown", "吹膜机组", "2.00", "6500.00", False, "制布"),
        (2, "分切制袋", "bag", "分切机组", "1.50", "14000.00", False, "制袋"),
        (3, "质检包装", "bag", "包装台", "0.60", "15000.00", True, "质检入库"),
    ],
    "PR-P-BX-002": [
        (1, "吹膜", "blown", "吹膜机组", "2.00", "6000.00", False, "制布"),
        (2, "柔印", "flexo", "柔印机组", "1.50", "8000.00", False, "凹印"),
        (3, "热切背心", "bag", "热切机组", "1.80", "12000.00", False, "制袋"),
        (4, "质检包装", "bag", "包装台", "0.80", "15000.00", True, "质检入库"),
    ],
    "PR-P-DD-005": [
        (1, "吹膜", "blown", "吹膜机组", "2.50", "5500.00", False, "制布"),
        (2, "淋膜", "coating", "淋膜机组", "2.00", "6000.00", False, "淋膜"),
        (3, "印刷", "print", "印刷机组", "1.50", "7000.00", False, "凹印"),
        (4, "提手缝合", "bag", "提手机", "3.00", "5000.00", False, "制袋"),
        (5, "质检包装", "bag", "包装台", "1.20", "5000.00", True, "质检入库"),
    ],
    "PR-P-LJ-006": [
        (1, "吹膜", "blown", "吹膜机组", "2.00", "6500.00", False, "制布"),
        (2, "分切卷筒", "bag", "分切卷筒机", "1.20", "12000.00", False, "制袋"),
        (3, "质检包装", "bag", "卷筒包装台", "0.50", "15000.00", True, "质检入库"),
    ],
    "PR-P-LT-001": [
        (1, "吹膜", "blown", "吹膜机组", "2.00", "6000.00", False, "制布"),
        (2, "淋膜", "coating", "淋膜机组", "1.50", "7000.00", False, "淋膜"),
        (3, "柔印", "flexo", "柔印机组", "1.50", "8000.00", False, "凹印"),
        (4, "热切制袋", "bag", "热切机组", "2.00", "11000.00", False, "制袋"),
        (5, "冲孔", "bag", "冲孔机组", "0.80", "12000.00", False, None),
        (6, "质检包装", "bag", "包装台", "1.00", "10000.00", True, "质检入库"),
    ],
    "PR-P-RH-004": [
        (1, "吹膜", "blown", "吹膜机组", "2.00", "6000.00", False, "制布"),
        (2, "复合", "composite", "复合机组", "1.20", "6000.00", False, "淋膜"),
        (3, "印刷", "print", "印刷机组", "1.50", "7500.00", False, "凹印"),
        (4, "缝合制袋", "bag", "缝合机组", "2.50", "9000.00", False, "制袋"),
        (5, "质检包装", "bag", "包装台", "1.00", "9500.00", True, "质检入库"),
    ],
    "PR-P-ZF-007": [
        (1, "吹膜", "blown", "吹膜机组", "2.00", "6200.00", False, "制布"),
        (2, "柔印", "flexo", "柔印机组", "1.50", "8000.00", False, "凹印"),
        (3, "淋膜", "coating", "淋膜机组", "1.30", "7000.00", False, "淋膜"),
        (4, "切袋封口", "bag", "切袋机组", "2.00", "12000.00", False, "制袋"),
        (5, "质检包装", "bag", "包装台", "0.80", "15000.00", True, "质检入库"),
    ],
}

# LT-001 的「冲孔」在旧库里的主键（反向重建时尽量恢复；该行旧库无任何引用）
_LEGACY_PK = {("PR-P-LT-001", "冲孔"): 20}

_TBD_BAG = "工时/节拍待标定"

# ── 目标态：(seq, name, workshop, operation_code, hours, rate, qc, remark, src_fwd)
#    src_fwd = 正向时从旧态的哪一行改过来（None = 正向新建）
_AFTER = {
    "PR-P-BQ-003": [
        (1, "制布", "fabric", "FABRIC", "2.00", "6500.00", False, "", "吹膜"),
        (2, "分切", "fabric", "SPLIT", "0.00", "0.00", False,
         "制布半成品经分切得到提手卷料；提手在制袋工序使用；工时/节拍待标定", None),
        (3, "凹印", "print", "PRINT", "0.00", "0.00", False,
         "外采膜（白膜/镀铝膜）凹印；工时/节拍待标定", None),
        (4, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：分切制袋；" + _TBD_BAG, "分切制袋"),
        (5, "质检入库", "bag", "QC", "0.60", "15000.00", True, "", "质检包装"),
    ],
    "PR-P-BX-002": [
        (1, "制布", "fabric", "FABRIC", "2.00", "6000.00", False, "", "吹膜"),
        (2, "凹印", "print", "PRINT", "1.50", "8000.00", False, "", "柔印"),
        (3, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：热切背心；" + _TBD_BAG, "热切背心"),
        (4, "质检入库", "bag", "QC", "0.80", "15000.00", True, "", "质检包装"),
    ],
    "PR-P-DD-005": [
        (1, "制布", "fabric", "FABRIC", "2.50", "5500.00", False, "", "吹膜"),
        (2, "凹印", "print", "PRINT", "1.50", "7000.00", False, "", "印刷"),
        (3, "淋膜", "coating", "COATING", "2.00", "6000.00", False, "", "淋膜"),
        (4, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：提手缝合（提手料见 BOM）；" + _TBD_BAG, "提手缝合"),
        (5, "质检入库", "bag", "QC", "1.20", "5000.00", True, "", "质检包装"),
    ],
    "PR-P-LJ-006": [
        (1, "制布", "fabric", "FABRIC", "2.00", "6500.00", False, "", "吹膜"),
        (2, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：分切卷筒；" + _TBD_BAG, "分切卷筒"),
        (3, "质检入库", "bag", "QC", "0.50", "15000.00", True, "", "质检包装"),
    ],
    "PR-P-LT-001": [
        (1, "制布", "fabric", "FABRIC", "2.00", "6000.00", False, "", "吹膜"),
        (2, "凹印", "print", "PRINT", "1.50", "8000.00", False, "", "柔印"),
        (3, "淋膜", "coating", "COATING", "1.50", "7000.00", False, "", "淋膜"),
        (4, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：热切制袋、冲孔；" + _TBD_BAG, "热切制袋"),
        (5, "质检入库", "bag", "QC", "1.00", "10000.00", True, "", "质检包装"),
    ],
    "PR-P-RH-004": [
        (1, "制布", "fabric", "FABRIC", "2.00", "6000.00", False, "", "吹膜"),
        (2, "凹印", "print", "PRINT", "1.50", "7500.00", False, "", "印刷"),
        (3, "淋膜", "coating", "COATING", "1.20", "6000.00", False, "", "复合"),
        (4, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：缝合制袋；" + _TBD_BAG, "缝合制袋"),
        (5, "质检入库", "bag", "QC", "1.00", "9500.00", True, "", "质检包装"),
    ],
    "PR-P-ZF-007": [
        (1, "制布", "fabric", "FABRIC", "2.00", "6200.00", False, "", "吹膜"),
        (2, "凹印", "print", "PRINT", "1.50", "8000.00", False, "", "柔印"),
        (3, "淋膜", "coating", "COATING", "1.30", "7000.00", False, "", "淋膜"),
        (4, "制袋", "bag", "BAG", "0.00", "0.00", False,
         "并入：切袋封口；" + _TBD_BAG, "切袋封口"),
        (5, "质检入库", "bag", "QC", "0.80", "15000.00", True, "", "质检包装"),
    ],
}

# 状态切换时允许被删除的行（不在目标表里的多余行）——白名单，别的一律抛错
_DROP_ON_FORWARD = {"PR-P-LT-001": ("冲孔",)}
_DROP_ON_BACKWARD = {"PR-P-BQ-003": ("分切", "凹印")}

# 会被别的表按主键引用的地方（删行前显形检查；只用游标，不跨 app import 模型）
_REF_TABLES = (
    ("mes_dispatchlist", "step_id"),
    ("mes_frozenroutestep", "step_id"),
    ("mes_workorder", "frozen_terminal_step_id"),
)


def _spec_tuple(seq, name, workshop, op_code, hours, rate, qc, remark):
    return (seq, name, workshop, op_code, Decimal(hours), Decimal(rate),
            bool(qc), remark or "")


def _old_tuples(code):
    return sorted(
        _spec_tuple(r[0], r[1], r[2], None, r[4], r[5], r[6], "")
        for r in _OLD[code])


def _after_tuples(code):
    return sorted(
        _spec_tuple(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7])
        for r in _AFTER[code])


def _current_tuples(rows, op_codes):
    return sorted(
        _spec_tuple(r.seq, r.name, r.workshop, op_codes.get(r.operation_id),
                    r.std_hours, r.std_rate, r.qc_required, r.remark)
        for r in rows)


def _has_refs(schema_editor, step_pk):
    # 迁移执行时传的是 schema_editor；单测里直接调 forward(apps, None) 时回落默认连接
    conn = (schema_editor.connection if schema_editor is not None
            else connections["default"])
    tables = set(conn.introspection.table_names())
    with conn.cursor() as cur:
        for table, col in _REF_TABLES:
            if table not in tables:
                continue
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} = %s", [step_pk])
            if cur.fetchone()[0]:
                return True
    return False


def _switch(apps, schema_editor, forward):
    ProcessRoute = apps.get_model("mdm", "ProcessRoute")
    ProcessStep = apps.get_model("mdm", "ProcessStep")
    Operation = apps.get_model("mdm", "Operation")
    WorkCenter = apps.get_model("mdm", "WorkCenter")

    op_by_code = {o.code: o for o in Operation.objects.all()}
    op_codes = {o.id: o.code for o in op_by_code.values()}

    for code, rows_spec in _OLD.items():
        route = ProcessRoute.objects.filter(code=code).first()
        if route is None:
            continue        # 幂等：这台库没有这条 demo 路线（例如全新库未 seed）

        rows = list(ProcessStep.objects.filter(route=route).order_by("seq", "pk"))
        if not rows:
            continue

        # ① 状态判定：已是目标态 → 跳过（幂等）；不是旧态也不是目标态 → 抛错（不猜）
        src_tuples = _old_tuples(code) if forward else _after_tuples(code)
        dst_tuples = _after_tuples(code) if forward else _old_tuples(code)
        cur_tuples = _current_tuples(rows, op_codes)
        if cur_tuples == dst_tuples:
            continue
        if cur_tuples != src_tuples:
            raise RuntimeError(
                f"{code} 的工序状态既不是迁移前旧态也不是目标态，拒绝自动改写："
                f"{[(r.seq, r.name, r.workshop) for r in rows]}")

        # ② 准备目标表（正向用 _AFTER 的 src_fwd；反向用 _OLD 的 src_bwd）
        if forward:
            specs = _AFTER[code]
            # (seq, name, workshop, op_code, hours, rate, qc, remark, src_name)
            targets = [(s[0], s[1], s[2], s[3], s[4], s[5], s[6], s[7], s[8])
                       for s in specs]
            drop_allowed = _DROP_ON_FORWARD.get(code, ())
        else:
            specs = _OLD[code]
            # 旧表列：(seq, name, workshop, wc_name, hours, rate, qc, src_bwd)
            targets = [(s[0], s[1], s[2], None, s[4], s[5], s[6], "", s[7])
                       for s in specs]
            drop_allowed = _DROP_ON_BACKWARD.get(code, ())

        by_name = {r.name: r for r in rows}
        dst_names = {t[1] for t in targets}
        src_names = {t[8] for t in targets if t[8]}

        # ③ 多余行：只允许白名单里的被合并行，且必须无引用
        for row in rows:
            if row.name in src_names or row.name in dst_names:
                continue
            if row.name not in drop_allowed:
                raise RuntimeError(
                    f"{code} 出现未预期的旧工序「{row.name}」(seq {row.seq})，拒绝删除")
            if _has_refs(schema_editor, row.pk):
                raise RuntimeError(
                    f"{code} 的工序「{row.name}」(pk={row.pk}) 仍被派工单/冻结工序/"
                    f"工单末道工序引用，不能删除 —— 需人工改挂后再迁移")

        # ④ seq 两段写：现存行先整体挪到 5000+，避开 unique_together(route, seq)
        for idx, row in enumerate(rows):
            ProcessStep.objects.filter(pk=row.pk).update(seq=5000 + idx)

        # ⑤ 逐条落目标（保留原行主键 → 派工/冻结/工单末道引用不断）
        for (seq, name, workshop, op_code, hours, rate, qc, remark, src_name) in targets:
            row = by_name.get(src_name) if src_name is not None else None
            if row is None:
                row = ProcessStep(route=route)
            row.seq = seq
            row.name = name
            row.workshop = workshop
            row.operation = op_by_code[op_code] if op_code else None
            row.std_hours = Decimal(hours)
            row.std_rate = Decimal(rate)
            row.qc_required = bool(qc)
            row.remark = remark
            if not forward and row.pk is None:
                # 反向重建被并入旧工序（如 LT-001 冲孔）：尽量恢复原主键 + 工作中心
                legacy = _LEGACY_PK.get((code, name))
                if legacy and not ProcessStep.objects.filter(pk=legacy).exists():
                    row.pk = legacy
                    row.id = legacy
                wc_name = next(s[3] for s in specs if s[1] == name)
                row.work_center = WorkCenter.objects.filter(name=wc_name).first()
            row.save()

        # ⑥ 最后删多余行（已确认无引用）
        for row in rows:
            if row.name in dst_names or row.name in src_names:
                continue
            ProcessStep.objects.filter(pk=row.pk).delete()


def forward(apps, schema_editor):
    _switch(apps, schema_editor, forward=True)


def backward(apps, schema_editor):
    _switch(apps, schema_editor, forward=False)


class Migration(migrations.Migration):

    dependencies = [
        ("mdm", "0052_operation_handle_to_split"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
