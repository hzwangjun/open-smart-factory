"""Version copy, semantic comparison and preflight; all scoped to visible products."""
import hashlib
import json
from decimal import Decimal
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view,permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from common.api import DenyReadonlyRoleWrites
from common.scope import scoped
from .models import Bom,BomHeader,BomStatus,Product,ProductType


FIELDS=['quantity','loss_rate','unit','material_id','material_code','material_name','operation_id','is_illustrative','remark']


def snapshot(header):
    rows=list(header.lines.select_related('material','operation').order_by('path','id'))
    raw=[{'id':r.pk,'parent':r.parent_id,**{k:str(getattr(r,k)) for k in FIELDS}} for r in rows]
    token=hashlib.sha256(json.dumps([header.pk,header.status,header.name,header.remark,raw],sort_keys=True).encode()).hexdigest()
    return rows,token


def semantic(rows):
    keys={};result={}
    for row in rows:
        code=row.material.code if row.material_id else row.material_code or '@ROOT'
        parent=keys.get(row.parent_id,())
        key=parent+(code,)
        if key in result:raise ValidationError('同一路径有重复物料，无法可靠比较，请先清理重复行')
        keys[row.pk]=key
        result[key]={'material':code,'path':' / '.join(key),'quantity':str(row.quantity),'loss_rate':str(row.loss_rate),'unit':row.unit,'operation':row.operation_id,'is_illustrative':row.is_illustrative,'remark':row.remark}
    return result


def check(header,rows):
    errors=[];warnings=[];root=[r for r in rows if r.parent_id is None]
    if len(root)!=1:errors.append('必须有且仅有一条根行，当前为 '+str(len(root)))
    elif root[0].quantity<=0:errors.append('根行基准用量必须大于零')
    if len(root)==1 and (root[0].material_id or root[0].material_code):
        errors.append('根行代表产品基准，不能填写子件或物料编码')
    from .costing import _base_in_product_unit,_UNIT_ALIAS,resolve
    if len(root)==1 and _base_in_product_unit(root[0].quantity,root[0].unit,header.product.unit) is None:errors.append('根行单位与产出物料单位不能折算')
    codes=[r.material_code for r in rows if r.material_code]
    archives={p.code:p for p in scoped(Product).filter(code__in=codes)}
    visible_ids=set(scoped(Product).filter(pk__in=[r.material_id for r in rows if r.material_id]).values_list('pk',flat=True))
    ids={r.pk for r in rows};parents={r.parent_id for r in rows if r.parent_id};unassigned=illustrative=unpriced=0;cost_cache={}
    if len(root)==1 and root[0].pk not in parents:errors.append('BOM 缺少物料明细')
    for r in rows:
        if r.material_id in visible_ids:
            label = f'物料「{r.material.code} {r.material.name}」'
        elif r.material_code:
            label = f'物料「{r.material_code} {r.material_name or ""}」'
        else:
            label = f'第{r.pk}行'
        if r.parent_id and r.parent_id not in ids:errors.append(f'{label}的父节点不属于当前版本')
        if r.quantity<=0 or r.loss_rate<0 or r.loss_rate>100:errors.append(f'{label}的用量或损耗率无效')
        if r.parent_id is None:continue
        if r.pk in parents and r.material_id:
            errors.append(f'{label}已关联子件，不能同时在本版本下挂明细；请维护子件自己的 BOM')
        if r.pk in parents and not r.material_id and r.material_code:
            errors.append(f'{label}为采购物料，不能再挂子项，请调整结构')
        if r.pk in parents and not r.material_id and not r.material_code:
            continue  # 只用于组织子项的分组行，不是物料档案。
        p=r.material if r.material_id in visible_ids else archives.get(r.material_code)
        if p is None:errors.append(f'{label}缺少可访问的物料档案');continue
        if not r.material_id and p.product_type in ProductType.tradable():
            errors.append(f'{label}是可生产子件，请通过子件关联，不要填写为采购物料')
        if not r.operation_id:unassigned+=1
        if r.is_illustrative:illustrative+=1
        left=_UNIT_ALIAS.get(r.unit);right=_UNIT_ALIAS.get(p.unit)
        if left is None or right is None or left[0]!=right[0]:errors.append(f'{label}的单位与物料档案不兼容')
        if resolve(p.code,cache=cost_cache).get('value') is None:unpriced+=1
    try:semantic(rows)
    except ValidationError:errors.append('同一路径有重复物料，可能导致重复投料')
    if len(root)==1:
        from .models import ProcessStep
        operations=set(ProcessStep.objects.filter(route__product=header.product,route__is_active=True,operation__isnull=False).values_list('operation_id',flat=True))
        mismatch=sum(1 for row in rows if row.parent_id==root[0].pk and row.operation_id and row.operation_id not in operations)
        if mismatch:warnings.append(f'{mismatch} 条直接用料的消耗工序未出现在该产品的启用工艺路线中，请核对工序及生产路线；此检查不包含下级半成品路线')
    if unassigned:warnings.append(f'{unassigned} 行未关联消耗工序，按工序倒扣时不会消耗这些行')
    if illustrative:warnings.append(f'{illustrative} 行含示意用量或损耗率，投产前需实测确认')
    if unpriced:warnings.append(f'{unpriced} 行缺少可计算的标准单价，材料成本不完整')
    if not header.production_orders.exists() and header.status==BomStatus.AUDITED:warnings.append('尚未被工单冻结；新工单首次生成投料单或倒扣时冻结所选版本')
    return {'errors':errors,'warnings':warnings,'line_count':len(rows),'frozen_orders':header.production_orders.count(),'note':'检查不修改数据；材料成本不包含人工、能耗、设备折旧；采购库存按物料编码匹配。'}


