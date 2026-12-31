# -*- coding: utf-8 -*-
"""GeoDraw 抽取层回归锁。

抽取的意义只在两点：Print3D 行为不变、且非建筑领域也能用它出图。
两条都用断言钉住，而不是靠"看起来没坏"。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src import GeoDraw  # noqa: E402
from src.Print3D import drawing  # noqa: E402


class TestReexport(unittest.TestCase):
    NAMES = ("MM_TO_M", "A3", "MARGIN", "LAYERS", "_out", "_f", "dxf_header",
             "dxf_line", "dxf_poly", "dxf_text", "dxf_dims_linear", "Sheet", "_fit")

    def test_all_names_still_visible(self):
        for n in self.NAMES:
            self.assertTrue(hasattr(drawing, n), "drawing 丢了 %s" % n)

    def test_same_objects_not_copies(self):
        for n in ("dxf_header", "dxf_line", "dxf_poly", "dxf_text",
                  "dxf_dims_linear", "Sheet", "_fit", "_f", "_out"):
            self.assertIs(getattr(drawing, n), getattr(GeoDraw, n),
                          "%s 是复制品而非同一对象，双份会漂移" % n)


class TestMechanicalUse(unittest.TestCase):
    """非建筑领域：一块带孔板的 1:1 DXF，只用 GeoDraw 原语。"""

    def test_plate_dxf_is_mm_and_self_consistent(self):
        e = GeoDraw.dxf_header(["OUTLINE", "HOLE", "DIM", "TEXT"])
        L, W, T = 200.0, 120.0, 3.0
        e += GeoDraw.dxf_poly([(0, 0), (L, 0), (L, W), (0, W)], "OUTLINE")
        e += GeoDraw.dxf_dims_linear([(0, -20, L, -20, "200"),
                                      (L + 20, 0, L + 20, W, "120")])
        e += GeoDraw.dxf_text(0, W + 20, 8.0, "P-03 门体连接板", "TEXT")
        e += ["0", "ENDSEC", "0", "EOF"]
        txt = "\n".join(e)
        self.assertIn("$INSUNITS", txt)
        # DXF 是"组码一行、值一行"的裸文本格式：$INSUNITS 后跟 70（码）再跟 4（毫米）。
        # 不是 Python 列表字面量，别按 '"70", "4"' 断言。
        self.assertIn("$INSUNITS\n70\n4\n", txt)
        self.assertIn("200", txt)
        self.assertEqual(e[-2:], ["0", "EOF"])

    def test_sheet_render_has_title_block(self):
        sh = GeoDraw.Sheet(title="机械零件图", subtitle="1:1 mm",
                           rows=[("件号", "P-01"), ("材料", "6063-T5")])
        sh.poly([(10, 10), (60, 10), (60, 40), (10, 40)])
        sh.dim_h(10, 60, 5, "50")
        out = sh.render()
        self.assertTrue(out.startswith("<svg"))
        self.assertIn("机械零件图", out)
        self.assertIn("6063-T5", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
