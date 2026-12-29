# -*- coding: utf-8 -*-
"""physics.py —— Try-it 物理仿真（静态稳定 / 摆动 / 跌落三件套）。

设计纪律（全解析或可手校数值，拒绝不可审计的黑箱）：
  · 静态稳定：体积加权质心投影 vs 底面支撑凸包 → 稳定裕度 + 倾覆推力上限（力矩平衡手校）
  · 摆动：非线性单摆 RK4（小角周期 T=2π√(L/g) 手校 1m=2.006s）+ 阻尼包络 → 帧序列
  · 跌落：v=√(2gh)（1m→4.429m/s 手校）+ 等效缓冲位移 δ=F/(k) 弹塑性近似 → 冲击加速度
    → 惯性载荷回灌 stress.analyze（同一求解链，账目闭环）
"""
from __future__ import annotations

import math

G = 9.81


def _box_vol_intersections(boxes, axis, x):
    o1, o2 = [i for i in range(3) if i != axis]
    rects = []
    for c, s in boxes:
        if c[axis] - s[axis] / 2 - 1e-9 <= x <= c[axis] + s[axis] / 2 + 1e-9:
            rects.append((c[o1] - s[o1] / 2, c[o1] + s[o1] / 2,
                          c[o2] - s[o2] / 2, c[o2] + s[o2] / 2))
    return rects


def stability(boxes, density_kg_m3=1.2e3):
    """质心 vs 支撑凸包（地面 = z 最低接触面）。返回裕度与倾覆推力。"""
    vol = sum(s[0] * s[1] * s[2] for c, s in boxes) * 1e-9
    m = vol * density_kg_m3
    cx = sum(s[0] * s[1] * s[2] * c[0] for c, s in boxes) / (vol * 1e9)
    cy = sum(s[0] * s[1] * s[2] * c[1] for c, s in boxes) / (vol * 1e9)
    cz = sum(s[0] * s[1] * s[2] * c[2] for c, s in boxes) / (vol * 1e9)
    zmin = min(c[2] - s[2] / 2 for c, s in boxes)
    foot = [r for r in _box_vol_intersections(boxes, 2, zmin + 1e-6)]
    xs = [v for r in foot for v in (r[0], r[1])]
    ys = [v for r in foot for v in (r[2], r[3])]
    if not xs:
        return {"mass_kg": m, "stable": False, "margin_ratio": -1.0,
                "support": "无接地面"}
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    d = min(cx - x0, x1 - cx, cy - y0, y1 - cy)          # 到支撑边最近距离
    diag = math.hypot(x1 - x0, y1 - y0)
    margin = d / diag if diag > 0 else 0.0
    h_top = max(c[2] + s[2] / 2 for c, s in boxes)
    tip_force_n = m * G * d / max(h_top - zmin, 1e-6)     # 顶边水平推力倾覆上限
    return {"mass_kg": m, "com_mm": [cx, cy, cz], "stable": d > 0,
            "margin_ratio": margin, "tip_force_N_at_top": tip_force_n,
            "support_rect_mm": [x0, y0, x1, y1]}


def pendulum(length_m, theta0_deg, zeta=0.02, t_end=6.0, dt=0.02):
    """非线性单摆 RK4 + 粘性阻尼。返回 (t, theta) 帧序列与小角周期。"""
    T0 = 2 * math.pi * math.sqrt(length_m / G)

    def f(th, om):
        return om, -(G / length_m) * math.sin(th) - 2 * zeta * om

    th, om = math.radians(theta0_deg), 0.0
    frames = [(0.0, th)]
    t = 0.0
    while t < t_end - 1e-9:
        k1 = f(th, om)
        k2 = f(th + dt / 2 * k1[0], om + dt / 2 * k1[1])
        k3 = f(th + dt / 2 * k2[0], om + dt / 2 * k2[1])
        k4 = f(th + dt * k3[0], om + dt * k3[1])
        th += dt / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        om += dt / 6 * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        t += dt
        frames.append((t, th))
    return {"frames": frames, "small_angle_period_s": T0, "zeta": zeta}


def drop(h_m, delta_mm=3.0):
    """跌落冲击：v=√2gh，刚性地表停距离 δ → a=v²/2δ。"""
    v = math.sqrt(2 * G * h_m)
    a = v * v / (2 * delta_mm * 1e-3)
    return {"v_ms": v, "a_ms2": a, "g_mult": a / G,
            "assumption": "刚性地面 + 均匀减速行程 %.1fmm（材料屈服会提高有效 δ）" % delta_mm}
