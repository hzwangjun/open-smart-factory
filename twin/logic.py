"""工艺逻辑层（``document['logic']``）—— 与 ``process`` / ``gis`` 同级、随场景一起发布。

放在哪里、为什么
----------------
本模块只做一件事：**校验并规范化前端存进来的工艺逻辑配置**。
它不采集、不推演、不写点位 —— 那些是运行态的事，由前端逻辑层读 ``warehouse_runtime``
的 ``values`` 完成（见 ``docs/scada_25d_product_design.md`` §4.1 三层分离）。

为什么要单独一个模块，而不是塞进 ``process.py``
------------------------------------------------
``process`` 管的是**工序关系图**（X6 节点 + 边，像素坐标），回答"这道工序排在哪、下一步去哪"；
``logic`` 管的是**运行规则**（阈值 / 联锁 / 报警事件），回答"液位低于多少停泵、报警怎么记"。
两者的合法值没有任何共同约束（一个带坐标系，一个带比较运算符），混在一起改一处会顺手影响另一处。
这与当年把 ``gis`` 与 ``process`` 拆开的理由完全一样：**共用没有单位的东西，不共用有语义的东西。**

⚠ ``logic`` 绝不进 GLB
----------------------
GLB 由 ``twin/scene_editor_geometry.recipe()`` + ``build_glb()`` 生成，
两者只遍历 ``document['nodes']``。逻辑规则是纯数据（阈值数字、条件表达式字符串），
没有任何三维几何含义。这里只保证"存得进去、读得出来、不会污染别处"。

安全边界（本模块最重要的一条）
------------------------------
联锁条件**不是 Python 表达式**，而是一份受限结构：只认白名单字段 + 白名单比较符 + 数字/布尔值。
绝不用 ``eval`` / ``exec`` 解释它 —— 画布草稿是用户可编辑的 JSON，
一旦把里面的字符串当代码执行，等于给任何能编辑画布的人一把服务端代码执行权。
判据：把 ``__import__('os')`` 塞进条件，必须被拒（见 ``twin/tests_logic.py``）。
"""

import copy
import math

from rest_framework.exceptions import ValidationError

# 上限：这些数决定单行 JSON 的体量，也决定前端一次要遍历多少条规则。
# 与 process.py 的 200 节点同量级：真实场景十几条规则就够，200 是宽松余量。
MAX_LEDGER = 200      # 台账条目（每台设备一条，引用现有 Machine/Device ID）
MAX_ALARMS = 100      # 报警阈值定义（每台设备可有多个量，如液位 + pH）
MAX_RULES = 100       # 联锁规则
MAX_EVENTS = 200      # 报警事件环形缓冲（超出丢最旧的，不无限涨）
MAX_TEXT = 128
MAX_ID = 64

# 顶层白名单：默认拒绝，加字段必须同时改这里。
# 与 scene_editor_views.py:39 的顶层 document 白名单是两层，别混。
LOGIC_KEYS = {"version", "ledger", "alarms", "rules", "events", "sim"}
LEDGER_KEYS = {"ref", "tag", "name", "spec", "interlock_note"}
ALARM_KEYS = {"id", "ref", "property", "ll", "l", "h", "hh", "unit", "enabled"}
RULE_KEYS = {"id", "name", "kind", "when", "then", "enabled"}
EVENT_KEYS = {"id", "alarm", "level", "value", "at", "ack_at", "ack_by", "restored_at"}

# 比较符白名单：与 component_behaviors.js:16 已有的 operator 集合一致，
# 多一个都不给 —— 前端解释器和后端校验器必须说同一种语言，否则
# "后端存进去了、前端不认识"就是一条永远不生效的死规则。
OPERATORS = {"gte", "gt", "lte", "lt", "eq"}
# 联锁动作白名单：只驱动画面/仿真层的状态，不碰真实写控制。
# 真实 PLC 写入仍走 openplatform 的独立白名单通道（docs/scene-editor.md:103），
# 这里不做任何扩展 —— 把"演示动作"和"现场动作"混在一个枚举里是最危险的。
ACTIONS = {"stop", "start", "standby", "alarm", "clear"}
# 报警等级：LL/L/H/HH 四级，值越低越紧急的顺序在 ALARM_LEVELS 里固定。
ALARM_LEVELS = {"LL", "L", "H", "HH"}


