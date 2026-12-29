"""A fixed reference track that never enters the device or WCS tables."""
from datetime import datetime, timedelta, timezone

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from wcs.motion_forecast import predict


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def route(request):
    try:
        horizon = int(request.query_params.get("horizon", "5"))
        if not 1 <= horizon <= 10:
            raise ValueError
    except ValueError:
        return Response({"detail": "请选择 1 至 10 秒的预测时长"}, status=400)
    start = datetime(2026, 1, 1, 2, tzinfo=timezone.utc)
    points = []
    for i in range(41):
        # Two straight runs with a transfer aisle, ending in gradual acceleration.
        step = max(0, i - 16)
        points.append(dict(x=round(-12 + min(i, 10) * .55 + step * .25 + step**2 * .004, 4),
                           y=0, z=min(6, max(0, i - 10)) * .6,
                           ts=(start + timedelta(seconds=i)).isoformat()))
    return Response({"data": dict(code="DEMO-CART", source="sim", points=points,
                                  truncated=False, forecast=predict(points, horizon=horizon))})
