"""GLB 文件体检（2026-10-22）
================================================================================
为什么要有这个：模型资产页的"上传"还没做（那是 P0-b），但**验收判据已经定好了**：
  · 三角形数超预算（3 万）→ 拒
  · 贴图用了 KTX2/Basis 压缩 → 拒，并给出"请改用 PNG/JPEG 后重新导出"
  · 文件太大（>30MB）→ 拒
这三条**必须在上传那一刻判**，不能等到渲染时：
  · 渲染时才报错 = 客户看到白屏 + 控制台英文报错，还要来找我们
  · 超面数 = 现场机器卡死，排查成本极高

只读 GLB 的头部与 JSON 块，**不解码网格数据** —— 所以对 30MB 的文件也是毫秒级。

GLB 结构（规范）：12 字节头 + 若干 chunk
  头：magic 'glTF'(0x46546C67) | version | length
  chunk：length | type | data     type 0x4E4F534A = 'JSON'，0x004E4942 = 'BIN'
"""

import json
import struct

#: 三角形数上限（与精度级预算一致：单模型 ≤ 3 万面）
MAX_TRIANGLES = 30000
#: 文件大小上限
MAX_BYTES = 30 * 1024 * 1024
#: 我们不解析的贴图压缩扩展（当前不接 KTX2 解码器）
UNSUPPORTED_EXTENSIONS = {"KHR_texture_basisu"}

_GL_MAGIC = 0x46546C67
_CHUNK_JSON = 0x4E4F534A


def inspect_glb(data: bytes, max_triangles=MAX_TRIANGLES, max_bytes=MAX_BYTES):
    try:
        return _inspect_glb(data, max_triangles, max_bytes)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, struct.error):
        return {'ok': False, 'triangles': None, 'size_bytes': len(data), 'extensions': [],
                'issues': [{'code': 'invalid_structure', 'message': 'GLB 数据结构无效或访问器损坏'}]}


def _inspect_glb(data: bytes, max_triangles=MAX_TRIANGLES, max_bytes=MAX_BYTES):
    """体检一个 .glb。**不抛异常**，所有问题都收集进 issues。

    返回：
        {
          "ok": bool,            # 是否通过全部检查
          "triangles": int|None, # 三角形数（数不出来就是 None）
          "size_bytes": int,
          "extensions": [...],   # 用到的扩展
          "issues": [{"code":..., "message":...}],
        }
    """
    issues = []
    size = len(data)

    if size < 12:
        return {"ok": False, "triangles": None, "size_bytes": size,
                "extensions": [],
                "issues": [{"code": "not_glb",
                            "message": "不是有效的 .glb 文件（长度不足 12 字节）"}]}

    magic, version, _length = struct.unpack_from("<III", data, 0)
    if magic != _GL_MAGIC:
        return {"ok": False, "triangles": None, "size_bytes": size,
                "extensions": [],
                "issues": [{"code": "not_glb",
                            "message": "不是 .glb 文件（魔数不对）"}]}

    if version != 2 or _length != size:
        return {'ok': False, 'triangles': None, 'size_bytes': size, 'extensions': [],
                'issues': [{'code': 'invalid_header', 'message': '仅支持完整的 GLB 2.0 文件，请重新导出'}]}
    # 找 JSON 块
    doc = None
    off = 12
    while off + 8 <= size:
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        if off + clen > size:
            break
        if ctype == _CHUNK_JSON:
            try:
                doc = json.loads(data[off:off + clen].decode("utf-8"))
            except Exception:
                issues.append({"code": "bad_json",
                               "message": "GLB 的 JSON 块解析失败（文件可能已损坏）"})
            break
        off += clen + ((4 - clen % 4) % 4)   # chunk 按 4 字节对齐

    if doc is None:
        issues.append({"code": "no_json_chunk",
                       "message": "GLB 里没有 JSON 块（文件不完整或不是 glTF 二进制）"})

    triangles = None
    extensions = []
    if doc is not None:
        extensions = list(doc.get("extensionsUsed") or [])
        required = list(doc.get("extensionsRequired") or [])
        # 三角形数：优先数网格的索引（÷3），没有索引就用位置数（÷3）
        # ⚠ glTF 里 indices / POSITION 都是**访问器下标**（整数），
        #   真正的数量在 accessors[i].count。直接把下标当数量会把 1 个面的模型
        #   算成 0 个三角形 —— 那会让"超面数"这条守卫对所有模型都失效。
        accessors = doc.get("accessors") or []

        def acc_count(idx):
            if not isinstance(idx, int) or not (0 <= idx < len(accessors)):
                return 0
            return int(accessors[idx].get("count") or 0)

        acc = 0
        for mesh in doc.get("meshes") or []:
            for prim in mesh.get("primitives") or []:
                if "indices" in prim:
                    acc += acc_count(prim["indices"]) // 3
                else:
                    acc += acc_count(prim.get("attributes", {}).get("POSITION")) // 3
        triangles = acc

        # ① 贴图压缩扩展（两种声明都算：used / required）
        for ext in set(extensions) | set(required):
            if ext in UNSUPPORTED_EXTENSIONS:
                issues.append({
                    "code": "ktx2_not_supported",
                    "message": "该模型使用 KTX2/Basis 压缩贴图，当前版本不支持。"
                               "请在导出时把贴图改为 PNG/JPEG 后重新导出。",
                })

    # ② 三角形预算
    if triangles is not None and triangles > max_triangles:
        issues.append({
            "code": "tri_over_budget",
            "message": f"三角形数 {triangles} 超过预算 {max_triangles}"
                       f"（单模型上限；请减面或改用 LOD）。",
        })

    # ③ 文件大小
    if size > max_bytes:
        issues.append({
            "code": "too_large",
            "message": f"文件 {size / 1024 / 1024:.1f}MB 超过上限 "
                       f"{max_bytes / 1024 / 1024:.0f}MB。",
        })

    return {"ok": not issues, "triangles": triangles, "size_bytes": size,
            "extensions": extensions, "issues": issues}