def _fail(message):
    """统一把错误包成 ``{"logic": [...]}``。

    为什么带键而不是裸字符串：DRF 会把裸串渲染成 ``["..."]``，前端只知道"出错了"；
    带 ``logic`` 键之后响应是 ``{"logic": ["工艺逻辑…"]}``，界面能直接把错误标在
    逻辑配置区，而不是让人去查 3D 画布（与 process.py::_fail 同一个理由）。
    """
    raise ValidationError({"logic": message})


def _is_number(value):
    """严格数字判断：bool 是 int 的子类，但 ``True`` 不该被当成阈值 1。"""
    return type(value) in (int, float) and math.isfinite(value)


def _text(value, label, *, low=1, high=MAX_TEXT, allow_empty=False):
    """校验并返回去空白后的字符串；必须不含控制字符。"""
    if not isinstance(value, str):
        _fail(f"工艺逻辑中{label}须为字符串")
    value = value.strip()
    if allow_empty and not value:
        return value
    if not low <= len(value) <= high:
        _fail(f"工艺逻辑中{label}长度须为 {low}～{high} 字，当前 {len(value)} 字")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        _fail(f"工艺逻辑中{label}包含控制字符")
    return value


def _ident(value, label):
    """标识类字段：最短 1 字、最长 64 字、不含空白与引号。

    不允许引号和空白是因为前端会按 id 拼 selector / 对象键；
    含引号的 id 会让选择器拼接变成注入面（与 process.py::_ident 同一口径）。
    """
    value = _text(value, label, low=1, high=MAX_ID)
    if any(ch.isspace() or ch in "\"'<>&" for ch in value):
        _fail(f"工艺逻辑中{label}不能包含空白或引号等特殊字符（收到 {value!r}）")
    return value


def _check_keys(raw, allowed, label):
    """白名单检查：多一个字段就拒绝并**报出字段名**。"""
    unknown = set(raw) - allowed
    if unknown:
        _fail(f"工艺逻辑中{label}包含未知字段 {sorted(unknown)}；只支持 {sorted(allowed)}")


