#!/usr/bin/env bash
# ============================================================
# 容器启动即建表 + 灌演示数据。
#
# 每条 seed 都做了幂等（重跑不重复造数据），所以容器重启不会把
# 演示库搞乱；但为了"每次起来都是干净的一份"，容器重建（volume 丢弃）
# 时会重新灌一遍。
#
# 为什么按这个顺序（不能乱）：
#   seed_dicts      —— 字典，下拉框的数据源，后面所有 seed 都读它
#   seed_demo       —— 主数据 + 订单 + 工单 + 派工 + 报工 + 库存
#   seed_asrs       —— 立库仓与库区（下面三条依赖它）
#   seed_wcs_*      —— 设备台账与南向设备
#   seed_asrs_locations —— 按货架参数批量生成货位（依赖 seed_asrs）
#   seed_twin_demo  —— 3D 组件库 + 场景 + 发布到大屏
# 漏跑后面这些不报错，只是画面空着 —— 所以这里不判断"成功"，
# 全部跑完再启动服务。
# ============================================================
set -e

echo "==> 1/7 建表"
python manage.py migrate --noinput

echo "==> 2/7 数据字典"
python manage.py seed_dicts

echo "==> 3/7 演示主数据（产品/订单/工单/派工/报工/库存）"
python manage.py seed_demo

# 把固定基准日的演示数据平移到"今天"附近。
# 不跑这条，「生产趋势（近 14 天）」「订单交付趋势（近 30 天）」会是空的
# —— 数据不在最近窗口里，而且不报错、只是看起来没数据。
python manage.py seed_demo_recenter --apply

echo "==> 4/7 角色权限"
python manage.py sync_roles

echo "==> 5/7 立库与设备"
python manage.py seed_asrs
python manage.py seed_wcs_devices
python manage.py seed_wcs_iot_devices
python manage.py seed_asrs_locations --apply

echo "==> 6/7 数字孪生场景"
python manage.py seed_twin_demo

echo "==> 7/7 补充演示数据"
python manage.py seed_org
python manage.py seed_work_calendar
python manage.py seed_scheduling_policies
python manage.py seed_assign_tasks
# 完成其中一部分上架任务 —— 不跑这条立库 840 个货位全是空的，
# 「库位网格」和「立库 3D 视图」一片灰。保留 1 条 pending 供演示待执行状态。
python manage.py seed_complete_tasks
python manage.py seed_material_stock --apply

echo ""
echo "=========================================================="
echo "  演示环境就绪"
echo "  地址：http://127.0.0.1:8000"
echo "  账号：admin / admin123"
echo "  只看制袋车间（越权矩阵演示）：chejian / demo1234"
echo "=========================================================="
echo ""

exec "$@"
