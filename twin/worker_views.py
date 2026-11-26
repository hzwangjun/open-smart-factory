from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from .runtime_views import PERMS


@api_view(['POST'])
@permission_classes(PERMS)
def ensure(request):
    from .worker_autostart import ensure_worker
    try:
        ensure_worker()
    except (OSError, RuntimeError):
        return Response({'detail': '模型处理服务启动失败，请稍后重试或联系管理员'}, status=503)
    return Response({'ready': True})
