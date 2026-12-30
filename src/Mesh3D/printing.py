# -*- coding: utf-8 -*-
"""printing.py — 打印级格式：3MF 与分件 STL（一律以**毫米**为模型单位）。

为什么不满足于已有 STL：
  * 标准 binary STL 不存单位，切片软件一律按 mm 解释；本仓场景是米，
    直接导出会得到 1/1000 的模型 —— 这里显式换算并在返回值里写清单位。
  * STL 也不带颜色/部件/排版。3MF 才有 unit 属性、object 列表（分件）
    与 build item 的摆放变换，是交付打印的正当格式。
  * 分件 STL 用于"打印后拼装"：一个 15 m 的楼不可能整块打印。

所有写出函数都可被本模块的 read_* 读回，tests/unit/test_mesh3d.py 与
tests/unit/test_print3d.py 就是靠这个做自洽校验（不靠"生成成功"）。
"""

from __future__ import annotations

import math
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

M3_TO_MM3 = 1e9
NS3D = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"


def _out(path: str | Path) -> Path:
    p = Path(path)
    if str(p.parent) not in ("", ".") and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _esc(s: Any) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def scale_to_mm(scene: Dict[str, Any]) -> float:
    unit = scene.get("units", "m")
    if unit == "mm":
        return 1.0
    if unit == "m":
        return 1000.0
    raise ValueError(f"scene.units 只能是 m 或 mm，收到 {unit!r}")


def unit_scale(scene_unit: str, target_unit: str) -> float:
    """场景单位 -> 目标单位的比例（先统一到米，再到目标，避免两次乘 1000 的老错）。"""
    per = {"m": 1.0, "mm": 0.001}
    if scene_unit not in per:
        raise ValueError(f"scene.units 只能是 m 或 mm，收到 {scene_unit!r}")
    if target_unit not in per:
        raise ValueError(f"目标单位只能是 m 或 mm，收到 {target_unit!r}")
    to_m = 1.0 if scene_unit == "m" else 0.001
    return to_m / per[target_unit]


def transform_matrix(tx: float = 0.0, ty: float = 0.0, tz: float = 0.0,
                      rot_z_deg: float = 0.0, scale: float = 1.0) -> List[float]:
    """3MF 的 3x4 行主序矩阵（12 个数）；平移在 m03/m13/m23。"""
    a = math.radians(rot_z_deg)
    c, s = math.cos(a), math.sin(a)
    return [c * scale, -s * scale, 0.0, tx,
            s * scale, c * scale, 0.0, ty,
            0.0, 0.0, 1.0 * scale, tz]


def _hex(color: Sequence[float]) -> str:
    return "#%02X%02X%02X" % tuple(int(round(255 * min(1.0, max(0.0, c)))) for c in color[:3])


