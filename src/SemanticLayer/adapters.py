"""Protocol-oriented adapter layer + Revit execution plan compiler (Blender-free)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from src.Contract.planhash import plan_hash


@dataclass
class NormalizedModel:
    """Canonical semantic representation: always mm + Z-up + provenance."""

    unit: str = "mm"
    up_axis: str = "Z"
    levels: List[Dict[str, Any]] = field(default_factory=list)
    elements: List[Dict[str, Any]] = field(default_factory=list)
    spaces: List[Dict[str, Any]] = field(default_factory=list)
    provenance: Dict[str, Any] = field(default_factory=dict)
    semantic_level: str = "bim"  # mesh | massing | bim


class ProtocolAdapter:
    semantic_level = "mesh"

    def ingest(self, source: Any) -> NormalizedModel:
        raise NotImplementedError

    @staticmethod
    def norm_unit(value: float, from_unit: str) -> float:
        factors = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "ft": 304.8, "in": 25.4}
        if from_unit not in factors:
            raise ValueError(f"不支持的单位: {from_unit}")
        return value * factors[from_unit]


class RevitAdapter(ProtocolAdapter):
    """Adapter for native Revit / DSL-to-Revit semantic elements."""

    semantic_level = "bim"

    def ingest(self, source: Dict[str, Any]) -> NormalizedModel:
        levels = [
            {"name": name, "elevation": info["elevation"], "height": info["height"]}
            for name, info in source.get("levels", {}).items()
        ]
        return NormalizedModel(
            unit=source.get("meta", {}).get("unit", "mm"),
            up_axis="Z",
            levels=levels,
            elements=list(source.get("elements", [])),
            spaces=list(source.get("rooms", [])),
            provenance={"source": "dsl_or_revit", "project": source.get("meta", {}).get("name", "")},
            semantic_level="bim",
        )


class McpAdapter(ProtocolAdapter):
    """Profile-driven MCP adapter enforcing semantic-level hard constraints."""

    def __init__(self, profile: Dict[str, Any]) -> None:
        self.profile = profile
        self.semantic_level = profile.get("semantic_level", "mesh")

    def ingest(self, source: Dict[str, Any]) -> NormalizedModel:
        elements = list(source.get("elements", []))
        if self.semantic_level == "mesh" and any(
            e.get("type") in ("wall", "door", "window") for e in elements
        ):
            raise ValueError("mesh 级来源不得产生 wall/door/window 语义")
        return NormalizedModel(
            unit=source.get("unit", "mm"),
            up_axis="Z",
            levels=list(source.get("levels", [])),
            elements=elements,
            spaces=list(source.get("spaces", [])),
            provenance={"tool": self.profile.get("tool", "unknown")},
            semantic_level=self.semantic_level,
        )


def compile_to_revit_plan(model: Dict[str, Any], wall_id_map: Dict[str, int] | None = None) -> Dict[str, Any]:
    """Compile a validated DSL semantic model into a Revit BridgeServer execution plan + plan_hash.

    Inspired by Sam-AEC/aec-model-bridge's two-phase approval gate:
    dry_run returns this plan and plan_hash; execution requires the exact matching hash.

    plan_hash 只有一种算法：PBH2（src/Contract/planhash.py，与 C# PlanHash.Compute 逐字节同规范），
    且只对 openings 求值 —— 这正是 /place_openings/plan 会回给客户端的那个 hash，
    因此本计划的 openings 可以原样 POST 给 /place_openings/execute 通过两阶段门禁。
    """
    wall_id_map = wall_id_map or {}
    walls_payload: List[Dict[str, Any]] = []
    openings_payload: List[Dict[str, Any]] = []

    for el in model.get("elements", []):
        if el.get("type") != "wall":
            continue
        walls_payload.append(
            {
                "mark": el["mark"],
                "level": el.get("level"),
                "start_mm": el["start"],
                "end_mm": el["end"],
                "thickness_mm": el["thickness"],
                "material": el.get("material"),
                "structural": el.get("structural", False),
            }
        )
        for op in el.get("openings", []):
            openings_payload.append(
                {
                    "wallMark": el["mark"],
                    "wallId": wall_id_map.get(el["mark"], 0),
                    "distFromStart": op["dist"],
                    "sillHeight": op["sill"],
                    "category": "Doors" if op["type"] == "door" else "Windows",
                    "typeName": op["family"],
                    "mark": op["mark"],
                }
            )

    # wallId=0 表示没拿到 Revit 侧的真实 ElementId：这样的 items 到了 /place_openings/execute
    # 只会逐条报"宿主墙不存在"。这里显式标出来并把计划标成不可执行，调用方必须补 wall_id_map。
    unmapped = [op["mark"] for op in openings_payload if op["wallId"] == 0]

    return {
        "project": model.get("meta", {}).get("name", "untitled"),
        "walls": walls_payload,
        "openings": openings_payload,
        "counts": {"walls": len(walls_payload), "openings": len(openings_payload)},
        "plan_hash": plan_hash(openings_payload),
        "executable": not unmapped,
        "unmapped_openings": unmapped,
    }
