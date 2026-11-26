"""数据分析台（Jupyter）的环境自检与模板清单（2026-10-28）。

## 这个页面到底干什么（先把定位说清，避免期待错位）

Jupyter **不是 3D 预览器**。看模型请用「模型资产」页的 three.js 预览
（那份是真正的实时渲染，能旋转、能点构件）。

Jupyter 是一个**交互式数据分析环境**（Notebook：代码 / 表格 / 图表 / 说明混排），
它在这套系统里的正当用途是：

  · 取数复核：某张报表的口径对不对，直接在库里跑一遍比对
  · 试算：改一个损耗率 / 单价，看看成本、产能怎么变（不改主数据）
  · 出一次性图：给客户或领导的临时分析，不值得做成固定报表的那种
  · 排查：接口数不对时，脱离前端直接看数据

它**不适合**：做成日常入口（那些应该做成固定页面）、替代大屏、或者当报表工具。

## 为什么不在页面里"一键启动" Jupyter

`jupyter lab` 是一个**长驻子进程**，绑端口、要 token、退出/崩溃/端口占用都要管。
用 Django 的 Web 进程去托管它，等于在应用里塞一个进程管理器：
进程活不过 Django 重启、多 worker 下会起出好几份、端口冲突时错误还很难读。

所以这一版只做三件事（都只读、都可靠）：
  1. 探明本机是否装了 jupyter、版本多少、notebooks 目录在哪；
  2. 探明 8888~8890 里有没有 Jupyter 已经在跑（有就直接给链接）；
  3. 给出**可直接复制**的启动命令（含 token 与只绑 127.0.0.1），
     由人在服务器上执行 —— 谁启动谁负责，出问题看得见。

真要一键启动，正确形态是一个独立的小 supervisor（或 nssm/systemd 服务），
不是塞进 requests-response 里 —— 这件事要做就单独做，别混在页面里。
"""
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

#: Jupyter 只在**本机**监听。绝不绑 0.0.0.0 —— 它默认没有鉴权强度可言，
#: 一旦对外，等于把"能执行任意 Python"的入口挂到厂区网上。
JUPYTER_PORT_RANGE = range(8888, 8891)

#: 预置模板放在项目根的 notebooks/ 下（随代码走，不在数据库里）。
NOTEBOOK_DIR = "notebooks"


def _notebook_dir():
    return Path(settings.BASE_DIR) / NOTEBOOK_DIR


