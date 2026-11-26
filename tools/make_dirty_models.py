"""生成 2 个**故意坏的**验收样本（2026-10-22）

为什么自己造，而不是从网上找脏的：
  脏模型必须是**设计出来的**。随手找来的脏模型只能证明"我们碰巧见过这一种"，
  而验收要证明的是"容错机制对这一类都成立"。

两个样本各测一条判据：
  dirty_over_budget.glb   三角形数 40000 > 预算 30000   → 测「超面数被拒」
  dirty_ktx2.glb         声明 KHR_texture_basisu      → 测「KTX2 贴图被拒」
                         （当前不接 KTX2 解码器，客户端会英文报错）
"""
import json
import os
import struct

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "twin_samples", "dirty")


def write_glb(doc, bin_data=b""):
    js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    chunks = [(0x4E4F534A, js)]
    if bin_data:
        b = bin_data + b"\x00" * ((4 - len(bin_data) % 4) % 4)
        chunks.append((0x004E4942, b))
    total = 12 + sum(8 + len(d) for _, d in chunks)
    out = struct.pack("<III", 0x46546C67, 2, total)
    for ctype, data in chunks:
        out += struct.pack("<II", len(data), ctype) + data
    return out


def simple_doc(triangles, extensions=None, required=None):
    """一个无索引的三角面片网格（三角形数 = 顶点数/3）。"""
    verts = triangles * 3
    pos = 0        # 访问器下标（glTF 规范：属性值是 accessors 的整数下标）
    doc = {
        "asset": {"version": "2.0", "generator": "make_dirty_models.py"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "sample"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": pos}}]}],
        "accessors": [{
            "bufferView": 0, "byteOffset": 0, "componentType": 5126,
            "count": verts, "type": "VEC3", "max": [1.0, 1.0, 0.0], "min": [0.0, 0.0, 0.0],
        }],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": verts * 12,
                         "target": 34962}],
        "buffers": [{"byteLength": verts * 12}],
    }
    if extensions:
        doc["extensionsUsed"] = extensions
    if required:
        doc["extensionsRequired"] = required
    return doc, b"\x00" * (verts * 12)


def main():
    os.makedirs(OUT, exist_ok=True)
    # ① 超面数
    doc, bin_data = simple_doc(40000)
    p1 = os.path.join(OUT, "dirty_over_budget.glb")
    with open(p1, "wb") as f:
        f.write(write_glb(doc, bin_data))
    # ② KTX2 贴图
    doc, bin_data = simple_doc(100, extensions=["KHR_texture_basisu"],
                               required=["KHR_texture_basisu"])
    p2 = os.path.join(OUT, "dirty_ktx2.glb")
    with open(p2, "wb") as f:
        f.write(write_glb(doc, bin_data))
    for p in (p1, p2):
        print("生成", os.path.relpath(p), os.path.getsize(p), "bytes")


if __name__ == "__main__":
    main()
