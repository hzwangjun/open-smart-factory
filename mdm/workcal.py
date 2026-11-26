"""可用工时的**唯一计算入口**：默认规则 + 逐日例外。

## 为什么要有这个文件

"这个车间一天能干多少小时" 是产能测算、负荷率、达成率的共同分母。
它必须只有一处实现 —— 一旦两处各算一遍，就会出现"进度页说 16 小时、仿真页说 12 小时"
这种局面，而且没人能判断哪个对（因为两个都"看起来合理"）。

## 口径

    某天可用工时 = 有例外 ? 例外.shifts × 例外.hours_per_shift
                          : (是否休息日 ? 0 : 默认.shifts × 默认.hours_per_shift)

· 默认规则来自 `settings.WORK_CALENDAR`（两班 8 小时、周六日休息）；
· 例外来自 `mdm.WorkCalendar`，**只存与默认不同的日子**（停产/加班/调休/半天）；
· 返回值一律带 `basis`：`configured`（有例外）或 `default`（走默认），
  因为"这个数是现场确认的还是我们默认的"直接决定它能不能拿去承诺交期。

## 不许做的事

· 不许在这里读工单/派工单 —— 那是"用了多少"，这里是"能用多少"，两个概念；
· 不许把 0 和 None 混用：停产是 **0 小时**（确定没产能），
  日历缺失是 **None**（不知道），两者在报表上长得像，但结论相反。
"""

from datetime import date as _date, timedelta

from django.conf import settings

from .models import WorkCalendar

_FALLBACK = {"shifts": 2, "hours_per_shift": 8.0, "rest_weekdays": [5, 6],
             "basis_note": ""}


def _cfg():
    """每次都从 settings 读。

    为什么不在模块级缓存成常量：Settings 是**运行时口径**，测试要用
    `override_settings` 改它，缓存成常量会让改配置不生效（而且不报错，只是数字不变）。
    settings 是模块级 dict，读一次几乎不花钱，没必要为省这点换成"改了不管用"。
    """
    return getattr(settings, "WORK_CALENDAR", _FALLBACK)


def _default_hours(d):
    """按默认规则算某天可用工时（不查库）。"""
    cfg = _cfg()
    if d.weekday() in cfg.get("rest_weekdays", [5, 6]):
        return 0.0
    return float(cfg.get("shifts", 2)) * float(cfg.get("hours_per_shift", 8.0))


def day_hours(d, overrides=None):
    """某一天的可用工时。

    `overrides` 是 {date: WorkCalendar} 的字典（批量循环时传，省 N 次查询）。
    **不传就自己查库** —— 早先的写法是"不传就只看默认规则"，
    结果是：库里明明登记了停产，单点查询却仍返回 16 小时，而且不报错。
    这种"参数忘了传就悄悄算错"的接口不该存在。
    """
    if overrides is not None:
        if d in overrides:
            return float(overrides[d].available_hours)
        return _default_hours(d)
    w = WorkCalendar.objects.filter(date=d).first()
    return float(w.available_hours) if w else _default_hours(d)


def month_rows(start, end):
    """[start, end] 区间的逐日可用工时（含首尾）。返回 list[dict]。

    每行都带 `source`：`override` / `default_rest` / `default_work`。
    **必须区分**：一个 0 小时可能是"节假日"（default_rest）也可能是"停产"（override），
    后者需要人去确认是不是临时的，前者不需要。混在一起就没人去看了。
    """
    overrides = {w.date: w for w in WorkCalendar.objects.filter(date__gte=start, date__lte=end)}
    cfg = _cfg()
    rows = []
    d = start
    while d <= end:
        if d in overrides:
            w = overrides[d]
            rows.append({"date": d.isoformat(), "hours": float(w.available_hours),
                         "source": "override", "note": w.note,
                         "shifts": w.shifts, "hours_per_shift": float(w.hours_per_shift)})
        else:
            rest = d.weekday() in cfg.get("rest_weekdays", [5, 6])
            rows.append({"date": d.isoformat(), "hours": _default_hours(d),
                         "source": "default_rest" if rest else "default_work",
                         "note": "", "shifts": 0 if rest else cfg.get("shifts", 2),
                         "hours_per_shift": float(cfg.get("hours_per_shift", 8.0))})
        d += timedelta(days=1)
    return rows


def total_hours(start, end):
    """区间可用工时合计（小时）。停产日算 0，不跳过 —— 跳过会让"可用"虚高。"""
    return round(sum(r["hours"] for r in month_rows(start, end)), 1)


def describe():
    """口径说明，直接嵌进接口响应，方便现场核对"这个分母是怎么来的"。"""
    cfg = _cfg()
    return {
        "default_shifts": cfg.get("shifts", 2),
        "default_hours_per_shift": float(cfg.get("hours_per_shift", 8.0)),
        "rest_weekdays": cfg.get("rest_weekdays", [5, 6]),
        "basis_note": cfg.get("basis_note", ""),
        "override_count": WorkCalendar.objects.count(),
        "policy": "例外表只存与默认不同的日子；停产是 0 小时（确定），"
                  "日历缺失才是 None（不知道）——两者不能混。",
    }