# ------------------------------------------------------------------ 3MF
def write_3mf(scene: Dict[str, Any], path: str | Path,
              items: Optional[List[Dict[str, Any]]] = None,
              title: str = "ai-revit print",
              metadata: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """scene -> 3MF（unit="millimeter"）。

    items 每项 {"node_index": i, "translate_mm": [x,y,z], "rot_z_deg": deg, "scale": s}；
    省略时就原地摆放（只做单位换算，不加变换）。
    """
    k = scale_to_mm(scene)
    nodes = scene["nodes"]
    use_items: List[Dict[str, Any]] = items if items is not None else [
        {"node_index": i, "translate_mm": [0.0, 0.0, 0.0], "rot_z_deg": 0.0, "scale": 1.0}
        for i in range(len(nodes))]

    palette = sorted({_hex(n.get("color", (0.7, 0.7, 0.7))) for n in nodes})
    pid_of = {c: 90000 + i for i, c in enumerate(palette)}

    obj_xml: List[str] = []
    total_v = total_t = 0
    for i, n in enumerate(nodes):
        verts = [[c * k for c in p] for p in n["vertices"]]
        vs = "".join(f'<vertex x="{v[0]:.6f}" y="{v[1]:.6f}" z="{v[2]:.6f}"/>' for v in verts)
        ts = "".join(f'<triangle v1="{n["indices"][j]}" v2="{n["indices"][j + 1]}" '
                     f'v3="{n["indices"][j + 2]}"/>' for j in range(0, len(n["indices"]), 3))
        pid = pid_of[_hex(n.get("color", (0.7, 0.7, 0.7)))]
        obj_xml.append(f'<object id="{i + 1}" type="model" name="{_esc(n["id"])}" '
                       f'pid="{pid}" pgroup="0">'
                       f'<mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh></object>')
        total_v += len(verts)
        total_t += len(n["indices"]) // 3

    mats = "".join(f'<material id="{pid_of[c]}" name="{c}" color="{c}"/>' for c in palette)
    base = (f'<basematerials id="90000">{mats}</basematerials>' if palette else "")

    build_xml = []
    for it in use_items:
        ni = int(it["node_index"])
        if not 0 <= ni < len(nodes):
            raise IndexError(f"node_index 越界: {ni}")
        t = it.get("translate_mm") or [0.0, 0.0, 0.0]
        tr = transform_matrix(float(t[0]), float(t[1]), float(t[2]),
                             float(it.get("rot_z_deg", 0.0)), float(it.get("scale", 1.0)))
        build_xml.append(f'<item objectid="{ni + 1}" transform="'
                         + " ".join(f"{v:.6f}" for v in tr) + '"/>')

    meta_xml = "".join(f'<metadata name="{_esc(mk)}">{_esc(mv)}</metadata>'
                       for mk, mv in (metadata or {}).items())
    model = ('<?xml version="1.0" encoding="UTF-8"?>'
             f'<model unit="millimeter" xml:lang="en-US" xmlns="{NS3D}">'
             f'<metadata name="Title">{_esc(title)}</metadata>'
             '<metadata name="Application">ai-revit src/Mesh3D/printing.py</metadata>'
             f'{meta_xml}'
             f'<resources>{"".join(obj_xml)}{base}</resources>'
             f'<build>{"".join(build_xml)}</build></model>')

    # group 元素必须在 object 之前？3MF 无强制顺序要求，但 basematerials 需带 pid 引用；
    # 这里用 object.pid 指向 material id（3MF 规范允许 pid 指向 material 或 basematerials）。
    content_types = ('<?xml version="1.0" encoding="UTF-8"?>'
                     f'<Types xmlns="{NS_CT}">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
                     '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<Relationships xmlns="{NS_PKG}">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            '</Relationships>')

    out = _out(path)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
    return {"format": "3mf", "files": [str(out)], "units": "millimeter",
            "objects": len(nodes), "build_items": len(use_items), "materials": len(palette),
            "vertices": total_v, "triangles": total_t, "bytes": out.stat().st_size}


def read_3mf(path: str | Path) -> Dict[str, Any]:
    """解析 3MF（自检/测试用）：单位、对象与三角形、build 变换、包结构。"""
    ns = {"m": NS3D}
    with zipfile.ZipFile(str(path)) as z:
        entries = z.namelist()
        model = z.read("3D/3dmodel.model").decode("utf-8")
        rels = z.read("_rels/.rels").decode("utf-8")
        ct = z.read("[Content_Types].xml").decode("utf-8")
    root = ET.fromstring(model)
    objects: List[Dict[str, Any]] = []
    for o in root.findall("m:resources/m:object", ns):
        mesh = o.find("m:mesh", ns)
        verts = [[float(v.get("x")), float(v.get("y")), float(v.get("z"))]
                 for v in (mesh.findall("m:vertices/m:vertex", ns) if mesh is not None else [])]
        tris = [(int(t.get("v1")), int(t.get("v2")), int(t.get("v3")))
                for t in (mesh.findall("m:triangles/m:triangle", ns) if mesh is not None else [])]
        objects.append({"id": o.get("id"), "name": o.get("name"), "type": o.get("type"),
                        "pid": o.get("pid"), "vertices": verts, "triangles": tris})
    build = [{"objectid": int(b.get("objectid")),
              "transform": [float(x) for x in (b.get("transform") or "").split()]}
             for b in root.findall("m:build/m:item", ns)]
    materials = [{"id": m.get("id"), "name": m.get("name"), "color": m.get("color")}
                 for m in root.findall("m:resources/m:basematerials/m:material", ns)]
    meta = {e.get("name"): (e.text or "") for e in root.findall("m:metadata", ns)}
    return {"units": root.get("unit"), "metadata": meta, "title": meta.get("Title"),
            "objects": objects, "build": build, "materials": materials, "entries": entries,
            "rels_ok": "3dmanufacturing/2013/01/3dmodel" in rels,
            "ct_ok": "3dmanufacturing-3dmodel+xml" in ct}


# ------------------------------------------------------------------ 分件 STL
def write_stl_parts(scene: Dict[str, Any], out_dir: str | Path, prefix: str = "part",
                    unit: str = "mm") -> List[Dict[str, Any]]:
    """每个部件一个 binary STL（默认 mm），用于分件打印后拼装。"""
    k = unit_scale(scene.get("units", "m"), unit)
    d = _out(Path(out_dir) / "_placeholder.txt").parent
    out: List[Dict[str, Any]] = []
    for i, n in enumerate(scene["nodes"]):
        v, ii = n["vertices"], n["indices"]
        buf = bytearray()
        buf += f"ai-revit {_esc(n['id'])} [{n['kind']}]".encode("ascii", "replace")[:79]
        buf = buf.ljust(80, b"\0")
        buf += struct.pack("<I", len(ii) // 3)
        for t in range(0, len(ii), 3):
            a, b, c = ([v[ii[t + j]][ax] * k for ax in range(3)] for j in range(3))
            e1 = [b[ax] - a[ax] for ax in range(3)]
            e2 = [c[ax] - a[ax] for ax in range(3)]
            cr = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2],
                  e1[0] * e2[1] - e1[1] * e2[0]]
            ln = math.sqrt(sum(x * x for x in cr)) or 1.0
            buf += struct.pack("<3f", *(x / ln for x in cr))
            for p in (a, b, c):
                buf += struct.pack("<3f", *p)
            buf += struct.pack("<H", 0)
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(n["id"]))
        fp = d / f"{prefix}_{i + 1:02d}_{name}.stl"
        fp.write_bytes(bytes(buf))
        out.append({"file": str(fp), "id": n["id"], "kind": n["kind"], "mark": n["mark"],
                    "level": n.get("level"), "triangles": len(ii) // 3,
                    "unit": unit, "bytes": fp.stat().st_size})
    return out


