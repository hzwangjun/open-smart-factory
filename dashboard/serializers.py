"""dashboard 不提供业务序列化器。

历史遗留说明
------------
本文件曾是 dashboard/models.py 里那批孤儿模型的配套序列化器（Product / Machine /
SalesOrder / WorkOrder），全项目无任何引用。孤儿模型已随 dashboard/models.py 清空
一并移除，此处同步清空，避免后续误 import 到一份与权威模型不同步的旧定义。

业务序列化器请到各 app 取用：
    mdm.serializers / om.serializers / mes.serializers / wms.serializers
"""
