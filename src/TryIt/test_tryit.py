# -*- coding: utf-8 -*-
"""test_tryit.py —— Try-it 手算断言组（门禁必须证明它会拦东西）。

python -m src.TryIt.test_tryit
"""
from __future__ import annotations

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from src.TryIt import stress, physics   # noqa: E402


def main() -> int:
    n_ok = 0

    # 1) 悬臂梁手算：F=100N L=200mm 截面 10x20 → σ = F·L/(b h²/6) = 30.000 MPa
    boxes = [([0, 0, 100], [10, 20, 200])]     # x 宽10, y 高20 不对——轴向 z：size[2]=200
    # 力沿 y（横向），中性轴按截面带积分自动求：截面在 x-y 面
    res = stress.analyze(boxes, axis=2, x0=0.0, load_pt=200.0, force_n=100.0,
                         material_yield_mpa=50.0)
    want = 100 * 0.2 / (0.01 * 0.02 ** 2 / 6) / 1e6
    assert abs(res["sigma_max_MPa"] - want) / want < 0.01, (res["sigma_max_MPa"], want)
    assert abs(res["SF"] - 50 / want) < 0.02, res["SF"]
    n_ok += 1
    print("[1/5] 悬臂梁 σmax=%.3f MPa vs 手算 %.3f · SF=%.2f" % (res["sigma_max_MPa"], want, res["SF"]))

    # 2) 过载必红：同样件 300N → σ=90 → SF 0.56 → pass=False
    res2 = stress.analyze(boxes, axis=2, x0=0.0, load_pt=200.0, force_n=300.0,
                          material_yield_mpa=50.0)
    assert res2["SF"] < 1.0 and not res2["pass"], res2["SF"]
    n_ok += 1
    print("[2/5] 过载门禁为红：SF=%.2f <1 正确拒绝" % res2["SF"])

    # 3) 单摆周期手算：L=1m → 2.006s
    p = physics.pendulum(1.0, 5.0)
    assert abs(p["small_angle_period_s"] - 2.0061) < 0.002
    # 大角帧序列回摆（能量方向性检查）：θ(0)=5°>0，半个周期后 θ<0
    half = p["small_angle_period_s"] / 2
    th_half = min(p["frames"], key=lambda f: abs(f[0] - half))[1]
    assert th_half < 0, th_half
    n_ok += 1
    print("[3/5] 单摆周期 %.4fs ≈手算 2.0061 且回摆方向正确" % p["small_angle_period_s"])

    # 4) 跌落：1m → v=4.4294 m/s；δ=3mm → a≈3259 m/s² ≈332g
    d = physics.drop(1.0, 3.0)
    assert abs(d["v_ms"] - math.sqrt(2 * 9.81)) < 1e-9
    # 手算恒等式：g_mult = v²/(2δ)/g = h/δ = 1/0.003 = 333.33
    assert abs(d["g_mult"] - 1.0 / 0.003) < 0.01, d["g_mult"]
    n_ok += 1
    print("[4/5] 跌落 v=%.3f m/s · %.0f g（手算一致）" % (d["v_ms"], d["g_mult"]))

    # 5) 稳定性：宽底座稳定；同件侧移质心出界 → stable False
    base = [([0, 0, 10], [100, 100, 20]), ([0, 0, 60], [20, 20, 80])]
    s1 = physics.stability(base)
    assert s1["stable"] and s1["margin_ratio"] > 0.1
    lean = [([0, 0, 10], [20, 20, 20]), ([60, 0, 60], [20, 20, 80])]   # 质心悬出底面
    s2 = physics.stability(lean)
    assert not s2["stable"], s2
    n_ok += 1
    print("[5/5] 稳定判据双向：正例裕度 %.2f / 质心越界例正确判翻" % s1["margin_ratio"])

    print("TRYIT SELFTEST PASS (%d/5)" % n_ok)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
