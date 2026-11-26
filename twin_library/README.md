# 工业组件库

本目录分发 **49 个 Kenney CC0 组件**，用于数字孪生画布的通用外观示意，可用于商业项目。完整许可原文随包保存在 `factory-kit-LICENSE.txt`、`city-kit-industrial-LICENSE.txt`。

- [Factory Kit 3.0](https://kenney.nl/assets/factory-kit)：32 个加工设备、机械臂、输送机、检测设备、管道和仓储设施。
- [City Kit (Industrial) 2.0](https://kenney.nl/assets/city-kit-industrial)：17 个厂房、储罐、水塔、集装箱及能源设施。

`manifest.json` 记录作者、原始来源、包校验值、每个文件的校验值和处理说明。原模型中的外部色表 PNG 已嵌入 GLB，保留几何和组件层级；运行时不请求外部素材站。模型为通用低多边形美术素材，不保证与某品牌设备的机械结构或实际尺寸一致，动画以静态姿态复用。

首次部署运行：

```powershell
python manage.py migrate
python manage.py twin_install_library
python manage.py twin_worker
```

安装命令复用现有转换、存储和组件记录格式，将组件作为已验证、已发布的库资产安装，并添加厂区、仓储作业区、自动化产线三个模板。可重复运行，不覆盖用户已编辑的模板或画布。

画布左侧「组件库」按厂房与建筑、工业设备、输送设备、仓储设施分类，支持搜索、点击和拖入。默认插入尺寸做展示比例调整，需按现场校正；真实设备和库位仍由用户明确绑定。