def _validate_ledger(value):
    """台账条目：只存引用与展示信息，**不复制主数据**。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_LEDGER:
        _fail(f"设备台账最多 {MAX_LEDGER} 条")
    out = []
    for raw in value:
        if not isinstance(raw, dict):
            _fail("设备台账每条须为对象")
        _check_keys(raw, LEDGER_KEYS, "设备台账")
        ref = raw.get("ref")
        if not isinstance(ref, dict) or set(ref) != {"kind", "id"} or ref["kind"] not in ("machine", "device") or type(ref["id"]) is not int or ref["id"] <= 0:
            _fail("设备台账的引用须指向现有机台或设备（machine / device + 正整数 ID）")
        item = {"ref": dict(ref), "tag": _ident(raw.get("tag"), "位号")}
        item["name"] = _text(raw.get("name"), "设备名称")
        item["spec"] = _text(raw.get("spec", ""), "规格", allow_empty=True)
        item["interlock_note"] = _text(raw.get("interlock_note", ""), "联锁说明", allow_empty=True)
        out.append(item)
    return out


def _validate_alarms(value, refs):
    """报警阈值：四级必须递增（LL < L < H < HH），否则规则永远不触发。

    为什么校验顺序而不是只校验单个数字：前端解析时按"从小到大"找第一个命中的等级，
    一旦 L > H，液位到 3.5 会同时满足 L 和 H，界面上两行报警同时亮 ——
    这种错在配置界面上看不出来，只有现场报警泛滥时才会暴露。
    """
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ALARMS:
        _fail(f"报警阈值最多 {MAX_ALARMS} 条")
    out = []
    seen = set()
    for raw in value:
        if not isinstance(raw, dict):
            _fail("报警阈值每条须为对象")
        _check_keys(raw, ALARM_KEYS, "报警阈值")
        ident = _ident(raw.get("id"), "报警标识")
        if ident in seen:
            _fail(f"报警标识重复：{ident}")
        seen.add(ident)
        ref = _ident(raw.get("ref"), "报警引用")
        if ref not in refs:
            _fail(f"报警 {ident} 引用了台账中不存在的设备 {ref}")
        threshold = {}
        for level in ("ll", "l", "h", "hh"):
            v = raw.get(level)
            if v is None:
                _fail(f"报警 {ident} 缺少 {level.upper()} 阈值；四级必须齐全")
            if not _is_number(v):
                _fail(f"报警 {ident} 的 {level.upper()} 阈值须为有限数字")
            threshold[level] = v
        if not (threshold["ll"] < threshold["l"] < threshold["h"] < threshold["hh"]):
            _fail(f"报警 {ident} 的四级阈值须满足 LL < L < H < HH")
        item = {"id": ident, "ref": ref, "property": _ident(raw.get("property"), "点位标识")}
        item.update(threshold)
        item["unit"] = _text(raw.get("unit", ""), "单位", allow_empty=True)
        item["enabled"] = bool(raw.get("enabled", True))
        out.append(item)
    return out


def _validate_condition(when):
    """联锁条件：只接受受限结构，不解释任意表达式。"""
    if not isinstance(when, dict):
        _fail("联锁条件须为对象")
    _check_keys(when, {"ref", "property", "operator", "value"}, "联锁条件")
    operator = when.get("operator")
    if operator not in OPERATORS:
        _fail(f"联锁比较符 {operator!r} 不在白名单 {sorted(OPERATORS)} 中")
    value = when.get("value")
    if not (_is_number(value) or isinstance(value, bool)):
        # 字符串也不给：一旦允许字符串比较，下一步就会有人塞 SQL/JS 片段进来。
        _fail("联锁条件的值只能是有限数字或布尔值")
    return {"ref": _ident(when.get("ref"), "条件引用"),
            "property": _ident(when.get("property"), "条件点位"),
            "operator": operator, "value": value}


def _validate_rules(value, refs):
    """联锁规则：条件白名单 + 动作白名单，禁止任何代码执行路径。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_RULES:
        _fail(f"联锁规则最多 {MAX_RULES} 条")
    out = []
    seen = set()
    for raw in value:
        if not isinstance(raw, dict):
            _fail("联锁规则每条须为对象")
        _check_keys(raw, RULE_KEYS, "联锁规则")
        ident = _ident(raw.get("id"), "规则标识")
        if ident in seen:
            _fail(f"规则标识重复：{ident}")
        seen.add(ident)
        when = _validate_condition(raw.get("when"))
        if when["ref"] not in refs:
            _fail(f"规则 {ident} 引用了台账中不存在的设备 {when['ref']}")
        then = raw.get("then")
        if not isinstance(then, dict) or set(then) != {"ref", "action"}:
            _fail(f"规则 {ident} 的动作须为 {{ref, action}}")
        if then["action"] not in ACTIONS:
            _fail(f"规则 {ident} 的动作 {then['action']!r} 不在白名单 {sorted(ACTIONS)} 中")
        if then["ref"] not in refs:
            _fail(f"规则 {ident} 的动作引用了台账中不存在的设备 {then['ref']}")
        out.append({"id": ident, "name": _text(raw.get("name"), "规则名称"),
                    "kind": _text(raw.get("kind", "interlock"), "规则类型"),
                    "when": when,
                    "then": {"ref": _ident(then["ref"], "动作引用"), "action": then["action"]},
                    "enabled": bool(raw.get("enabled", True))})
    return out


