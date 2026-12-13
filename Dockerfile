# ============================================================
# Open Smart-Factory —— 一条命令起完整演示环境
#
#   docker compose up --build
#   打开 http://127.0.0.1:8000  →  admin / admin123
#
# 为什么需要它
# ------------
# 原生起环境要跑 11 条命令（migrate + 8 个 seed + twin_worker），
# 且有先后依赖：漏跑 seed_twin_demo 不报错、只是大屏空着，
# 漏跑 seed_asrs_locations 货位一个都没有。README 里写过
# "有人为此排查了两小时"。
#
# 这个镜像把整条链固化进 entrypoint：容器启动即建表、灌数据、
# 起服务，不需要宿主装 Python、不需要关心版本。
# ============================================================

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBUG=True \
    ALLOWED_HOSTS=*

WORKDIR /app

# ---------- 系统依赖 ----------
# libgl1 / libxrender1：trimesh + Pillow 处理 GLB 贴图时的运行时库
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 \
        libxrender1 \
        libxext6 \
        curl \
    && rm -rf /var/lib/apt/lists/*

# ---------- Python 依赖 ----------
# 先单独拷依赖清单：改业务代码时这一层走缓存，不必重装
COPY requirements.txt requirements-twin.txt ./
RUN pip install --upgrade pip \
    && pip install -r requirements.txt \
    && pip install -r requirements-twin.txt

# ---------- 项目代码 ----------
COPY . .

# ---------- 启动脚本 ----------
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/login/ || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