class CopyInput(serializers.Serializer):
    code=serializers.CharField(max_length=32)
    version=serializers.CharField(max_length=16)
    fingerprint=serializers.CharField(max_length=64)


class AddLineInput(serializers.Serializer):
    """新增一条 BOM 明细。**层级不收**：`path`/`level` 由 `Bom.save()` 从 parent 推。

    让客户端传 level/path 是本项目反复踩的坑 —— 它是派生值，前端算错不报错，
    只是树悄悄塌掉（见 `Bom` 模型注释）。所以这里连字段都不暴露。
    """
    parent = serializers.IntegerField(allow_null=True, required=False, default=None)
    material = serializers.IntegerField(allow_null=True, required=False, default=None)
    material_code = serializers.CharField(max_length=64, allow_blank=True,
                                          required=False, default="")
    material_name = serializers.CharField(max_length=128, allow_blank=True,
                                          required=False, default="")
    quantity = serializers.DecimalField(max_digits=12, decimal_places=3,
                                        min_value=Decimal('0.001'))
    loss_rate = serializers.DecimalField(max_digits=5, decimal_places=2,
                                         min_value=Decimal('0'), max_value=Decimal('100'),
                                         required=False, default=Decimal('0'))
    unit = serializers.CharField(max_length=16)
    operation = serializers.IntegerField(allow_null=True, required=False, default=None)
    # 默认 True：没有证据证明是实测就按示意算，与 `Bom.is_illustrative` 同口径。
    is_illustrative = serializers.BooleanField(required=False, default=True)
    remark = serializers.CharField(max_length=256, allow_blank=True,
                                   required=False, default="")


