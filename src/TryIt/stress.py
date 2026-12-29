# -*- coding: utf-8 -*-
"""stress.py —— 梁切片应力估算器（对标 Claude 3D Builds 的 Try-it 应力热力图）。

方法：沿承力轴切片，矩形并集截面解析求 A/S/I（分带积分），静力学求 V(x)/M(x)，
σ(x)=M·c/I + τ=1.5V/A → von Mises 沿轴云图 + 安全系数 SF=σ_yield/σ_max。

诚实边界（与官方免责同级）：一阶梁理论近似，适用杆/梁/板类功能件（支架、壳体边框、
梁柱）；不适用于尖峰应力集中（缺口/孔边需网格 FEM 或试验）。凡承重与安全件必须
实机验证——本工具是筛查器，不是认证。

手算校验（tests 锁死）：悬臂梁 F=100N、L=200mm、截面 10×20mm：
  W=bh²/6=6.6667e-7 m³，M=F·L=20 N·m → σ=30.000 MPa 精确复现。
"""
from __future__ import annotations

import math

G = 9.81


def _rect_union_sections(rects):
    """截面矩形集 [(y0,y1,z0,z1)] → 解析 (A, Qz, Iz, c)。

    按 y 分带：每带高度 w，z 区间并集；带内 A=Σlen·w，二阶矩对 z 中性轴迭代。
    先求 (A, Sy) 定中性轴，再求 I_z（平移轴）。
    """
    ys = sorted({r[0] for r in rects} | {r[1] for r in rects})
    bands = []
    for a, b in zip(ys, ys[1:]):
        if b - a < 1e-12:
            continue
        iv = sorted([(r[2], r[3]) for r in rects if r[0] <= a + 1e-9 and r[1] >= b - 1e-9])
        merged = []
        for lo, hi in iv:
            if merged and lo <= merged[-1][1] + 1e-9:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        for lo, hi in merged:
            bands.append((a, b, lo, hi))
    A = sum((bb - aa) * (hh - ll) for aa, bb, ll, hh in bands)
    if A <= 0:
        return 0.0, 0.0, 0.0, 0.0
    Sy = sum((bb - aa) * (hh - ll) * (hh + ll) / 2 for aa, bb, ll, hh in bands)
    zn = Sy / A
    I = 0.0
    cmax = 0.0
    for aa, bb, ll, hh in bands:
        w = bb - aa
        h = hh - ll
        I += w * h ** 3 / 12 + w * h * ((ll + hh) / 2 - zn) ** 2
        cmax = max(cmax, abs(ll - zn), abs(hh - zn))
    return A, Sy, I, cmax


def section_at(boxes, axis, x):
    """boxes: [(center[3], size[3])] mm。axis∈{0:x,1:y,2:z}，求 x 处截面属性。"""
    o1, o2 = [i for i in range(3) if i != axis]
    rects = []
    for c, s in boxes:
        if c[axis] - s[axis] / 2 - 1e-9 <= x <= c[axis] + s[axis] / 2 + 1e-9:
            rects.append((c[o1] - s[o1] / 2, c[o1] + s[o1] / 2,
                          c[o2] - s[o2] / 2, c[o2] + s[o2] / 2))
    if not rects:
        return 0.0, 0.0, 0.0, 0.0
    return _rect_union_sections(rects)


def analyze(boxes, axis, x0, load_pt, force_n, material_yield_mpa,
            n_slices=120, load_kind="transverse"):
    """梁应力扫描。约定：axis 向 x0 侧固定（悬臂），力作用于 load_pt（轴向坐标 mm）。

    返回 distribution + σ_max + SF（yield/σ_max；σ_max≈0 → SF=inf）。
    """
    xs = [x0 + (load_pt - x0) * i / (n_slices - 1) for i in range(n_slices)]
    dist = []
    smax = 0.0
    xfail = 0.0
    for x in xs:
        A, Sy, I, c = section_at(boxes, axis, x)
        if A <= 0 or I <= 0:
            continue
        if load_kind == "transverse":
            V = force_n
            M = force_n * abs(load_pt - x) / 1000.0        # N·m（mm→m）
            sig = M * (c * 1e-3) / (I * 1e-12) / 1e6          # MPa（mm⁴→m⁴ = 1e-12）
            tau = 1.5 * V / (A * 1e-6) / 1e6 if A else 0.0   # MPa
        else:  # axial
            sig = force_n / (A * 1e-6) / 1e6
            tau = 0.0
            M = 0.0
        vm = math.sqrt(sig ** 2 + 3 * tau ** 2)
        dist.append({"x_mm": x, "A_mm2": A, "I_mm4": I, "sigma_MPa": sig,
                     "tau_MPa": tau, "vonMises_MPa": vm})
        if vm > smax:
            smax = vm
            xfail = x
    sf = (material_yield_mpa / smax) if smax > 1e-9 else float("inf")
    return {"distribution": dist, "sigma_max_MPa": smax, "fail_x_mm": xfail,
            "SF": sf, "pass": sf >= 1.0,
            "model": "beam-theory first-order; stress concentrations not covered"}
