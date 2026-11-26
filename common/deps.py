"""可选依赖的统一装载点：缺件时说人话，不要退化成「服务器内部错误」。

## 为什么要有这个模块（2026-10-26 排产事故的产物）

`mes/scheduling.py` 里裸 `from ortools... import` 抛出的 ModuleNotFoundError
被 `common/api.py` 的兜底改写成"服务器内部错误，请联系管理员" ——
**最该给的信息（哪个包没装、装在哪个解释器下）恰好被抹掉了**，
用户唯一的动作变成"等管理员"，而真实修复只有一条 pip 命令。

本项目还有第二个放大器：**同时存在两套 Python**
（用户手工跑 `C:\\Python314\\python.exe`、agent 跑项目 `.venv`）。
装依赖只装一边，功能就在另一边静默失效，而代码一行都没错。

所以约定：**凡是"只在某些环境才有"的依赖，一律从这里取**，
失败时抛 :class:`DependencyUnavailable`，由 `common/api.py` 统一回 **503**
（不是 500 —— 环境缺件不是"系统 bug"，两者的处理动作完全不同）。

对应的启动侧守卫在 `common/checks.py::OPTIONAL_DEPS`：
缺依赖时 `runserver` 一启动就打印解释器路径与安装命令，不用等用户点开功能。
"""

import importlib
import logging
import sys

logger = logging.getLogger(__name__)


class DependencyUnavailable(RuntimeError):
    """当前解释器下缺某个可选依赖。

    视图层**不要**自己 try/except 它：`common/api.py` 的处理器已经统一
    转成 503 + 可操作文案。自己接一遍只会漏掉某条路径，症状是
    "有的页面给提示、有的页面还是 500"。
    """


def require_module(module, *, feature, install):
    """导入模块；失败抛 :class:`DependencyUnavailable`。

    :param module:  顶层模块名（如 ``"psutil"``）
    :param feature: 用中文说清"哪个功能需要它"（进错误文案）
    :param install: 给人照抄的安装命令（**要带版本号**，与 requirements/锁文件一致）
    """
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        # 日志里记**解释器绝对路径**：本项目"两套 Python"是反复踩的坑，
        # 只说"缺 psutil"会让人在 .venv 里装一遍（本来就有），然后困惑"装了还不行"。
        logger.error(
            "依赖不可用：%s 需要 %s，但当前解释器 %s 导入失败（%s）。请在该解释器下执行：%s",
            feature, module, sys.executable, exc, install)
        raise DependencyUnavailable(
            f"{feature}需要 {module}，但运行本服务的 Python 环境没有安装它。"
            f"请在**运行本服务的那个 Python** 下执行：{install}"
        ) from exc
