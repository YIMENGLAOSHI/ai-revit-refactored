#!/usr/bin/env python3
"""渲染验收 CLI：scene.json -> 多视角 PNG -> 视觉门禁 -> JSON 证据。

    python src/RenderEvidence/run_render.py --outdir out/render
    python -m src.RenderEvidence.run_render --scene path.json --outdir out/render

没有 Blender 时输出 status=NOT_VERIFIED 并正常退出（exit 0），
绝不把「没渲染」伪装成「渲染通过」。门禁 FAIL 时 exit 3。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.RenderEvidence.visual_gate import analyze_outdir
else:
    from .visual_gate import analyze_outdir

REPO = Path(__file__).resolve().parents[2]
RENDER_SCRIPT = Path(__file__).resolve().parent / "render_scene.py"
DEFAULT_SCENE = REPO / "examples" / "mecha_room.scene.json"


def find_blender(explicit: str | None = None) -> str | None:
    candidates: List[str] = [
        explicit or "",
        os.environ.get("BLENDER_BIN", ""),
        shutil.which("blender") or "",
        "/opt/blender/blender",
        "/usr/bin/blender",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return str(Path(c).resolve())
    return None


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True,
                              timeout=20).stdout.strip()
    except Exception:
        return ""


def source_stamp() -> Dict[str, Any]:
    """证据绑定的源码版本：交付包据此判断这份渲染证据是不是"当前 commit 的那一次"。"""
    return {
        "source_commit": _git("rev-parse", "HEAD") or "unknown",
        "source_tree_clean": _git("status", "--porcelain", "--untracked-files=no") == "",
    }


def run(scene: Path, outdir: Path, blender: str | None) -> Dict[str, Any]:
    report: Dict[str, Any] = {
        "status": "NOT_VERIFIED",
        "scene": str(scene),
        "outdir": str(outdir),
        **source_stamp(),
    }
    outdir.mkdir(parents=True, exist_ok=True)
    if not scene.exists():
        report["reason"] = f"场景文件不存在：{scene}"
        return report
    if not blender:
        report["reason"] = "未找到 Blender；视觉验收跳过，不冒充通过"
        return report
    if not RENDER_SCRIPT.exists():
        report["reason"] = f"渲染脚本缺失：{RENDER_SCRIPT}"
        return report

    cmd = [blender, "-b", "-noaudio", "--factory-startup",
           "--python", str(RENDER_SCRIPT), "--", str(scene), str(outdir)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        report["reason"] = "Blender 渲染超时（>900s）"
        return report
    report["blender"] = blender
    report["render_exit"] = proc.returncode
    # 关键：Blender 在 --python 脚本抛异常时仍返回 0，不能只看退出码。
    # 用 render_meta.json 是否生成作为「脚本真正跑完」的判据。
    meta_path = outdir / "render_meta.json"
    if proc.returncode != 0 or not meta_path.exists():
        report["reason"] = "Blender 渲染失败（脚本异常或退出码非 0）"
        report["stderr_tail"] = proc.stderr[-1200:]
        report["stdout_tail"] = proc.stdout[-1200:]
        return report

    report["render_meta"] = json.loads(meta_path.read_text(encoding="utf-8"))
    report["gate"] = analyze_outdir(outdir)
    report["status"] = report["gate"]["status"]
    if report["status"] == "FAIL":
        report["reason"] = "视觉门禁未通过，见 gate.results"
    return report


def main() -> int:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="渲染验收（Blender 无头 + 视觉门禁）")
    ap.add_argument("--scene", default=str(DEFAULT_SCENE), help="scene.json 路径")
    ap.add_argument("--outdir", default="out/render", help="证据输出目录")
    ap.add_argument("--blender", default=None, help="Blender 可执行文件路径")
    ap.add_argument("--json", default=None, help="另存 JSON 报告路径")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    if not outdir.is_absolute():
        outdir = REPO / outdir
    report = run(Path(args.scene), outdir, find_blender(args.blender))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (outdir / "render_evidence.json").write_text(text, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(text, encoding="utf-8")
    print(text)
    return 3 if report["status"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