def read_stl(path: str | Path) -> Dict[str, Any]:
    """读回 STL（binary 或 ascii）：三角形数与包围盒（文件里数值的单位即写入时的单位）。"""
    raw = Path(path).read_bytes()
    if raw[:5] == b"solid" and b"facet normal" in raw[:512]:
        txt = raw.decode("utf-8", "replace")
        pts = [tuple(float(x) for x in m) for m in
               re.findall(r"vertex\s+(-?[\d.eE+]+)\s+(-?[\d.eE+]+)\s+(-?[\d.eE+]+)", txt)]
        return {"ascii": True, "triangles": txt.count("facet normal"),
                "min": _mn(pts), "max": _mx(pts), "points": pts}
    n = struct.unpack("<I", raw[80:84])[0]
    pts = []
    for i in range(n):
        off = 84 + 50 * i
        vals = struct.unpack("<9f", raw[off + 12:off + 48])
        pts += [vals[0:3], vals[3:6], vals[6:9]]
    return {"ascii": False, "triangles": n, "min": _mn(pts), "max": _mx(pts), "points": pts}


def _mn(pts: Sequence[Sequence[float]]) -> List[float]:
    return [min(p[i] for p in pts) for i in range(3)] if pts else [0.0, 0.0, 0.0]


def _mx(pts: Sequence[Sequence[float]]) -> List[float]:
    return [max(p[i] for p in pts) for i in range(3)] if pts else [0.0, 0.0, 0.0]


# ------------------------------------------------------------------ 床幅分件
def _fits_mm(size, build):
    x, y, z = size
    return z <= build[2] and ((x <= build[0] and y <= build[1])
                              or (y <= build[0] and x <= build[1]))


def split_mesh_to_fit(verts_mm, tri, build_mm, depth=0, max_depth=8, max_pieces=64):
    """把毫米坐标的网格递归 bisect 到每块都放得进 build_mm。

    返回 (pieces, failures)：
      pieces    = [{"vertices","indices"}]，每块都通过水密性检查；
      failures  = [{"reason","depth"}]，盖面失败或超过深度/块数上限时记录，
                  **对应几何不会出现在 pieces 里**——不产出看着闭合实则漏水的零件，
                  也不静默留下一个超床幅的原件。
    """
    from .mesh_clip import clip_mesh
    from .tessellate import edge_manifold

    mn = [min(v[i] for v in verts_mm) for i in range(3)]
    mx = [max(v[i] for v in verts_mm) for i in range(3)]
    size = [mx[i] - mn[i] for i in range(3)]
    if _fits_mm(size, build_mm):
        return ([{"vertices": verts_mm, "indices": tri}] if edge_manifold(tri)
                else []), ([] if edge_manifold(tri) else [{"reason": "not_manifold", "depth": depth}])
    if depth >= max_depth:
        return [], [{"reason": "max_depth", "depth": depth}]
    axis = max(range(3), key=lambda i: size[i])
    cut = mn[axis] + size[axis] / 2.0
    lo, hi = clip_mesh(verts_mm, tri, axis, cut)
    pieces, failures = [], []
    for p in (lo, hi):
        if not p["tri"] or p["empty"]:
            continue
        if not p["cap_ok"]:
            failures.append({"reason": "cap_failed", "depth": depth + 1})
            continue
        ps, fs = split_mesh_to_fit(p["verts"], p["tri"], build_mm, depth + 1,
                                   max_depth, max_pieces)
        pieces.extend(ps)
        failures.extend(fs)
        if len(pieces) > max_pieces:
            return [], [{"reason": "too_many_pieces", "depth": depth}]
    return pieces, failures


