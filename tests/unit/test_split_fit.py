# -*- coding: utf-8 -*-
"""床幅分件接线的验收：不合格的分件一块都不许写出。

重点是**门禁**而不是成功率：复杂截面会失败，这是已知事实；
不可接受的是把坏分件当成果交给下游。
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.Mesh3D.printing import split_scene_to_fit, read_stl   # noqa: E402

M = 0.001


def box(x0, x1, y0, y1, z0, z1):
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    t = [4, 5, 6, 4, 6, 7, 0, 3, 2, 0, 2, 1, 0, 1, 5, 0, 5, 4,
         2, 3, 7, 2, 7, 6, 1, 2, 6, 1, 6, 5, 3, 0, 4, 3, 4, 7]
    return [[c * M for c in p] for p in v], t


def scene_of(nodes):
    return {"units": "m", "nodes": [dict(id=i, kind="beam", mark=i, level=1,
                                         vertices=v, indices=t) for i, (v, t) in nodes]}


class TestSplitFit(unittest.TestCase):
    def test_fits_node_untouched(self):
        v, t = box(0, 50, 0, 50, 0, 50)
        rep = split_scene_to_fit(scene_of([("small", (v, t))]), (250, 250, 250),
                                 tempfile.mkdtemp())
        self.assertEqual(rep["rows"][0]["action"], "as_is")
        self.assertEqual(rep["pieces_written"], 0)

    def test_long_beam_splits_and_conserves(self):
        v, t = box(0, 600, 0, 100, 0, 100)
        out = tempfile.mkdtemp()
        rep = split_scene_to_fit(scene_of([("beam", (v, t))]), (250, 250, 250), out)
        row = rep["rows"][0]
        self.assertEqual(row["action"], "split")
        self.assertFalse(row["dropped"], "简单凸体必须能分件")
        self.assertLessEqual(row["volume_rel"], 1e-6)
        for f in rep["files"]:
            d = read_stl(f["file"])
            self.assertLessEqual(d["max"][0] - d["min"][0], 250.0 + 1e-6)

    def test_bad_pieces_are_never_written(self):
        """守恒不合格时必须整块不写出，并留下 volume_not_conserved 记录。"""
        import src.Mesh3D.printing as pr
        v, t = box(0, 600, 0, 100, 0, 100)
        orig = pr.split_mesh_to_fit
        try:
            def fake(V, T, build, *a, **kw):
                return [p for p in orig(V, T, build, **kw)[0]][:1], []   # 只留一段 -> 体积必不守恒
            pr.split_mesh_to_fit = fake
            rep = split_scene_to_fit(scene_of([("beam", (v, t))]), (250, 250, 250),
                                     tempfile.mkdtemp())
        finally:
            pr.split_mesh_to_fit = orig
        row = rep["rows"][0]
        self.assertEqual(row["pieces"], 0)
        self.assertTrue(row["dropped"])
        self.assertIn("volume_not_conserved", [f["reason"] for f in row["failures"]])
        self.assertEqual(rep["files"], [], "不合格分件不得落盘")

    def test_source_scene_not_mutated(self):
        v, t = box(0, 600, 0, 100, 0, 100)
        sc = scene_of([("beam", (v, t))])
        before = [list(map(list, n["vertices"])) for n in sc["nodes"]]
        split_scene_to_fit(sc, (250, 250, 250), tempfile.mkdtemp())
        after = [list(map(list, n["vertices"])) for n in sc["nodes"]]
        self.assertEqual(before, after)
        self.assertEqual(len(sc["nodes"]), 1)


if __name__ == "__main__":
    unittest.main()
