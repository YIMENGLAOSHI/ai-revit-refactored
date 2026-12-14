#!/usr/bin/env python3
"""把散落产物汇编成自包含交付目录 DELIVERY/。

    python tools/delivery/build_package.py --outdir DELIVERY

产物分组、状态、哈希全部从真实文件读取。缺产物 -> 该组标 MISSING，
绝不假装存在；验收状态从各产物的 JSON 字段提取，不硬编码。

渲染与无头 C# 两项是**环境相关证据**（要 Blender / 要 Windows + dotnet），
本机常常跑不了：历史证据不能当成本次构建的 PASS，只有
  (a) 证据自带 source_commit 且等于当前 HEAD（且跟踪文件无改动），或
  (b) 证据文件是在本次构建开始之后写出的（本次实跑），或
  (c) 显式证据清单 out/evidence_manifest.json 声明它属于当前 HEAD
才算 FRESH；否则标 STALE（文件在但不是本次/本 commit 的）或 NOT_VERIFIED（没有证据）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))  # 直接跑脚本时让 tools.delivery 可导入

EVIDENCE_MANIFEST = REPO / "out" / "evidence_manifest.json"

# 交付分组：(目录名, 中文标题, [(源相对路径, 目标文件名)])
GROUPS = [
    ("01-项目模型", "项目模型", [
        ("examples/3d/mecha_room.scene.json", "scene.json"),
        ("examples/3d/mecha_room.glb", "model.glb"),
        ("examples/3d/mecha_room.manifest.json", "manifest.json"),
    ]),
    ("02-工程图纸", "工程图纸", [
        ("examples/print/mecha_room_plan.dxf", "平面图.dxf"),
        ("examples/print/mecha_room_sections.dxf", "剖面图.dxf"),
        ("examples/print/mecha_room_plan.svg", "平面图.svg"),
        ("examples/print/mecha_room_layout.svg", "床面排版.svg"),
        ("examples/print/mecha_room_parts.svg", "单件明细.svg"),
    ]),
    ("03-工程量清单", "工程量清单", [
        ("examples/boq/boq.json", "boq.json"),
        ("examples/boq/boq.csv", "工程量清单.csv"),
        ("examples/boq/boq.svg", "工程量清单.svg"),
    ]),
    ("04-构件加工清单", "构件加工清单", [
        ("examples/fabrication/cutlist.json", "cutlist.json"),
        ("examples/fabrication/cutlist.csv", "下料清单.csv"),
        ("examples/fabrication/cutlist.svg", "下料清单.svg"),
    ]),
    ("05-3D打印包", "3D 打印包", [
        ("examples/print/mecha_room_print_plan.json", "print_plan.json"),
        ("examples/print/mecha_room_all_pieces.3mf", "全部件.3mf"),
        ("examples/print/mecha_room_plate01.3mf", "板01.3mf"),
        ("examples/print/mecha_room_plate02.3mf", "板02.3mf"),
        ("examples/print/mecha_room_plate03.3mf", "板03.3mf"),
        ("examples/print/index.html", "打印包原页.html"),
    ]),
    ("06-渲染证据", "渲染证据", [
        # 候选源按优先级排列：先本次流水线产物 out/render，再入库的历史证据 examples/render。
        # 状态判据见 classify_evidence —— 选了哪一份，checks 里就按哪一份的时效性判定。
        (("out/render/iso.png", "examples/render/iso.png"), "轴测.png"),
        (("out/render/front.png", "examples/render/front.png"), "正立面.png"),
        (("out/render/side.png", "examples/render/side.png"), "侧立面.png"),
        (("out/render/top.png", "examples/render/top.png"), "俯视.png"),
        (("out/render/render_evidence.json", "examples/render/render_evidence.json"),
         "render_evidence.json"),
        (("out/render/render_meta.json", "examples/render/render_meta.json"), "render_meta.json"),
    ]),
    ("07-无头验证", "无头 C# 验证（无 Revit / 无 GPU）", [
        ("docs/HEADLESS-CI-RUN.log", "HEADLESS-CI-RUN.log"),
        ("docs/HEADLESS-CI-RESULTS.md", "结果说明.md"),
        ("stub/RevitAPI/RevitAPI.cs", "RevitAPI.stub.cs"),
        ("stub/RevitAPIUI/RevitAPIUI.cs", "RevitAPIUI.stub.cs"),
    ]),
    ("08-IFC渲染", "IFC 几何渲染（ifcopenshell.geom）", [
        ("examples/mecha_room_render.png", "IFC渲染.png"),
    ]),
    ("09-成本报告", "3D 打印成本报告", [
        ("examples/print/mecha_room_cost_report.json", "cost_report.json"),
    ]),
    ("10-发送安全门", "发送前安全门（确认绑定哈希+时间戳 / 改动即作废 / unknown 不重发）", [
        ("examples/print/mecha_room_gate.json", "gate_approval.json"),
        ("src/Print3D/gate.py", "gate.py"),
        ("tests/unit/test_print_gate.py", "test_print_gate.py"),
    ]),
]

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True,
                              timeout=20).stdout.strip()
    except Exception:
        return ""


def _git_sha() -> str:
    return _git("rev-parse", "--short", "HEAD") or "unknown"


def _tracked_tree_clean() -> bool:
    """只看待跟踪文件：CI 会往 out/ 写未跟踪产物，那不算"源码被改过"。"""
    return _git("status", "--porcelain", "--untracked-files=no") == ""


def _resolve(candidates: Any) -> str:
    """分组条目可以是单个相对路径，也可以是按优先级排列的候选路径列表。"""
    if isinstance(candidates, str):
        return candidates
    for rel in candidates:
        if (REPO / rel).exists():
            return rel
    return candidates[0]


def _load_evidence_manifest(path: Path = EVIDENCE_MANIFEST) -> Dict[str, Any]:
    """显式证据清单：{"items": {"<检查名>": {"path": ..., "source_commit": ...}}}。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        items = data.get("items")
        return items if isinstance(items, dict) else {}
    except Exception:
        return {}