def _port_open(port):
    """本机端口是否有服务在听。

    用 connect_ex 而不是 bind：bind 只能判断"空闲"，判断不出"已经在跑"。
    timeout 必须给（默认可能挂很久）：这是页面每次打开都要跑的探测。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _jupyter_launcher():
    """探测 Jupyter 是否可用，返回 (启动器参数列表, 版本)；不可用返回 (None, "")。

    为什么不能只用 `shutil.which("jupyter")`：
    Windows 上 `pip install --user` 把脚本装到 `%APPDATA%/Python/Python314/Scripts`，
    **这个目录默认不在 PATH 上** —— which 找不到，但模块装得好好的。
    实测就踩过：装完 jupyterlab，页面仍显示"未安装"。
    所以第二档回退到 `python -m jupyterlab`（跟具体解释器绑定，绕开 PATH）。

    返回的是**参数列表**而不是单个字符串：启动命令要用同一份启动器拼出来，
    否则会出"自检说装了、给的命令却跑不起来"这种自相矛盾。
    """
    exe = shutil.which("jupyter")
    if exe:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True,
                                 text=True, timeout=5)
            if out.returncode == 0:
                return [exe], (out.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        out = subprocess.run([sys.executable, "-m", "jupyterlab", "--version"],
                             capture_output=True, text=True, timeout=8)
        if out.returncode == 0:
            return [sys.executable, "-m", "jupyterlab"], (out.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None, ""


@never_cache
@api_view(["GET"])
@permission_classes([IsAdminUser])
def analytics_status(request):
    """环境自检：jupyter 在不在、notebooks 目录、端口占用、可复制的启动命令。

    只给管理员：这个接口会暴露服务器上的路径与端口，
    对业务角色没有用处，也没必要让他们知道。
    """
    launcher, version = _jupyter_launcher()
    running = [p for p in JUPYTER_PORT_RANGE if _port_open(p)]
    folder = _notebook_dir()
    exists = folder.is_dir()
    items = []
    if exists:
        for path in sorted(folder.glob("*.ipynb")):
            stat = path.stat()
            items.append({
                "name": path.name,
                "title": _title_of(path),
                "size_kb": round(stat.st_size / 1024, 1),
                "updated_at": stat.st_mtime,
            })
    # 启动命令：只能本机访问 + 用 token 校验 + 目录锁在 notebooks/
    # 用 root_dir 而不是 notebook-dir：root_dir 会把可访问范围限制在这个目录内，
    # notebook-dir 只决定"从哪开始"，上层目录仍可点进去。
    # 启动命令用**探测到的同一个启动器**拼（见 _jupyter_launcher 的注释）：
    # which 找不到时用 `"<python>" -m jupyterlab`，直接绑定解释器，不依赖 PATH。
    prefix = (" ".join('"%s"' % part if " " in part else part
                       for part in launcher)) if launcher else "jupyter lab"
    command = (
        '%s --no-browser --allow-root --ip=127.0.0.1 --port=8888 '
        '--ServerApp.root_dir="%s" --ServerApp.token="<自定一个长串>"'
        % (prefix, folder)
    )
    notes = [
        "只绑 127.0.0.1：这块屏在厂区网里，Jupyter 默认能执行任意 Python，"
        "对外暴露等于开一个后门。",
        "启动的是长驻进程，请在服务器上单独开一个窗口跑，或用 nssm/systemd 托管；"
        "本页不代管进程（Django 重启会连带杀掉，多 worker 还会起出多份）。",
        "Notebook 里的查询请用只读账号连接数据库：它能绕过所有业务校验。",
        # 这里刻意不代填 token：token 只有启动它的那个人（和他的日志）知道，
        # 应用替它记一份密文等于凭空多出一个密钥存储点。
        "首次打开要粘贴 token：在启动窗口的日志里找 `http://127.0.0.1:8888/lab?token=…` 那一段。",
    ]
    if not launcher:
        # 没装就直说怎么装，别只显示"未安装"让人去猜。
        # 装它约 100MB 依赖（jupyterlab + notebook + ipykernel），
        # 只在**需要分析**的机器上装即可，不是运行本系统的硬依赖。
        notes.insert(0, "本机未安装：pip install jupyterlab（约 100MB 依赖，"
                        "只影响本页，不影响系统其它功能）")
    return Response({
        "jupyter": {
            "available": bool(launcher),
            # 展示用：可能是 jupyter.exe，也可能是 "<python> -m jupyterlab"
            "exe": " ".join(launcher) if launcher else "",
            "launcher": launcher or [],
            "version": version,
            "running_ports": running,
            "url": ("http://127.0.0.1:%d/lab" % running[0]) if running else "",
        },
        "notebook_dir": str(folder),
        "notebook_dir_exists": exists,
        "notebooks": items,
        "command": command,
        "notes": notes,
    })


def _title_of(path):
    """从 .ipynb 里取第一个 markdown 标题，取不到就用文件名。

    为什么读文件：模板列表里"bom_cost_check.ipynb"这种名字对 PM 没有意义，
    真正该显示的是里面那句中文标题。文件很小（几 KB），直接读不心疼。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for cell in data.get("cells", []):
            if cell.get("cell_type") != "markdown":
                continue
            source = "".join(cell.get("source", []))
            for line in source.splitlines():
                line = line.strip()
                if line.startswith("#"):
                    return line.lstrip("#").strip()[:64]
    except (OSError, ValueError):
        pass
    return path.stem


@never_cache
@api_view(["GET"])
@permission_classes([IsAdminUser])
def analytics_notebook(request, name):
    """下载某个预置模板。

    ⚠ 只允许 notebooks/ 目录下的 `*.ipynb`，且**不接受路径分隔符**：
    这个参数直接来自 URL，若拼进文件路径就是标准的目录穿越
    （`../../config/settings.py`）。所以白名单校验放在取文件名之前。
    """
    if "/" in name or "\\" in name or not name.endswith(".ipynb"):
        raise Http404("模板不存在")
    path = (_notebook_dir() / name).resolve()
    root = _notebook_dir().resolve()
    # 再挡一次：`..` 之类在不同平台下解析结果不同，只有 resolve 之后比父目录才稳。
    if root not in path.parents or not path.is_file():
        raise Http404("模板不存在")
    return FileResponse(path.open("rb"), as_attachment=True, filename=name)
