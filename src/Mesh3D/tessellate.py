# -*- coding: utf-8 -*-
"""tessellate.py — AI 产物（语义模型 / model.json）-> 3D 网格场景。

这是"AI 产物转 3D 建模"的核心一步：语义层只到"构件 + 参数"为止
（墙轴线+厚+洞口、管段中心线+截面），本模块把它变成**可直接渲染/打印的三角网格**，
单位米（glTF 契约单位），并与 geomspec 的解析体积互相对账。

做法与取舍
----------
* 墙：沿轴按洞口边界切成若干竖板，每块竖板再沿高度扣除洞口区间
  -> 得到**互不重叠的长方体集合**，等价于对贯通洞口做精确布尔差，
     所以网格体积 = 解析净体积（tests 里逐件断言，误差 <1e-9）。
     非贯通（sill+height > 层高 或 端距为负）不会被静默忽略，会进 scene["warnings"]。
* 管段：圆截面->正棱柱近似（SEGMENTS_CIRCLE 段），矩形截面->长方体；
  与 IFC 里的 IfcExtrudedAreaSolid 是同一中心线/同一截面，只是离散化。
* 房间：bounded_by 轴网环闭合棱柱；楼板：外包盒。二者是近似体积，标 approximate=true。
* 每个 node 带 semantic 载荷（mark / kind / system / level / volume_mm3 / material），
  3D 里点选即可回指构件与 Revit ElementId 计划 —— 这就是 AI 产物 ↔ 模型的双向锚点。

不做的事
--------
* 不做曲面/弧墙（语义层没有）；不做 CSG 通用布尔（用可精确分解的轴对齐长方体替代）；
* 不做贴图/UV（manifest 里带 material 语义色，viewer 用顶点色/面色）。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.IFCPipeline import geomspec  # noqa: E402

MM_TO_M = 0.001
SEGMENTS_CIRCLE = 32        # 圆截面棱柱近似段数：内接正多边形体积偏差 ≈ 2π²/(3N²)，N=32 -> 0.64%
EPS = 1e-12

KIND_COLOR = {
    "wall": (0.72, 0.70, 0.66),
    "door": (0.55, 0.32, 0.16),
    "window": (0.55, 0.75, 0.85),
    "slab": (0.55, 0.55, 0.58),
    "room": (0.30, 0.55, 0.85),
    "duct": (0.85, 0.55, 0.15),
    "pipe": (0.20, 0.60, 0.45),
    "tray": (0.85, 0.75, 0.20),
    "beam": (0.45, 0.40, 0.55),
}


# ------------------------------------------------------------------ 图元生成
def box(center: Sequence[float], size: Sequence[float],
        angle_rad: float = 0.0) -> Tuple[List[List[float]], List[int]]:
    """轴对齐（或绕 Z 旋转 angle_rad）长方体：8 顶点 / 12 三角面（右手外向）。"""
    hx, hy, hz = [abs(s) / 2.0 for s in size]
    u = [math.cos(angle_rad), math.sin(angle_rad), 0.0]
    v = [-math.sin(angle_rad), math.cos(angle_rad), 0.0]
    w = [0.0, 0.0, 1.0]
    verts: List[List[float]] = []
    for ix in (0, 1):
        for iy in (0, 1):
            for iz in (0, 1):
                sx, sy, sz = (-1.0, 1.0)[ix], (-1.0, 1.0)[iy], (-1.0, 1.0)[iz]
                verts.append([center[0] + sx * hx * u[0] + sy * hy * v[0] + sz * hz * w[0],
                              center[1] + sx * hx * u[1] + sy * hy * v[1] + sz * hz * w[1],
                              center[2] + sx * hx * u[2] + sy * hy * v[2] + sz * hz * w[2]])

    def i(ix: int, iy: int, iz: int) -> int:
        return (ix * 2 + iy) * 2 + iz

    idx = [i(0, 0, 1), i(0, 1, 1), i(1, 1, 1), i(0, 0, 1), i(1, 1, 1), i(1, 0, 1),
           i(0, 0, 0), i(1, 0, 0), i(1, 1, 0), i(0, 0, 0), i(1, 1, 0), i(0, 1, 0),
           i(0, 0, 0), i(0, 1, 0), i(0, 1, 1), i(0, 0, 0), i(0, 1, 1), i(0, 0, 1),
           i(1, 0, 0), i(1, 0, 1), i(1, 1, 1), i(1, 0, 0), i(1, 1, 1), i(1, 1, 0),
           i(0, 0, 0), i(0, 0, 1), i(1, 0, 1), i(0, 0, 0), i(1, 0, 1), i(1, 0, 0),
           i(0, 1, 0), i(1, 1, 0), i(1, 1, 1), i(0, 1, 0), i(1, 1, 1), i(0, 1, 1)]
    return verts, orient_outward(verts, idx)


def prism(ring: Sequence[Sequence[float]], z0: float, z1: float) -> Tuple[List[List[float]], List[int]]:
    """竖直棱柱：底面多边形（任意凸/简单多边形，绕序自动纠正）+ 高。"""
    poly = [list(p[:2]) for p in ring]
    if signed_area(poly) < 0:
        poly = list(reversed(poly))
    n = len(poly)
    verts = [[p[0], p[1], z0] for p in poly] + [[p[0], p[1], z1] for p in poly]
    idx: List[int] = []
    for k in range(1, n - 1):  # 底面（法向 -Z）
        idx += [0, k + 1, k]
    top0 = n
    for k in range(1, n - 1):  # 顶面（法向 +Z）
        idx += [top0, top0 + k, top0 + k + 1]
    for k in range(n):  # 侧面
        a, b = k, (k + 1) % n
        idx += [a, b, b + n, a, b + n, a + n]
    return verts, orient_outward(verts, idx)


def cylinder(a: Sequence[float], b: Sequence[float], radius: float,
             segments: int = SEGMENTS_CIRCLE) -> Tuple[List[List[float]], List[int]]:
    """正棱柱近似的圆柱（段数越多越接近；与 IFC 的 IfcCircleProfileDef 同一中心线）。"""
    axis = [b[i] - a[i] for i in range(3)]
    length = math.sqrt(sum(x * x for x in axis))
    if length < EPS:
        raise ValueError("圆柱长度为零")
    d = [x / length for x in axis]
    ref = [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0]
    dot = sum(ref[i] * d[i] for i in range(3))
    xaxis = norm([ref[i] - dot * d[i] for i in range(3)])
    yaxis = cross(d, xaxis)
    verts: List[List[float]] = []
    for cap in (0, 1):
        base = [a[i] + d[i] * length * cap for i in range(3)]
        for k in range(segments):
            t = 2.0 * math.pi * k / segments
            verts.append([base[i] + radius * (math.cos(t) * xaxis[i] + math.sin(t) * yaxis[i])
                          for i in range(3)])
        verts.append(list(base))  # 盖中心点
    n = verts.__len__()
    c0, c1 = segments, 2 * segments + 1  # 两端中心索引
    idx: List[int] = []
    for k in range(segments):
        kn = (k + 1) % segments
        idx += [k, kn, c0]                      # 底盖（法向 -d）
        idx += [segments + 1 + kn, segments + 1 + k, c1]  # 顶盖
        idx += [k, kn, segments + 1 + kn, k, segments + 1 + kn, segments + 1 + k]
    return verts, orient_outward(verts, idx)


def norm(v: Sequence[float]) -> List[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n > EPS else [1.0, 0.0, 0.0]


def cross(a: Sequence[float], b: Sequence[float]) -> List[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def signed_area(poly: Sequence[Sequence[float]]) -> float:
    n = len(poly)
    return sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1]
               for i in range(n)) / 2.0


def orient_outward(verts: List[List[float]], indices: List[int]) -> List[int]:
    """把每个三角形翻成法向朝外（相对于部件质心）。

    这些图元都是**凸**的（长方体/棱柱/圆柱近似），质心判据可靠。
    手写绕序很容易侧面对、盖子反 —— 那样有符号体积会部分抵消，
    体积看起来"小三倍"却不报错，所以这里统一自动定向，不靠人记绕序。
    """
    if not verts:
        return indices
    cx = sum(v[0] for v in verts) / len(verts)
    cy = sum(v[1] for v in verts) / len(verts)
    cz = sum(v[2] for v in verts) / len(verts)
    out: List[int] = []
    for k in range(0, len(indices), 3):
        a, b, c = (verts[indices[k]], verts[indices[k + 1]], verts[indices[k + 2]])
        e1 = [b[i] - a[i] for i in range(3)]
        e2 = [c[i] - a[i] for i in range(3)]
        n = cross(e1, e2)
        mx = (a[0] + b[0] + c[0]) / 3.0 - cx
        my = (a[1] + b[1] + c[1]) / 3.0 - cy
        mz = (a[2] + b[2] + c[2]) / 3.0 - cz
        if n[0] * mx + n[1] * my + n[2] * mz < 0:
            out += [indices[k], indices[k + 2], indices[k + 1]]
        else:
            out += [indices[k], indices[k + 1], indices[k + 2]]
    return out


# ------------------------------------------------------------------ 网格度量
def mesh_volume(verts: Sequence[Sequence[float]], indices: Sequence[int]) -> float:
    """带符号体积之和（散度定理），返回绝对值：单位与顶点坐标一致（这里是米）。"""
    total = 0.0
    for k in range(0, len(indices), 3):
        a, b, c = (verts[indices[k]], verts[indices[k + 1]], verts[indices[k + 2]])
        total += (a[0] * (b[1] * c[2] - b[2] * c[1])
                  - a[1] * (b[0] * c[2] - b[2] * c[0])
                  + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return abs(total)


def mesh_area(verts: Sequence[Sequence[float]], indices: Sequence[int]) -> float:
    total = 0.0
    for k in range(0, len(indices), 3):
        a, b, c = verts[indices[k]], verts[indices[k + 1]], verts[indices[k + 2]]
        e1 = [b[i] - a[i] for i in range(3)]
        e2 = [c[i] - a[i] for i in range(3)]
        cr = cross(e1, e2)
        total += math.sqrt(sum(x * x for x in cr)) / 2.0
    return total


def signed_volume(verts: Sequence[Sequence[float]], indices: Sequence[int]) -> float:
    total = 0.0
    for k in range(0, len(indices), 3):
        a, b, c = verts[indices[k]], verts[indices[k + 1]], verts[indices[k + 2]]
        total += (a[0] * (b[1] * c[2] - b[2] * c[1])
                  - a[1] * (b[0] * c[2] - b[2] * c[0])
                  + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return total


def degenerate_triangles(verts: Sequence[Sequence[float]], indices: Sequence[int],
                        eps: float = 1e-12) -> int:
    """零面积三角形数量。切片软件遇到它会直接报错或产生破面。"""
    n = 0
    for k in range(0, len(indices), 3):
        a, b, c = verts[indices[k]], verts[indices[k + 1]], verts[indices[k + 2]]
        cr = cross([b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)])
        if math.sqrt(sum(x * x for x in cr)) <= eps:
            n += 1
    return n


def node_bbox(verts: Sequence[Sequence[float]]) -> Dict[str, Any]:
    if not verts:
        return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]}
    mn = [min(v[i] for v in verts) for i in range(3)]
    mx = [max(v[i] for v in verts) for i in range(3)]
    return {"min": mn, "max": mx, "size": [mx[i] - mn[i] for i in range(3)]}


def vertex_normals(verts: Sequence[Sequence[float]], indices: Sequence[int]) -> List[List[float]]:
    """面积加权的平滑顶点法向（glTF NORMAL / STL 面法向都由它派生）。"""
    acc = [[0.0, 0.0, 0.0] for _ in verts]
    for k in range(0, len(indices), 3):
        a, b, c = verts[indices[k]], verts[indices[k + 1]], verts[indices[k + 2]]
        cr = cross([b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)])
        for vi in (indices[k], indices[k + 1], indices[k + 2]):
            acc[vi] = [acc[vi][i] + cr[i] for i in range(3)]
    return [norm(v) if any(abs(x) > 0 for x in v) else [0.0, 0.0, 1.0] for v in acc]


def edge_manifold(indices: Sequence[int]) -> bool:
    """水密性：每条无向边恰被 2 个三角形使用（逐部件判定，非焊接顶点）。"""
    counts: Dict[Tuple[int, int], int] = {}
    for k in range(0, len(indices), 3):
        tri = indices[k:k + 3]
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            key = (min(a, b), max(a, b))
            counts[key] = counts.get(key, 0) + 1
    return all(v == 2 for v in counts.values())


# ------------------------------------------------------------------ 场景构建
def _wall_nodes(w: Dict[str, Any], warnings: List[str]) -> List[Dict[str, Any]]:
    """墙 -> 互不重叠长方体集合（贯通洞口的精确分解）。"""
    L, T, H = w["length_mm"], w["thickness_mm"], w["height_mm"]
    axis, mid, elev = w["axis"], w["center"], float(w.get("elevation_mm", 0.0))

    def place(dist_mm: float, thick_mm: float, zc_rel_mm: float) -> List[float]:
        # 局部 (沿轴 dist, 法向 0, 相对本层底的 z) -> 世界坐标（mm）。
        # 竖向必须加 elevation_mm：geomspec 的洞口 center 是绝对坐标，
        # 而这里的竖板 z 是按本层 0..H 算的，漏加就会把 2F 墙放到 1F。
        s = dist_mm - L / 2.0
        return [mid[0] + s * axis[0], mid[1] + s * axis[1], elev + zc_rel_mm]

    cuts = []
    for c in w["cuts"]:
        d0, d1 = c["dist_mm"], c["dist_mm"] + c["width_mm"]
        z0, z1 = c["sill_mm"], c["sill_mm"] + c["height_mm"]
        if d0 < -EPS or d1 > L + EPS or z1 > H + EPS or z0 < -EPS:
            warnings.append(f"{w['mark']}/{c['mark']}: 洞口超出墙体范围，未从网格中扣除")
            continue
        cuts.append((max(d0, 0.0), min(d1, L), max(z0, 0.0), min(z1, H), c))
    nodes: List[Dict[str, Any]] = []
    edges = sorted({0.0, L} | {x for c in cuts for x in (c[0], c[1])})
    for e0, e1 in zip(edges, edges[1:]):
        if e1 - e0 < 1e-6:
            continue
        band = sorted([(c[2], c[3]) for c in cuts if c[0] <= e0 + 1e-6 and c[1] >= e1 - 1e-6])
        z = 0.0
        for z0, z1 in band:
            if z0 - z > 1e-6:
                nodes.append(("seg", [(e0 + e1) / 2.0, 0.0, (z + z0) / 2.0], [e1 - e0, T, z0 - z]))
            z = max(z, z1)
        if H - z > 1e-6:
            nodes.append(("seg", [(e0 + e1) / 2.0, 0.0, (z + H) / 2.0], [e1 - e0, T, H - z]))
    out = []
    for k, (tag, local, size) in enumerate(nodes):
        center = place(local[0], size[1], local[2])
        verts, idx = box([c * MM_TO_M for c in center], [s * MM_TO_M for s in size], w["angle_rad"])
        out.append({
            "id": f"{w['mark']}#{k}", "kind": "wall", "mark": w["mark"], "part": k,
            "prim": {"type": "box", "center": center, "size": size,
                     "angle_rad": w["angle_rad"]},
            "material": w.get("material"), "level": w["level"],
            "color": KIND_COLOR["wall"],
            "vertices": verts, "indices": idx,
            "volume_m3": mesh_volume(verts, idx),
            "semantic": {"type": "wall", "mark": w["mark"], "length_mm": L,
                         "thickness_mm": T, "height_mm": H, "cuts": len(w["cuts"])},
        })
    return out


def frame(a: Sequence[float], b: Sequence[float]) -> Tuple[List[float], List[float], List[float], float]:
    """(方向 d, 截面局部 x, 截面局部 y, 长度)，均为单位/实测长度，坐标系与顶点一致。"""
    axis = [b[i] - a[i] for i in range(3)]
    length = math.sqrt(sum(x * x for x in axis))
    if length < EPS:
        raise ValueError("段长度为零")
    d = [x / length for x in axis]
    ref = [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0]
    dot = sum(ref[i] * d[i] for i in range(3))
    x = norm([ref[i] - dot * d[i] for i in range(3)])
    y = cross(d, x)
    return d, x, y, length


def swept_box(a: Sequence[float], b: Sequence[float], width: float,
               height: float) -> Tuple[List[List[float]], List[int]]:
    """沿任意方向 a->b 扫掠 width x height 矩形：8 顶点 / 12 三角形（外向绕序）。"""
    d, x, y, length = frame(a, b)
    mid = [(a[i] + b[i]) / 2.0 for i in range(3)]
    hw, hh, hl = width / 2.0, height / 2.0, length / 2.0
    verts = []
    for ix in (0, 1):
        for iy in (0, 1):
            for iz in (0, 1):
                sx, sy, sz = (-1.0, 1.0)[ix], (-1.0, 1.0)[iy], (-1.0, 1.0)[iz]
                verts.append([mid[i] + sx * hw * x[i] + sy * hh * y[i] + sz * hl * d[i]
                              for i in range(3)])

    def i(ix: int, iy: int, iz: int) -> int:
        return (ix * 2 + iy) * 2 + iz

    idx = [i(0, 0, 1), i(0, 1, 1), i(1, 1, 1), i(0, 0, 1), i(1, 1, 1), i(1, 0, 1),
           i(0, 0, 0), i(1, 0, 0), i(1, 1, 0), i(0, 0, 0), i(1, 1, 0), i(0, 1, 0),
           i(0, 0, 0), i(1, 0, 0), i(1, 0, 1), i(0, 0, 0), i(1, 0, 1), i(0, 0, 1),
           i(0, 1, 0), i(0, 1, 1), i(1, 1, 1), i(0, 1, 0), i(1, 1, 1), i(1, 1, 0),
           i(0, 0, 0), i(0, 0, 1), i(0, 1, 1), i(0, 0, 0), i(0, 1, 1), i(0, 1, 0),
           i(1, 0, 0), i(1, 1, 0), i(1, 1, 1), i(1, 0, 0), i(1, 1, 1), i(1, 0, 1)]
    return verts, orient_outward(verts, idx)


def _tube_nodes(t: Dict[str, Any]) -> Dict[str, Any]:
    a = [v * MM_TO_M for v in t["a"]]
    b = [v * MM_TO_M for v in t["b"]]
    sec = t["section"]
    if sec["shape"] == "circle":
        r = sec["diameter_mm"] / 2.0 * MM_TO_M
        verts, idx = cylinder(a, b, r)
        solid = "cylinder"
    else:
        verts, idx = swept_box(a, b, sec["width_mm"] * MM_TO_M, sec["height_mm"] * MM_TO_M)
        solid = "swept_box"
    return {
        "id": t["mark"], "kind": t["kind"], "mark": t["mark"], "part": 0,
        "prim": {"type": "swept", "a": t["a"], "b": t["b"], "section": t["section"]},
        "material": t.get("system"), "level": t["level"], "solid": solid,
        "color": KIND_COLOR.get(t["kind"], (0.6, 0.6, 0.6)),
        "vertices": verts, "indices": idx, "volume_m3": mesh_volume(verts, idx),
        "semantic": {"type": t["kind"], "mark": t["mark"], "system": t.get("system"),
                     "length_mm": t["length_mm"], "section": sec,
                     "insulation_mm": t["insulation_mm"],
                     "requires_human_decision": True},
    }


def clip_polygon(poly: Sequence[Sequence[float]], axis: int, value: float,
                 keep: str = "below") -> List[List[float]]:
    """Sutherland-Hodgman 单侧裁剪（axis=0/1，keep=below/above）。给分件切割用。

    非凸多边形被一条直线切分时结果是多个多边形，这里只返回**主连通块**，
    并在调用处标注 approximate —— 语义层的房间环都是矩形，实际不会触发该退化情况。
    """
    def inside(p): return p[axis] <= value if keep == "below" else p[axis] >= value
    def inter(p, q):
        dp = q[axis] - p[axis]
        if abs(dp) < 1e-12:
            return list(p)
        t = (value - p[axis]) / dp
        return [p[i] + t * (q[i] - p[i]) for i in range(3) if i < 2] + [0.0]
    out: List[List[float]] = []
    n = len(poly)
    for i in range(n):
        cur, nxt = list(poly[i]), list(poly[(i + 1) % n])
        if len(cur) < 2:
            cur = cur + [0.0] * (2 - len(cur))
        if len(nxt) < 2:
            nxt = nxt + [0.0] * (2 - len(nxt))
        ci, ni = inside(cur), inside(nxt)
        if ci:
            out.append(cur[:2] + [cur[2] if len(cur) > 2 else 0.0])
        if ci != ni:
            out.append(inter(cur[:2], nxt[:2])[:2] + [cur[2] if len(cur) > 2 else 0.0])
    return [[p[0], p[1]] + ([p[2]] if len(p) > 2 else []) for p in out]


def build_scene(model: Dict[str, Any], segments: int = SEGMENTS_CIRCLE,
                unit: str = "m") -> Dict[str, Any]:
    """model.json 的裸模型 -> 3D 场景。

    unit="m"（渲染/IFC 习惯）或 "mm"（**3D 打印习惯**：STL/3MF/切片软件默认毫米）。
    从 m 切到 mm 只是整体乘以 1000 并写进 scene["units"]，
    顶点生成逻辑只有一套 —— 避免出现"渲染用米、打印用毫米"两份会漂移的代码。
    """
    if unit not in ("m", "mm"):
        raise ValueError("unit 只能是 m 或 mm")
    k = 1.0 if unit == "m" else 1000.0
    spec = geomspec.build_spec(model)
    # 越界洞口由 geomspec 统一拒绝（不进 cuts），这里把它的警告原样带进 scene；
    # 网格分块与解析体积因此对越界洞口是同一个口径：都不扣减。
    warnings: List[str] = list(spec.get("warnings", []))
    nodes: List[Dict[str, Any]] = []
    for w in spec["walls"]:
        nodes += _wall_nodes(w, warnings)
    for t in spec["tubes"]:
        n = _tube_nodes(t)
        nodes.append(n)
    for r in spec["rooms"]:
        if not r["closed"] or not r["ring"]:
            warnings.append(f"房间 {r['mark']} 未闭合，跳过网格生成")
            continue
        ring_m = [[p[0] * MM_TO_M, p[1] * MM_TO_M] for p in r["ring"]]
        verts, idx = prism(ring_m, r["aabb"]["min"][2] * MM_TO_M,
                           (r["aabb"]["min"][2] + r["height_mm"]) * MM_TO_M)
        nodes.append({"id": r["mark"], "kind": "room", "mark": r["mark"], "part": 0,
                      "prim": {"type": "prism", "ring": r["ring"],
                               "z0": r["aabb"]["min"][2], "z1": r["aabb"]["min"][2] + r["height_mm"]},
                      "material": "space", "level": r["level"], "solid": "prism",
                      "color": KIND_COLOR["room"], "alpha": 0.18,
                      "vertices": verts, "indices": idx, "volume_m3": mesh_volume(verts, idx),
                      "approximate": True,
                      "semantic": {"type": "room", "name": r["mark"],
                                   "bounded_by": r["bounded_by"],
                                   "footprint_area_mm2": r["footprint_area_mm2"]}})
    for sl in spec["slabs"]:
        bb = sl["aabb"]
        center = [(bb["min"][0] + bb["max"][0]) / 2.0, (bb["min"][1] + bb["max"][1]) / 2.0,
                  (bb["min"][2] + bb["max"][2]) / 2.0]
        size = [bb["max"][0] - bb["min"][0], bb["max"][1] - bb["min"][1], sl["thickness_mm"]]
        verts, idx = box([c * MM_TO_M for c in center], [s * MM_TO_M for s in size], 0.0)
        nodes.append({"id": sl["mark"], "kind": "slab", "mark": sl["mark"], "part": 0,
                      "prim": {"type": "box", "center": center, "size": size, "angle_rad": 0.0},
                      "material": sl.get("material"), "level": sl["level"], "solid": "box",
                      "color": KIND_COLOR["slab"], "vertices": verts, "indices": idx,
                      "volume_m3": mesh_volume(verts, idx), "approximate": True,
                      "semantic": {"type": "slab", "mark": sl["mark"],
                                   "thickness_mm": sl["thickness_mm"]}})
    # 洞口作为独立薄体（门窗），便于 3D 里点选回指 /place_openings 的 items
    for w in spec["walls"]:
        for c in w["cuts"]:
            center = [c["center"][0], c["center"][1], c["center"][2]]
            size = [c["width_mm"], w["thickness_mm"], c["height_mm"]]  # 与 to_ifc 的洞口薄体同尺寸
            verts, idx = box([x * MM_TO_M for x in center], [s * MM_TO_M for s in size],
                             w["angle_rad"])
            nodes.append({"id": c["mark"], "kind": c["type"], "mark": c["mark"], "part": 0,
                          "prim": {"type": "box", "center": center, "size": size,
                                   "angle_rad": w["angle_rad"]},
                          "material": c.get("family") or "", "level": w["level"], "solid": "box",
                          "color": KIND_COLOR[c["type"]], "vertices": verts, "indices": idx,
                          "volume_m3": mesh_volume(verts, idx),
                          "semantic": {"type": c["type"], "mark": c["mark"], "host_wall": w["mark"],
                                       "distFromStart_mm": c["dist_mm"], "sill_mm": c["sill_mm"],
                                       "width_mm": c["width_mm"], "height_mm": c["height_mm"],
                                       "family": c.get("family")}})

    # 单位换算 + 每个部件补齐打印/渲染要用的度量（法向、朝向、面积、包围盒、退化面）
    for n in nodes:
        n["vertices"] = [[c * k for c in p] for p in n["vertices"]]
        n["volume_unit_m3"] = round(n["volume_m3"], 9)
        n["volume_total_units"] = round(n["volume_m3"] * (k ** 3), 6)
        n["surface_units2"] = round(mesh_area(n["vertices"], n["indices"]), 6)
        n["bbox"] = node_bbox(n["vertices"])
        n["outward"] = signed_volume(n["vertices"], n["indices"]) > 0
        n["degenerate_triangles"] = degenerate_triangles(n["vertices"], n["indices"])
        n["manifold"] = edge_manifold(n["indices"])
        n["normals"] = vertex_normals(n["vertices"], n["indices"])
    vol_key = "volume_mm3" if unit == "mm" else "volume_m3"
    for n in nodes:
        n["volume_" + ("mm3" if unit == "mm" else "m3")] = n["volume_total_units"]
    bbox = _nodes_bbox(nodes)
    stats = {
        "nodes": len(nodes),
        "vertices": sum(len(n["vertices"]) for n in nodes),
        "triangles": sum(len(n["indices"]) // 3 for n in nodes),
        "volume_unit_total": round(sum(n["volume_total_units"] for n in nodes
                                       if n["kind"] != "room"), 6),
        # 兼容旧字段名（run_mesh3d 与既有测试在读）
        "volume_m3_total": round(sum(n["volume_m3"] for n in nodes if n["kind"] != "room"), 6),
        "surface_units2_total": round(sum(n["surface_units2"] for n in nodes
                                          if n["kind"] != "room"), 6),
        "watertight_all": all(n["manifold"] for n in nodes),
        "outward_all": all(n["outward"] for n in nodes),
        "degenerate_triangles": sum(n["degenerate_triangles"] for n in nodes),
        "unit": unit,
    }
    _ = vol_key
    return {
        "format": "ai-revit.scene/1",
        "units": unit, "up_axis": "Z",
        "source": {"project": model.get("meta", {}).get("name"), "semantic_unit": "mm",
                   "converter": "src/Mesh3D/tessellate.py"},
        "bbox": bbox, "stats": stats, "nodes": nodes, "warnings": warnings,
    }


def _nodes_bbox(nodes: List[Dict[str, Any]]) -> Dict[str, Any]:
    pts = [p for n in nodes for p in n["vertices"]]
    if not pts:
        return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]}
    mn = [min(p[i] for p in pts) for i in range(3)]
    mx = [max(p[i] for p in pts) for i in range(3)]
    return {"min": mn, "max": mx, "size": [mx[i] - mn[i] for i in range(3)]}


def scene_from_document(doc: Dict[str, Any], segments: int = SEGMENTS_CIRCLE,
                        unit: str = "m") -> Dict[str, Any]:
    """接受 s1_compile 的整份 model.json（含 model 字段）或裸模型。"""
    return build_scene(doc.get("model", doc), segments=segments, unit=unit)
