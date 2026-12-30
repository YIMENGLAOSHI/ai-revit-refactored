# -*- coding: utf-8 -*-
"""mesh_clip 单元测试：分件后必须仍水密、可定向、体积守恒。

判据不是"切完了没报错"，而是三条硬条件：
  A 每块无向边恰好被两个三角形共用，且每条边的两个方向各出现一次（可定向）；
  B 各块带符号体积之和 = 原体积（相对容差 1e-6）；
  C 退化输入（平面穿过已有顶点、平面在体外、零厚度）不崩、不产出假零件。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from Mesh3D.mesh_clip import clip_mesh, clip_part, signed_volume   # noqa: E402

M = 0.001
CUBE = [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0],
        [0, 0, 10], [10, 0, 10], [10, 10, 10], [0, 10, 10]]
CUBE = [[c * M for c in p] for p in CUBE]
CTRI = [4, 5, 6, 4, 6, 7, 0, 3, 2, 0, 2, 1, 0, 1, 5,
        0, 5, 4, 2, 3, 7, 2, 7, 6, 1, 2, 6, 1, 6, 5,
        3, 0, 4, 3, 4, 7]


def edge_stats(V, T):
    und, dir_ = {}, {}
    for t in range(0, len(T), 3):
        for a, b in ((T[t], T[t + 1]), (T[t + 1], T[t + 2]), (T[t + 2], T[t])):
            und[(a, b) if a < b else (b, a)] = und.get((a, b) if a < b else (b, a), 0) + 1
            dir_[(a, b)] = dir_.get((a, b), 0) + 1
    paired = all(n == 2 for n in und.values())
    orient = paired and all(dir_[(a, b)] == 1 and dir_[(b, a)] == 1 for (a, b) in und)
    return paired, orient


class TestClipMesh(unittest.TestCase):
    def test_halves_are_closed_and_oriented(self):
        lo, hi = clip_mesh(CUBE, CTRI, 2, 5 * M)
        self.assertTrue(lo["cap_ok"] and hi["cap_ok"])
        for p in (lo, hi):
            paired, orient = edge_stats(p["verts"], p["tri"])
            self.assertTrue(paired, "存在未被两个面共用的边")
            self.assertTrue(orient, "缠绕不一致：网格无明确内外之分")
            self.assertGreater(signed_volume(p["verts"], p["tri"]), 0, "法向应朝外")

    def test_volume_conservation(self):
        lo, hi = clip_mesh(CUBE, CTRI, 2, 5 * M)
        base = abs(signed_volume(CUBE, CTRI))
        tot = abs(signed_volume(lo["verts"], lo["tri"])) + abs(signed_volume(hi["verts"], hi["tri"]))
        self.assertAlmostEqual(tot, base, delta=base * 1e-6)
        self.assertAlmostEqual(base, 1000 * M ** 3, places=9)   # 10mm 立方体 = 1000 mm³

    def test_all_three_axes(self):
        for axis in (0, 1, 2):
            with self.subTest(axis=axis):
                lo, hi = clip_mesh(CUBE, CTRI, axis, 5 * M)
                self.assertTrue(lo["cap_ok"] and hi["cap_ok"])
                for p in (lo, hi):
                    paired, orient = edge_stats(p["verts"], p["tri"])
                    self.assertTrue(paired and orient)
                    self.assertGreater(signed_volume(p["verts"], p["tri"]), 0)


class TestClipPart(unittest.TestCase):
    def test_three_way_split_conserves_volume(self):
        r = clip_part(CUBE, CTRI, 0, 3)
        self.assertTrue(r["ok"], r["reason"])
        self.assertEqual(len(r["pieces"]), 3)
        tot = 0.0
        for p in r["pieces"]:
            paired, orient = edge_stats(p["verts"], p["tri"])
            self.assertTrue(paired and orient)
            tot += abs(signed_volume(p["verts"], p["tri"]))
        self.assertAlmostEqual(tot, abs(signed_volume(CUBE, CTRI)), delta=1e-6 * 1000 * M ** 3)

    def test_count_one_is_identity(self):
        r = clip_part(CUBE, CTRI, 2, 1)
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["pieces"]), 1)

    def test_plane_through_existing_vertices(self):
        """切割面正好穿过左立方体的 x=10mm 面：不得两侧重复认领。"""
        V = CUBE + [[p[0] + 300 * M, p[1], p[2]] for p in CUBE]
        T = CTRI + [i + len(CUBE) for i in CTRI]
        lo, hi = clip_mesh(V, T, 0, 10 * M)
        self.assertTrue(lo["cap_ok"] and hi["cap_ok"])
        vlo = abs(signed_volume(lo["verts"], lo["tri"])) / M ** 3
        vhi = abs(signed_volume(hi["verts"], hi["tri"])) / M ** 3
        self.assertAlmostEqual(vlo, 1000.0, delta=1e-3)
        self.assertAlmostEqual(vhi, 1000.0, delta=1e-3)
        for p in (lo, hi):
            paired, orient = edge_stats(p["verts"], p["tri"])
            self.assertTrue(paired and orient)

    def test_plane_outside_solid(self):
        lo, hi = clip_mesh(CUBE, CTRI, 2, 100 * M)
        self.assertTrue(hi["empty"] or not hi["tri"])
        self.assertTrue(lo["tri"])
        self.assertAlmostEqual(abs(signed_volume(lo["verts"], lo["tri"])),
                               abs(signed_volume(CUBE, CTRI)), delta=1e-9 * 1000 * M ** 3)

    def test_zero_extent_does_not_fake_pieces(self):
        """全部顶点共面（零厚度）时不应产出分件，而是显式失败。"""
        flat = [[0, 0, 0], [10 * M, 0, 0], [10 * M, 10 * M, 0], [0, 10 * M, 0]]
        r = clip_part(flat, [0, 1, 2, 0, 2, 3], 2, 4)
        self.assertFalse(r["ok"])
        self.assertEqual(r["pieces"], [])


if __name__ == "__main__":
    unittest.main()
