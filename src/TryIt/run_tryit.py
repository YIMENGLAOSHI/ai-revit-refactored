# -*- coding: utf-8 -*-
"""run_tryit.py —— Try-it 入口：场景 JSON → 逐件物理/应力账 + 云图 + 摆动 GIF。

  python -m src.TryIt.run_tryit --scene examples/mecha_room.scene.json \
      --material PLA --load-n 80 --out examples/tryit
自测：python -m src.TryIt.run_tryit --selftest
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from src.TryIt import stress, physics   # noqa: E402

# 材料账（来源标注：厂商/规范典型值，非本仓实测——SF 判定按最不利读取）
MATERIALS = {
    "PLA":   {"yield_MPa": 50, "E_GPa": 3.5, "density_kg_m3": 1240, "src": "厂商典型值"},
    "PETG":  {"yield_MPa": 55, "E_GPa": 2.1, "density_kg_m3": 1270, "src": "厂商典型值"},
    "ABS":   {"yield_MPa": 40, "E_GPa": 2.3, "density_kg_m3": 1050, "src": "厂商典型值"},
    "AL6061": {"yield_MPa": 276, "E_GPa": 69, "density_kg_m3": 2700, "src": "GB/T 3190 典型"},
    "STEEL": {"yield_MPa": 355, "E_GPa": 200, "density_kg_m3": 7850, "src": "Q235 级典型"},
    "MU10-brick": {"yield_MPa": 3.4, "E_GPa": 8.9, "density_kg_m3": 1900, "src": "GB/T 13544 抗压强度级"},
}


def load_boxes(scene_path, part=None):
    s = json.load(open(scene_path, encoding="utf-8"))
    nodes = s.get("nodes", [])
    parts = {}
    for nd in nodes:
        prim = nd.get("prim", {})
        if prim.get("type") != "box":
            continue
        key = (nd.get("mark"), nd.get("part"))
        # 场景单位 m，prim.center/size 记录为 mm（本项目 scene 双标，取 prim 的 mm）
        boxes = parts.setdefault("mark:" + str(nd.get("mark")), {"boxes": [], "material": nd.get("material")})
        boxes["boxes"].append((prim["center"], prim["size"]))
    return parts


def plot_stress(res, out_png, label):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.cm as cm
    from matplotlib.colors import Normalize
    import numpy as np
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    d = res["distribution"]
    if not d:
        return False
    xs = [p["x_mm"] for p in d]
    sg = [p["vonMises_MPa"] for p in d]
    fig, ax = plt.subplots(figsize=(9, 3.2), dpi=150)
    vmax = max(sg) or 1.0
    norm = Normalize(0, vmax)
    m = cm.plasma
    for x0, x1, s0, s1 in zip(xs, xs[1:], sg, sg[1:]):
        ax.add_patch(plt.Rectangle((x0, -1), x1 - x0, 2, color=m(norm(max(s0, s1))), ec="none"))
    ax.set_ylim(-1.6, 2.2)
    ax.set_xlim(min(xs), max(xs))
    ax.plot(xs, [1.55 * s / vmax for s in sg], color="k", lw=1.2)
    ax.annotate("σ_max=%.1f MPa @x=%.0f" % (res["sigma_max_MPa"], res["fail_x_mm"]),
                xy=(res["fail_x_mm"], 1.55), xytext=(8, 6), textcoords="offset points", fontsize=9)
    ax.text(min(xs), -1.45, "固定端", fontsize=9)
    ax.text(max(xs), -1.45, "加载点", fontsize=9)
    ax.set_title("%s — von Mises 沿轴云图 · SF=%.2f %s" % (
        label, res["SF"], "PASS" if res["pass"] else "FAIL(超屈服)"), fontsize=11)
    ax.set_xlabel("x (mm)")
    ax.axis("off")
    fig.tight_layout()
    fig.savefig(out_png)
    plt.close(fig)
    return True


def plot_pendulum_gif(sim, out_gif, length_px=0.5):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import imageio

    fr = sim["frames"][::2]
    with imageio.get_writer(out_gif, duration=0.04, loop=0) as w:
        for i in (0, len(fr) // 3, len(fr) * 2 // 3, len(fr) - 1):
            t, th = fr[min(i, len(fr) - 1)]
            fig, ax = plt.subplots(figsize=(3.4, 3.6), dpi=70)
            ax.plot([0, length_px * math.sin(th)], [0, -length_px * math.cos(th)], "k-", lw=2)
            ax.plot(length_px * math.sin(th), -length_px * math.cos(th), "o", ms=14, mfc="#d33")
            ax.plot(0, 0, "ks", ms=6)
            ax.set_xlim(-0.62, 0.62)
            ax.set_ylim(-0.62, 0.1)
            ax.set_title("t=%.2fs  θ=%.1f°" % (t, math.degrees(th)), fontsize=9)
            ax.axis("off")
            fig.canvas.draw()
            w.append_data(np.frombuffer(fig.canvas.buffer_rgba(), dtype="uint8")
                          .reshape(fig.canvas.get_width_height()[1],
                                   fig.canvas.get_width_height()[0], 4)[:, :, :3].copy())
            plt.close(fig)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scene", default=os.path.join(ROOT, "examples", "mecha_room.scene.json"))
    ap.add_argument("--material", default="PLA")
    ap.add_argument("--load-n", type=float, default=80.0)
    ap.add_argument("--drop-h", type=float, default=1.2)
    ap.add_argument("--out", default=os.path.join(ROOT, "examples", "tryit"))
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        from src.TryIt import test_tryit
        raise SystemExit(test_tryit.main())
    os.makedirs(a.out, exist_ok=True)
    mat = MATERIALS.get(a.material) or MATERIALS["PLA"]
    parts = load_boxes(a.scene)
    report = {"material": a.material, "material_src": mat["src"], "disclaimer":
              "一阶梁理论筛查器；应力集中与冲击细节需网格 FEM/实测；安全件必须实机验证。",
              "parts": {}}
    for mark, pd in parts.items():
        boxes = pd["boxes"]
        if not boxes:
            continue
        zmax = max(c[2] + s[2] / 2 for c, s in boxes)
        zmin = min(c[2] - s[2] / 2 for c, s in boxes)
        L = zmax - zmin
        if L < 1:
            continue
        # 竖向构件：侧向载荷悬臂模型（wind/hand-push 等效）
        res = stress.analyze(boxes, 2, zmin, zmax, a.load_n, mat["yield_MPa"])
        stab = physics.stability(boxes, mat["density_kg_m3"])
        dr = physics.drop(a.drop_h)
        drop_force = dr["g_mult"] * stab["mass_kg"] * 9.81
        res_drop = stress.analyze(boxes, 2, zmin, zmax, drop_force, mat["yield_MPa"])
        png = os.path.join(a.out, "%s_stress.png" % mark.replace(":", "_").replace("'", ""))
        plot_stress(res, png, "%s 静载 %.0fN" % (mark, a.load_n))
        report["parts"][mark] = {
            "static_load": {"force_N": a.load_n, "sigma_max_MPa": round(res["sigma_max_MPa"], 2),
                            "SF": round(res["SF"], 2) if math.isfinite(res["SF"]) else "inf",
                            "pass": res["pass"], "cloud_png": os.path.basename(png) if os.path.isfile(png) else None},
            "stability": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in stab.items()},
            "drop_test": {"height_m": a.drop_h, "g_mult": round(dr["g_mult"], 1),
                          "SF_after_drop": round(res_drop["SF"], 2) if math.isfinite(res_drop["SF"]) else "inf",
                          "pass": res_drop["pass"]},
        }
    gif = os.path.join(a.out, "swing_demo.gif")
    plot_pendulum_gif(physics.pendulum(0.4, 35), gif)
    report["swing_demo"] = {"length_m": 0.4, "small_angle_period_s":
                            round(2 * math.pi * math.sqrt(0.4 / 9.81), 3), "gif": "swing_demo.gif"}
    json.dump(report, open(os.path.join(a.out, "tryit_report.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("tryit 报告:", os.path.join(a.out, "tryit_report.json"))
    for m, r in report["parts"].items():
        print("  %-12s 静载SF=%s 稳定=%s 跌落SF=%s" % (
            m, r["static_load"]["SF"], r["stability"]["stable"], r["drop_test"]["SF_after_drop"]))


if __name__ == "__main__":
    main()
