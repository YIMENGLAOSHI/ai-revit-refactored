# -*- coding: utf-8 -*-
"""s2 / to_ifc 共用的解析几何（纯函数、无第三方依赖、单位一律 mm、坐标 Z-up）。

单一真相：s2_shapes.py 出的碰撞体和 to_ifc.py 出的 IFC 几何都必须走这里，
否则两条路径会各自漂移（本项目阶段二的验收正是依赖"同一模型的两条独立几何路径互相对账"）。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

MM_TO_M = 0.001
DEFAULT_LEVEL = {"elevation": 0.0, "height": 3000.0}
#: 洞口越界判据的容差（mm）：与 tessellate._wall_nodes 的 EPS 同量级，避免浮点噪声制造假越界。
BOUNDS_EPS = 1e-6


def _unit(v: Sequence[float]) -> List[float]:
    n = math.sqrt(sum(x * x for x in v))
    if n < 1e-12:
        raise ValueError("零向量无法归一化")
    return [x / n for x in v]


def _cross(a: Sequence[float], b: Sequence[float]) -> List[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def level_of(el: Dict[str, Any], levels: Dict[str, Any]) -> Tuple[str, float, float]:
    """(level_name, elevation_mm, height_mm)；构件缺标高时用第一层。"""
    name = str(el.get("level") or (next(iter(levels)) if levels else "1F"))
    info = levels.get(name) or DEFAULT_LEVEL
    return name, float(info.get("elevation", 0.0)), float(info.get("height", 3000.0))


def opening_within_wall(wall_length_mm: float, wall_height_mm: float,
                        op: Dict[str, Any]) -> bool:
    """洞口是否完整落在宿主墙内：沿轴 0..墙长、竖向 0..层高，且宽/高为正。

    这是"能不能扣减"的唯一判据：validator 用它报 blocker，本模块用它决定是否扣体积，
    所以不会出现"解析体积扣了、网格跳过了"的口径分裂（曾因此多扣 0.3 m³）。
    越界洞口一律**拒绝**（不裁剪、不扣减），由上层按 blocker 处理。
    """
    dist, width = float(op["dist"]), float(op["width"])
    sill, height = float(op["sill"]), float(op["height"])
    return (width > 0.0 and height > 0.0
            and dist >= -BOUNDS_EPS and dist + width <= wall_length_mm + BOUNDS_EPS
            and sill >= -BOUNDS_EPS and sill + height <= wall_height_mm + BOUNDS_EPS)


def walls(model: Dict[str, Any]) -> List[Dict[str, Any]]:
    levels = model.get("levels") or {}
    out: List[Dict[str, Any]] = []
    for el in model.get("elements", []):
        if el.get("type") != "wall":
            continue
        lvl, elev, hgt = level_of(el, levels)
        sx, sy = float(el["start"][0]), float(el["start"][1])
        ex, ey = float(el["end"][0]), float(el["end"][1])
        start = [sx, sy, elev]
        dx, dy = ex - sx, ey - sy
        length = math.sqrt(dx * dx + dy * dy)
        if length < 1e-9:
            raise ValueError(f"墙 {el.get('mark')} 轴线长度为零")
        u = _unit([dx, dy, 0.0])
        v = _unit(_cross([0.0, 0.0, 1.0], u))
        thickness = float(el["thickness"])
        cuts: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []
        for op in el.get("openings", []):
            ow, oh = float(op["width"]), float(op["height"])
            d0 = float(op["dist"])
            if not opening_within_wall(length, hgt, op):
                # 越界洞口不进 cuts：to_ifc 的布尔差、s2 的 shapes、tessellate 的分块、
                # 加工清单与图纸全部按 cuts 迭代，因此一处拒绝处处拒绝。
                rejected.append({
                    "mark": op["mark"], "wall": el["mark"], "type": op["type"],
                    "family": op.get("family", ""),
                    "dist_mm": d0, "sill_mm": float(op["sill"]), "width_mm": ow, "height_mm": oh,
                })
                continue
            cuts.append({
                "mark": op["mark"], "type": op["type"], "family": op.get("family", ""),
                "dist_mm": d0, "sill_mm": float(op["sill"]), "width_mm": ow, "height_mm": oh,
                # 中心沿墙轴，洞口体积按实际墙厚计（切箱比墙厚，布尔结果只吃掉重叠部分）
                "center": [start[0] + u[0] * (d0 + ow / 2.0), start[1] + u[1] * (d0 + ow / 2.0),
                           elev + float(op["sill"]) + oh / 2.0],
                "volume_mm3": ow * oh * thickness,
            })
        gross = length * thickness * hgt
        void = sum(c["volume_mm3"] for c in cuts)
        out.append({
            "mark": el["mark"], "kind": "wall", "level": lvl, "elevation_mm": elev, "height_mm": hgt,
            "material": el.get("material"), "structural": bool(el.get("structural")),
            "start": start, "end": [float(el["end"][0]), float(el["end"][1]), elev],
            "axis": u, "normal": v, "length_mm": length, "angle_rad": math.atan2(u[1], u[0]),
            "thickness_mm": thickness, "center": [(start[0] + el["end"][0]) / 2.0,
                                                  (start[1] + el["end"][1]) / 2.0,
                                                  elev + hgt / 2.0],
            "gross_volume_mm3": gross, "void_volume_mm3": void, "volume_mm3": gross - void,
            "cuts": cuts, "rejected_cuts": rejected,
        })
    return out


def tubes(model: Dict[str, Any]) -> List[Dict[str, Any]]:
    """直管段：圆（管）或矩形（风管/桥架/梁）。半径取矩形长边一半，偏保守。"""
    levels = model.get("levels") or {}
    out: List[Dict[str, Any]] = []
    for el in model.get("elements", []):
        kind = el.get("type")
        if kind not in ("duct", "pipe", "tray", "beam"):
            continue
        a = [float(v) for v in el["from_pt"]]
        b = [float(v) for v in el["to_pt"]]
        dist = math.dist(a, b)
        if dist < 1e-9:
            raise ValueError(f"{el.get('mark')} 起止点重合")
        ins = float(el.get("insulation", 0.0) or 0.0)
        if kind == "pipe":
            dia = float(el.get("diameter", 0.0)) + 2 * ins
            radius = dia / 2.0
            section = {"shape": "circle", "diameter_mm": dia, "width_mm": dia, "height_mm": dia}
        else:
            size = [float(x) for x in (el.get("size") or [0.0, 0.0])]
            w, h = size[0] + 2 * ins, size[1] + 2 * ins
            radius = max(w, h) / 2.0
            section = {"shape": "rect", "width_mm": w, "height_mm": h}
        area = section_area_mm2(section)
        direction = [c / dist for c in (b[i] - a[i] for i in range(3))]
        out.append({
            "mark": el["mark"], "kind": kind, "system": el.get("system"),
            "level": el.get("level") or level_of(el, levels)[0],
            "a": a, "b": b, "dir": direction, "length_mm": dist,
            "radius_mm": radius, "section": section,
            "insulation_mm": ins, "volume_mm3": area * dist,
            "slope": float(el.get("slope", 0.0) or 0.0),
        })
    return out


def section_area_mm2(section: Dict[str, Any]) -> float:
    if section["shape"] == "circle":
        return math.pi * (section["diameter_mm"] / 2.0) ** 2
    return section["width_mm"] * section["height_mm"]


def _closed_ring(wall_list: List[Dict[str, Any]], tol: float = 1.0) -> Optional[List[List[float]]]:
    """把 bounded_by 的墙轴段串成闭合环（与 validator._chain_walls 同一判据）。"""
    if not wall_list:
        return None
    segs = [([float(w["start"][0]), float(w["start"][1])],
             [float(w["end"][0]), float(w["end"][1])]) for w in wall_list]
    used = [False] * len(segs)
    poly = [list(segs[0][0]), list(segs[0][1])]
    used[0] = True
    while not all(used):
        last = poly[-1]
        matched = False
        for i, (a, b) in enumerate(segs):
            if used[i]:
                continue
            if math.dist(last, a) < tol:
                poly.append(list(b)); used[i] = True; matched = True; break
            if math.dist(last, b) < tol:
                poly.append(list(a)); used[i] = True; matched = True; break
        if not matched:
            return None
    if len(poly) < 4 or math.dist(poly[0], poly[-1]) >= tol:
        return None
    return poly[:-1]


def rooms(model: Dict[str, Any]) -> List[Dict[str, Any]]:
    levels = model.get("levels") or {}
    wmap = {w["mark"]: w for w in walls(model)}
    out: List[Dict[str, Any]] = []
    for room in model.get("rooms", []):
        ws = [wmap[m] for m in room.get("bounded_by", []) if m in wmap]
        if not ws:
            continue
        ring = _closed_ring(ws)
        elev = ws[0]["elevation_mm"]
        hgt = ws[0]["height_mm"]
        xs = [v for w in ws for v in (w["start"][0], w["end"][0])]
        ys = [v for w in ws for v in (w["start"][1], w["end"][1])]
        area = polygon_area(ring) if ring else (max(xs) - min(xs)) * (max(ys) - min(ys))
        out.append({
            "mark": room["name"], "kind": "room", "ring": ring,
            "bounded_by": list(room.get("bounded_by", [])),
            "aabb": {"min": [min(xs), min(ys), elev], "max": [max(xs), max(ys), elev + hgt]},
            "footprint_area_mm2": area, "height_mm": hgt, "volume_mm3": area * hgt,
            "closed": ring is not None, "level": ws[0]["level"],
            "min_area_m2": room.get("min_area"), "wfr_min": room.get("wfr_min"),
        })
    return out


def polygon_area(poly: Sequence[Sequence[float]]) -> float:
    n = len(poly)
    return abs(sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1]
                   for i in range(n))) / 2.0


def slabs(model: Dict[str, Any]) -> List[Dict[str, Any]]:
    levels = model.get("levels") or {}
    ws = walls(model)
    out = []
    if not ws:
        return out
    xs = [v for w in ws for v in (w["start"][0], w["end"][0])]
    ys = [v for w in ws for v in (w["start"][1], w["end"][1])]
    for el in model.get("elements", []):
        if el.get("type") != "slab":
            continue
        lvl, elev, _h = level_of(el, levels)
        th = float(el["thickness"])
        out.append({
            "kind": "slab", "mark": el["mark"], "material": el.get("material"), "level": lvl,
            "thickness_mm": th,
            "aabb": {"min": [min(xs), min(ys), elev - th], "max": [max(xs), max(ys), elev]},
            "footprint_area_mm2": (max(xs) - min(xs)) * (max(ys) - min(ys)),
            "volume_mm3": (max(xs) - min(xs)) * (max(ys) - min(ys)) * th,
        })
    return out


def bbox(model: Dict[str, Any]) -> Dict[str, Any]:
    """实体包围盒（mm）。

    注意这里必须是**含墙高与管半径的实体包盒**，而不是轴网中心线包盒：
    上一版只收了墙端点与管段端点，2F 墙顶与管道直径被漏掉，
    导致 s1/s2 报的 bbox 比 IFC/3D 实际小一层楼（由跨路径对账抓出）。
    """
    pts: List[List[float]] = []
    for w in walls(model):
        u, v = w["axis"], w["normal"]
        hx, hy, hz = w["length_mm"] / 2.0, w["thickness_mm"] / 2.0, w["height_mm"] / 2.0
        cx, cy, cz = w["center"]
        for sx in (-1, 1):
            for sy in (-1, 1):
                for sz in (-1, 1):
                    pts.append([cx + sx * hx * u[0] + sy * hy * v[0],
                                cy + sx * hx * u[1] + sy * hy * v[1],
                                cz + sz * hz])
    for t in tubes(model):
        r = t["radius_mm"]
        for p in (t["a"], t["b"]):
            pts.append([p[0] - r, p[1] - r, p[2] - r])
            pts.append([p[0] + r, p[1] + r, p[2] + r])
    for r in rooms(model):
        pts += [r["aabb"]["min"], r["aabb"]["max"]]
    for s in slabs(model):
        pts += [s["aabb"]["min"], s["aabb"]["max"]]
    if not pts:
        return {}
    mn = [min(p[i] for p in pts) for i in range(3)]
    mx = [max(p[i] for p in pts) for i in range(3)]
    return {"min": mn, "max": mx, "size": [mx[i] - mn[i] for i in range(3)],
            "kind": "solid"}


def levels_map(model: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    raw = model.get("levels") or {}
    if not raw:
        return {"1F": {"elevation": 0.0, "height": 3000.0}}
    return {str(k): {"elevation": float(v.get("elevation", 0.0)),
                     "height": float(v.get("height", 3000.0))} for k, v in raw.items()}


def build_spec(model: Dict[str, Any]) -> Dict[str, Any]:
    """One deterministic geometry document consumed by s2 and to_ifc."""
    walls_, tubes_, rooms_, slabs_ = walls(model), tubes(model), rooms(model), slabs(model)
    rejected = [c for w in walls_ for c in w["rejected_cuts"]]
    return {
        "units": "mm", "up_axis": "Z",
        "levels": levels_map(model),
        "counts": {"walls": len(walls_), "tubes": len(tubes_), "rooms": len(rooms_),
                   "slabs": len(slabs_),
                   "openings": sum(len(w["cuts"]) for w in walls_),
                   "rejected_openings": len(rejected)},
        "walls": walls_, "tubes": tubes_, "rooms": rooms_, "slabs": slabs_,
        "bbox": bbox(model),
        "volume_mm3": {
            "walls_gross": sum(w["gross_volume_mm3"] for w in walls_),
            "walls_void": sum(w["void_volume_mm3"] for w in walls_),
            "walls_net": sum(w["volume_mm3"] for w in walls_),
            "tubes": sum(t["volume_mm3"] for t in tubes_),
            "slabs": sum(s["volume_mm3"] for s in slabs_),
        },
        # 越界洞口：纯几何入口（to_ifc / s2 / tessellate 直接吃 model）也能看到 blocker，
        # 不必等 DSL 侧的 validator 先跑一遍。
        "blockers": [{
            "item": f"洞口 {c['mark']} 越界",
            "measured": {"dist_mm": [c["dist_mm"], c["dist_mm"] + c["width_mm"]],
                         "sill_mm": [c["sill_mm"], c["sill_mm"] + c["height_mm"]],
                         "width_mm": c["width_mm"], "height_mm": c["height_mm"]},
            "required": f"洞口完整落在墙 {c['wall']} 内（沿轴 0..墙长、竖向 0..层高，宽/高 > 0）",
            "severity": "blocker",
            "note": "越界洞口不参与几何扣减；网格与解析体积因此保持一致",
            "code_ref": "几何",
            "requires_human_decision": True,
        } for c in rejected],
        "warnings": [f"{c['wall']}/{c['mark']}: 洞口超出墙体范围，未从几何中扣除"
                     for c in rejected],
    }
