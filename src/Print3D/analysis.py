# -*- coding: utf-8 -*-
"""analysis.py — 可打印性校核 + 分件 + 耗材估算（打印方案唯一判定入口）。

每一项判定都有物理依据，不做"看起来能打印"的乐观输出：

  幅面 fit        缩放后的部件包围盒 vs 机型成型空间（分件规则见 split_plan）
  最小特征 thin   缩放后的最薄尺寸 vs max(2×喷嘴, 2×层厚) —— 1:100 时 200mm 墙只剩 2mm，
                  比两层壁还薄，切片会得到破面，所以这是 blocker 不是建议
  悬垂 supports   朝下面（外法向 z<0）且**不贴在床面上**的面积占比，超过阈值需要支撑
  稳定性 stability 底面接触面积/高度：细长竖块（接触比过小）打印中易被刮掉
  耗材 material   外壳（perimeters×nozzle）+ 填充（infill）体积 × 密度，
                  耗时用挤出速率推 —— 都是**工程估算**，不是切片结果，误差 ±30%

分件规则 split_plan：默认 element（一个构件一件，墙体由多块并成一体）；
tile 模式把每块单独成件，打印后拼 — 适合超过幅面的长构件与薄墙运输。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

MM_PER_M = 1000.0


# ------------------------------------------------------------------ 网格度量
def tri_area(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> float:
    e1 = [b[i] - a[i] for i in range(3)]
    e2 = [c[i] - a[i] for i in range(3)]
    cr = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2],
          e1[0] * e2[1] - e1[1] * e2[0]]
    return math.sqrt(sum(x * x for x in cr)) / 2.0


def mesh_metrics(verts: Sequence[Sequence[float]], indices: Sequence[int],
                 unit_per_mm: float = 1.0) -> Dict[str, Any]:
    """网格度量（换算到毫米）：带符号体积、外表面积、包围盒、退化三角形数。

    unit_per_mm = 顶点单位 -> mm 的系数（scene 是 m 时 = 1000，是 mm 时 = 1）。
    体积用**带符号四面体之和再取绝对值**：逐三角形取绝对值会把原点侧的
    贡献重复计入，虚高数倍（这个错我自己犯过一次，被读回测试抓到）。
    """
    vmin = [math.inf] * 3
    vmax = [-math.inf] * 3
    area = 0.0
    signed = 0.0
    degen = 0
    for t in range(0, len(indices), 3):
        tri = []
        for v in (indices[t], indices[t + 1], indices[t + 2]):
            p = verts[v]
            q = [p[0] * unit_per_mm, p[1] * unit_per_mm, p[2] * unit_per_mm]
            tri.append(q)
            for ax in range(3):
                vmin[ax] = min(vmin[ax], q[ax])
                vmax[ax] = max(vmax[ax], q[ax])
        a, b, c = tri
        e1 = [b[ax] - a[ax] for ax in range(3)]
        e2 = [c[ax] - a[ax] for ax in range(3)]
        cr = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0]]
        ar = math.sqrt(sum(x * x for x in cr)) / 2.0
        area += ar
        if ar <= 1e-12:
            degen += 1
        signed += (a[0] * (b[1] * c[2] - b[2] * c[1])
                   - a[1] * (b[0] * c[2] - b[2] * c[0])
                   + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    if not math.isfinite(vmin[0]):
        vmin = [0.0, 0.0, 0.0]
        vmax = [0.0, 0.0, 0.0]
    return {"volume_mm3": abs(signed), "signed_volume_mm3": signed, "surface_mm2": area,
            "degenerate": degen,
            "bbox": {"min": vmin, "max": vmax},
            "size_mm": [vmax[ax] - vmin[ax] for ax in range(3)]}


def support_metrics(verts: Sequence[Sequence[float]], indices: Sequence[int],
                    unit_per_mm: float, support_angle_deg: float,
                    layer_mm: float) -> Dict[str, float]:
    """朝下面积中"不贴床"的那部分 = 需要支撑的投影面积。"""
    zmin = min(v[2] for v in verts) * unit_per_mm if verts else 0.0
    lim = math.cos(math.radians(max(0.0, min(89.0, support_angle_deg))))
    down_total = down_support = 0.0
    for t in range(0, len(indices), 3):
        a = [verts[indices[t + 0]][i] * unit_per_mm for i in range(3)]
        b = [verts[indices[t + 1]][i] * unit_per_mm for i in range(3)]
        c = [verts[indices[t + 2]][i] * unit_per_mm for i in range(3)]
        e1 = [b[i] - a[i] for i in range(3)]
        e2 = [c[i] - a[i] for i in range(3)]
        cr = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0]]
        ar = math.sqrt(sum(x * x for x in cr)) / 2.0
        if ar <= 0:
            continue
        nz = cr[2] / (2.0 * ar)
        zc = (a[2] + b[2] + c[2]) / 3.0
        if nz <= -lim:                      # 面向下，且不是床面那一层
            down_total += ar
            if zc > zmin + layer_mm * 1.5:
                down_support += max(0.0, ar * (-nz))   # 越平越需要支撑，按法向加权
    return {"down_area_mm2": round(down_total, 2),
            "support_area_mm2": round(down_support, 2)}


def rotate_z(verts: Sequence[Sequence[float]], deg: float) -> List[List[float]]:
    if deg % 360 == 0:
        return [[v[0], v[1], v[2]] for v in verts]
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return [[v[0] * c - v[1] * s, v[0] * s + v[1] * c, v[2]] for v in verts]


def tilt_x90(verts: Sequence[Sequence[float]]) -> List[List[float]]:
    """躺倒：绕 X 轴 90°（把竖直长墙放平），再抬到 z=0。"""
    out = [[v[0], -v[2], v[1]] for v in verts]
    dz = min(p[2] for p in out)
    return [[p[0], p[1], p[2] - dz] for p in out]


# ------------------------------------------------------------------ 分件
def part_from_node(node: Dict[str, Any], scene_units: str = "m",
                   mode: str = "element") -> Dict[str, Any]:
    """把一个语义构件转成打印件描述（几何 + 语义 + 建议摆放）。"""
    verts = node["vertices"]
    idx = node["indices"]
    unit_per_mm = 1.0 if scene_units == "mm" else MM_PER_M
    m = mesh_metrics(verts, idx, unit_per_mm)
    size = m["size_mm"]
    # 摆放建议：细长件（长/最短边 > 3）躺平打印更快更稳；薄板立放会翘边
    ratio = max(size) / max(min(size), 1e-6)
    if ratio > 3.0 and min(size) < 30.0:
        lying = tilt_x90(verts) if node["kind"] in ("wall", "slab", "door", "window") else None
        orient = {"prefer": "lay_flat" if lying else "as_modelled",
                  "note": "细长件躺平：接触面积大、无悬垂，但需要后续粘接"}
    else:
        orient = {"prefer": "as_modelled", "note": "比例接近，按模型姿态打印"}
    return {
        "part_id": node["id"], "kind": node["kind"], "mark": node["mark"],
        "level": node.get("level"), "material_group": node.get("material"),
        "source_units": scene_units,
        "triangles": len(idx) // 3,
        "as_modelled": {"size_mm": [round(x, 3) for x in size],
                        "volume_mm3": round(m["volume_mm3"], 3),
                        "surface_mm2": round(m["surface_mm2"], 3),
                        "bbox": m["bbox"], "watertight": _manifold(idx),
                        "outward": m["signed_volume_mm3"] > 0},
        "orientation": orient, "semantic": node.get("semantic", {}), "color": node.get("color"),
        "vertices": verts, "indices": idx,
    }


def _manifold(idx: Sequence[int]) -> bool:
    seen: Dict[Tuple[int, int], int] = {}
    for t in range(0, len(idx), 3):
        for x, y in ((idx[t], idx[t + 1]), (idx[t + 1], idx[t + 2]), (idx[t + 2], idx[t])):
            k = (min(x, y), max(x, y))
            seen[k] = seen.get(k, 0) + 1
    return all(v == 2 for v in seen.values())


def scale_part(part: Dict[str, Any], scale: float) -> Dict[str, Any]:
    upm = MM_PER_M if part["source_units"] == "m" else 1.0
    sized = [x * scale for x in part["as_modelled"]["size_mm"]]
    vol = part["as_modelled"]["volume_mm3"] * (scale ** 3)
    area = part["as_modelled"]["surface_mm2"] * (scale ** 2)
    return {**part, "as_modelled": {**part["as_modelled"],
                                    "size_mm": [round(x, 3) for x in sized]},
            "printed_size_mm": [round(x, 3) for x in sized],
            "printed_volume_mm3": round(vol, 3), "printed_surface_mm2": round(area, 3)}


# ------------------------------------------------------------------ 校核
def analyze_part(part: Dict[str, Any], prof: Dict[str, Any]) -> Dict[str, Any]:
    size = part["printed_size_mm"]
    build = prof["build_mm"]
    issues: List[Dict[str, Any]] = []
    mf = prof["min_feature_mm"]
    thinnest = min(size) if size else 0.0
    if thinnest < mf:
        issues.append({"severity": "blocker", "kind": "too_thin",
                       "detail": f"最薄边 {thinnest:.2f}mm < 可打印最小特征 {mf:.2f}mm"
                                 f"（喷嘴 {prof['nozzle_mm']}mm / 层厚 {prof['layer_mm']}mm）",
                       "fix": "加大比例、换 0.2mm 喷嘴、或把该构件与相邻构件合并打印"})
    over = [axis for axis in range(3) if size[axis] > build[axis]]
    if over:
        issues.append({"severity": "blocker", "kind": "does_not_fit",
                       "detail": "缩放后 " + "×".join(f"{x:.0f}" for x in size) +
                                 f" mm 超出 {prof['printer_name']} 成型空间 " +
                                 "×".join(str(int(b)) for b in build) + " mm",
                       "fix": "用 --split 让分件沿最长轴切成多块，或换大幅面机型"})
    if not part["as_modelled"]["watertight"]:
        issues.append({"severity": "blocker", "kind": "not_watertight",
                       "detail": "网格不是封闭流形体，切片会得到破面",
                       "fix": "检查 Mesh3D 的长方体分解（本仓墙件按构造应为水密）"})
    if not part["as_modelled"]["outward"]:
        issues.append({"severity": "blocker", "kind": "inward_normals",
                       "detail": "面片朝内（带符号体积为负），切片会反转实体",
                       "fix": "调用 Mesh3D.orient_outward"})
    base_area = size[0] * size[1]
    stability = base_area / max(size[2], 1e-6)
    if size[2] > 3 * max(size[0], size[1]) and stability < 40:
        issues.append({"severity": "warn", "kind": "tall_thin",
                       "detail": f"高 {size[2]:.0f}mm 而底面积仅 {base_area:.0f}mm²，立着打印易被刮倒",
                       "fix": "改躺平打印（orientation.prefer=lay_flat）或加底板"})
    area_scaled = part["printed_surface_mm2"]
    sp = support_metrics(part["vertices"], part["indices"],
                         (MM_PER_M if part["source_units"] == "m" else 1.0) * prof["scale"],
                         prof["support_angle_deg"], prof["layer_mm"])
    ratio = sp["support_area_mm2"] / max(area_scaled, 1e-9)
    sp["support_ratio"] = round(ratio, 4)
    if ratio > 0.15:
        issues.append({"severity": "warn", "kind": "supports_advised",
                       "detail": f"需支撑投影 ≈{sp['support_area_mm2']:.0f}mm²"
                                 f"（占打印表面积 {ratio:.0%}，判据 support_angle_deg="
                                 f"{prof['support_angle_deg']}）",
                       "fix": "旋转摆放/加底板；光固化必须加支撑"})
    return {"issues": issues, "support": sp, "blockers": [i for i in issues if i["severity"] == "blocker"],
            "warnings": [i for i in issues if i["severity"] == "warn"]}


def estimate_consumption(part: Dict[str, Any], prof: Dict[str, Any]) -> Dict[str, Any]:
    """外壳 + 填充的工程估算（±30%，非切片实测）。"""
    v = part["printed_volume_mm3"]
    sa = part["printed_surface_mm2"]
    if v <= 0:
        return {"printed_volume_mm3": 0.0, "mass_g": 0.0, "est_minutes": 0.0,
                "model": "zero-volume"}
    shell_t = prof["perimeters"] * prof["nozzle_mm"]
    shell_v = min(v, sa * shell_t * 0.5)          # 0.5：近似只算一半表面积为壁厚贡献
    interior = max(v - shell_v, 0.0)
    printed = shell_v + interior * prof["infill"]
    mass = printed * prof["density_g_cm3"] / 1000.0
    rate = prof["extrude_mm3_per_s"] or 8.0
    minutes = printed / rate / 60.0 * 1.15         # +15% 空驶/换层
    return {"printed_volume_mm3": round(printed, 2), "mass_g": round(mass, 2),
            "est_minutes": round(minutes, 1),
            "model": f"shell {shell_t:.2f}mm × {prof['perimeters']} perimeters"
                     f" + infill {prof['infill']:.0%}, density {prof['density_g_cm3']}g/cm³,"
                     f" extrude {rate}mm³/s"}


def analyze_piece(piece: Dict[str, Any], prof: Dict[str, Any],
                  chosen: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """针对 pieces.build_piece 的输出做打印校核（毫米、已按比例缩放）。"""
    size = piece["bbox"]["size"]
    issues: List[Dict[str, Any]] = []
    mf = prof["min_feature_mm"]
    thinnest = min(size) if size else 0.0
    if thinnest and thinnest < mf:
        issues.append({"severity": "blocker", "kind": "too_thin",
                       "detail": f"最薄边 {thinnest:.2f}mm < 最小可打印特征 {mf:.2f}mm"
                                 f"（喷嘴 {prof['nozzle_mm']} / 层厚 {prof['layer_mm']}）",
                       "fix": "加大比例或换更细喷嘴；此件在此比例下无法成型"})
    if not piece["manifold"]:
        issues.append({"severity": "blocker", "kind": "not_watertight",
                       "detail": "网格不是封闭流形体，切片会失败",
                       "fix": "检查 tessellate 的长方体分解（本仓按构造应为水密）"})
    if not piece["outward"]:
        issues.append({"severity": "blocker", "kind": "inward_normals",
                       "detail": "面片朝内（带符号体积<0），切片会反转实体",
                       "fix": "Mesh3D.tessellate.orient_outward"})
    if piece.get("degenerate"):
        issues.append({"severity": "warn", "kind": "degenerate_triangles",
                       "detail": f"{piece['degenerate']} 个零面积三角形",
                       "fix": "检查图元退化参数（零长管/零厚板）"})
    build = prof["build_mm"]
    if chosen and not chosen.get("fits", True):
        issues.append({"severity": "blocker", "kind": "does_not_fit",
                       "detail": f"打印尺寸 {size[0]:.1f}×{size[1]:.1f}×{size[2]:.1f}mm "
                                 f"超出 {prof['printer_name']} 的 "
                                 + "×".join(str(int(b)) for b in build) + "mm",
                       "fix": "提高拆分数量、降低比例或换大幅面机型"})
    if size and size[2] > max(size[0], size[1]) * 4:
        issues.append({"severity": "warn", "kind": "tall_thin_stability",
                       "detail": f"高 {size[2]:.1f}mm 而底面仅 {size[0]:.1f}×{size[1]:.1f}mm，立着打印易脱板",
                       "fix": "用 orient.pick_orientation(prefer='sturdy') 改躺平"})
    sup = (chosen or {}).get("support_ratio", 0.0)
    if sup > 0.15:
        issues.append({"severity": "warn", "kind": "supports_advised",
                       "detail": f"需支撑面积占打印表面积 {sup:.0%}",
                       "fix": "换姿态（见 alternatives）或准备支撑去除"})
    return {"issues": issues, "blockers": [i for i in issues if i["severity"] == "blocker"],
            "warnings": [i for i in issues if i["severity"] == "warn"],
            "min_feature_mm": round(thinnest, 3)}


# ------------------------------------------------------------------ 分件（过长拆分）
def split_plan(parts: List[Dict[str, Any]], prof: Dict[str, Any],
               granularity: str = "element", allow_split: bool = True,
               gap_mm: float = 2.0) -> Dict[str, Any]:
    """决定打印件清单：沿最长轴把超幅面构件拆成若干段，只给出**区间**。

    返回 {"parts": [...], "split_needed": bool, "gap_mm": float, "note": str}。

    现状（2026-12-30 核对，见下）：
      * 本函数**当前未被任何调用点使用**；实际在跑的分件是
        `Print3D/pieces.split_prim`（在 `pieces.py` 内以
        `nxt.extend(split_prim(sp, axis, need))` 调用）。
      * 本函数只产出 `{"axis","count"}` 区间，**不做几何切割**。
      * 几何落实分两层：
        - 图元级：`Print3D/pieces.split_prim`，仅支持 `box` / `swept`；
        - **网格级：`Mesh3D/mesh_clip.clip_part(verts, tri, axis, count)`**，
          用于裸三角网格（外部生成工具产出的 mesh），含切口盖面与可定向保证。
      * 历史备注：此处曾写「几何由 run_print3d 用 clip_part 落实」而该函数
        当时并不存在；现已在 `Mesh3D` 下真正实现，指向有效。
      * 已知边界：`clip_part` 对截面复杂（多环/非凸带孔）的切口会显式返回
        `ok=False, reason="cap_failed"`，**不产出看似闭合实则漏水的零件**；
        在 sand3d 数据集抽样的超床幅网格上递归分件成功率约 68.8%。
    """
    build = prof["build_mm"]
    out: List[Dict[str, Any]] = []
    for p in parts:
        size = p["printed_size_mm"]
        axis = max(range(3), key=lambda i: size[i])
        need = math.ceil(size[axis] / max(build[axis] - gap_mm, 1.0)) if allow_split else 1
        if need <= 1:
            out.append({**p, "splits": None, "granularity": granularity})
            continue
        if granularity == "element":
            # 墙体这类由多块长方体组成的构件，改为按 tile 出件最直观
            out.append({**p, "splits": {"axis": axis, "count": need}, "granularity": "tiles"})
        else:
            out.append({**p, "splits": {"axis": axis, "count": need}, "granularity": granularity})
    return {"parts": out, "split_needed": any(x.get("splits") for x in out),
            "gap_mm": gap_mm, "note": "拆分沿包围盒最长轴，仅给出区间；图元级落实见 pieces.split_prim"
                "（仅 box/swept），网格级落实见 Mesh3D.mesh_clip.clip_part"}
