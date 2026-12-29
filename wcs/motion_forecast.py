"""Read-only short trajectory fitting. See docs/motion_forecast.md."""
from datetime import datetime, timezone
from math import dist, hypot, isfinite
from statistics import median


VERSION = "1.0"
_MAX_SPEED = 20.0
_MAX_ACCELERATION = 3.0
_ZERO = (0., 0., 0.)
_AXES = ("x", "y", "z")


def _sample(row):
    raw = row["ts"]
    if not isinstance(raw, str) or len(raw) > 64:
        raise ValueError
    stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError
    xyz = tuple(row[k] for k in _AXES)
    if any(type(v) not in (float, int) or not isfinite(v) or abs(v) > 10000 for v in xyz):
        raise ValueError
    return stamp.astimezone(timezone.utc), xyz


def _fit(samples, degree):
    """Fit displacement from the last observation, with time scaled to [-1, 0]."""
    if degree == 0:
        return _ZERO, _ZERO
    window = samples[-8:]
    t0, origin = window[-1]
    span = t0 - window[0][0]
    times = [(t - t0) / span for t, _ in window]
    s2 = sum(t ** 2 for t in times)
    s3 = sum(t ** 3 for t in times)
    s4 = sum(t ** 4 for t in times)
    det = s2 * s4 - s3 * s3
    if degree == 2 and det < 1e-9:
        return None
    velocity, acceleration = [], []
    for axis in range(3):
        delta = [p[axis] - origin[axis] for _, p in window]
        b1 = sum(t * d for t, d in zip(times, delta))
        if degree == 1:
            velocity.append(b1 / s2 / span)
            acceleration.append(0.)
        else:
            b2 = sum(t * t * d for t, d in zip(times, delta))
            velocity.append((b1 * s4 - b2 * s3) / det / span)
            acceleration.append(2 * (b2 * s2 - b1 * s3) / det / span ** 2)
    if hypot(*velocity) > _MAX_SPEED + 1e-8 or hypot(*acceleration) > _MAX_ACCELERATION + 1e-8:
        return None
    return velocity, acceleration


def _project(origin, model, dt):
    v, a = model
    final = [u + k * dt for u, k in zip(v, a)]
    if hypot(*final) > _MAX_SPEED + 1e-8 or sum(u * f for u, f in zip(v, final)) < -1e-8:
        return None
    xyz = tuple(x + (u + f) * dt / 2 for x, u, f in zip(origin, v, final))
    if any(abs(x) > 10000 for x in xyz):
        return None
    return xyz


def _rollout(samples, degree, holdout):
    # Fit each prefix independently so no held-out position enters its own fit.
    errors = []
    for i in range(len(samples) - holdout, len(samples)):
        model = _fit(samples[:i], degree)
        if model is None:
            return None
        t, origin = samples[i - 1]
        estimate = _project(origin, model, samples[i][0] - t)
        if estimate is None:
            return None
        errors.append(dist(estimate, samples[i][1]))
    return errors


def predict(points, horizon=5):
    """Fit one equipment/source stream; historic forecasts start at its final sample."""
    valid = type(horizon) is int and 1 <= horizon <= 10
    result = dict(available=False, reason="", motion="暂不可预测", speed_mps=None,
                  origin_ts=None, horizon_s=horizon if valid else None, points=[],
                  validation_mae_m=None, validation_samples=0)

    def reject(reason):
        return {**result, "reason": reason}

    if not valid:
        return reject("请选择一至十秒的预测时长。")
    if not isinstance(points, (list, tuple)) or not points:
        return reject("该时段没有可用的位置记录。")
    try:
        observations = [_sample(row) for row in points[-32:]]
    except (TypeError, KeyError, ValueError, OverflowError):
        return reject("位置或采集时间无效，请检查上报数据。")
    result["origin_ts"] = points[-1]["ts"]
    if len(observations) < 6:
        return reject("需要至少六个连续位置点，请增加采样或扩大查询时段。")
    intervals = [(b[0] - a[0]).total_seconds() for a, b in zip(observations, observations[1:])]
    if min(intervals) <= 0:
        return reject("位置时间重复或倒序，请检查采集时钟。")
    gap = min(30., 4 * median(intervals))
    start = 0
    for i, dt in enumerate(intervals, 1):
        step = dist(observations[i - 1][1], observations[i][1])
        if dt > gap or step > _MAX_SPEED * dt + 1e-8:
            start = i
    if len(observations) - start < 6:
        return reject("近期上报中断或位置突跳，请等待连续采样。")

    end, origin = observations[-1]
    samples = [((t - end).total_seconds(), p) for t, p in observations[start:]]
    holdout = min(6, len(samples) - 4)
    steps = [dist(a[1], b[1]) for a, b in zip(samples, samples[1:])]
    tolerance = max(.15, .45 * median(steps[-8:]))
    still = all(dist(p, origin) <= .02 for _, p in samples[-3:]) and sum(steps[-2:]) <= -.02 * samples[-3][0]
    best = None
    for degree in ([0] if still else [1, 2]):
        errors = _rollout(samples, degree, holdout)
        if errors is None:
            continue
        mae = sum(errors) / holdout
        if mae > tolerance or errors[-1] > tolerance:
            continue
        if best and mae + max(.005, .05 * best[0]) >= best[0]:
            continue
        model = _fit(samples, degree)
        if model is None:
            continue
        best = mae, degree, model
    if not best:
        return reject("近期运动变化较大，无法可靠外推，请等待更多位置点。")
    mae, degree, model = best
    # A less accurate model must not mask a limit violation of the best fit.
    path = [_project(origin, model, dt) for dt in range(1, horizon + 1)]
    if None in path:
        return reject("运动超出外推范围，请缩短预测时长或等待更多位置点。")
    v, a = model
    slowing = sum(u * k for u, k in zip(v, a)) < 0
    motion = ("静止", "匀速", "匀减速" if slowing else "匀加速")[degree]
    return {**result, "available": True, "motion": motion, "speed_mps": round(hypot(*v), 5),
            "validation_mae_m": round(mae, 6), "validation_samples": holdout,
            "points": [dict(dt=i, x=round(x, 6), y=round(y, 6), z=round(z, 6))
                       for i, (x, y, z) in enumerate(path, 1)]}
