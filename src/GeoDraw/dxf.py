# -*- coding: utf-8 -*-
"""GeoDraw.dxf — DXF（R12）原语层。

从 src/Print3D/drawing.py **原样搬出**（函数体逐字节未改），
因为这套原语与建筑无关：它只吃"模型毫米 + 多边形 + 标注元组"，
机械零件图、装配图、任何 2D 工程图都需要它。

留在 Print3D 的是建筑语义层（墙/洞口/MEP/排版），它依赖本层。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import List, Sequence, Tuple

MM_TO_M = 0.001

A3 = (420.0, 297.0)                       # 纸面毫米

MARGIN = 12.0

TITLE_W, TITLE_H = 150.0, 38.0   # 8 行参数需要 38mm，30mm 会让最后两行溢出图框


LAYERS = ["AXIS", "WALL", "OPENING", "MEP", "DIM", "TEXT", "FRAME", "BED", "ROOM"]



def _out(path):
    """写出前建父目录。"""
    from pathlib import Path as _P
    p = _P(path)
    if str(p.parent) not in ("", ".") and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    return p



def _f(v: float, nd: int = 3) -> str:
    s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


# ==================================================================== DXF

def dxf_header(layers: Sequence[str] = LAYERS) -> List[str]:
    out = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009",
           "9", "$INSUNITS", "70", "4",                      # 4 = 毫米
           "9", "$MEASUREMENT", "70", "1", "0", "ENDSEC",
           "0", "SECTION", "2", "TABLES", "0", "TABLE", "2", "LAYER", "70", str(len(layers))]
    for name in layers:
        out += ["0", "LAYER", "2", name, "70", "0", "62", "7", "6", "CONTINUOUS"]
    out += ["0", "ENDTAB", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
    return out



def dxf_line(x1: float, y1: float, x2: float, y2: float, layer: str) -> List[str]:
    return ["0", "LINE", "8", layer, "10", _f(x1), "20", _f(y1), "30", "0",
            "11", _f(x2), "21", _f(y2), "31", "0"]



def dxf_poly(pts: Sequence[Sequence[float]], layer: str, closed: bool = True) -> List[str]:
    out = ["0", "POLYLINE", "8", layer, "70", "1" if closed else "0"]
    for p in pts:
        out += ["0", "VERTEX", "8", layer, "10", _f(p[0]), "20", _f(p[1]), "30", "0"]
    return out + ["0", "SEQEND"]



def dxf_text(x: float, y: float, h: float, s: str, layer: str = "TEXT") -> List[str]:
    return ["0", "TEXT", "8", layer, "10", _f(x), "20", _f(y), "30", "0",
            "40", _f(h), "1", str(s)]



def dxf_dims_linear(pts: Sequence[Tuple[float, float, float, float, str]],
                    layer: str = "DIM") -> List[str]:
    """(x1,y1,x2,y2,label) —— 标注线 + 延伸线 + 文字（文字里是真实 mm 数值）。"""
    out: List[str] = []
    for x1, y1, x2, y2, label in pts:
        out += dxf_line(x1, y1, x2, y2, layer)
        dx, dy = x2 - x1, y2 - y1
        n = math.hypot(dx, dy) or 1.0
        ox, oy = -dy / n * 3000.0, dx / n * 3000.0        # 6m 图纸上 30mm 的延伸（模型 mm）
        out += dxf_line(x1, y1, x1 + ox, y1 + oy, layer)
        out += dxf_line(x2, y2, x2 + ox, y2 + oy, layer)
        out += dxf_text((x1 + x2) / 2.0 + ox, (y1 + y2) / 2.0 + oy, 2500.0, label, "DIM")
    return out


