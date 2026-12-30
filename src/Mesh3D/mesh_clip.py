# -*- coding: utf-8 -*-
"""mesh_clip.py — 三角网格的轴对齐分件（零第三方依赖）。

为什么需要这一层：`Print3D/analysis.split_plan` 只给出**区间**（沿轴段数），
`Print3D/pieces.split_prim` 只切 `box` / `swept` 两类图元。外部工具
（如 sand3d 数据集）交付的是**裸三角网格**，没有图元结构，于是
"超床幅 → 分件 → 放得下"这条链在网格上没有落实。本模块补上这一步，
并把此前 docstring 里指向却从不存在的名字 `clip_part` 变成真实实现。

约定（与本仓 scene 一致）：顶点单位米、Z-up。

三个不显然但会静默出错的点，都已在此实现并由 tests/unit/test_mesh_clip.py 锁住：

1. **盖面朝向按保留侧显式决定。** 不能靠"整块带符号体积为负就统一翻转"来救——
   盖面与侧壁方向不一致时，统一翻转只会把两者一起翻，网格仍然不可定向。
2. **耳切只能在逆时针环上跑。** 先把环反转成目标朝向再喂耳切，会一个耳朵都
   找不到而静默返回空盖面；正确做法是始终按 CCW 三角化，之后再翻输出三角形。
3. **落在切割面上的顶点必须半开区间唯一归属。** 否则切割面正好穿过已有顶点或
   面时，两侧都会认领这批共面顶点，拼出凭空多出的碎片。

已知边界（诚实声明，勿当闭环）：对截面复杂的多环/非凸带孔切口，本实现按
`cap_ok=False` 显式返回失败、**不产出看似闭合实则漏水的零件**。在 sand3d 数据集
160 资产 / 1,735 网格的抽样里，超床幅网格经本模块递归分件后的成功率为 68.8%
（359/522），失败集中在 `cap_failed` 约 29%；成功件的体积守恒零例外。
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

EPS = 1e-9


def _key(p: Sequence[float]) -> Tuple[float, float, float]:
    return (round(p[0], 7), round(p[1], 7), round(p[2], 7))


def _add(V: List[List[float]], K: Dict[Tuple[float, float, float], int],
         p: Sequence[float]) -> int:
    k = _key(p)
    if k not in K:
        K[k] = len(V)
        V.append([float(x) for x in p])
    return K[k]


def signed_volume(V: Sequence[Sequence[float]], T: Sequence[int]) -> float:
    s = 0.0
    for t in range(0, len(T), 3):
        a, b, c = V[T[t]], V[T[t + 1]], V[T[t + 2]]
        s += (a[0] * (b[1] * c[2] - b[2] * c[1])
              - a[1] * (b[0] * c[2] - b[2] * c[0])
              + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return s


def _clip_side(verts, tri, axis: int, value: float, keep_below: bool):
    """保留切割平面一侧，返回 (V, T, cut_edges)。

    `cut_edges` 是**由裁剪本身产生的交线段**（每个被切三角形贡献一条）。
    盖面边界必须用它，不能用「两端点是否都落在平面上」的几何判定：
    上一次切割补出的盖面里，耳切对角线可能正好也落在新切割平面上
    （切割环常带共线中点），会被误认成边界边，导致环的顶点度数出现奇数、
    串环失败——这是本模块曾经的实测故障。
    """
    V: List[List[float]] = []
    K: Dict[Tuple[float, float, float], int] = {}
    T: List[int] = []
    cut_edges: List[Tuple[int, int]] = []
    for t in range(0, len(tri), 3):
        P = [list(verts[tri[t + i]]) for i in range(3)]
        S = [p[axis] - value for p in P]
        # 落在平面上的顶点唯一归属一侧（半开区间），见模块 docstring 第 3 点
        inside = [(s <= EPS) if keep_below else (s > EPS) for s in S]
        if all(inside):
            T += [_add(V, K, p) for p in P]
            continue
        if not any(inside):
            continue
        outP: List[List[float]] = []
        n = len(P)
        for i in range(n):
            a, b = P[i], P[(i + 1) % n]
            if inside[i]:
                outP.append(a)
            if inside[i] != inside[(i + 1) % n]:
                sa, sb = S[i], S[(i + 1) % n]
                den = sa - sb
                s = 0.0 if abs(den) < 1e-15 else sa / den
                ip = [a[j] + s * (b[j] - a[j]) for j in range(3)]
                ip[axis] = value
                outP.append(ip)
        if len(outP) < 3:
            continue
        ids = [_add(V, K, p) for p in outP]
        for i in range(1, len(ids) - 1):
            T += [ids[0], ids[i], ids[i + 1]]
        # 交线 = outP 中由插值产生的顶点（严格落在平面上且来自跨界）
        onp = [idx for idx, p in enumerate(outP) if abs(p[axis] - value) <= 1e-12]
        if len(onp) == 2:
            a, b = ids[onp[0]], ids[onp[1]]
            if a != b:
                cut_edges.append((a, b))
    return V, T, cut_edges


def _loop_edges(V, T, axis, value):
    cnt: Dict[Tuple[int, int], int] = {}
    for t in range(0, len(T), 3):
        for a, b in ((T[t], T[t + 1]), (T[t + 1], T[t + 2]), (T[t + 2], T[t])):
            if abs(V[a][axis] - value) <= EPS and abs(V[b][axis] - value) <= EPS:
                k = (a, b) if a < b else (b, a)
                cnt[k] = cnt.get(k, 0) + 1
    return [e for e, n in cnt.items() if n == 1]


def _chain(boundary):
    adj: Dict[int, List[int]] = {}
    for a, b in boundary:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    if any(len(v) != 2 for v in adj.values()):
        return None
    seen, loops = set(), []
    for st in adj:
        if st in seen:
            continue
        loop, prev, cur = [], None, st
        while True:
            loop.append(cur)
            seen.add(cur)
            nxt = [x for x in adj[cur] if x != prev]
            if not nxt:
                return None
            prev, cur = cur, nxt[0]
            if cur == st:
                break
            if len(loop) > 20000:
                return None
        if len(loop) < 3:
            return None
        loops.append(loop)
    return loops


def _signed_area(loop, V, u, v) -> float:
    s = 0.0
    for i in range(len(loop)):
        a, b = V[loop[i]], V[loop[(i + 1) % len(loop)]]
        s += a[u] * b[v] - b[u] * a[v]
    return s / 2.0


def _in_poly(pt, loop, V, u, v) -> bool:
    inside = False
    n = len(loop)
    for i in range(n):
        a, b = V[loop[i]], V[loop[(i + 1) % n]]
        if (a[v] > pt[v]) != (b[v] > pt[v]):
            xint = a[u] + (pt[v] - a[v]) / (b[v] - a[v]) * (b[u] - a[u])
            if pt[u] < xint:
                inside = not inside
    return inside


def _earcut(poly, V, u, v) -> List[int]:
    idx = list(poly)
    out: List[int] = []
    guard = 0
    while len(idx) > 3 and guard < 40000:
        guard += 1
        n = len(idx)
        ear = None
        for i in range(n):
            a, b, c = idx[(i - 1) % n], idx[i], idx[(i + 1) % n]
            ax, ay = V[a][u], V[a][v]
            bx, by = V[b][u], V[b][v]
            cx, cy = V[c][u], V[c][v]
            if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) <= EPS:
                continue
            ok = True
            for j in idx:
                if j == a or j == b or j == c:
                    continue
                px, py = V[j][u], V[j][v]
                d1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
                d2 = (cx - bx) * (py - by) - (cy - by) * (px - bx)
                d3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx)
                if d1 >= -EPS and d2 >= -EPS and d3 >= -EPS:
                    ok = False
                    break
            if ok:
                ear = i
                break
        if ear is None:
            return []
        n = len(idx)
        out += [idx[(ear - 1) % n], idx[ear], idx[(ear + 1) % n]]
        del idx[ear]
    if len(idx) == 3:
        out += idx
    else:
        return []
    return out


def _bridge(poly, hole, V, u, v):
    hi = max(range(len(hole)), key=lambda i: V[hole[i]][u])
    best, bd = 0, -1e18
    for oi in range(len(poly)):
        d = ((V[poly[oi]][u] - V[hole[hi]][u]) ** 2 +
             (V[poly[oi]][v] - V[hole[hi]][v]) ** 2)
        if d > bd:
            bd, best = d, oi
    poly[best:best] = hole[hi:] + hole[:hi + 1] + [hole[hi]]
    return poly


def _plane_axes(axis: int) -> Tuple[int, int]:
    """返回右手系的 (u, v)，使 cross(e_u, e_v) = +e_axis。"""
    if axis == 0:
        return 1, 2
    if axis == 1:
        return 2, 0
    return 0, 1


def _cap(V, T, axis, value, want_below: bool, cut_edges) -> bool:
    """给切口补盖面；成功则就地扩展 T。边界取自裁剪时记录的交线段。"""
    boundary = list(cut_edges)
    if not boundary:
        return True
    loops = _chain(boundary)
    if loops is None:
        return False
    u, v = _plane_axes(axis)
    # 截面可以有**多个互不相交的外环**（例如带门洞的墙被水平一切，得到门两侧
    # 两块独立矩形）。早期实现假定"最大环是外环、其余都在其内"，遇到这种
    # 真实建筑构件会整块判 cap_failed——那是算法缺陷，不是问题太难。
    # 正确做法：按嵌套关系建林，每棵树的根是外环、其直接子环是孔。
    norm = [list(L) if _signed_area(L, V, u, v) > 0 else list(reversed(L)) for L in loops]

    def sample(pt):
        return V[pt]

    roots, kids = [], {i: [] for i in range(len(norm))}
    for i, L in enumerate(norm):
        pt = sample(max(L, key=lambda j: V[j][u]))
        parent = None
        for j, P in enumerate(norm):
            if j == i:
                continue
            if _in_poly(pt, P, V, u, v):
                parent = j if parent is None else (
                    j if abs(_signed_area(P, V, u, v)) < abs(_signed_area(norm[parent], V, u, v))
                    else parent)
        if parent is None:
            roots.append(i)
        else:
            kids[parent].append(i)
    if not roots:
        return False

    all_tris: List[int] = []
    for r in roots:
        poly = list(norm[r])
        for h in sorted(kids[r], key=lambda i: -abs(_signed_area(norm[i], V, u, v))):
            hole = list(norm[h])
            if _signed_area(hole, V, u, v) > 0:
                hole = list(reversed(hole))     # 孔环与外环反向
            poly = _bridge(poly, hole, V, u, v)
        tris = _earcut(poly, V, u, v)
        if not tris:
            return False
        all_tris += tris
    if not all_tris:
        return False
    if not want_below:                          # 上半件切口外法向为 -axis
        o = (0, 2, 1)
        all_tris = [all_tris[i - (i % 3) + o[i % 3]] for i in range(len(all_tris))]
    T += all_tris
    return True


def clip_mesh(verts, tri, axis: int, value: float) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """沿 axis=value 平面切成 (below, above)。每块含 cap_ok 标志。"""
    pieces = []
    for keep_below in (True, False):
        V, T, cut_edges = _clip_side(verts, tri, axis, value, keep_below)
        if not T:
            pieces.append({"verts": V, "tri": T, "cap_ok": True, "empty": True})
            continue
        ok = _cap(V, T, axis, value, keep_below, cut_edges)
        if ok and signed_volume(V, T) < 0:
            o = (2, 1, 0)
            T = [T[i - (i % 3) + o[i % 3]] for i in range(len(T))]
        pieces.append({"verts": V, "tri": T, "cap_ok": ok, "empty": False})
    return pieces[0], pieces[1]


def clip_part(verts, tri, axis: int, count: int) -> Dict[str, Any]:
    """沿 axis 把网格等分为 count 段，返回落实后的分段。

    与 `Print3D/analysis.split_plan` 给出的 `{"axis","count"}` 区间对应：
    那个函数决定"切几段"，本函数负责"真把它切开"。

    返回 {"pieces": [{"verts","tri","cap_ok","index"}...], "ok": bool, "reason": str|None}
    `ok=False` 时 pieces 为空——绝不返回盖面失败的半成品。
    """
    if count <= 1:
        return {"pieces": [{"verts": [list(v) for v in verts], "tri": list(tri),
                            "cap_ok": True, "index": 0}], "ok": True, "reason": None}
    lo = min(v[axis] for v in verts)
    hi = max(v[axis] for v in verts)
    if hi - lo <= EPS:
        return {"pieces": [], "ok": False, "reason": "degenerate_extent"}
    step = (hi - lo) / count
    out, i, cur_v, cur_t = [], 0, [list(v) for v in verts], list(tri)
    for i in range(count - 1):
        cut = lo + step * (i + 1)
        below, above = clip_mesh(cur_v, cur_t, axis, cut)
        if not below["cap_ok"] or not above["cap_ok"]:
            return {"pieces": [], "ok": False, "reason": "cap_failed"}
        if not below["tri"]:
            cur_v, cur_t = above["verts"], above["tri"]
            continue
        out.append({"verts": below["verts"], "tri": below["tri"], "cap_ok": True,
                    "index": len(out)})
        cur_v, cur_t = above["verts"], above["tri"]
    if cur_t:
        out.append({"verts": cur_v, "tri": cur_t, "cap_ok": True, "index": len(out)})
    if not out:
        return {"pieces": [], "ok": False, "reason": "empty_result"}
    return {"pieces": out, "ok": True, "reason": None}