def _validate_events(value, alarm_ids):
    """报警事件环形缓冲：只留最近 MAX_EVENTS 条，字段缺一不可。"""
    if value is None:
        return []
    if not isinstance(value, list):
        _fail("报警事件须为数组")
    if len(value) > MAX_EVENTS:
        # 超出不是报错而是截尾：运行态事件是"最近发生过什么"，
        # 无限保留会让单行 document 一直涨，最后整个草稿保存都很慢。
        value = value[-MAX_EVENTS:]
    out = []
    for raw in value:
        if not isinstance(raw, dict):
            _fail("报警事件每条须为对象")
        _check_keys(raw, EVENT_KEYS, "报警事件")
        alarm = _ident(raw.get("alarm"), "事件所属报警")
        if alarm not in alarm_ids:
            _fail(f"报警事件引用了未定义的报警 {alarm}")
        level = raw.get("level")
        if level not in ALARM_LEVELS:
            _fail(f"报警事件的等级 {level!r} 无效")
        item = {"id": _ident(raw.get("id"), "事件标识"), "alarm": alarm,
                "level": level, "value": raw.get("value"), "at": raw.get("at")}
        if not _is_number(item["value"]):
            _fail("报警事件的数值须为有限数字")
        item["at"] = _text(item["at"], "发生时间")
        for key in ("ack_at", "ack_by", "restored_at"):
            item[key] = _text(raw.get(key, ""), key, allow_empty=True)
        out.append(item)
    return out


def _validate_sim(value):
    """仿真时钟配置：倍率 1～10000，默认 120（1 秒真实 = 120 秒工艺）。

    为什么限上限：演示时 1 秒 = 一天那种倍率会让液位每帧跳几个数，
    看起来像随机数而不是工艺过程 —— 演示的可信度反而下降。
    为什么按传了才校验：老草稿没有 sim，不加空键（与 logic 本身同款口径）。
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        _fail("仿真配置须为对象")
    unknown = set(value) - {"speed", "enabled"}
    if unknown:
        _fail(f"仿真配置包含未知字段 {sorted(unknown)}；只支持 speed / enabled")
    speed = value.get("speed", 120)
    if type(speed) not in (int, float) or not math.isfinite(speed) or not 1 <= speed <= 10000:
        _fail("仿真倍率须为 1～10000 的有限数字")
    return {"speed": speed, "enabled": bool(value.get("enabled", False))}


def validate_logic(value):
    """校验 ``document['logic']`` 并返回 ``deepcopy`` 后的规范化副本。

    与 ``process.py::validate_process`` 完全同形：不返回入参对象本身，
    否则调用方（``validate_document``）写进 draft.document 后，
    前端手里那份还被引用着，后续就地改一处就污染了已存的草稿。

    传了才校验：老画布没有 logic，补一个空键会让"有没有配置过逻辑"
    失去区分度（与 process 的处理一致）。
    """
    if not isinstance(value, dict):
        _fail("工艺逻辑配置须为对象（{}）")
    _check_keys(value, LOGIC_KEYS, "工艺逻辑配置")
    version = value.get("version", 1)
    if type(version) is not int or version < 1:
        _fail("工艺逻辑版本号须为正整数")
    ledger = _validate_ledger(value.get("ledger"))
    refs = {item["tag"] for item in ledger}
    alarms = _validate_alarms(value.get("alarms"), refs)
    rules = _validate_rules(value.get("rules"), refs)
    events = _validate_events(value.get("events"), {a["id"] for a in alarms})
    sim = _validate_sim(value.get("sim"))
    out = {"version": version, "ledger": ledger, "alarms": alarms,
           "rules": rules, "events": events}
    if sim is not None:
        out["sim"] = sim
    return copy.deepcopy(out)
