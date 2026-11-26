"""物模型导入/导出格式（2026-10-26，四件事的第 3 条 —— 只出格式，不动表）。

## 为什么先出格式

struct 化要动物模型表（现有 3 个模型、89 个属性，`ThingProperty` 是平铺的）。
直接改表的风险不在 DDL，而在**存量数据没有地方存放"组件层级"**：
改完必然要人工重排，而人工重排需要一份**可读、可审、可回滚**的中间格式。

所以这一版只做两件事：
  1. **导出**：把现在的平铺属性导出成目标格式（组件暂时都落在 `_ungrouped` 下）；
  2. **校验**：把一份 JSON 按目标规则检查一遍，**不写库**。
导入（写库）后来按同一份格式补上了（`import_payload`），
组件边界不再等用户填 —— 见 `seed_thing_model_struct` 命令的内置 `PLAN`。

## 目标格式（与《物模型与外部API对接优化方案》§2.4 对齐）

```json
{
  "modelId": "CNC_MachiningCenter_V1",
  "version": "1.0",
  "category": "machining equipment",
  "properties": [
    {"identifier": "spindle", "type": "struct", "name": "主轴",
     "specs": [
       {"identifier": "speed", "dataType": "float", "unit": "r/min", "level": "L1"},
       {"identifier": "temp",  "dataType": "float", "unit": "degC", "level": "L2"}
     ]},
    {"identifier": "runStatus", "type": "enum", "dataType": "enum",
     "enum": {"0": "STOP", "1": "RUN"}, "level": "L1"}
  ]
}
```

三条规则（校验器就查这三条）：
  · `identifier` 全模型唯一（struct 内部同理）—— 重名会让"取哪个值"取决于遍历顺序；
  · `type=struct` 必须有非空 `specs`，且 struct **不嵌套**（最多一层）——
    两层以上在 3D 绑定里无法表达（绑定路径只到 `component.attr`）；
  · `level` ∈ L1/L2/L3：L1 驱动 3D 动画、L2 上卡片/看板、L3 只进历史库不进模型
    （方案 §2.7 的分级要求）。
"""

import logging

from .models import ThingModel, ThingProperty

logger = logging.getLogger(__name__)

#: 点位分级白名单（L3 不进物模型；导入时出现 L3 会给出提示而不是报错）
LEVELS = {"L1", "L2", "L3"}
#: 叶子属性的合法 dataType（与 ThingProperty.data_type 的枚举一致）
LEAF_TYPES = {"int", "float", "bool", "string", "enum"}


def export_payload(model=None):
    """导出一个/全部物模型 → 目标格式（可 json.dumps）。

    现在表里已经有 `parent`（2026-10-26 struct 化），所以导出的是**真正的树**：
    顶层属性与组件按 sort 排；组件的子属性放在它的 `specs` 里。
    """
    models = [model] if model else list(ThingModel.objects.filter(is_active=True))
    out = []
    for m in models:
        props = list(m.properties.select_related("parent").order_by("sort", "identifier"))

        def leaf(p):
            item = {
                "identifier": p.identifier,
                "name": p.name,
                "dataType": p.data_type,
                "unit": p.unit or "",
                "access": p.access,
                "level": p.level or "",
            }
            if p.data_type == "enum":
                item["type"] = "enum"
                item["enum"] = p.enum_values or {}
            return item

        tree = []
        for p in props:
            if p.parent_id or p.data_type != "struct":
                continue
            children = [leaf(c) for c in props if c.parent_id == p.pk]
            tree.append({"identifier": p.identifier, "type": "struct",
                         "name": p.name, "specs": children})
        # 没有挂组件的属性留在顶层（历史数据就是这样，不硬塞进_ungrouped）
        tree.extend(leaf(p) for p in props
                    if p.parent_id is None and p.data_type != "struct")
        out.append({
            "modelId": m.code,
            "version": m.version or "1.0",
            "category": m.category or "",
            "properties": tree,
        })
    return {"exported_at": None, "models": out}  # exported_at 由调用方填（便于测试稳定）


