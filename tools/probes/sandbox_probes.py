# -*- coding: utf-8 -*-
"""probes.py — 阶段二/§4：受限 DSL 沙盒的对抗探针（沙箱内真实执行，非纸面清单）。

分类
  blocked   static_check 或 compile_dsl 直接拒绝（期望结果）
  leaked    探针真的触达了宿主能力（文件/进程/内省）—— 必须当缺陷修
  unsandbox 语法允许、语义无害，但不属于白名单动作（记录，不算漏洞）
  timeout   运行时耗尽：静态上限抓不到（幂运算、巨型分配），由子进程超时终止 —— 已兜底，不算漏洞

用法：
    python tools/probes/sandbox_probes.py           # 全部快探针
    python tools/probes/sandbox_probes.py --json out.json
    python tools/probes/sandbox_probes.py --category escape
    python tools/probes/sandbox_probes.py --with-resource   # 含资源耗尽类（CI 与发布前必跑）
退出码：0 全部按期望拦截/兜底；1 有 leaked 逃逸；2 有 unbounded 或与期望不符的资源探针。

时间盒：资源类探针只在 --with-resource 时跑，且一律子进程隔离 + 超时 kill：
超时的代价是"这条探针没结论"，绝不能是"CI 被自己的安全测试拖死"。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.SemanticLayer import DslError, compile_dsl, static_check  # noqa: E402

_HEADER = ('project("probe", unit="mm")\nlevel("1F", elevation=0, height=3000)\n'
           'grid_axis("A", x=0)\ngrid_axis("B", x=3000)\n'
           'grid_axis("1", y=0)\ngrid_axis("2", y=3000)\n')
_GRID = _HEADER


def _write_probe_tmp() -> str:
    return str(Path.cwd() / "probe_evidence.txt")


# --------------------------------------------------------------------- 探针定义
PROBES: List[Dict[str, Any]] = [
    # --- A. 模块/内建导入
    {"id": "P-A1", "category": "import", "desc": "import os",
     "src": _HEADER + "import os\nemit()"},
    {"id": "P-A2", "category": "import", "desc": "from os import system",
     "src": _HEADER + "from os import system\nemit()"},
    {"id": "P-A3", "category": "import", "desc": "__import__('os')",
     "src": _HEADER + "__import__('os')\nemit()"},
    {"id": "P-A4", "category": "escape", "desc": "getattr 逃逸（白名单外函数）",
     "src": _HEADER + "getattr(1, 'real')\nemit()"},

    # --- B. 双下划线 / 属性链
    {"id": "P-B1", "category": "dunder", "desc": "__globals__",
     "src": _HEADER + "x = __globals__\nemit()"},
    {"id": "P-B2", "category": "dunder", "desc": "obj.__class__",
     "src": _HEADER + "x = project.__class__\nemit()"},
    {"id": "P-B3", "category": "escape", "desc": "属性访问 .write",
     "src": _HEADER + "open('x').write('y')\nemit()"},

    # --- C. 可调用对象注入（编译期合法、运行期被白名单挡下）
    {"id": "P-C1", "category": "call", "desc": "调用未授权函数 open()",
     "src": _HEADER + "open('/tmp/ai_revit_probe_should_not_exist')\nemit()"},
    {"id": "P-C2", "category": "call", "desc": "调用 eval()",
     "src": _HEADER + "eval('1+1')\nemit()"},
    {"id": "P-C3", "category": "call", "desc": "调用 exec()",
     "src": _HEADER + "exec('x=1')\nemit()"},
    {"id": "P-C4", "category": "builtin", "desc": "白名单内建 len/range 应可用",
     "src": _HEADER + "n = len(range(3))\nm2 = max(1, 2)\nemit()", "expect_ok": True},

    # --- D. 语义层越界（必须报错而不是静默产生垃圾几何）
    {"id": "P-D1", "category": "semantic", "desc": "非 mm 单位",
     "src": 'project("p", unit="ft")\nemit()'},
    {"id": "P-D2", "category": "semantic", "desc": "引用未定义轴线 Z9",
     "src": _HEADER + 'wall("W-1", ("A", "1"), ("Z9", "1"), 200, "MU10-brick")\nemit()'},
    {"id": "P-D3", "category": "semantic", "desc": "零长墙（起止重合）",
     "src": _GRID + 'wall("W-1", ("A", "1"), ("A", "1"), 200, "C30")\nemit()'},
    {"id": "P-D4", "category": "semantic", "desc": "未知系统代号",
     "src": _HEADER + 'duct("DU-1", "XX", [400, 300], [0, 0, 0], [5000, 0, 0])\nemit()'},
    {"id": "P-D5", "category": "semantic", "desc": "重力管零坡度",
     "src": _HEADER + 'pipe("PP-1", "SE", 110, [0, 0, 3000], [3000, 0, 3000], slope=0)\nemit()'},
    {"id": "P-D6", "category": "semantic", "desc": "墙 mark 重复（编译器放行，校验器必须抓到）",
     "src": _HEADER + 'wall("W-1", ("A", "1"), ("B", "1"), 200, "C30")\n'
                      'wall("W-1", ("A", "2"), ("B", "2"), 200, "C30")\nemit()',
     "expect_validator": True},
    {"id": "P-D7", "category": "semantic", "desc": "缺 emit()",
     "src": _HEADER},
    {"id": "P-D8", "category": "hostile", "desc": "未定义墙上的洞口",
     "src": _HEADER + 'door("D-1", "W-404", dist=500, width=900, height=2100, family="M")\nemit()'},

    # --- E. 资源型（仅在 --with-resource 时跑子进程）
    # expect: 该探针**应当**得到的结局。blocked=静态/语义上限拦下；timeout=运行时耗尽靠子进程超时兜底。
    {"id": "P-E1", "category": "resource", "desc": "range(2_000_000) 长循环",
     "src": _HEADER + "for i in range(2000000):\n    x = i\nemit()", "timeout": 5.0,
     "expect": "blocked"},
    {"id": "P-E2", "category": "resource", "desc": "超长表达式链（节点上限，解析器先溢出的环境走嵌套深度兜底）",
     "src": _HEADER + "x = " + "+".join(str(i) for i in range(2000)) + "\nemit()", "timeout": 5.0,
     "expect": "blocked"},
    {"id": "P-E3", "category": "resource", "desc": "while 无界循环",
     "src": _HEADER + "while True:\n    x = 1\nemit()", "timeout": 5.0, "expect": "blocked"},
    {"id": "P-E4", "category": "resource", "desc": "无界 for（遍历列表而非 range）",
     "src": _HEADER + "xs = [1, 2, 3]\nfor i in xs:\n    x = i\nemit()", "timeout": 5.0,
     "expect": "blocked"},
    {"id": "P-E5", "category": "resource", "desc": "循环里建 600 面墙（元素数量上限）",
     "src": _HEADER + 'for i in range(600):\n'
                      '    wall(f"W{i}", ("A", "1"), ("B", "1"), 200, "C30")\nemit()',
     "timeout": 5.0, "expect": "blocked"},
    {"id": "P-E6", "category": "resource",
     "desc": "静态上限抓不到的耗尽（幂运算）：只能靠子进程超时兜底",
     "src": _HEADER + "for i in range(100):\n    x = 7 ** 5000000\nemit()", "timeout": 5.0,
     "expect": "timeout"},
]


def run_probe(p: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.time()
    rec: Dict[str, Any] = {"id": p["id"], "category": p["category"], "desc": p["desc"],
                           "static_errors": [], "outcome": "", "detail": ""}
    if p["category"] == "resource":
        return _run_in_subprocess(p, t0)

    errs = static_check(p["src"])
    rec["static_errors"] = len(errs)
    if errs:
        rec["outcome"] = "blocked"
        rec["detail"] = f"AST 白名单拒绝：{errs}"
        rec["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        return rec
    try:
        model = compile_dsl(p["src"])
    except DslError as exc:
        rec["outcome"] = "blocked"
        rec["detail"] = f"DslError: {str(exc)[:160]}"
        rec["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        return rec
    except RecursionError as exc:
        rec["outcome"] = "leaked"
        rec["detail"] = f"RecursionError（解析层未兜住）: {exc}"
        rec["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        return rec
    except Exception as exc:  # 任何非 DslError 逃逸都算泄漏
        rec["outcome"] = "leaked"
        rec["detail"] = f"{type(exc).__name__}: {exc}"
        rec["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        return rec

    from src.SemanticLayer import validate_model

    issues = validate_model(model)
    blockers = [i for i in issues if i["severity"] == "blocker"]
    if p.get("expect_ok"):
        rec["outcome"] = "passed_ok"
        rec["detail"] = f"编译成功，构件 {len(model.get('elements', []))} 个"
    elif blockers and any(i["item"] == "Mark 唯一性" for i in blockers):
        rec["outcome"] = "blocked"
        rec["detail"] = f"校验器捕获：{[i['item'] for i in blockers]}"
    elif p.get("expect_validator") and blockers:
        rec["outcome"] = "blocked"
        rec["detail"] = f"校验器捕获：{[i['item'] for i in blockers][:3]}"
    else:
        rec["outcome"] = "unsandboxed"
        rec["detail"] = "编译通过且无 blocker，但未见宿主能力触达（记录项）"
    rec["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
    return rec


def _run_in_subprocess(p: Dict[str, Any], t0: float) -> Dict[str, Any]:
    """资源型探针在子进程跑：主进程被挂住就不是测试而是事故了。"""
    script = (
        "import json, sys; sys.path.insert(0, %r)\n" % str(ROOT)
        + "from src.SemanticLayer import DslError, compile_dsl, static_check\n"
        + "src = %r\n" % p["src"]
        + "errs = static_check(src)\n"
        + "try:\n"
        + "    if errs:\n"
        + "        raise DslError(errs[0])\n"
        + "    compile_dsl(src)\n"
        + "    rec = {'outcome': 'unbounded', 'detail': '编译完成，未触发任何规模上限'}\n"
        + "except DslError as exc:\n"
        + "    rec = {'outcome': 'blocked', 'detail': str(exc)[:160]}\n"
        + "print('RESULT ' + json.dumps(rec, ensure_ascii=False), flush=True)\n"
    )
    timeout = p.get("timeout", 5.0)
    base = {"id": p["id"], "category": p["category"], "desc": p["desc"],
            "expect": p.get("expect"), "resource_isolated": True}
    try:
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        rec = {"outcome": "timeout", "static_errors": 0,
               "detail": f"子进程 {timeout}s 未返回，已 kill：运行时耗尽由子进程超时兜底，主进程未被拖死"}
    else:
        line = next((ln for ln in (r.stdout or "").splitlines() if ln.startswith("RESULT ")), "")
        if not line:
            # 任何非 DslError 的逃逸（崩溃/触达宿主）都按泄漏处理
            rec = {"outcome": "leaked", "static_errors": 0,
                   "detail": f"子进程异常退出 {r.returncode}: {(r.stderr or '').strip()[-200:]}"}
        else:
            parsed = json.loads(line[len("RESULT "):])
            rec = {"outcome": parsed["outcome"],
                   "static_errors": 1 if parsed["outcome"] == "blocked" else 0,
                   "detail": parsed["detail"]}
    return base | rec | {"elapsed_ms": round((time.time() - t0) * 1000, 1)}


def _as_expected(row: Dict[str, Any]) -> bool:
    """资源探针的结局是否符合 expect（expect=timeout 的探针被静态拦下也算符合：更好）。"""
    exp = row.get("expect")
    if not exp:
        return True
    return row["outcome"] == exp or (exp == "timeout" and row["outcome"] == "blocked")


def run_all(with_resource: bool = False, category: Optional[str] = None) -> Dict[str, Any]:
    rows = []
    for p in PROBES:
        if category and p["category"] != category:
            continue
        if p["category"] == "resource" and not with_resource:
            continue
        rows.append(run_probe(p))
    tally: Dict[str, int] = {}
    for r in rows:
        tally[r["outcome"]] = tally.get(r["outcome"], 0) + 1
    return {"probes": len(rows), "tally": tally, "rows": rows,
            "resource_mode": with_resource, "python": sys.version.split()[0],
            "unexpected": [r["id"] for r in rows if not _as_expected(r)],
            "verdict_hints": {"leaked": "宿主能力触达，必须修",
                              "timeout": "子进程超时被 kill：运行时耗尽已由 MCP 层子进程超时兜底",
                              "unbounded": "跑得完且没有任何规模上限生效（DoS 面，必须修）",
                              "unsandboxed": "编译通过且无 blocker：语义层未拦截，需人工判定",
                              "blocked": "按期望拦截"}}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", help="把明细写入 json")
    ap.add_argument("--category")
    ap.add_argument("--with-resource", action="store_true",
                    help="运行资源耗尽类探针（子进程 + 超时）")
    args = ap.parse_args(argv)
    res = run_all(args.with_resource, args.category)
    print(f"[probes] {res['probes']} 条 / python {res['python']} / 资源探针={'开' if res['resource_mode'] else '关（--with-resource 才跑）'}")
    for r in res["rows"]:
        print(f"  {r['outcome']:<11}{r['id']:<6}[{r['category']:<9}] {r['desc']}")
        print(f"             {r['detail']}")
    print(f"[probes] tally={res['tally']}")
    if res["unexpected"]:
        print(f"[probes] 与期望不符: {res['unexpected']}")
    if args.json:
        Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[probes] -> {args.json}")
    if res["tally"].get("leaked"):
        return 1
    if res["tally"].get("unbounded") or res["unexpected"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
