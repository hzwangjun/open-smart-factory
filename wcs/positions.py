"""设备实时位置与有界轨迹。

数据库模式跨进程共享，按设备维护一条快照并单独记录不同来源的历史。
进程内模式仅用于回退与单进程测试。120 秒未上报时不展示旧位置。
"""

import math
import threading
import time
from datetime import datetime, timezone as _tz
from django.conf import settings
from django.db import transaction

TTL_SECONDS = 120
RETENTION_SECONDS = 7 * 86400
MAX_SAMPLES = 20000
QUERY_LIMIT = 2000

_LOCK = threading.Lock()
_POS = {}          # code -> {"x","y","z","ts","source"}


def _database_enabled():
    return bool(getattr(settings, 'WCS_POSITION_DATABASE_ENABLED', False))


def normalize_source(source):
    if (not isinstance(source, str) or len(source) > 64
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in source)):
        raise ValueError("上报来源格式无效")
    return source.strip()


def put(code, x, y, z=0, source="", ts=None):
    """按采样时刻写入。乱序补传可进入轨迹，但不让实时位置倒退。"""
    now = time.time()
    values = (x, y, z if z is not None else 0, ts if ts is not None else now)
    try:
        if any(isinstance(v, bool) for v in values):
            raise ValueError
        x, y, z, ts = map(float, values)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("位置坐标及采样时间必须是数字") from None
    if any(not math.isfinite(v) or abs(v) > 10000 for v in (x, y, z)):
        raise ValueError("位置坐标须为 −10000 至 10000 米的有限数字")
    if not 0 <= ts <= now:
        raise ValueError("位置采样时间无效或晚于当前时间")
    source = normalize_source(source) or "unknown"
    code = str(code)
    entry = dict(x=x, y=y, z=z, ts=ts, source=source)
    if _database_enabled():
        _persist(code, x, y, z, source, ts, now)
    else:
        with _LOCK:
            if code not in _POS or _POS[code]["ts"] <= ts:
                _POS[code] = entry
    return entry


@transaction.atomic
def _persist(code, x, y, z, source, ts, now):
    from wcs.models import EquipmentLatestPosition, EquipmentPositionSample, WcsEquipment

    # Write first, avoiding a SQLite read-to-write lock upgrade on each report.
    latest = EquipmentLatestPosition.objects
    values = dict(x=x, y=y, z=z, source=source, timestamp=ts)
    if not latest.filter(code=code, timestamp__lte=ts).update(**values):
        current, created = latest.select_for_update().get_or_create(code=code, defaults=values)
        if not created and current.timestamp <= ts:
            latest.filter(code=code).update(**values)

    equipment_id = WcsEquipment.objects.filter(code=code).values_list("pk", flat=True).first()
    if equipment_id is None:
        # Standalone snapshot clients can submit uncatalogued codes in-process.
        # Public reports always require a visible registered equipment record.
        return
    samples = EquipmentPositionSample.objects.filter(equipment_id=equipment_id)
    earliest = now - RETENTION_SECONDS
    samples.filter(timestamp__lt=earliest).delete()
    if ts < earliest:
        return
    sample = EquipmentPositionSample(equipment_id=equipment_id, **values)
    EquipmentPositionSample.objects.bulk_create(
        [sample], update_conflicts=True, update_fields=["x", "y", "z"],
        unique_fields=["equipment", "source", "timestamp"],
    )
    # Both retention queries use the covering (equipment, timestamp, id) index.
    expired = samples.order_by("-timestamp", "-pk").values("pk")[MAX_SAMPLES:]
    samples.filter(pk__in=expired).delete()


def trajectory(equipment, source, seconds, end, horizon):
    """Return the newest bounded window chronologically, without mixing sources."""
    from wcs.motion_forecast import predict

    now = time.time()
    end = now if end is None else end
    start = max(end - seconds, now - RETENTION_SECONDS)
    rows = equipment.position_samples.filter(
        source=source, timestamp__gte=start, timestamp__lte=min(end, now),
    ).order_by("-timestamp").values("timestamp", "x", "y", "z")[:QUERY_LIMIT + 1]
    points = list(rows)
    truncated = len(points) > QUERY_LIMIT
    if truncated:
        points.pop()
    points.reverse()
    for point in points:
        point["ts"] = datetime.fromtimestamp(point.pop("timestamp"), _tz.utc).isoformat()
    return dict(code=equipment.code, source=source, points=points,
                truncated=truncated, forecast=predict(points, horizon=horizon))


def get(code):
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition
        row = EquipmentLatestPosition.objects.filter(code=str(code)).values('x', 'y', 'z', 'timestamp', 'source').first()
        return dict(x=row['x'], y=row['y'], z=row['z'], ts=row['timestamp'], source=row['source']) if row else None
    with _LOCK:
        return dict(_POS[str(code)]) if str(code) in _POS else None


def snapshot(max_age=TTL_SECONDS, now=None):
    """还没过期的位置（列表）。过期的**不删**也**不返回**：

    不删是因为清理交给下一次写入覆盖即可（一台车会持续上报）；
    但过期的一定不返回 —— 返回了就等于"假装它还在"。
    """
    now = now if now is not None else time.time()
    out = []
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition
        rows = EquipmentLatestPosition.objects.filter(timestamp__gte=now-max_age, timestamp__lte=now).values('code', 'x', 'y', 'z', 'timestamp', 'source')
        for row in rows:
            age = now - row['timestamp']
            out.append({'code': row['code'], 'x': row['x'], 'y': row['y'], 'z': row['z'],
                        'age_seconds': round(age, 1), 'source': row['source'],
                        'ts': datetime.fromtimestamp(row['timestamp'], _tz.utc).isoformat()})
        return sorted(out, key=lambda r: r['code'])
    with _LOCK:
        for code, e in _POS.items():
            age = now - e["ts"]
            if not 0 <= age <= max_age:
                continue
            out.append({
                "code": code,
                "x": e["x"], "y": e["y"], "z": e["z"],
                "age_seconds": round(age, 1),
                "source": e["source"],
                "ts": datetime.fromtimestamp(e["ts"], _tz.utc).isoformat(),
            })
    out.sort(key=lambda r: r["code"])
    return out


def clear():
    """清空（测试用；也可给运维做"忘掉所有位置"）。"""
    if _database_enabled():
        from wcs.models import EquipmentLatestPosition, EquipmentPositionSample
        EquipmentPositionSample.objects.all().delete()
        EquipmentLatestPosition.objects.all().delete()
        return
    with _LOCK:
        _POS.clear()