def split_scene_to_fit(scene, build_mm, out_dir, prefix="split", max_pieces=64):
    """场景 -> 逐节点床幅分件，写出分件 STL 并返回报告（不改原 scene）。

    scene 单位按 `scene["units"]`（m / mm）换算到毫米后切割，写出单位固定 mm。
    报告字段全部为实测值：每节点的分块数、体积守恒相对误差、水密与失败原因。
    """
    from pathlib import Path as _P
    from .tessellate import edge_manifold, mesh_volume


    k = unit_scale(scene.get("units", "m"), "mm")
    d = _P(out_dir)
    rows, total_pieces, total_fail = [], 0, 0
    sub_nodes, sub_ids = [], []
    for i, n in enumerate(scene["nodes"]):
        v_mm = [[c * k for c in v] for v in n["vertices"]]
        tri = list(n["indices"])
        if not tri:
            continue
        mn = [min(v[a] for v in v_mm) for a in range(3)]
        mx = [max(v[a] for v in v_mm) for a in range(3)]
        size = [round(mx[a] - mn[a], 3) for a in range(3)]
        if _fits_mm(size, build_mm):
            rows.append({"id": n["id"], "mark": n.get("mark"), "size_mm": size,
                        "action": "as_is", "pieces": 1, "dropped": False,
                        "watertight": edge_manifold(tri), "volume_rel": 0.0,
                        "failures": []})
            continue
        base = abs(mesh_volume(v_mm, tri))
        pieces, failures = split_mesh_to_fit(v_mm, tri, build_mm, max_pieces=max_pieces)
        # 关键：0 块绝不等于成功。`all([])` 为 True、空求和为 0 都会把
        # 「一块都没切出来」伪装成「全部水密且体积守恒」，必须显式区分。
        rel = None
        if pieces and base > 1e-9:
            tot = sum(abs(mesh_volume(p["vertices"], p["indices"])) for p in pieces)
            rel = abs(tot - base) / base
        # 守恒门禁：分件后总体积必须回到原件体积，否则这套分件是坏的，
        # **一块都不写出**。实测存在「几何看着闭合、体积差 99.6%」的情况，
        # 若只按水密性放行就会把坏 STL 交给下游。
        if pieces and base > 1e-9 and rel is not None and rel > 1e-6:
            failures.append({"reason": "volume_not_conserved", "depth": 0,
                             "rel": round(rel, 6)})
            pieces = []
            rel = None
        for j, p in enumerate(pieces):
            nid = f"{n['id']}#s{j + 1}"
            sub_nodes.append({"id": nid, "kind": n.get("kind"), "mark": n.get("mark"),
                              "level": n.get("level"), "vertices": p["vertices"],
                              "indices": p["indices"]})
            sub_ids.append(nid)
        total_pieces += len(pieces)
        total_fail += len(failures)
        rows.append({"id": n["id"], "mark": n.get("mark"), "size_mm": size,
                    "action": "split", "pieces": len(pieces),
                    "dropped": len(pieces) == 0,
                    "volume_rel": None if rel is None else round(rel, 8),
                    "watertight": (bool(pieces)
                                   and all(edge_manifold(p["indices"]) for p in pieces)),
                    "failures": failures})
    written = []
    if sub_nodes:
        d.mkdir(parents=True, exist_ok=True)
        sub = {"units": "mm", "nodes": sub_nodes}
        written = write_stl_parts(sub, d, prefix=prefix, unit="mm")
    return {"build_mm": list(build_mm), "rows": rows,
            "oversized_nodes": sum(1 for r in rows if r["action"] == "split"),
            "pieces_written": len(sub_nodes), "files": written,
            "failed_pieces": total_fail,
            "note": "分件仅额外产出 split_*.stl 与报告；原 scene 与既有产物不受影响"}
