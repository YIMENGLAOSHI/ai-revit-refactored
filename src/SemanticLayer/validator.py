"""Shapely-based architectural & code-compliance constraint validator."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

from src.IFCPipeline.geomspec import level_of, opening_within_wall

MATERIALS: Dict[str, Dict[str, Any]] = {
    "AAC-A5.0": {"kind": "block", "mod": 50, "density": 500},
    "AAC-A3.5": {"kind": "block", "mod": 50, "density": 400},
    "MU10-brick": {"kind": "brick", "mod": 50, "density": 1800},
    "C30": {"kind": "conc", "mod": 50, "density": 2500},
}

AXIS_MOD = 300       # 3M 模数 (GB/T 50001)
DOOR_MIN = 900       # 疏散门最小净宽 mm (GB 50016-2014)
EGRESS_MAX = 22000   # 22 m 近似最大直线疏散距离 mm (GB 50016-2014 表 5.5.17)


def _seg_rect(w: Dict[str, Any]) -> Polygon:
    (x1, y1), (x2, y2) = w["start"], w["end"]
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / length * w["thickness"] / 2.0, dx / length * w["thickness"] / 2.0
    return Polygon(
        [
            (x1 + nx, y1 + ny),
            (x2 + nx, y2 + ny),
            (x2 - nx, y2 - ny),
            (x1 - nx, y1 - ny),
        ]
    )


def _chain_walls(walls: List[Dict[str, Any]], tol: float = 1.0) -> Optional[Polygon]:
    if not walls:
        return None
    segs = [(tuple(w["start"]), tuple(w["end"])) for w in walls]
    used = [False] * len(segs)
    poly = [segs[0][0], segs[0][1]]
    used[0] = True
    while sum(used) < len(segs):
        last = poly[-1]
        matched = False
        for i, (a, b) in enumerate(segs):
            if used[i]:
                continue
            if math.dist(last, a) < tol:
                poly.append(b)
                used[i] = True
                matched = True
                break
            if math.dist(last, b) < tol:
                poly.append(a)
                used[i] = True
                matched = True
                break
        if not matched:
            return None
    if len(poly) < 4 or math.dist(poly[0], poly[-1]) >= tol:
        return None
    return Polygon(poly[:-1])


def _room_area(walls: List[Dict[str, Any]]) -> Optional[Polygon]:
    outer = _chain_walls(walls)
    if outer is None or not outer.is_valid:
        return None
    return outer.difference(unary_union([_seg_rect(w) for w in walls]))


def _door_points(walls: List[Dict[str, Any]]) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for w in walls:
        (x1, y1), (x2, y2) = w["start"], w["end"]
        length = math.hypot(x2 - x1, y2 - y1) or 1.0
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        for o in w.get("openings", []):
            if o["type"] == "door":
                d = o["dist"] + o["width"] / 2.0
                pts.append((x1 + ux * d, y1 + uy * d))
    return pts


def _max_egress(
    room_poly: Polygon, door_pts: List[Tuple[float, float]], step: float = 200.0
) -> Optional[float]:
    if not door_pts:
        return None
    minx, miny, maxx, maxy = room_poly.bounds
    worst = 0.0
    x = minx
    while x <= maxx:
        y = miny
        while y <= maxy:
            p = Point(x, y)
            if room_poly.contains(p):
                worst = max(worst, min(math.hypot(x - dx, y - dy) for dx, dy in door_pts))
            y += step
        x += step
    return worst


def validate_model(model: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Run all 12 architectural/code checks; every issue carries requires_human_decision=True."""
    out: List[Dict[str, Any]] = []

    def add(item: str, measured: Any, required: Any, sev: str, note: str, ref: str) -> None:
        out.append(
            {
                "item": item,
                "measured": measured,
                "required": required,
                "severity": sev,
                "note": note,
                "code_ref": ref,
                "requires_human_decision": True,
            }
        )

    # 1. Mark 唯一性（含主体构件与洞口）
    all_marks = [e["mark"] for e in model.get("elements", [])]
    for e in model.get("elements", []):
        for o in e.get("openings", []):
            all_marks.append(o["mark"])
    if len(all_marks) != len(set(all_marks)):
        add("Mark 唯一性", len(all_marks) - len(set(all_marks)), 0, "blocker", "存在重复 Mark", "内部规则")

    # 2. 轴距 3M 模数
    axes = model.get("axes", {})
    xs = sorted(v[0] for v in axes.values() if v[0] is not None)
    ys = sorted(v[1] for v in axes.values() if v[1] is not None)
    for axis_name, seq in (("横轴", xs), ("纵轴", ys)):
        for a, b in zip(seq, seq[1:]):
            if (b - a) % AXIS_MOD != 0:
                add(
                    f"{axis_name}间距",
                    b - a,
                    AXIS_MOD,
                    "major",
                    f"{a}->{b} 非 {AXIS_MOD} 模数",
                    "GB/T 50001",
                )

    walls = [e for e in model.get("elements", []) if e.get("type") == "wall"]
    levels = model.get("levels") or {}
    for w in walls:
        # 3 & 11. 材料白名单与墙厚模数
        mat = w.get("material")
        if mat not in MATERIALS:
            add(f"墙 {w['mark']} 材料", mat, "白名单内", "blocker", "材料缺失或不在白名单，算量将失效", "内部规则")
        else:
            mod = MATERIALS[mat]["mod"]
            if w["thickness"] % mod != 0:
                add(
                    f"墙 {w['mark']} 厚度",
                    w["thickness"],
                    f"%{mod}==0",
                    "major",
                    "厚度不符合材料模数",
                    "内部规则",
                )

        # 4, 5, 6, 7. 洞口边界（含竖向）、端距、重叠、门净宽
        level_h = level_of(w, levels)[2]
        spans = sorted((o["dist"], o["dist"] + o["width"], o["mark"], o) for o in w.get("openings", []))
        for a, b, mk, o in spans:
            # 越界判据与 geomspec.opening_within_wall 同一个函数：校验器报 blocker 的洞口，
            # 几何侧必然也不扣体积（反之亦然），不会出现"一边扣减一边跳过"。
            if not opening_within_wall(w["len"], level_h, o):
                add(
                    f"洞口 {mk} 越界",
                    {"沿轴": [round(a), round(b)],
                     "竖向": [round(o["sill"]), round(o["sill"] + o["height"])],
                     "宽": o["width"], "高": o["height"]},
                    {"沿轴": [0, round(w["len"])], "竖向": [0, round(level_h)],
                     "宽": ">0", "高": ">0"},
                    "blocker",
                    "洞口超出宿主墙范围（沿轴或竖向越界，或宽/高非正）",
                    "几何",
                )
            if o["type"] == "door" and o["width"] < DOOR_MIN:
                add(
                    f"门 {mk} 洞宽",
                    o["width"],
                    DOOR_MIN,
                    "major",
                    "疏散门净宽不足",
                    "GB 50016-2014",
                )
            if a < 200 or w["len"] - b < 200:
                add(
                    f"洞口 {mk} 离墙端",
                    round(min(a, w["len"] - b)),
                    200,
                    "minor",
                    "距墙端过近，结构边缘构件可能冲突",
                    "内部规则",
                )
        for (_, b, m1, _), (c, _, m2, _) in zip(spans, spans[1:]):
            if c < b:
                add(
                    f"洞口重叠 {m1}/{m2}",
                    round(b - c),
                    0,
                    "blocker",
                    "同一墙上洞口区间相交",
                    "几何",
                )

    # 8, 9, 10. 房间闭合、面积、窗地比、近似疏散距离
    for r in model.get("rooms", []):
        ws = [w for w in walls if w["mark"] in r.get("bounded_by", [])]
        if len(ws) != len(r.get("bounded_by", [])):
            add(
                f"房间 {r['name']}",
                len(ws),
                len(r.get("bounded_by", [])),
                "blocker",
                "bounded_by 引用了不存在的墙",
                "内部规则",
            )
            continue
        inner = _room_area(ws)
        if inner is None:
            add(f"房间 {r['name']}", None, "闭合", "blocker", "墙段无法首尾相连成闭合多边形", "几何")
            continue
        area_m2 = inner.area / 1e6
        if r.get("min_area") is not None and area_m2 < r["min_area"]:
            add(
                f"房间 {r['name']} 面积",
                round(area_m2, 2),
                r["min_area"],
                "major",
                "小于最小使用面积",
                "GB 50096-2011",
            )
        if r.get("wfr_min") is not None:
            wa_m2 = sum(o["width"] * o["height"] for w in ws for o in w["openings"] if o["type"] == "window") / 1e6
            ratio = wa_m2 / area_m2 if area_m2 > 0 else 0.0
            if ratio < r["wfr_min"]:
                add(
                    f"房间 {r['name']} 窗地比",
                    round(ratio, 3),
                    r["wfr_min"],
                    "major",
                    "窗地面积比不足",
                    "GB 50096-2011",
                )
        dpts = _door_points(ws)
        worst = _max_egress(inner, dpts)
        if worst is not None and worst > EGRESS_MAX:
            add(
                f"房间 {r['name']} 疏散距离",
                round(worst),
                EGRESS_MAX,
                "major",
                "近似最大直线距离超标（未考虑路径绕行，偏保守）",
                "GB 50016-2014(2018)",
            )

    return out
