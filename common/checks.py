"""启动自检：把「环境缺件」在启动时喊出来，而不是等用户点按钮才报 500。

## 为什么需要这个文件（2026-10-26 事故）

用户点「排产预览」，界面回「服务器内部错误，请联系管理员」。排查链是：

    POST /api/v1/mes/scheduling/run/
      → mes/views.py::scheduling_run
      → mes/scheduling.py::solve_schedule
      → from ortools.sat.python import cp_model
      → ModuleNotFoundError: No module named 'ortools'
      → common/api.py 的统一兜底 → 只回一句"请联系管理员"

真实原因只有一句话：**8000 端口那个服务用的解释器里没装 ortools**。

本项目**同时存在两套 Python**（PROJECT_STATE 里已写明）：
用户手工跑 `C:\\Python314\\python.exe`，agent 跑项目里的 `.venv`。
装依赖只装了 `.venv` 那一边，于是"我这边测试全绿、用户那边必崩"。

这类问题的特点是：**代码一行都没错**，所以 code review / 单测 / 门禁
全都发现不了；它只在"某个人用某个解释器启动"的那一刻才成立。

## 为什么用 Django system checks

`runserver` / `manage.py check` / `migrate` 都会先跑一遍 system checks，
而且结果**打印在启动输出里**。于是"缺依赖"从"点开功能才知道"
提前到"启动那一眼就知道"，且不依赖任何人记得去看日志。

## 为什么是 Warning 不是 Error

Error 会让 `runserver` 直接拒绝启动 —— 这太狠了：ortools 只影响排产，
不该连累出入库、报工、大屏。**局部功能降级**好过**整个系统起不来**。
但降级必须**说出来**（Warning 会打印 + 前端按钮会置灰并指路），
不能静默 —— 静默降级是这次事故真正的教训。
"""

import sys

from django.core.checks import Warning, register

#: 可选/外挂依赖清单：``(模块名, 影响的功能, 安装命令)``。
#:
#: 为什么写死版本号：requirements.txt 锁了 ortools==9.15.6755，
#: 不锁版本时 pip 会装最新版，而 absl-py / protobuf 的大版本跳跃
#: **曾经破坏过 ortools 的 python 绑定**（requirements.txt 里有记录）。
#: 给人照抄的命令必须和锁文件一致，否则"按提示装了却还是崩"。
OPTIONAL_DEPS = (
    ("ortools", "自动排产（OR-Tools CP-SAT 求解器）",
     'pip install "ortools==9.15.6755"'),
    ("numpy", "数字孪生模型转换（DXF/OBJ 解析）",
     "pip install numpy"),
    # 系统运维页（2026-10-26）：CPU/内存/磁盘/网络/进程/句柄全从这里取。
    # 它是"只在某些环境才有"的典型 —— 缺了只会让运维页 503，
    # 其它模块完全正常，所以特别容易在换机器/换解释器时被漏掉。
    ("psutil", "系统运维页（硬件资源与进程监控）",
     'pip install "psutil==7.2.2"'),
    # 扫码入库（2026-10-26）：报工/工单/派工单的二维码生成。
    # 缺了只会让二维码那一块 503，其它功能照常 —— 正是"只在某些环境才有"的典型。
    ("qrcode", "扫码入库（二维码生成）", 'pip install "qrcode==8.2"'),
    # 数字孪生模型转换（2026-10-27）：SketchUp .skp 直读 → GLB。
    # 纯 Python、MIT、无需 SketchUp 客户端或 Trimble SDK（openskp）。
    # 缺了只影响 .skp 这一种格式，其余格式照常 —— 同样是"只有某些环境才有"。
    ("openskp", "数字孪生模型转换（SketchUp .skp → GLB）",
     'pip install "openskp==1.3.0"'),
    # 减面（面数预算）：超预算模型要靠它压到 3 万面以内。
    # 缺了的表现**不是**转换失败，而是转换报 ModuleNotFoundError（twin 的
    # 高面数用例就是因此红的）—— 属于"只在某些环境才有"的典型。
    ("fast_simplification", "数字孪生模型减面（面数预算）",
     'pip install "fast_simplification==0.1.11"'),
    # GLB 的 Draco 压缩（可选，上传时开关）：缺了只影响那个开关，
    # 其余格式照常 —— 但它表现为"压缩选项勾了就报错"，所以要报出来。
    ("DracoPy", "数字孪生 GLB 的 Draco 压缩（可选）", 'pip install "DracoPy"'),
    # STEP / IGES：48MB 的 OCCT 绑定（cadquery-ocp）。缺了只影响这两种格式，
    # 转换能力接口会如实把 cad_formats 报成空 —— 而不是让人传上去才发现失败。
    # ⚠ 它有 cp314/win_amd64 轮子（2026-10-28 实测），装完 STEP 用例即转绿。
    ("OCP", "数字孪生 STEP/IGES 转换（可选）",
     'pip install "cadquery-ocp==8.0.1.1.0"'),
)


@register()
def check_optional_deps(app_configs, **kwargs):
    """逐个探测可选依赖，缺哪个就报哪个（附当前解释器路径与安装命令）。

    为什么要报**解释器路径**：本项目"两套 Python"是反复踩的坑。
    只说"缺 ortools"会让人在 `.venv` 里装一遍（本来就有），
    然后困惑"装了怎么还不行" —— 路径一出来，问题自明。
    """
    issues = []
    for module, feature, install in OPTIONAL_DEPS:
        try:
            __import__(module)
        except ImportError:
            issues.append(Warning(
                f"缺少依赖 {module}：{feature} 将不可用。",
                hint=(f"当前解释器：{sys.executable}\n"
                      f"修复：在该解释器下执行 {install}\n"
                      f"⚠ 本项目有两套环境（.venv 与系统 Python），"
                      f"要给**启动服务的那个**装。"),
                id="common.W001",
            ))
    return issues
