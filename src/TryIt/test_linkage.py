# -*- coding: utf-8 -*-
"""test_linkage.py —— 机构联动三锚（解析精确）。

python -m src.TryIt.test_linkage
"""
from __future__ import annotations

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from src.TryIt import linkage   # noqa: E402


def main() -> int:
    r, L, omega = 12.0, 30.0, 4.0
    sim = linkage.slider_crank(r, L, omega, t_end=2 * math.pi / omega, dt=0.002)

    # 锚 1：行程 = 2r 精确
    assert abs(sim["stroke"] - 2 * r) < 1e-6, sim["stroke"]
    print("[1/3] 曲柄滑块行程 %.4f = 2r（精确）" % sim["stroke"])

    # 锚 2：解析速度 vs 数值微分（中点区）
    n = len(sim["t"])
    dt = sim["t"][1] - sim["t"][0]
    errs = []
    for i in range(20, n - 20, 13):
        if abs(sim["v"][i]) < 1.0:               # 近零点不比相对误差
            continue
        # 五点中心差分 O(h⁴)
        dv = (sim["x"][i - 2] - 8 * sim["x"][i - 1] + 8 * sim["x"][i + 1] - sim["x"][i + 2]) / (12 * dt)
        errs.append(abs(dv - sim["v"][i]) / abs(sim["v"][i]))
    assert max(errs) < 0.02, max(errs)
    print("[2/3] 速度公式与位移数值微分一致（最大相对差 %.2f%% <2%%）" % (max(errs) * 100))

    # 锚 3：齿轮-齿条传动比 eff=1 时转角精确 = 位移/半径×ratio
    g = linkage.rack_pinion([0, 10, 20, 30], gear_r=15.0, ratio=2.0, eff=1.0)
    assert abs(g["theta"][-1] - 30 / 15 * 2.0) < 1e-12
    print("[3/3] 齿条 30mm→齿轮 %.3f rad（=位移/r×i 精确）" % g["theta"][-1])

    # GIF 落盘（视觉件另检）
    out = os.path.join(ROOT, "examples", "tryit", "slider_crank.gif")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    linkage.animate_gif(sim, out)
    assert os.path.isfile(out) and os.path.getsize(out) > 10000, os.path.getsize(out)
    print("GIF:", out, os.path.getsize(out) // 1024, "KB")
    print("LINKAGE SELFTEST PASS (3/3)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
