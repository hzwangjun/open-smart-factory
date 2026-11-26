"""挑候选样本：把候选模型下到临时目录，量面数、读许可，只报结论不落盘。

用法：python tools/probe_model_candidates.py ToyCar Corset AntiqueCamera ...

为什么要单独一个探针（2026-10-22）：
  想给 DamagedHelmet（CC BY-NC，禁商用）找个能商用的替代，第一版选了 ToyCar。
  下载 + 体检一跑才发现它 **108936 面**，远超我们自己定的 30000 面上限 ——
  即"用一份会被本系统拒收的模型，去验收干净样本能正常上传"。
  体积和许可都能靠 HEAD/README 看出，**面数必须真读到文件才知道**，所以得先探。
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 为了直接 import fetch_sample_models
from twin.glb_inspect import inspect_glb  # noqa: E402
# 许可判据共用一份：MARKERS/RESTRICTIVE 只在 audit_sample_licenses 里定义。
# 各写一份的话，探针和审计会各自漂移，最后谁也说不清哪个是对的。
from audit_sample_licenses import MARKERS, RESTRICTIVE  # noqa: E402
from fetch_sample_models import (  # noqa: E402
    _download, probe_routes, readme_url_of)

BASE = "https://raw.githubusercontent.com/KhronosGroup/glTF-Sample-Assets/main/Models"
BUDGET_TRI = 30000


def main(names):
    tmp = tempfile.mkdtemp(prefix="probe_")
    routes = probe_routes(f"{BASE}/BoxTextured/glTF-Binary/BoxTextured.glb")
    if not routes:
        print("下载路径全不可达")
        return 1

    print(f"{'候选':<22}{'面数':>8}{'体积MB':>9}  体检      许可")
    good = []
    try:
        for n in names:
            glb = os.path.join(tmp, n + ".glb")
            rd = os.path.join(tmp, n + ".md")
            try:
                size, _v = _download(f"{BASE}/{n}/glTF-Binary/{n}.glb", glb, routes=routes)
                rep = inspect_glb(open(glb, "rb").read())
            except Exception as exc:
                print(f"{n:<22}{'-':>8}{'-':>9}  取不到   {type(exc).__name__}")
                continue
            try:
                _download(readme_url_of(f"{BASE}/{n}/glTF-Binary/{n}.glb"), rd, routes=routes)
                sec = open(rd, encoding="utf-8", errors="replace").read()
                sec = sec[sec.find("## Legal"):] if "## Legal" in sec else ""
                lic = [k for k, v in MARKERS.items() if v.lower() in sec.lower()]
            except Exception:
                lic = ["许可未取到"]
            ok = rep["ok"]
            print(f"{n:<22}{rep['triangles']:>8}{size / 1048576:>9.1f}  "
                  f"{'通过' if ok else '超限':<8} {','.join(lic) or '-'}")
            if ok and not (set(lic) & set(RESTRICTIVE)):
                good.append(n)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n可作干净样本（面数合规且许可可商用）：", ", ".join(good) or "无")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["ToyCar"]))
