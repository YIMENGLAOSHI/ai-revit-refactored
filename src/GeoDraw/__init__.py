# -*- coding: utf-8 -*-
"""GeoDraw — 与领域无关的工程图原语层（DXF R12 + A3 图框）。

抽取动机：`src/Print3D/drawing.py` 里真正可复用的部分（DXF 实体写出、
手算标注线、A3 图框与 `_fit`）和建筑语义混在一个文件里，
导致任何"从参数化模型出可加工图纸"的下游都要复制一份，
复制品会漂移。本层是单一来源，Print3D 与外部仓都走它。

设计口径（沿用源文件注释，未改）：
  * DXF 用米制毫米、模型 1:1（$INSUNITS=4），CAD 里量出即真实尺寸；
  * 尺寸是手算标注线 + 文字，不是 DIMENSION 实体——R12 的 DIMENSION 依赖块定义，
    各家读取实现差异大，宁可画线写值也不能让同一个数在不同 CAD 里显示成两个值。
"""

from .dxf import (A3, LAYERS, MARGIN, MM_TO_M, TITLE_H, TITLE_W, _f, _out,
                  dxf_dims_linear, dxf_header, dxf_line, dxf_poly, dxf_text)
from .sheet import Sheet, _fit

__all__ = ["A3", "LAYERS", "MARGIN", "MM_TO_M", "TITLE_H", "TITLE_W", "Sheet",
           "_f", "_fit", "_out", "dxf_dims_linear", "dxf_header", "dxf_line",
           "dxf_poly", "dxf_text"]
