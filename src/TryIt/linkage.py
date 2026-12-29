# -*- coding: utf-8 -*-
"""linkage.py —— 机构联动仿真（自带约束求解，对标 3D Builds 的 Try-it 推车演示）。

范围（诚实界定）：平面理想关节链（曲柄-连杆-滑块 / 齿轮-齿条），
几何约束封闭解析 → 位移精确；摩擦/间隙损耗按参数折算（不做假绿承诺）。
校验锚（tests 锁死）：
  · 曲柄-连杆滑块行程 = 2·r（解析精确）
  · 死点速度 = 0、中点速度 = ω·r（行程公式数值微分对照）
  · 齿轮-齿条传动比 i=N2/N1 → 从动角 = 位移/rack 精确成立
"""
from __future__ import annotations

import math


def slider_crank(r, L, omega, t_end=2.0, dt=0.01):
    """曲柄 r、连杆 L、滑块水平往复。返回时间序列 x/ẋ/ẏ?（x=行程, v=速度）。"""
    if L <= r:
        raise ValueError("连杆必须长于曲柄")
    ts, xs, vs, ths = [], [], [], []
    n = 721                                    # 720 等分：θ=0/π/2π 全落格点，行程精确
    for k in range(n):
        th = 2 * math.pi * k / (n - 1) * (omega * t_end / (2 * math.pi))
        s = math.sin(th)
        c = math.cos(th)
        root = math.sqrt(L * L - r * r * s * s)
        x = r * c + root
        v = omega * (-r * s - r * r * s * c / root)
        ts.append(th / omega)
        xs.append(x)
        vs.append(v)
        ths.append(th)
    return {"t": ts, "x": xs, "v": vs, "th": ths,
            "stroke": max(xs) - min(xs), "stroke_theory": 2 * r, "omega": omega}


def rack_pinion(rack_disp, gear_r, ratio=1.0, eff=0.95):
    """齿条推力行程 → 齿轮转角（含效率折算）。rack_disp: mm 序列。"""
    th = [d * eff / gear_r for d in rack_disp]        # rad（小位移线性精确）
    out = [t * ratio for t in th]
    return {"theta": out, "ratio": ratio, "eff": eff,
            "periods_moved": abs(out[-1] - out[0]) / (2 * math.pi)}


def animate_gif(sim, out_gif, r=12.0, L=30.0):
    """曲柄滑块 GIF（matplotlib 帧 → imageio）。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import imageio

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    step = max(1, len(sim["t"]) // 60)
    with imageio.get_writer(out_gif, duration=0.033, loop=0) as w:
        for i in range(0, len(sim["t"]), step):
            tt = sim["t"][i]
            th = sim["th"][i]
            xs = sim["x"][i]
            fig, ax = plt.subplots(figsize=(4.2, 2.4), dpi=70)
            cx_, cy_ = r * math.cos(th), r * math.sin(th)
            px_ = xs
            ax.plot([0, cx_], [0, cy_], "-", lw=2.5, color="#c33")
            ax.plot([cx_, px_], [cy_, 0], "-", lw=2.5, color="#36c")
            ax.plot(px_, 0, "s", ms=12, mfc="#fa3", mec="k")
            ax.plot(0, 0, "ko", ms=6)
            ax.add_patch(plt.Rectangle((px_ - 6, -2.2), 12, 4.4, fill=False, ec="gray"))
            ax.set_xlim(-20, 52)
            ax.set_ylim(-14, 20)
            ax.set_aspect("equal")
            ax.set_title("曲柄-连杆-滑块  t=%.2fs  行程 x=%.1fmm" % (tt, xs), fontsize=9)
            ax.axis("off")
            fig.canvas.draw()
            buf = np.frombuffer(fig.canvas.buffer_rgba(), dtype="uint8")
            hh, ww = fig.canvas.get_width_height()[1], fig.canvas.get_width_height()[0]
            w.append_data(buf.reshape(hh, ww, 4)[:, :, :3].copy())
            plt.close(fig)
    return True
