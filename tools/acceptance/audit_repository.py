# -*- coding: utf-8 -*-
"""audit_repository.py — 仓库真实性与凭据审计（本地 git 元数据，不联网）。

检查：
  * 当前 HEAD / 分支 / 是否存在指定提交
  * Print3D / Mesh3D 源文件是否完整入库（对照期望清单）
  * README 是否登记了 Print3D 入口（文档与代码一致性）
  * 工作树是否混入敏感凭据（ghp_ / github_pat_）

用法：
    python tools/acceptance/audit_repository.py --expect-sha 6059cab
    python tools/acceptance/audit_repository.py --json report.json
退出码：0 全 PASS；1 有 FAIL。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parents[2]

EXPECT_FILES = [
    "src/Print3D/__init__.py", "src/Print3D/printers.py", "src/Print3D/pieces.py",
    "src/Print3D/orient.py", "src/Print3D/analysis.py", "src/Print3D/layout.py",
    "src/Print3D/drawing.py", "src/Print3D/pipeline.py",
    "src/GeoDraw/__init__.py", "src/GeoDraw/dxf.py",
    "src/GeoDraw/sheet.py", "src/Print3D/run_print3d.py",
    "src/Mesh3D/printing.py", "src/Mesh3D/run_mesh3d.py",
    "tests/unit/test_print3d.py",
]


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True,
                              text=True, timeout=30).stdout.strip()
    except Exception:
        return ""


def _check(results: List[Dict[str, Any]], name: str, ok: bool, detail: str = "") -> None:
    results.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})


def audit(expect_sha: str = "") -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    head = _git("rev-parse", "HEAD")
    branch = _git("branch", "--show-current")
    _check(results, "仓库是有效的 git 工作树", bool(head), head[:12])
    if expect_sha:
        all_sha = _git("rev-list", "--all")
        _check(results, f"提交 {expect_sha} 在历史中",
               any(s.startswith(expect_sha) for s in all_sha.splitlines()))

    missing = [p for p in EXPECT_FILES if not (REPO / p).exists()]
    _check(results, "Print3D/Mesh3D 源文件完整入库", not missing, f"缺失 {missing}")

    readme = (REPO / "README.md").read_text(encoding="utf-8") if (REPO / "README.md").exists() else ""
    _check(results, "README 登记 Print3D 入口",
           "src.Print3D.run_print3d" in readme or "src/Print3D/run_print3d" in readme)

    # 凭据扫描（工作树文本文件）
    hits: List[str] = []
    for fp in REPO.rglob("*"):
        if not fp.is_file() or ".git" in fp.parts or fp.suffix in {".stl", ".3mf", ".glb", ".png"}:
            continue
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if re.search(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}", txt):
            hits.append(str(fp.relative_to(REPO)))
    _check(results, "工作树无泄露凭据", not hits, f"命中文件 {hits[:5]}")

    npass = sum(1 for r in results if r["status"] == "PASS")
    return {"status": "PASS" if npass == len(results) else "FAIL",
            "head": head, "branch": branch, "total": len(results),
            "pass": npass, "fail": len(results) - npass, "results": results}


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--expect-sha", default="")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    report = audit(args.expect_sha)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(f"[audit] {report['status']} {report['pass']}/{report['total']} PASS "
          f"(HEAD {report['head'][:12]} @ {report['branch']})")
    for r in report["results"]:
        if r["status"] != "PASS":
            print(f"  FAIL {r['name']}: {r['detail']}", file=sys.stderr)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
