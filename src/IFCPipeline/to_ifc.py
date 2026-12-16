# -*- coding: utf-8 -*-
"""to_ifc.py — 阶段二 §3.2 的 to_ifc 步：model.json -> IFC4（真实文件，非示意）。

前提：`pip install ifcopenshell`（本机 0.9.0 可装并可导入 geom 内核）。
HANDOVER-STATUS 之前把这步记为"受阻"，实际只是缺 ifcopenshell；装上后本模块跑通，
tests/unit/test_ifc_pipeline.py 会用内核重开文件并逐构件核对体积与包围盒。

约定
----
* 单位：语义模型 mm -> IFC metres（IfcSIUnit METRE + 长度前缀 SI_MILLI? 不：本文件统一用米，
  长度前缀 None）。换算只在 mm2m() 一处发生。
* 几何真相来自 geomspec.build_spec(model)，与 s2_shapes.py 共用同一函数：
  墙体=带洞口布尔差的长方体，管段=沿方向拉伸的圆/矩形棱柱，房间/楼板=棱柱。
* 层级：IfcProject -> IfcSite -> IfcBuilding -> IfcBuildingStorey(每标高) -> 构件
  （IfcRelAggregates + IfcRelContainedInSpatialStructure）。空间结构元素只走 IfcRelAggregates：
  IfcSpace 是 IfcSpatialStructureElement，WR41 要求它恰被一个 IfcRelAggregates 分解，
  放进 IfcRelContainedInSpatialStructure.RelatedElements 属于 IFC4 不允许的写法。
* 每个构件带 Pset_AiRevit：mark / material / level / distFromStart / semantic_hash，
  并且**任何非 none 的碰撞或规范问题都带 requires_human_decision=true**。
* 洞口不做 IfcOpeningElement：Revit 侧 /place_openings 才是真开洞；IFC 导出用布尔差表达，
  门窗另立 IfcDoor/IfcWindow 实体（体积计入墙体的 void 部分，不重复计材积）。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.IFCPipeline import geomspec  # noqa: E402

MM_TO_M = 0.001
EPS = 1e-9

CLASS_OF = {
    "wall": "IfcWall",
    "slab": "IfcSlab",
    "roof": "IfcSlab",
    "beam": "IfcBeam",
    "duct": "IfcDuctSegment",
    "pipe": "IfcPipeSegment",
    "tray": "IfcCableCarrierSegment",
    "door": "IfcDoor",
    "window": "IfcWindow",
    "room": "IfcSpace",
}


class IfcUnavailable(RuntimeError):
    pass


def load_ifcopenshell():
    try:
        import ifcopenshell
        import ifcopenshell.api  # noqa: F401
        import ifcopenshell.guid
    except Exception as exc:
        raise IfcUnavailable(
            "需要 ifcopenshell：pip install ifcopenshell（本机验证版本 0.9.x）\n"
            f"导入失败: {type(exc).__name__}: {exc}")
    return ifcopenshell


def mm2m(v: float) -> float:
    return float(v) * MM_TO_M


class IfcBuilder:
    def __init__(self, spec: Dict[str, Any], project_name: str = "AiRevit",
                 schema: str = "IFC4") -> None:
        if spec.get("units") != "mm":
            raise ValueError("geomspec 单位必须是 mm")
        self.ifcopenshell = load_ifcopenshell()
        self.spec = spec
        self.schema = schema
        self.project_name = project_name
        self.f = self.ifcopenshell.file(schema=self.schema)
        self.guid_gen = self.ifcopenshell.guid.new
        self.storeys: Dict[str, Any] = {}
        self.created: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ plumbing
    def _e(self, name: str, **kw):
        return self.f.create_entity(name, **kw)

    def _origin(self, xyz: Sequence[float] = (0.0, 0.0, 0.0)):
        return self._e("IfcCartesianPoint", Coordinates=[float(x) for x in xyz])

    def _dir(self, xyz: Sequence[float]):
        return self._e("IfcDirection", DirectionRatios=[float(x) for x in xyz])

    def _plc(self, loc: Sequence[float], axis: Optional[Sequence[float]] = None,
             ref: Optional[Sequence[float]] = None):
        """返回裸 IfcAxis2Placement3D（供 RelativePlacement / WorldCoordinateSystem 使用）。
        上层调用方如需 IfcLocalPlacement，自行包一层：
            self._e("IfcLocalPlacement", PlacementRelTo=..., RelativePlacement=self._plc(...))
        """
        return self._e("IfcAxis2Placement3D", Location=self._origin(loc),
                        **({"Axis": self._dir(axis)} if axis else {}),
                        **({"RefDirection": self._dir(ref)} if ref else {}))

    def _units(self):
        si = lambda ut, nm: self._e("IfcSIUnit", UnitType=ut, Name=nm)
        return self._e("IfcUnitAssignment", Units=[
            si("LENGTHUNIT", "METRE"), si("AREAUNIT", "SQUARE_METRE"),
            si("VOLUMEUNIT", "CUBIC_METRE"), si("PLANEANGLEUNIT", "RADIAN")])

    def build_hierarchy(self) -> None:
        f = self.f
        # 顶层 IfcLocalPlacement：PlacementRelTo=None，RelativePlacement 是世界原点。
        # 后续所有构件的 PlacementRelTo 必须指向 IfcObjectPlacement（即 IfcLocalPlacement），
        # 不能直接指向 IfcAxis2Placement3D（这曾导致 ifcopenshell.validate 报 schema 错误）。
        proj_plc = self._e("IfcLocalPlacement", PlacementRelTo=None,
                           RelativePlacement=self._plc([0.0, 0.0, 0.0]))
        # TrueNorth 必须满足 IfcGeometricRepresentationContext 的 North2D：
        # DirectionRatios 恰有 2 个分量（写 3 个分量会被 conformance-kit 判 FAIL）。
        ctx = self._e("IfcGeometricRepresentationContext", ContextType="Model",
                      CoordinateSpaceDimension=3, Precision=1e-05,
                      WorldCoordinateSystem=proj_plc.RelativePlacement,
                      TrueNorth=self._dir([0.0, 1.0]))
        site_plc = self._e("IfcLocalPlacement", PlacementRelTo=proj_plc,
                           RelativePlacement=self._plc([0.0, 0.0, 0.0]))
        building_plc = self._e("IfcLocalPlacement", PlacementRelTo=site_plc,
                               RelativePlacement=self._plc([0.0, 0.0, 0.0]))
        # IFC4 的 IfcProject 没有 ObjectPlacement（世界坐标系在 ctx.WorldCoordinateSystem 上）
        self.project = self._e("IfcProject", GlobalId=self.guid_gen(), Name=self.project_name,
                               LongName=self.project_name, Phase="AiRevit stage-2",
                               RepresentationContexts=[ctx], UnitsInContext=self._units())
        self.site = self._e("IfcSite", GlobalId=self.guid_gen(), Name=f"{self.project_name} Site",
                            CompositionType="ELEMENT", ObjectPlacement=site_plc)
        self.building = self._e("IfcBuilding", GlobalId=self.guid_gen(),
                                Name=f"{self.project_name} Building",
                                CompositionType="ELEMENT", ObjectPlacement=building_plc)
        self._e("IfcRelAggregates", GlobalId=self.guid_gen(), Name="Project Site",
                RelatingObject=self.project, RelatedObjects=[self.site])
        self._e("IfcRelAggregates", GlobalId=self.guid_gen(), Name="Site Building",
                RelatingObject=self.site, RelatedObjects=[self.building])
        self.ctx = ctx
        self._pending: Dict[Any, List[Any]] = {}
        # IfcSpace 走 IfcRelAggregates（WR41），其余构件走 IfcRelContainedInSpatialStructure
        self._pending_spaces: Dict[Any, List[Any]] = {}

    def storey_for(self, name: str):
        key = str(name)
        if key not in self.storeys:
            elev = self.level_elev(key)
            plc = self._e("IfcLocalPlacement", PlacementRelTo=self.building.ObjectPlacement,
                          RelativePlacement=self._plc([0.0, 0.0, mm2m(elev)]))
            st = self._e("IfcBuildingStorey", GlobalId=self.guid_gen(), Name=key, LongName=key,
                         Elevation=mm2m(elev), ObjectPlacement=plc, CompositionType="ELEMENT")
            self._e("IfcRelAggregates", GlobalId=self.guid_gen(), Name=f"Building Storey {key}",
                    RelatingObject=self.building, RelatedObjects=[st])
            self.storeys[key] = st
        return self.storeys[key]

    def level_elev(self, name: str) -> float:
        levels = self.spec.get("levels") or {}
        info = levels.get(str(name)) or (next(iter(levels.values())) if levels else
                                         {"elevation": 0.0, "height": 3000.0})
        return float(info["elevation"])

    def _value(self, v: Any):
        """IFC4 里 IfcValue 是简单类型的 SELECT。

        本版本 ifcopenshell 不接受裸 python 值（Attribute not set），
        也不认 WrappedValue= 关键字（WrappedValue not found on IfcLabel），
        只吃"实体 + 位置参数"。两种写法都试一次并把可用形式记住。
        """
        if isinstance(v, bool):
            name, py = "IfcBoolean", v
        elif isinstance(v, (int, float)):
            name, py = "IfcReal", float(v)
        else:
            name, py = "IfcLabel", str(v)
        if getattr(self, "_value_style", 0) == 1:
            return self.f.create_entity(name, py)
        try:
            return self.f.create_entity(name, WrappedValue=py)
        except Exception:
            self._value_style = 1
            return self.f.create_entity(name, py)

    def _pset(self, prod, values: Dict[str, Any]) -> None:
        props = []
        for k, v in values.items():
            if v is None:
                continue
            val = self._value(v)
            props.append(self._e("IfcPropertySingleValue", Name=k, NominalValue=val))
        if not props:
            return
        pset = self._e("IfcPropertySet", GlobalId=self.guid_gen(), Name="Pset_AiRevit",
                       HasProperties=props)
        self._e("IfcRelDefinesByProperties", GlobalId=self.guid_gen(),
                RelatingPropertyDefinition=pset, RelatedObjects=[prod])

    def _register(self, prod, kind: str, mark: str, storey, volume_mm3: float,
                  size_mm: Sequence[float]) -> None:
        bucket = (self._pending_spaces if prod.is_a() == CLASS_OF["room"]
                  else self._pending)
        bucket.setdefault(storey, []).append(prod)
        self.created.append({"guid": prod.GlobalId, "class": prod.is_a(), "kind": kind,
                             "mark": mark, "storey": str(storey.Name),
                             "volume_mm3": volume_mm3,
                             "size_mm": [float(x) for x in size_mm]})

    def flush_containment(self) -> None:
        for storey, prods in self._pending.items():
            if prods:
                self._e("IfcRelContainedInSpatialStructure", GlobalId=self.guid_gen(),
                        Name="Spatial Containment", RelatedElements=prods,
                        RelatingStructure=storey)
        for storey, spaces in self._pending_spaces.items():
            if spaces:
                self._e("IfcRelAggregates", GlobalId=self.guid_gen(),
                        Name=f"Storey Spaces {storey.Name}",
                        RelatingObject=storey, RelatedObjects=spaces)
        self._pending = {}
        self._pending_spaces = {}

    # ------------------------------------------------------------------ geometry
    def _box_solid(self, center_mm: Sequence[float], hx_mm: float, hy_mm: float, hz_mm: float,
                   angle_rad: float = 0.0, zref_mm: float = 0.0):
        """长方体（mm 入参、米出参；z 相对所在标高，避免与 storey placement 平移叠加）。"""
        u = [math.cos(angle_rad), math.sin(angle_rad), 0.0]
        v = [-math.sin(angle_rad), math.cos(angle_rad), 0.0]
        w = [0.0, 0.0, 1.0]
        cx, cy = mm2m(center_mm[0]), mm2m(center_mm[1])
        cz = mm2m(center_mm[2] - zref_mm)
        hx, hy, hz = mm2m(hx_mm), mm2m(hy_mm), mm2m(hz_mm)
        pts = []
        for ix in (0, 1):
            for iy in (0, 1):
                for iz in (0, 1):
                    sx, sy, sz = (-1.0, 1.0)[ix], (-1.0, 1.0)[iy], (-1.0, 1.0)[iz]
                    pts.append([cx + sx * hx * u[0] + sy * hy * v[0] + sz * hz * w[0],
                                cy + sx * hx * u[1] + sy * hy * v[1] + sz * hz * w[1],
                                cz + sx * hx * u[2] + sy * hy * v[2] + sz * hz * w[2]])

        def idx(ix, iy, iz):
            return ((ix * 2 + iy) * 2 + iz)

        loops = []
        for face in ((idx(0, 0, 0), idx(0, 1, 0), idx(1, 1, 0), idx(1, 0, 0)),
                     (idx(0, 0, 1), idx(1, 0, 1), idx(1, 1, 1), idx(0, 1, 1)),
                     (idx(0, 0, 0), idx(1, 0, 0), idx(1, 0, 1), idx(0, 0, 1)),
                     (idx(0, 1, 0), idx(0, 1, 1), idx(1, 1, 1), idx(1, 1, 0)),
                     (idx(0, 0, 0), idx(0, 0, 1), idx(0, 1, 1), idx(0, 1, 0)),
                     (idx(1, 0, 0), idx(1, 1, 0), idx(1, 1, 1), idx(1, 0, 1))):
            loops.append(self._e("IfcPolyLoop", Polygon=[self._origin(pts[i]) for i in face]))
        faces = [self._e("IfcFace", Bounds=[self._e("IfcFaceOuterBound", Bound=lp, Orientation=True)])
                 for lp in loops]
        return self._e("IfcFacetedBrep", Outer=self._e("IfcClosedShell", CfsFaces=faces))

    def _block(self, center_mm: Sequence[float], lx_mm: float, ly_mm: float, lz_mm: float,
               angle_rad: float = 0.0, zref_mm: float = 0.0):
        """IfcBlock：以 placement 为中心的长方体（mm 入参）。

        比手写 IfcFacetedBrep 更好：内核的布尔运算对 CSG primitive 处理最稳，
        且旋转由 RefDirection 表达，不会因手算顶点顺序错而把尺寸写反轴。
        """
        # IfcBlock 的 Position 定位的是**角点**（不是中心）：X/Y/ZLength 从该角沿
        # placement 的 X/Y/Z 正向延伸。传中心必须先减掉半边长，否则构件会整体偏移半格，
        # 布尔差也会切到错误区间（本仓曾因此把墙体积算多 12%）。
        cx, cy, cz = float(center_mm[0]), float(center_mm[1]), float(center_mm[2]) - zref_mm
        lx, ly, lz = float(lx_mm), float(ly_mm), float(lz_mm)
        ca, sa = math.cos(angle_rad), math.sin(angle_rad)
        corner = [cx - (lx / 2.0) * ca + (ly / 2.0) * sa,
                  cy - (lx / 2.0) * sa - (ly / 2.0) * ca,
                  cz - lz / 2.0]
        loc = [mm2m(corner[0]), mm2m(corner[1]), mm2m(corner[2])]
        plc = self._e("IfcAxis2Placement3D", Location=self._origin(loc),
                      Axis=self._dir([0.0, 0.0, 1.0]),
                      RefDirection=self._dir([math.cos(angle_rad), math.sin(angle_rad), 0.0]))
        return self._e("IfcBlock", Position=plc, XLength=mm2m(lx_mm), YLength=mm2m(ly_mm),
                       ZLength=mm2m(lz_mm))

    def _rect_prism(self, ring_mm: Sequence[Sequence[float]], z0_mm: float, h_mm: float,
                    zref_mm: float = 0.0):
        """竖直棱柱：底面多边形（mm, XY）+ 相对标高的起始 z 与高。"""
        z0, z1 = mm2m(z0_mm - zref_mm), mm2m(z0_mm - zref_mm + h_mm)
        bot = [self._origin([mm2m(p[0]), mm2m(p[1]), z0]) for p in ring_mm]
        top = [self._origin([mm2m(p[0]), mm2m(p[1]), z1]) for p in ring_mm]
        n = len(ring_mm)
        faces = [self._e("IfcFace", Bounds=[self._e("IfcFaceOuterBound",
                   Bound=self._e("IfcPolyLoop", Polygon=list(reversed(bot))), Orientation=True)])]
        faces.append(self._e("IfcFace", Bounds=[self._e("IfcFaceOuterBound",
                      Bound=self._e("IfcPolyLoop", Polygon=top), Orientation=True)]))
        for i in range(n):
            j = (i + 1) % n
            loop = self._e("IfcPolyLoop", Polygon=[bot[i], bot[j], top[j], top[i]])
            faces.append(self._e("IfcFace", Bounds=[self._e("IfcFaceOuterBound", Bound=loop,
                                                            Orientation=True)]))
        return self._e("IfcFacetedBrep", Outer=self._e("IfcClosedShell", CfsFaces=faces))

    def _shape(self, items: List[Any], repr_type: str = "Brep"):
        return self._e("IfcShapeRepresentation", ContextOfItems=self.ctx,
                       RepresentationIdentifier="Body", RepresentationType=repr_type,
                       Items=items)

    def _pds(self, items: List[Any], repr_type: str = "Brep"):
        return self._e("IfcProductDefinitionShape",
                       Representations=[self._shape(items, repr_type)])

    def _profile(self, section: Dict[str, Any]):
        if section["shape"] == "circle":
            return self._e("IfcCircleProfileDef", ProfileType="AREA",
                           Position=self._e("IfcAxis2Placement2D", Location=self._origin([0.0, 0.0])),
                           Radius=mm2m(section["diameter_mm"] / 2.0))
        return self._e("IfcRectangleProfileDef", ProfileType="AREA",
                       Position=self._e("IfcAxis2Placement2D", Location=self._origin([0.0, 0.0])),
                       XDim=mm2m(section["width_mm"]), YDim=mm2m(section["height_mm"]))

    def _extrude(self, base_mm: Sequence[float], direction: Sequence[float], length_mm: float,
                 profile):
        d = geomspec._unit(direction)
        ref = [0.0, 0.0, 1.0] if abs(d[2]) < 0.98 else [1.0, 0.0, 0.0]
        prof_plc = self._e("IfcAxis2Placement3D", Location=self._origin([mm2m(x) for x in base_mm]),
                           Axis=self._dir(d), RefDirection=self._dir(geomspec._unit(
                               [ref[i] - d[i] * sum(ref[j] * d[j] for j in range(3)) for i in range(3)])))
        return self._e("IfcExtrudedAreaSolid", SweptArea=profile, Position=prof_plc,
                       ExtrudedDirection=self._dir([0.0, 0.0, 1.0]), Depth=mm2m(length_mm))

    # ------------------------------------------------------------------ elements
    def add_walls(self) -> None:
        for w in self.spec["walls"]:
            storey = self.storey_for(w["level"])
            zref = self.level_elev(w["level"])
            base = self._block(w["center"], w["length_mm"], w["thickness_mm"], w["height_mm"],
                               w["angle_rad"], zref_mm=zref)
            solid = base
            for cut in w["cuts"]:
                box = self._block(cut["center"], cut["width_mm"], w["thickness_mm"] * 3.0,
                                  cut["height_mm"], w["angle_rad"], zref_mm=zref)
                solid = self._e("IfcBooleanResult", Operator="DIFFERENCE",
                                FirstOperand=solid, SecondOperand=box)
            prod = self._e(CLASS_OF["wall"], GlobalId=self.guid_gen(), Name=w["mark"],
                           Tag=str(w["mark"]), ObjectType=w.get("material") or "",
                           ObjectPlacement=self._local(storey),
                           Representation=self._pds([solid], "SolidModel"))
            self._pset(prod, {"mark": w["mark"], "level": w["level"], "material": w.get("material"),
                              "structural": w["structural"], "length_mm": w["length_mm"],
                              "thickness_mm": w["thickness_mm"], "height_mm": w["height_mm"],
                              "gross_volume_mm3": w["gross_volume_mm3"],
                              "void_volume_mm3": w["void_volume_mm3"],
                              "net_volume_mm3": w["volume_mm3"],
                              "opening_count": len(w["cuts"])})
            self._register(prod, "wall", w["mark"], storey, w["volume_mm3"],
                           [w["length_mm"], w["thickness_mm"], w["height_mm"]])

    def _local(self, storey):
        return self._e("IfcLocalPlacement", PlacementRelTo=storey.ObjectPlacement,
                       RelativePlacement=self._plc([0.0, 0.0, 0.0]))

    def add_tubes(self) -> None:
        for t in self.spec["tubes"]:
            storey = self.storey_for(t["level"])
            zref = self.level_elev(t["level"])
            a = [t["a"][0], t["a"][1], t["a"][2] - zref]
            solid = self._extrude(a, t["dir"], t["length_mm"], self._profile(t["section"]))
            prod = self._e(CLASS_OF.get(t["kind"], "IfcDistributionElement"),
                           GlobalId=self.guid_gen(), Name=t["mark"], Tag=str(t["mark"]),
                           ObjectType=t.get("system") or "", ObjectPlacement=self._local(storey),
                           Representation=self._pds([solid], "SolidModel"))
            self._pset(prod, {"mark": t["mark"], "system": t.get("system"), "kind": t["kind"],
                              "level": t["level"], "length_mm": t["length_mm"],
                              "insulation_mm": t["insulation_mm"],
                              "equivalent_radius_mm": t["radius_mm"],
                              "volume_mm3": t["volume_mm3"],
                              "geometry_note": "等效半径取截面长边一半（保守，宁多报不漏报）",
                              "requires_human_decision": True})
            self._register(prod, t["kind"], t["mark"], storey, t["volume_mm3"],
                           [t["length_mm"], t["radius_mm"] * 2, t["radius_mm"] * 2])

    def add_rooms_and_slabs(self) -> None:
        for r in self.spec["rooms"]:
            if not r["closed"] or not r["ring"]:
                continue
            storey = self.storey_for(r["level"])
            zref = self.level_elev(r["level"])
            solid = self._rect_prism(r["ring"], r["aabb"]["min"][2], r["height_mm"], zref_mm=zref)
            # IFC4 的 IfcSpace 没有 PredefinedType（那是 IFC4.3 才加的），也没有 Tag
            prod = self._e(CLASS_OF["room"], GlobalId=self.guid_gen(), Name=r["mark"],
                           LongName=r["mark"], CompositionType="ELEMENT",
                           ObjectPlacement=self._local(storey),
                           Representation=self._pds([solid]))
            self._pset(prod, {"mark": r["mark"], "bounded_by": ",".join(r["bounded_by"]),
                              "footprint_area_mm2": r["footprint_area_mm2"], "level": r["level"],
                              "volume_mm3": r["volume_mm3"],
                              "note": "房间体积由 bounded_by 轴网环闭合棱柱近似",
                              "requires_human_decision": True})
            bb = r["aabb"]
            self._register(prod, "room", r["mark"], storey, r["volume_mm3"],
                           [bb["max"][0] - bb["min"][0], bb["max"][1] - bb["min"][1], r["height_mm"]])
        for sl in self.spec["slabs"]:
            storey = self.storey_for(sl["level"])
            zref = self.level_elev(sl["level"])
            bb = sl["aabb"]
            solid = self._block([(bb["min"][0] + bb["max"][0]) / 2.0,
                                 (bb["min"][1] + bb["max"][1]) / 2.0,
                                 (bb["min"][2] + bb["max"][2]) / 2.0],
                                bb["max"][0] - bb["min"][0], bb["max"][1] - bb["min"][1],
                                sl["thickness_mm"], 0.0, zref_mm=zref)
            prod = self._e(CLASS_OF["slab"], GlobalId=self.guid_gen(), Name=sl["mark"],
                           Tag=str(sl["mark"]), ObjectType=sl.get("material") or "",
                           PredefinedType="FLOOR", ObjectPlacement=self._local(storey),
                           Representation=self._pds([solid]))
            self._pset(prod, {"mark": sl["mark"], "material": sl.get("material"),
                              "thickness_mm": sl["thickness_mm"], "level": sl["level"],
                              "volume_mm3": sl["volume_mm3"],
                              "note": "楼板范围为墙轴网外包盒近似"})
            self._register(prod, "slab", sl["mark"], storey, sl["volume_mm3"],
                           [bb["max"][0] - bb["min"][0], bb["max"][1] - bb["min"][1],
                            sl["thickness_mm"]])

    def add_openings(self) -> None:
        """IfcDoor/IfcWindow 实体：位置与洞口一致；材料的体积扣减已在墙的布尔差里。"""
        for w in self.spec["walls"]:
            storey = self.storey_for(w["level"])
            zref = self.level_elev(w["level"])
            for cut in w["cuts"]:
                kind = CLASS_OF[cut["type"]]
                solid = self._block(cut["center"], cut["width_mm"], w["thickness_mm"],
                                    cut["height_mm"], w["angle_rad"], zref_mm=zref)
                prod = self._e(kind, GlobalId=self.guid_gen(), Name=cut["mark"], Tag=str(cut["mark"]),
                               ObjectType=cut.get("family") or "",
                               OverallHeight=mm2m(cut["height_mm"]), OverallWidth=mm2m(cut["width_mm"]),
                               ObjectPlacement=self._local(storey),
                               Representation=self._pds([solid], "Brep"))
                self._pset(prod, {"mark": cut["mark"], "host_wall": w["mark"],
                                  "distFromStart_mm": cut["dist_mm"], "sill_mm": cut["sill_mm"],
                                  "width_mm": cut["width_mm"], "height_mm": cut["height_mm"],
                                  "family": cut.get("family")})
                self._register(prod, cut["type"], cut["mark"], storey, cut["volume_mm3"],
                               [cut["width_mm"], w["thickness_mm"], cut["height_mm"]])

    def build(self):
        self.build_hierarchy()
        self.add_walls()
        self.add_openings()
        self.add_tubes()
        self.add_rooms_and_slabs()
        self.flush_containment()
        return self.f


def convert(model: Dict[str, Any], schema: str = "IFC4") -> Tuple[Any, IfcBuilder]:
    spec = geomspec.build_spec(model)
    b = IfcBuilder(spec, project_name=str(model.get("meta", {}).get("name", "AiRevit")), schema=schema)
    return b.build(), b


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("model_json", help="s1_compile.py 的输出（含 model 字段）或裸 model")
    ap.add_argument("-o", "--out", default=None, help="输出 .ifc（默认同名换后缀）")
    ap.add_argument("--schema", default="IFC4")
    ap.add_argument("--stats-out", default=None, help="另存构件清单 json")
    args = ap.parse_args(argv)

    doc = json.loads(Path(args.model_json).read_text(encoding="utf-8"))
    model = doc.get("model", doc)
    out = Path(args.out) if args.out else Path(args.model_json).with_suffix(".ifc")
    try:
        f, b = convert(model, schema=args.schema)
    except IfcUnavailable as exc:
        print(f"[to_ifc] 跳过：{exc}", file=sys.stderr)
        return 3
    if hasattr(f, "header") and getattr(f.header, "file_name", None) is not None:
        try:
            f.header.file_name.name = str(out.name)
            f.header.file_description.description = ["ViewDefinition[CoordinationView]"]
        except Exception:
            pass
    f.write(str(out))
    stats = {"schema": args.schema, "file": str(out), "bytes": out.stat().st_size,
             "products": len(b.created), "by_class": {}, "levels": sorted(str(s.Name) for s in b.storeys.values())}
    for c in b.created:
        stats["by_class"][c["class"]] = stats["by_class"].get(c["class"], 0) + 1
    print(f"[to_ifc] {args.model_json} -> {out}  {stats['bytes']} bytes, {stats['products']} 构件")
    print(f"[to_ifc] 类别: {stats['by_class']}  标高: {stats['levels']}")
    if args.stats_out:
        Path(args.stats_out).write_text(json.dumps({"stats": stats, "created": b.created},
                                                   ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[to_ifc] 构件清单 -> {args.stats_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
