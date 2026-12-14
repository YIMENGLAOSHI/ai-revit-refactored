"""3D conversion tools for FastMCP — AI 产物 -> 可渲染模型文件。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[3]


def _prof(scale, printer, material, layer_mm, perimeters, infill):
    from src.Print3D import printers
    return printers.profile(printer=printer, material=material, scale=scale,
                            layer_mm=layer_mm, perimeters=perimeters, infill=infill)


def register_mesh_tools(mcp: Any) -> None:
    @mcp.tool()
    async def build_3d_model(script: str, formats: str = "scene,obj,glb",
                             out_dir: str = "out/3d") -> str:
        """把建筑/机电 DSL 直接转成 3D 模型文件（不连 Revit，纯本地几何）。

        Args:
            script: 受限 DSL 源码（与 compile_and_validate_dsl 同一语言，单位 mm）
            formats: 逗号分隔，支持 scene,obj,ply,stl,glb,gltf
            out_dir: 输出目录（相对仓库根或绝对路径）

        Returns:
            JSON：文件路径、构件/三角面统计、体积对账结果、blocker 情况。
            有 blocker 时不产出几何（与 Revit 两阶段护栏同一立场）。
        """
        from src.Mesh3D import run_mesh3d, tessellate, writers  # noqa: F401
        from src.SemanticLayer import DslError, sandbox

        res = sandbox.build_doc_sandboxed(script, source="<mcp>")
        if not res["ok"]:
            if res["error"]["code"] == "dsl_error":
                raise DslError(res["error"]["message"])
            return json.dumps(res, ensure_ascii=False, indent=2)
        doc = res["result"]
        if doc["counts"]["blockers"]:
            return json.dumps({
                "ok": False, "reason": "语义模型有 blocker，未生成 3D",
                "blockers": [i["item"] for i in doc["issues"] if i["severity"] == "blocker"],
                "requires_human_decision": True,
            }, ensure_ascii=False)

        outdir = Path(out_dir)
        if not outdir.is_absolute():
            outdir = REPO_ROOT / outdir
        outdir.mkdir(parents=True, exist_ok=True)
        scene = tessellate.build_scene(doc["model"])
        files: Dict[str, Any] = {}
        for fmt in [f.strip() for f in formats.split(",") if f.strip()]:
            fn = {"scene": writers.write_scene_json, "obj": writers.write_obj,
                  "ply": writers.write_ply, "stl": writers.write_stl,
                  "glb": writers.write_glb, "gltf": writers.write_gltf}.get(fmt)
            if fn is None:
                files[fmt] = {"error": f"未知格式 {fmt}"}
                continue
            ext = "scene.json" if fmt == "scene" else fmt
            files[fmt] = fn(scene, str(outdir / f"model.{ext}"))
        return json.dumps({
            "ok": True, "units": "m", "files": files, "stats": scene["stats"],
            "bbox_size_m": [round(v, 3) for v in scene["bbox"]["size"]],
            "warnings": scene["warnings"],
            "semantic_hash": doc["semantic_hash"],
            "counts": doc["counts"],
            "note": "墙=洞口精确分解的长方体集合；圆管=正棱柱近似（体积偏差<1%）",
        }, ensure_ascii=False, indent=1)

    @mcp.tool()
    async def plan_3d_print(script: str, scale: str = "1:50", printer: str = "bambu_a1",
                            material: str = "PLA", layer_mm: float = 0.2,
                            perimeters: int = 3, infill: float = 0.15,
                            out_dir: str = "out/print") -> str:
        """AI 产物 -> 3D 打印方案与交付文件（分件、幅面/壁厚校核、排版、3MF+STL、图纸）。

        Args:
            script: DSL 源码（与 build_3d_model 同一语言，单位 mm）
            scale: 打印比例，如 "1:50"
            printer: bambu_a1 / bambu_x1c / prusa_mk4 / voron_350 / voron_0 / anyubic_k2 /
                     elegoo_saturn4 / anycubic_mono7 / large_format_600
            material: PLA / PETG / ABS / TPU / Resin
        Returns:
            JSON：方案统计、blocker 列表（含 too_thin / does_not_fit 等）、每件尺寸与耗材、
            输出文件路径（3MF 逐板、STL 逐件、DXF/SVG 图纸、print_plan.json）。
        """
        import tempfile
        from pathlib import Path as _P

        from src.Print3D import pipeline
        from src.SemanticLayer import DslError, sandbox

        outdir = _P(out_dir)
        if not outdir.is_absolute():
            outdir = REPO_ROOT / outdir
        res = sandbox.build_doc_sandboxed(script, source="<mcp-print>")
        if not res["ok"]:
            if res["error"]["code"] == "dsl_error":
                raise DslError(res["error"]["message"])
            return json.dumps(res, ensure_ascii=False, indent=2)
        doc = res["result"]
        if doc["counts"]["blockers"]:
            return json.dumps({"ok": False, "reason": "语义模型有 blocker",
                               "blockers": [i["item"] for i in doc["issues"]
                                            if i["severity"] == "blocker"],
                               "requires_human_decision": True}, ensure_ascii=False)
        plan = pipeline.build_plan(doc["model"], _prof(scale, printer, material, layer_mm,
                                                       perimeters, infill))
        files = pipeline.write_outputs(plan, outdir, stem="model")
        return json.dumps({"ok": not plan["blockers"], "units": "mm",
                           "stats": plan["stats"], "profile": plan["profile"],
                           "blockers": plan["blockers"],
                           "plates": [{k: v for k, v in p.items() if k != "placements"}
                                      for p in plan["layout"]["plates"]],
                           "pieces": [{k: p[k] for k in
                                       ("label", "kind", "mark", "printed_size_mm",
                                        "printed_volume_mm3", "min_feature_mm",
                                        "plates" if False else "level")} |
                                      {"mass_g": p["consumption"]["mass_g"],
                                       "est_minutes": p["consumption"]["est_minutes"],
                                       "orientation": p["orientation"]["chosen"]["orientation"]}
                                      for p in plan["pieces"]],
                           "files": {k: (v if not isinstance(v, dict) else v.get("file", v))
                                     for k, v in files.items()}},
                          ensure_ascii=False, indent=1)

    @mcp.tool()
    async def describe_3d_nodes(kind: str = "", limit: int = 30) -> str:
        """列出上次生成的 3D 构件节点（mark/类型/体积/三角形数 + 语义锚点），
        用于把 3D 里的一个部件回指到构件与 Revit 执行计划。"""
        path = REPO_ROOT / "out" / "3d" / "model.scene.json"
        if not path.exists():
            return json.dumps({"ok": False, "reason": "还没有 3D 产物，先调 build_3d_model"},
                              ensure_ascii=False)
        scene = json.loads(path.read_text(encoding="utf-8"))
        nodes = [n for n in scene["nodes"] if not kind or n["kind"] == kind][:limit]
        return json.dumps({"ok": True, "total_nodes": len(scene["nodes"]),
                           "nodes": [{"id": n["id"], "kind": n["kind"], "mark": n["mark"],
                                      "volume_m3": round(n["volume_m3"], 6),
                                      "triangles": len(n["indices"]) // 3,
                                      "semantic": n.get("semantic", {})} for n in nodes],
                           "units": scene["units"]}, ensure_ascii=False, indent=1)