def classify_evidence(path: Path, head_sha: str, tree_clean: bool, run_started_at: float,
                      declared_commit: Optional[str] = None) -> Dict[str, str]:
    """判定一份环境相关证据的时效性 -> {"state": FRESH|STALE|MISSING, "reason": str}。

    FRESH 只认三种情况（按判定顺序，满足其一）：
      1. 证据文件的 mtime 不早于本次构建开始时间（本次实跑，与工作树状态无关）；
      2. 证据自带的 source_commit 等于当前 HEAD，且跟踪文件无改动；
      3. 显式证据清单声明它属于当前 HEAD（declared_commit），且跟踪文件无改动。
    其余一律 STALE；文件不存在是 MISSING。
    """
    path = Path(path)
    if not path.exists():
        return {"state": "MISSING", "reason": "证据文件不存在"}
    if path.stat().st_mtime >= run_started_at:
        return {"state": "FRESH", "reason": "证据文件在本次构建开始之后写出（本次实跑）"}
    if not tree_clean:
        return {"state": "STALE", "reason": "跟踪文件有未提交改动，按 commit 绑定的证据不覆盖当前工作树"}
    if head_sha:
        if declared_commit and head_sha.startswith(declared_commit.strip().lower()):
            return {"state": "FRESH", "reason": f"证据清单声明 source_commit={declared_commit[:12]}，与当前 HEAD 一致"}
        try:
            stamped = str(json.loads(path.read_text(encoding="utf-8")).get("source_commit") or "")
        except Exception:
            stamped = ""  # 日志类证据没有 JSON 头，只能靠清单或文件时间
        if stamped and head_sha.startswith(stamped.strip().lower()):
            return {"state": "FRESH", "reason": f"证据自带 source_commit={stamped[:12]}，与当前 HEAD 一致"}
    return {"state": "STALE", "reason": "证据早于本次构建，且未标注与当前 HEAD 一致的 source_commit"}


