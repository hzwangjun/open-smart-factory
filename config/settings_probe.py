"""临时探针设置：数据库指向 tmp 副本，绝不动主库。

只在本机验收时用，跑完即删（不进 git）。
"""
from .settings import *  # noqa: F401,F403

DATABASES['default']['NAME'] = BASE_DIR / 'tmp' / 'probe_db.sqlite3'  # noqa: F405