@api_view(['GET','POST'])
@permission_classes([IsAuthenticated,DenyReadonlyRoleWrites])
def tools(request,pk,action):
    header=get_object_or_404(scoped(BomHeader,'product__workshop').select_related('product'),pk=pk)
    if action=='add-line':
        """为草稿单新增明细行；已审核单只能复制新版本（与 `Bom.save()` 同一把锁）。"""
        if request.method!='POST':return Response({'detail':'请提交明细内容'},status=405)
        if header.status!=BomStatus.DRAFT:
            return Response({'detail':'已审核的BOM不能新增明细，请复制为新版本后再改'},status=409)
        data=AddLineInput(data=request.data);data.is_valid(raise_exception=True);v=data.validated_data
        parent_id=v.get('parent');material_id=v.get('material');code=(v.get('material_code') or '').strip()
        if material_id and code:
            raise ValidationError('子件（可生产物）与采购物料编码只能填一个')
        if material_id and int(material_id)==header.product_id:
            raise ValidationError('产品不能作为自己的子件（自环）')
        with transaction.atomic():
            parent=None
            if parent_id is not None:
                parent=get_object_or_404(Bom,pk=parent_id,header=header)
                # 根行是"产品基准容器"，**本来就该挂多条用料**，不能按"有下级"拦 ——
                # 否则第二行起全被拒，报错还说"请选最末一级的行"，用户会以为选错了。
                # 只有非根行（半成品/分组行）才受 check() 的"不能再挂明细"约束：
                # 那种行挂了子件就代表它自己有 BOM，再往它下面加料是两套口径混用。
                if parent.parent_id is not None and parent.children.exists():
                    raise ValidationError('该行已有下级，请选最末一级的行作为父节点')
            elif header.lines.filter(parent__isnull=True).exists():
                raise ValidationError('已有根行；新增明细请选择父节点')
            row=Bom.objects.create(
                product=header.product,header=header,parent=parent,
                material_id=material_id,material_code=code,
                material_name=(v.get('material_name') or '').strip(),
                quantity=v['quantity'],loss_rate=v['loss_rate'],unit=v['unit'],
                operation_id=v.get('operation'),
                is_illustrative=v['is_illustrative'],remark=v.get('remark') or '',
                created_by=request.user,updated_by=request.user)
            # 用**同一个 check()** 做落库后校验：单位兼容、采购料挂子项、
            # 可生产子件误填编码等规则不在这里重写第二份。有错就整笔回滚。
            rows,token=snapshot(header)
            errors=check(header,rows)['errors']
            if errors:raise ValidationError(errors[:3])
            from .serializers import BomSerializer
            return Response({'line':BomSerializer(row).data,'fingerprint':token,
                             'warnings':check(header,rows)['warnings']},status=201)
    if action=='copy':
        if request.method!='POST':return Response({'detail':'请提交新版本信息'},status=405)
        data=CopyInput(data=request.data);data.is_valid(raise_exception=True);v=data.validated_data
        with transaction.atomic():
            rows,token=snapshot(header)
            if v['fingerprint']!=token:return Response({'detail':'源BOM已变更，请重新检查后复制'},status=409)
            if BomHeader.objects.filter(code=v['code']).exists() or BomHeader.objects.filter(product=header.product,version=v['version']).exists():raise ValidationError('BOM编号或该产品的版本已存在')
            target=BomHeader.objects.create(product=header.product,code=v['code'],version=v['version'],name=header.name,remark=f'复制自 {header.code} {header.version}'[:256],created_by=request.user,updated_by=request.user)
            mapping={}
            pending=list(rows)
            while pending:
                ready=[r for r in pending if r.parent_id is None or r.parent_id in mapping]
                if not ready:raise ValidationError('源BOM存在断链或环，不能复制')
                for r in ready:
                    new=Bom(product=header.product,header=target,parent=mapping.get(r.parent_id),**{k:getattr(r,k) for k in FIELDS},created_by=request.user,updated_by=request.user)
                    new.save();mapping[r.pk]=new;pending.remove(r)
            from .serializers import BomHeaderSerializer
            return Response(BomHeaderSerializer(target).data,status=201)
    if request.method!='GET':return Response(status=405)
    rows,token=snapshot(header)
    if action=='check':return Response({**check(header,rows),'fingerprint':token,'source':header.code+' '+header.version})
    if action=='compare':
        other_id=serializers.IntegerField(min_value=1).run_validation(request.query_params.get('other'))
        other=get_object_or_404(scoped(BomHeader,'product__workshop'),pk=other_id,product=header.product)
        before=semantic(rows);after=semantic(snapshot(other)[0]);changes=[]
        for key in sorted(set(before)|set(after)):
            a=before.get(key);b=after.get(key)
            if a!=b:changes.append({'path':' / '.join(key),'kind':'新增' if not a else '删除' if not b else '修改','before':a,'after':b})
        return Response({'source':header.code+' '+header.version,'target':other.code+' '+other.version,'changes':changes,'note':'从当前版本看向对比版本；单位按原值比较，不自动等价折算。'})
    raise ValidationError('未知BOM工具')
