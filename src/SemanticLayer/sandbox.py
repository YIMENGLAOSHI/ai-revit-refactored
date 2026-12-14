# -*- coding: utf-8 -*-
"""受限 DSL 编译的子进程隔离层：超时 + CPU/内存上限 + 结构化错误。

static_check 的 AST 白名单与规模上限挡不住所有耗尽型脚本（幂运算、巨型整数/字符串
分配都能用几个节点表达）。MCP 工具面又必须直接吃外部脚本，所以编译一律放进子进程：

* 父进程只等 ``timeout_s`` 秒，超时即 kill —— 主进程永不因 DSL 被拖死；
* 子进程在 POSIX 上给自己加 RLIMIT_CPU / RLIMIT_AS（Windows 无 resource 模块，只靠超时）；
* 任何失败都回到调用方手里一个结构化 dict：``{"ok": False, "error": {"code", "message", ...}}``，
  code ∈ timeout | resource_limit | dsl_error | crash。

本模块只跑仓内固定入口（compile_dsl / build_model），不接受调用方传入任意代码。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from .dsl_compiler import MAX_AST_NODES, MAX_ELEMENTS, MAX_LOOP_ITERATIONS, MAX_SCRIPT_BYTES

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_TIMEOUT_S = 10.0
#: 子进程虚拟内存上限（POSIX）。python + shapely 常驻约 0.3~0.6 GiB，2 GiB 留足余量。
MEMORY_LIMIT_BYTES = 2 * 1024 * 1024 * 1024

LIMITS = {
    "max_script_bytes": MAX_SCRIPT_BYTES,
    "max_ast_nodes": MAX_AST_NODES,
    "max_loop_iterations": MAX_LOOP_ITERATIONS,
    "max_elements": MAX_ELEMENTS,
}

#: 子进程脚本：读 stdin 的 JSON 请求，写一行 JSON 结果到 stdout。
_CHILD = r'''
import json
import sys


def _apply_limits(timeout_s):
    try:
        import resource
    except ImportError:
        return
    cpu = int(timeout_s) + 1
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    try:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    except (ValueError, OSError):
        pass


def main():
    req = json.loads(sys.stdin.read())
    _apply_limits(float(req["timeout_s"]))
    sys.path.insert(0, req["root"])
    try:
        if req["entry"] == "model":
            from src.SemanticLayer import compile_dsl
            result = compile_dsl(req["src"])
        elif req["entry"] == "doc":
            from src.IFCPipeline.s1_compile import build_model
            result = build_model(req["src"], source=req["source"])
        else:
            raise ValueError("unknown entry: " + str(req["entry"]))
    except BaseException as exc:
        from src.SemanticLayer import DslError
        if isinstance(exc, DslError):
            out = {"ok": False, "error": {"code": "dsl_error", "message": str(exc)}}
        else:
            code = "resource_limit" if isinstance(exc, (MemoryError, RecursionError)) else "crash"
            out = {"ok": False, "error": {"code": code,
                                          "message": "%s: %s" % (type(exc).__name__, exc)}}
    else:
        out = {"ok": True, "result": result}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    sys.stdout.flush()


main()
'''


def _error(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message, "limits": LIMITS, **extra}}


def run_sandboxed(entry: str, src: str, timeout_s: Optional[float] = None,
                  source: str = "<mcp>") -> Dict[str, Any]:
    """在子进程里执行 ``entry``（"model" -> compile_dsl，"doc" -> s1_compile.build_model）。

    返回 ``{"ok": True, "result": ...}`` 或 ``{"ok": False, "error": {...}}``；
    永不抛超时类异常，也不让子进程活过 ``timeout_s``（默认 DEFAULT_TIMEOUT_S，测试可改）。
    """
    timeout_s = float(timeout_s or DEFAULT_TIMEOUT_S)
    payload = json.dumps({"entry": entry, "src": src, "source": source,
                          "root": str(REPO_ROOT), "timeout_s": timeout_s},
                         ensure_ascii=False)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    child = _CHILD.replace("MEMORY_LIMIT_BYTES", str(MEMORY_LIMIT_BYTES))
    try:
        proc = subprocess.run(
            [sys.executable, "-c", child],
            input=payload, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout_s, cwd=str(REPO_ROOT), env=env,
        )
    except subprocess.TimeoutExpired:
        return _error("timeout", f"DSL 子进程 {timeout_s}s 未返回，已终止", timeout_s=timeout_s)
    except OSError as exc:
        return _error("crash", f"无法启动 DSL 子进程: {exc}")

    if proc.returncode != 0:
        tail = (proc.stderr or "").strip()[-400:]
        if proc.returncode < 0:
            # 被信号终止：RLIMIT_CPU(SIGXCPU) / RLIMIT_AS 触顶等
            return _error("resource_limit",
                          f"DSL 子进程被信号 {-proc.returncode} 终止（CPU/内存上限）: {tail}")
        return _error("crash", f"DSL 子进程退出码 {proc.returncode}: {tail}")
    try:
        return json.loads(proc.stdout)
    except (ValueError, TypeError):
        return _error("crash", f"DSL 子进程输出不可解析: {(proc.stdout or '')[:200]}")


def compile_model_sandboxed(src: str, timeout_s: Optional[float] = None) -> Dict[str, Any]:
    """compile_dsl 的隔离开箱（DSL -> 语义模型）。"""
    return run_sandboxed("model", src, timeout_s)


def build_doc_sandboxed(src: str, source: str = "<mcp>",
                        timeout_s: Optional[float] = None) -> Dict[str, Any]:
    """s1_compile.build_model 的隔离开箱（DSL -> model.json 文档，含 issues/计数）。"""
    return run_sandboxed("doc", src, timeout_s, source=source)
