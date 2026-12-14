"""Blender-free DSL compilation and Shapely compliance validation MCP tools."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from src.SemanticLayer import DslError, canonical_hash, compile_to_revit_plan, sandbox, validate_model


def register_dsl_tools(mcp: Any) -> None:
    @mcp.tool()
    async def compile_and_validate_dsl(script: str,
                                       wall_id_map: Optional[Dict[str, int]] = None) -> str:
        """在 AST 白名单沙盒（子进程 + 超时）中编译建筑/机电 DSL 脚本，运行 Shapely 规范校验并输出 Revit 执行计划。

        Args:
            script: 受限 DSL 源码（单位 mm）
            wall_id_map: {墙 mark: Revit ElementId}；洞口必须映射到真实墙体才能得到可执行计划，
                可先用 list_walls 取 ElementId。缺失的洞口会作为 blocker 报出，不给可执行计划。
        """
        res = sandbox.compile_model_sandboxed(script)
        if not res["ok"]:
            if res["error"]["code"] == "dsl_error":
                raise DslError(res["error"]["message"])
            return json.dumps(res, ensure_ascii=False, indent=2)
        model = res["result"]

        issues = validate_model(model)
        blockers = [i for i in issues if i["severity"] == "blocker"]
        plan = compile_to_revit_plan(model, wall_id_map) if not blockers else None
        if plan is not None and plan["unmapped_openings"]:
            # wallId=0 的洞口在 Revit 侧定位不到：宁可拒发计划，也不给一个注定逐条失败的 execute。
            issues.append({
                "item": "洞口 wallId 映射",
                "measured": plan["unmapped_openings"],
                "required": "每个洞口都映射到真实 Revit 墙 ElementId",
                "severity": "blocker",
                "note": "未提供 wall_id_map：这些洞口 wallId=0，拒绝生成可执行计划",
                "code_ref": "两阶段门禁",
                "requires_human_decision": True,
            })
            blockers = [i for i in issues if i["severity"] == "blocker"]
            plan = None
        return json.dumps(
            {
                "semantic_hash": canonical_hash(model),
                "issue_count": len(issues),
                "blocker_count": len(blockers),
                "issues": issues,
                "revit_plan": plan,
            },
            ensure_ascii=False,
            indent=2,
        )
