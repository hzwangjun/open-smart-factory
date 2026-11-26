import tempfile
import warnings
from pathlib import Path

from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from . import storage
from .gis import images_in_scope,image_row,calibrate
from .models import TwinMapImage,TwinSceneDraft
from .runtime_views import PERMS,assets_in_scope


@never_cache
@api_view(['GET','POST'])
@permission_classes(PERMS)
def upload_image(request):
    if request.method=='GET':
        ids=request.query_params.get('ids','').split(',')
        if len(ids)>8 or any(not i.isdigit() for i in ids):raise ValidationError('请指定最多8张底图ID')
        return Response({'items':[image_row(i) for i in images_in_scope().filter(pk__in=ids)]})
    from PIL import Image,ImageOps,UnidentifiedImageError
    if not str(request.data.get('asset_id','')).isdigit():raise ValidationError('请先保存画布后导入底图')
    asset=get_object_or_404(assets_in_scope(),pk=request.data.get('asset_id'),is_active=True)
    draft=get_object_or_404(TwinSceneDraft,asset=asset)
    upload=request.FILES.get('file')
    if not upload or upload.size>32*1024*1024:raise ValidationError('底图文件须为PNG、JPEG、WebP或TIFF，大小不超过32MB')
    with tempfile.TemporaryDirectory() as directory:
        source=Path(directory)/'upload';original=Path(directory)/'original.png';preview=Path(directory)/'preview.png'
        with source.open('wb') as stream:
            for chunk in upload.chunks():stream.write(chunk)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error',Image.DecompressionBombWarning)
                with Image.open(source) as image:
                    if image.format not in ('PNG','JPEG','WEBP','TIFF') or image.width*image.height>40_000_000:raise ValidationError('底图格式不支持或超过4000万像素，请先裁剪或缩小后上传')
                    image=ImageOps.exif_transpose(image);image.load();image=image.convert('RGBA' if 'A' in image.getbands() else 'RGB')
                    width,height=image.size;image.save(original,format='PNG');image.thumbnail((2048,2048));image.save(preview,format='PNG')
        except (UnidentifiedImageError,OSError,ValueError,Image.DecompressionBombWarning,Image.DecompressionBombError):raise ValidationError('底图文件损坏、格式无效或像素数过大')
        digest=storage.sha256_of(original);key=storage.object_key_for(digest,'.png');storage.save_file(original,key)
        preview_digest=storage.sha256_of(preview);preview_key=storage.object_key_for(preview_digest,'.png');storage.save_file(preview,preview_key)
    image=TwinMapImage.objects.create(name=Path(upload.name.replace('\\','/')).name[:128] or '底图',object_key=key,preview_key=preview_key,sha256=digest,width=width,height=height,size=upload.size,created_by=request.user,updated_by=request.user)
    draft.map_images.add(image)
    return Response(image_row(image),status=201)


@api_view(['GET'])
@permission_classes(PERMS)
def image_file(request,pk):
    image=get_object_or_404(images_in_scope(),pk=pk)
    try:stream=storage.abs_path(image.object_key if request.query_params.get('original')=='1' else image.preview_key).open('rb')
    except (OSError,ValueError):
        from rest_framework.exceptions import NotFound
        raise NotFound('底图文件缺失，请重新导入')
    response=FileResponse(stream,content_type='image/png');response['Cache-Control']='private, max-age=3600';response['X-Content-Type-Options']='nosniff'
    return response


@never_cache
@api_view(['POST'])
@permission_classes(PERMS)
def calibration(request):
    return Response(calibrate(request.data))