def build(outdir: Path) -> Dict[str, Any]:
    outdir = Path(outdir)
    if not outdir.is_absolute():
        outdir = REPO / outdir
    outdir.mkdir(parents=True, exist_ok=True)
    run_started_at = time.time()
    head_sha = _git("rev-parse", "HEAD")
    tree_clean = _tracked_tree_clean()
    declared = _load_evidence_manifest()

    groups: List[Dict[str, Any]] = []
    total_files = 0
    for dirname, title, entries in GROUPS:
        dest_dir = outdir / dirname
        dest_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for candidates, name in entries:
            src_rel = _resolve(candidates)
            src = REPO / src_rel
            if not src.exists():
                files.append({"name": name, "source": src_rel,
                              "status": "MISSING", "sha256": None, "bytes": 0})
                continue
            dst = dest_dir / name
            shutil.copy2(src, dst)
            files.append({
                "name": name, "source": src_rel, "status": "OK",
                "sha256": _sha256(dst), "bytes": dst.stat().st_size,
            })
            total_files += 1
        missing = sum(1 for f in files if f["status"] == "MISSING")
        groups.append({
            "dir": dirname, "title": title,
            "status": "MISSING" if missing == len(files) else
                      ("PARTIAL" if missing else "OK"),
            "files": files,
        })

    # 验收状态：从各产物真实 JSON 精确提取；交付包不自行编造结论。
    def nested_status(rel: str, *keys: str) -> str:
        try:
            d = json.loads((REPO / rel).read_text(encoding="utf-8"))
            for k in keys:
                d = d[k]
            return str(d)
        except Exception:
            return "UNKNOWN"

    checks = {
        "工程量清单对账": nested_status("examples/boq/boq.json", "reconciliation", "status"),
        "加工清单体积守恒": nested_status("examples/fabrication/cutlist.json", "reconciliation", "status"),
    }
    try:
        pp = json.loads((REPO / "examples/print/mecha_room_print_plan.json").read_text(encoding="utf-8"))
        checks["打印件可制造性"] = "PASS" if pp["stats"]["blockers"] == 0 else "FAIL"
    except Exception:
        checks["打印件可制造性"] = "UNKNOWN"

    # 环境相关证据：先判时效，再谈结论。历史证据永远不会被当成 PASS。
    evidence: Dict[str, Any] = {}

    def evidence_check(name: str, rel: str, recorded: str) -> None:
        entry = declared.get(name) or {}
        if entry.get("path") not in (None, rel):
            entry = {}  # 清单里指的是另一份文件，不适用于当前这份
        verdict = classify_evidence(REPO / rel, head_sha, tree_clean, run_started_at,
                                    declared_commit=entry.get("source_commit"))
        state = verdict["state"]
        checks[name] = recorded if state == "FRESH" else ("STALE" if state == "STALE" else "NOT_VERIFIED")
        evidence[name] = {"source": rel, "state": state, "reason": verdict["reason"],
                          "recorded_status": recorded if state != "MISSING" else None}

    render_rel = _resolve(("out/render/render_evidence.json", "examples/render/render_evidence.json"))
    evidence_check("渲染视觉门禁", render_rel,
                   nested_status(render_rel, "status") if (REPO / render_rel).exists() else "UNKNOWN")

    # 无头 C# 验证：读真实执行日志的结论，但只有本次/本 commit 的日志才算数
    hl_rel = "docs/HEADLESS-CI-RUN.log"
    if (REPO / hl_rel).exists():
        _t = (REPO / hl_rel).read_text(encoding="utf-8", errors="replace")
        recorded_cs = "PASS" if ("7/7" in _t and "no Revit install, no GPU" in _t) else "PARTIAL"
    else:
        recorded_cs = "UNKNOWN"
    evidence_check("无头C#验证", hl_rel, recorded_cs)

    checks["IFC几何渲染"] = "OK" if (REPO / "examples/mecha_room_render.png").exists() else "MISSING"
    try:
        cj = json.loads((REPO / "examples/print/mecha_room_cost_report.json").read_text(encoding="utf-8"))
        checks["成本报告"] = "OK" if cj.get("schema") == "ai-revit.cost/1" else "UNKNOWN"
    except Exception:
        checks["成本报告"] = "MISSING"

    try:
        gt = json.loads((REPO / "examples/print/mecha_room_gate.json").read_text(encoding="utf-8"))
        ap = (gt.get("approvals") or {}).get("mecha_room") or {}
        checks["发送安全门"] = "OK" if len(ap.get("file_sha256", "")) == 64 else "MISSING"
    except Exception:
        checks["发送安全门"] = "MISSING"

    manifest = {
        "schema": "ai-revit.delivery/1",
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "source_commit": _git_sha(),
        "source_tree_clean": tree_clean,
        "project": "机电机房-示例",
        "total_files": total_files,
        "groups": groups,
        "checks": checks,
        "evidence": evidence,
        "not_verified": [
            "Revit 实机加载端到端：本包不含实机证据；C# 是否已在当前 commit 无头编译通过，以 checks['无头C#验证'] 与 evidence 为准",
            "DXF 在真实 CAD 软件中打开（已做结构级读回）",
            "真实浏览器 WebGL 交互（构图/曝光/裁切仅在渲染证据为 PASS 时才算被覆盖）",
            "造价（无单价库，不出造价数字）",
        ],
    }
    (outdir / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # 自动生成静态首页（相对路径、双击可开）+ 甲方说明，让交付包自包含。
    try:
        from tools.delivery.render_index import build_index
        (outdir / "index.html").write_text(
            build_index(outdir / "MANIFEST.json"), encoding="utf-8")
    except Exception as e:
        manifest["index_error"] = str(e)
    src_readme = REPO / "tools/delivery/DELIVERY_README.md"
    if src_readme.exists():
        shutil.copy2(src_readme, outdir / "README.md")
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="生成甲方交付包")
    ap.add_argument("--outdir", default="DELIVERY")
    ap.add_argument("--json", default=None, help="另存 manifest 副本")
    args = ap.parse_args()
    outdir = Path(args.outdir)
    if not outdir.is_absolute():
        outdir = REPO / outdir
    m = build(outdir)
    text = json.dumps(m, ensure_ascii=False, indent=2)
    if args.json:
        Path(args.json).write_text(text, encoding="utf-8")
    print(f"[delivery] {m['total_files']} 文件 / {len(m['groups'])} 组 / commit {m['source_commit']}")
    for k, v in m["checks"].items():
        print(f"  {k}: {v}")
    bad = any(g["status"] == "MISSING" for g in m["groups"])
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
