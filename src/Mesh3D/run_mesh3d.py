# -*- coding: utf-8 -*-
"""run_mesh3d.py — AI 产物 -> 3D 模型文件（一条命令）。

输入可以是 .dsl、s1 的 model.json，或裸语义模型 json；输出：
    <stem>.scene.json  本仓可点选场景（含每个构件的 semantic 载荷）
    <stem>.obj/.mtl    Blender / Revit Direct Design 通用
    <stem>.ply         MeshLab / CloudCompare（带语义色）
    <stem>.stl         切片、算量复核、3D 打印
    <stem>.glb/.gltf   浏览器 / Cesium / 游戏引擎
    <stem>.manifest.json  构件 <-> 网格 <-> 单位 <-> 体积三种路径的对账结果

用法：
    python src/Mesh3D/run_mesh3d.py                        # 默认 examples/mecha_room.dsl
    python src/Mesh3D/run_mesh3d.py my.dsl --outdir out
退出码：0 成功；2 语义模型有 blocker；3 与 IFC 内核几何对不上。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.IFCPipeline import geomspec  # noqa: E402
from src.Mesh3D import printing, tessellate, writers  # noqa: E402

FORMATS = ("scene", "obj", "ply", "stl", "glb", "gltf")


def load_model(path: Path) -> Dict[str, Any]:
    """接受 .dsl / model.json / 裸 model.json。"""
    if path.suffix == ".dsl":
        from src.IFCPipeline.s1_compile import build_model

        doc = build_model(path.read_text(encoding="utf-8"), source=str(path))
        if doc["counts"]["blockers"]:
            raise SystemExit(f"语义模型有 {doc['counts']['blockers']} 个 blocker，拒绝出 3D："
                             + "; ".join(i["item"] for i in doc["issues"]
                                         if i["severity"] == "blocker"))
        return doc, doc["model"]
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw, raw.get("model", raw)


def run(src: Path, outdir: Path, formats: List[str], segments: int,
        cross_check_ifc: bool = True, split_fit: Optional[List[int]] = None) -> int:
    outdir.mkdir(parents=True, exist_ok=True)
    doc, model = load_model(src)
    stem = src.stem.replace(".model", "")
    scene = tessellate.build_scene(model, segments=segments)
    spec = geomspec.build_spec(model)

    files: Dict[str, Any] = {}
    for fmt in formats:
        fn = {"scene": writers.write_scene_json, "obj": writers.write_obj,
              "ply": writers.write_ply, "stl": writers.write_stl,
              "glb": writers.write_glb, "gltf": writers.write_gltf}[fmt]
        path = outdir / f"{stem}.{ 'glb' if fmt=='glb' else fmt }"
        if fmt == "scene":
            path = outdir / f"{stem}.scene.json"
        files[fmt] = fn(scene, path)
        print(f"[3d] {fmt:<5} -> {path.name}")

    # 三种独立路径的体积对账：geomspec 解析 / 本模块网格 / IFC 内核三角化
    analytic = {t["mark"]: t["volume_mm3"] / 1e9 for t in spec["tubes"]}
    analytic.update({w["mark"]: w["volume_mm3"] / 1e9 for w in spec["walls"]})
    meshed: Dict[str, float] = {}
    for n in scene["nodes"]:
        if n["kind"] in ("wall", "duct", "pipe", "tray", "beam"):
            meshed[n["mark"]] = meshed.get(n["mark"], 0.0) + n["volume_m3"]
    rows = []
    problems: List[str] = []
    for k in sorted(analytic):
        rel = abs(analytic[k] - meshed.get(k, float("nan"))) / max(analytic[k], 1e-9)
        ok = rel <= 0.03
        rows.append({"mark": k, "analytic_m3": round(analytic[k], 6),
                     "mesh_m3": round(meshed.get(k, float("nan")), 6),
                     "rel": round(rel, 5), "ok": ok})
        if not ok:
            problems.append(f"{k}: 解析 vs 网格体积差 {rel:.2%}")

    if cross_check_ifc:
        ifc_path = outdir / f"{stem}.ifc"
        if not ifc_path.exists() and (REPO_ROOT / "examples" / "mecha_room.ifc").exists():
            ifc_path = REPO_ROOT / "examples" / "mecha_room.ifc"
        if ifc_path.exists():
            try:
                from src.Mesh3D import from_ifc

                sc_ifc = from_ifc.scene_from_ifc(ifc_path)
                cmp = from_ifc.compare(scene, sc_ifc)
                files["ifc_cross_check"] = {"ifc": str(ifc_path), "bbox_delta_mm": cmp["bbox_delta_mm"],
                                            "mismatch": cmp["mismatch"],
                                            "checked": len(cmp["rows"])}
                problems += cmp["mismatch"]
                print(f"[3d] ifc   与 {ifc_path.name} 内核几何对账：{len(cmp['rows'])} 件，"
                      f"包围盒差 {cmp['bbox_delta_mm']} mm，不一致 {len(cmp['mismatch'])} 处")
            except Exception as exc:
                files["ifc_cross_check"] = {"available": False, "reason": str(exc)}
                print(f"[3d] ifc   交叉核对跳过：{exc}", file=sys.stderr)

    if split_fit:
        rep = printing.split_scene_to_fit(scene, tuple(split_fit), outdir / "split",
                                          prefix=stem)
        files["split_fit"] = {"build_mm": rep["build_mm"],
                              "oversized_nodes": rep["oversized_nodes"],
                              "pieces_written": rep["pieces_written"],
                              "failed_pieces": rep["failed_pieces"],
                              "stl_files": [f["file"] for f in rep["files"]]}
        (outdir / f"{stem}.split.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[3d] split 床幅 {rep['build_mm']}：超幅构件 {rep['oversized_nodes']} 个 -> "
              f"分件 {rep['pieces_written']} 块，盖面/水密失败 {rep['failed_pieces']} 处"
              f"（失败几何不写出，见 {stem}.split.json）")
        for r in rep["rows"]:
            if r["action"] == "split":
                flag = "ok" if (r["watertight"] and r["volume_rel"] < 1e-6 and not r["failures"]) else "!"
                vr = "n/a" if r["volume_rel"] is None else f"{r['volume_rel']:.2e}"
                why = ",".join(sorted({f["reason"] for f in r["failures"]})) or "-"
                print(f"   {flag} {r['id']} {r['size_mm']} -> {r['pieces']} 块 "
                      f"水密={r['watertight']} 体积相对误差={vr} "
                      f"{'DROPPED ' if r['dropped'] else ''}原因={why}")

    manifest = {
        "schema": "ai-revit.mesh3d.manifest/1",
        "source": {"input": str(src), "project": model.get("meta", {}).get("name"),
                   "semantic_hash": (doc or {}).get("semantic_hash")},
        "units": {"scene": "m", "semantic": "mm", "gltf": "m (Y-up, 导出时置换)"},
        "bbox": scene["bbox"], "stats": scene["stats"], "files": files,
        "volume_reconciliation": {"rows": rows, "mismatch": problems,
                                  "note": "analytic=geomspec；mesh=本模块三角化；ifc=IfcOpenShell 内核"},
        "node_index": [{"id": n["id"], "mark": n["mark"], "kind": n["kind"],
                        "triangles": len(n["indices"]) // 3,
                        "volume_m3": round(n["volume_m3"], 6),
                        "semantic": n.get("semantic", {})} for n in scene["nodes"]],
    }
    (outdir / f"{stem}.manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[3d] manifest -> {stem}.manifest.json  构件节点={len(scene['nodes'])} "
          f"三角面={scene['stats']['triangles']} 水密={scene['stats']['watertight_all']}")
    if scene["warnings"]:
        for wmsg in scene["warnings"]:
            print("   ! " + wmsg, file=sys.stderr)
    if problems:
        print(f"[3d] 体积对账有 {len(problems)} 处不一致：", file=sys.stderr)
        for p in problems[:10]:
            print("   - " + p, file=sys.stderr)
        return 3
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    # 跨平台稳健：中文 Windows 控制台默认 gbk，任何不可编码字符(µ/²/³/° 等)不应让 CLI 崩溃。
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="AI 产物 -> 3D 模型文件")
    ap.add_argument("src", nargs="?", default=str(REPO_ROOT / "examples" / "mecha_room.dsl"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "examples"))
    ap.add_argument("--formats", default=",".join(FORMATS),
                    help="逗号分隔，可选：" + ",".join(FORMATS))
    ap.add_argument("--segments", type=int, default=tessellate.SEGMENTS_CIRCLE,
                    help="圆截面的棱柱近似段数")
    ap.add_argument("--split-fit", metavar="WxHxD", default=None,
                    help="按成型空间（毫米，如 250x250x250）对超床幅构件做网格级分件，"
                         "额外写出 <outdir>/split/*.stl 与 <stem>.split.json；默认不启用")
    ap.add_argument("--no-ifc-check", action="store_true")
    ap.add_argument("--with-viewer", action="store_true",
                    help="把 web/viewer.html 一并拷到 outdir（同目录可直接读 model.scene.json）")
    args = ap.parse_args(argv)
    fmts = [f.strip() for f in args.formats.split(",") if f.strip() in FORMATS]
    if args.with_viewer:
        outdir = Path(args.outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        src_html = REPO_ROOT / "web" / "viewer.html"
        if src_html.exists():
            (outdir / "index.html").write_text(src_html.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"[3d] viewer -> {outdir / 'index.html'}")
    fit = None
    if args.split_fit:
        try:
            nums = [int(x) for x in args.split_fit.lower().replace("×", "x").split("x") if x.strip()]
        except ValueError:
            raise SystemExit("--split-fit 需为 宽x高x深 毫米整数，例如 250x250x250")
        if len(nums) != 3 or any(v <= 0 for v in nums):
            raise SystemExit("--split-fit 需为三个正整数，例如 250x250x250")
        fit = nums
    return run(Path(args.src), Path(args.outdir), fmts or ["scene"], args.segments,
               cross_check_ifc=not args.no_ifc_check, split_fit=fit)


if __name__ == "__main__":
    raise SystemExit(main())