def import_payload(data, dry_run=False):
    """把一份目标格式的 JSON **写进物模型表**（2026-10-26）。

    ## 三条策略（都是为了能回滚、不丢配置）

    1. **按 identifier upsert**，不删不改名：文件里没有的属性**保留不动**
       （删掉会连带丢失 min/max/address 这些手工配过的东西）；
    2. **两级、两趟**：先建 / 对齐组件（`data_type=struct` 的顶层项），
       再把叶子挂到 `parent` 上 —— 一趟走完的话，子属性可能比组件先生成，
       parent 就挂空了；
    3. 物模型不存在时**新建**（code 作 name 兜底），但**不改**已存在模型的
       category/version（那是人工维护的口径，不该被导入覆盖）。

    :return: (summary, errors)；errors 非空表示中途有失败（事务已回滚）
    """
    from django.db import transaction

    from .models import DataType, ThingModel, ThingProperty

    summary = {"models": 0, "components": 0, "properties": 0, "kept": 0}
    errors = []

    try:
        with transaction.atomic():
            for m in data.get("models", []):
                code = (m.get("modelId") or "").strip()
                if not code:
                    errors.append("有模型缺 modelId，已跳过")
                    continue
                model = ThingModel.objects.filter(code=code).first()
                if model is None:
                    if dry_run:
                        summary["models"] += 1
                        continue
                    model = ThingModel.objects.create(
                        code=code, name=code, category=m.get("category") or "")
                summary["models"] += 1

                props = m.get("properties") or []
                touched = set()

                # ---- 第一趟：组件 ----
                comps = {}
                for item in props:
                    if item.get("type") != "struct":
                        continue
                    ident = (item.get("identifier") or "").strip()
                    if not ident:
                        errors.append(f"{code}: 有组件缺 identifier")
                        continue
                    if not dry_run:
                        comp, _ = ThingProperty.objects.update_or_create(
                            thing_model=model, identifier=ident,
                            defaults={"name": item.get("name") or ident,
                                      "data_type": DataType.STRUCT,
                                      "parent": None})
                        comps[ident] = comp.pk
                    # 计数放在 dry_run 之外：试跑的意义就是"告诉我将要发生什么"，
                    # 报 0 个组件等于什么都没说。
                    summary["components"] += 1
                    touched.add(ident)

                # ---- 第二趟：叶子（顶层 + 组件内）----
                def put_leaf(item, parent_pk):
                    ident = (item.get("identifier") or "").strip()
                    if not ident:
                        errors.append(f"{code}: 有属性缺 identifier")
                        return
                    dt = item.get("dataType") or "float"
                    if dt == DataType.STRUCT:
                        errors.append(f"{code}.{ident}: struct 不能嵌套，已跳过")
                        return
                    defaults = {
                        "name": item.get("name") or ident,
                        "data_type": dt,
                        "unit": (item.get("unit") or "")[:16],
                        "access": item.get("access") or "r",
                        "level": (item.get("level") or "")[:2],
                        "parent_id": parent_pk,
                        "enum_values": item.get("enum") or None,
                    }
                    if not dry_run:
                        ThingProperty.objects.update_or_create(
                            thing_model=model, identifier=ident, defaults=defaults)
                    summary["properties"] += 1
                    touched.add(ident)

                for item in props:
                    if item.get("type") == "struct":
                        for child in item.get("specs") or []:
                            put_leaf(child, comps.get((item.get("identifier") or "").strip()))
                    else:
                        put_leaf(item, None)

                # 文件里没提到的属性：保留（只计数，让人知道还有多少没纳入）
                summary["kept"] += model.properties.exclude(
                    identifier__in=list(touched)).count()
    except Exception as exc:                     # noqa: BLE001 - 事务已回滚
        return summary, [f"导入失败（已回滚）：{exc}"]

    return summary, errors


def validate_payload(data):
    """校验一份导出/待导入的 JSON。返回 (errors, warnings)。

    **只检查、不写库**：格式还没定稿，先让人看见"这份文件哪里不合规"。
    errors 表示"导入会失败"，warnings 表示"能导入但要注意"。
    """
    errors, warnings = [], []
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return ["顶层必须是 {'models': [...]}"], warnings

    for mi, m in enumerate(data["models"]):
        tag = f"models[{mi}]"
        if not m.get("modelId"):
            errors.append(f"{tag} 缺 modelId")
        if not isinstance(m.get("properties"), list):
            errors.append(f"{tag} properties 必须是数组")
            continue

        seen = set()

        def walk(items, path, depth=0):
            for it in items:
                ident = it.get("identifier")
                where = f"{path}.{ident}"
                if not ident:
                    errors.append(f"{where} 缺 identifier")
                    continue
                if ident in seen:
                    errors.append(f"{where} identifier 重名（全模型必须唯一）")
                seen.add(ident)

                typ = it.get("type")
                if typ == "struct":
                    if depth >= 1:
                        errors.append(f"{where} struct 不能嵌套（最多一层）")
                    specs = it.get("specs")
                    if not isinstance(specs, list) or not specs:
                        errors.append(f"{where} struct 的 specs 不能为空")
                        continue
                    walk(specs, where, depth + 1)
                else:
                    dt = it.get("dataType")
                    if dt not in LEAF_TYPES:
                        errors.append(f"{where} dataType 「{dt}」不认识"
                                      f"（允许：{'/'.join(sorted(LEAF_TYPES))}）")
                    lv = it.get("level")
                    if lv and lv not in LEVELS:
                        errors.append(f"{where} level 「{lv}」不认识（允许 L1/L2/L3）")
                    if lv == "L3":
                        warnings.append(f"{where} 是 L3 —— 按方案它**不应进物模型**，"
                                        f"只进历史库")
                    if dt == "enum" and not it.get("enum"):
                        warnings.append(f"{where} 是枚举但没给 enum 映射，"
                                        f"导入后界面上只能显示原始码值")

        walk(m["properties"], tag)
    return errors, warnings
