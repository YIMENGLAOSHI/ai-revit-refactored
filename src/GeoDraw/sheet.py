# -*- coding: utf-8 -*-
"""GeoDraw.sheet — 图框与排版原语（A3 纸面毫米 + 图框标题栏）。

同样是从 src/Print3D/drawing.py 原样搬出的通用层：`Sheet` 只认
"纸面毫米、多边形、文字、尺寸线"，不认墙也不认构件。
"""

from __future__ import annotations

from typing import Iterable, List, Optional, Sequence, Tuple

A3 = (420.0, 297.0)
MARGIN = 12.0
TITLE_W, TITLE_H = 150.0, 38.0

class Sheet:
    """A3 横向图框，坐标 = 纸面毫米，Y 向上。"""

    def __init__(self, size: Tuple[float, float] = A3, title: str = "",
                 subtitle: str = "", rows: Optional[List[Tuple[str, str]]] = None) -> None:
        self.w, self.h = size
        self.title = title
        self.subtitle = subtitle
        self.rows = rows or []
        self.body: List[str] = []

    def _pt(self, x: float, y: float) -> Tuple[float, float]:
        return (x, self.h - y)

    def line(self, x1, y1, x2, y2, stroke="#222", width=0.25, dash=None, layer="") -> None:
        p1, p2 = self._pt(x1, y1), self._pt(x2, y2)
        da = f' stroke-dasharray="{dash}"' if dash else ""
        self.body.append(f'<line x1="{p1[0]:.2f}" y1="{p1[1]:.2f}" x2="{p2[0]:.2f}" '
                         f'y2="{p2[1]:.2f}" stroke="{stroke}" stroke-width="{width}"{da}/>')

    def poly(self, pts: Iterable[Sequence[float]], fill="none", stroke="#222", width=0.25,
             opacity=1.0, dash=None) -> None:
        s = " ".join(f"{self._pt(p[0], p[1])[0]:.2f},{self._pt(p[0], p[1])[1]:.2f}" for p in pts)
        da = f' stroke-dasharray="{dash}"' if dash else ""
        self.body.append(f'<polygon points="{s}" fill="{fill}" fill-opacity="{opacity}" '
                         f'stroke="{stroke}" stroke-width="{width}"{da}/>')

    def text(self, x, y, s, size=3.2, anchor="start", color="#111", weight="400") -> None:
        p = self._pt(x, y)
        self.body.append(f'<text x="{p[0]:.2f}" y="{p[1]:.2f}" font-size="{size}" '
                         f'text-anchor="{anchor}" fill="{color}" font-weight="{weight}" '
                         f'font-family="ui-sans-serif,system-ui,sans-serif">{s}</text>')

    def dim_h(self, x1, x2, y, label, size=2.6) -> None:
        self.line(x1, y - 2.2, x1, y + 2.2, "#999", 0.18)
        self.line(x2, y - 2.2, x2, y + 2.2, "#999", 0.18)
        self.line(x1, y, x2, y, "#333", 0.3)
        for ex, ey in ((x1, y), (x2, y)):     # 箭头（两个小三角）
            d = 1.6
            self.poly([(ex, ey), (ex + (d if ex == x1 else -d), ey + 0.45),
                       (ex + (d if ex == x1 else -d), ey - 0.45)], fill="#333", stroke="none")
        self.text((x1 + x2) / 2.0, y + 1.5, label, size, "middle", "#111")

    def dim_v(self, y1, y2, x, label, size=2.6) -> None:
        self.line(x - 2.2, y1, x + 2.2, y1, "#999", 0.18)
        self.line(x - 2.2, y2, x + 2.2, y2, "#999", 0.18)
        self.line(x, y1, x, y2, "#333", 0.3)
        self.text(x - 1.2, (y1 + y2) / 2.0, label, size, "end", "#111")

    def render(self) -> str:
        head = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}mm" height="{self.h}mm" '
                f'viewBox="0 0 {self.w} {self.h}">')
        frame = [
            f'<rect x="0" y="0" width="{self.w}" height="{self.h}" fill="#fff"/>',
        ]
        x0, y0 = MARGIN, MARGIN
        x1, y1 = self.w - MARGIN, self.h - MARGIN
        tb = [
            f'<rect x="{x0}" y="{y0}" width="{x1 - x0:.2f}" height="{y1 - y0:.2f}" fill="none" stroke="#333" stroke-width="0.5"/>',
            f'<rect x="{x1 - TITLE_W:.2f}" y="{y1 - TITLE_H:.2f}" width="{TITLE_W}" height="{TITLE_H}" fill="#f7f7f7" stroke="#333" stroke-width="0.35"/>',
        ]
        tx, ty = x1 - TITLE_W + 3, y1 - TITLE_H + 5.5
        txt = [f'<text x="{tx}" y="{ty}" font-size="4.2" font-weight="600">{self.title}</text>']
        for r, (k, v) in enumerate(self.rows):
            txt.append(f'<text x="{tx}" y="{ty + 4.4 + r * 3.4}" font-size="2.6" fill="#444">{k}</text>')
            txt.append(f'<text x="{tx + 26}" y="{ty + 4.4 + r * 3.4}" font-size="2.6">{v}</text>')
        if self.subtitle:
            txt.append(f'<text x="{x0 + 3}" y="{y0 + 6}" font-size="3.2" fill="#444">{self.subtitle}</text>')
        return head + "".join(frame + tb + txt + self.body) + "</svg>"



def _fit(bb: Sequence[float], box_w: float, box_h: float) -> Tuple[float, float, float]:
    """返回 (scale, ox, oy)：模型 mm -> 纸面 mm，居中放进入口区。"""
    x0, y0, x1, y1 = bb
    mw, mh = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    s = min(box_w / mw, box_h / mh)
    return s, (box_w - mw * s) / 2.0 - x0 * s, (box_h - mh * s) / 2.0 - y0 * s


