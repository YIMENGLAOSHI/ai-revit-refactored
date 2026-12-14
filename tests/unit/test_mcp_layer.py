# -*- coding: utf-8 -*-
"""MCP 层：工具注册与"客户端真实代码路径"回归。

两件事必须是可测试的：
 1. create_server() 真的把 query/write/dsl 三组工具注册进 FastMCP；
 2. 客户端字段大小写与 BridgeServer 契约一致（JSON 大小写敏感，PowerShell 不敏感，
    所以 ps1 全绿也可能在这里 400）。做法：把 MockBridge 起在随机端口，
    直接用 src.McpServer 的客户端与工具函数跑一遍。
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.mock_bridge import serve  # noqa: E402

TOKEN = "mcp-test-token"
DSL_MCP = (ROOT / "examples" / "mecha_room.dsl").read_text(encoding="utf-8")


class TestServerWiring(unittest.TestCase):
    def test_create_server_registers_expected_tools(self):
        try:
            from src.McpServer.server import create_server
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"mcp 未安装：{exc}")
        app = create_server()
        names = asyncio.run(_tool_names(app))
        for need in ("ping", "list_walls", "list_levels", "bridge_meta",
                     "place_openings", "compile_and_validate_dsl",
                     "build_3d_model", "describe_3d_nodes", "plan_3d_print"):
            self.assertIn(need, names, f"MCP 工具缺失：{need}")


async def _tool_names(app):
    return [t.name for t in await app.list_tools()]


class TestClientAgainstMockBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.bridge = serve("127.0.0.1", 0, TOKEN)
        cls.host, cls.port = "127.0.0.1", cls.bridge.http_port

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_place_openings_two_phase_via_mcp_tool(self):
        from src.McpServer import revit_api
        from src.McpServer.tools import write_tools

        client = revit_api.RevitApiClient(host=self.host, port=self.port, token=TOKEN)
        holder = lambda: client  # noqa: E731
        captured = {}

        class FakeMcp:
            def tool(self, *_a, **_k):
                def deco(fn):
                    captured["fn"] = fn
                    return fn
                return deco

        write_tools.register_write_tools(FakeMcp(), holder)
        tool = captured["fn"]
        items = [{"wallId": 101, "distFromStart": 1000, "sillHeight": 900,
                  "category": "Doors", "typeName": "M0921", "mark": "MCP-T1"}]

        dry = asyncio.run(tool(items=items, dry_run=True))
        self.assertIn("plan_hash=", dry)
        self.assertNotIn("plan_hash=\n", dry, "plan_hash 为空 —— 客户端字段大小写与端侧不一致")
        ph = dry.split("plan_hash=")[1].strip().splitlines()[0].strip()
        self.assertRegex(ph, r"^[0-9a-f]{16}$")
        self.assertEqual(len(self.bridge.model["openings"]), 0, "dry_run 竟然写了模型")

        # 错 hash：write_tools 走 raise_for_status -> 必须抛，且绝不能落库
        with self.assertRaises(Exception) as ctx:
            asyncio.run(tool(items=items, dry_run=False, plan_hash="0" * 16))
        self.assertIn("400", str(ctx.exception))
        self.assertEqual(len(self.bridge.model["openings"]), 0, "被拒的 execute 竟然写了模型")

        done = asyncio.run(tool(items=items, dry_run=False, plan_hash=ph))
        self.assertIn("任务已入队", done)
        import time

        for _ in range(60):
            if self.bridge.model["openings"]:
                break
            time.sleep(0.05)
        self.assertEqual(len(self.bridge.model["openings"]), 1)
        self.assertEqual(self.bridge.model["openings"][0]["mark"], "MCP-T1")

    def test_list_walls_survives_line_arc_without_radius(self):
        from src.McpServer.revit_api import RevitApiClient
        from src.McpServer.tools import query_tools

        client = RevitApiClient(host=self.host, port=self.port, token=TOKEN)
        captured = {}

        class FakeMcp:
            def tool(self, *_a, **_k):
                def deco(fn):
                    captured[fn.__name__] = fn
                    return fn
                return deco

        query_tools.register_query_tools(FakeMcp(), lambda: client)
        text = asyncio.run(captured["list_walls"](offset=0, limit=20))
        self.assertIn("Wall 101", text)
        self.assertIn("line", text)
        self.assertIn("arc", text)            # 弧墙也必须出现在摘要里
        self.assertNotIn("None", text)
        self.assertIn("单位", text)

    def test_ping_tool_reports_online(self):
        from src.McpServer.revit_api import RevitApiClient
        from src.McpServer.tools import query_tools

        captured = {}

        class FakeMcp:
            def tool(self, *_a, **_k):
                def deco(fn):
                    captured[fn.__name__] = fn
                    return fn
                return deco

        query_tools.register_query_tools(FakeMcp(),
                                         lambda: RevitApiClient(host=self.host, port=self.port, token=TOKEN))
        out = asyncio.run(captured["bridge_meta"]())
        self.assertIn("unit_contract", out)


class TestMeshTool(unittest.TestCase):
    """AI 产物 -> 3D 必须能从 MCP 工具面直接调起（模型自己会用的就是这一层）。"""

    def test_build_3d_model_writes_files_and_reports_reconciliation(self):
        import tempfile as _tf

        from src.McpServer.tools import mesh_tools

        captured: Dict[str, Any] = {}

        class FakeMcp:
            def tool(self):
                def deco(fn):
                    captured[fn.__name__] = fn
                    return fn
                return deco

        mesh_tools.register_mesh_tools(FakeMcp())
        dsl = DSL_MCP
        with _tf.TemporaryDirectory() as d:
            out = asyncio.run(captured["build_3d_model"](script=dsl, formats="scene,obj,glb",
                                                          out_dir=d))
            data = json.loads(out)
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["units"], "m")
            self.assertTrue(data["stats"]["watertight_all"])
            self.assertTrue((Path(d) / "model.scene.json").exists())
            self.assertTrue((Path(d) / "model.glb").exists())
            self.assertGreater(data["stats"]["triangles"], 300)
            sc = json.loads((Path(d) / "model.scene.json").read_text(encoding="utf-8"))
            hosts = {n["semantic"].get("host_wall") for n in sc["nodes"] if n["kind"] == "door"}
            self.assertEqual(hosts, {"W-A", "W-C", "W-G"})

    def test_blockers_stop_geometry_output(self):
        from src.McpServer.tools import mesh_tools

        captured: Dict[str, Any] = {}

        class FakeMcp:
            def tool(self):
                def deco(fn):
                    captured[fn.__name__] = fn
                    return fn
                return deco

        mesh_tools.register_mesh_tools(FakeMcp())
        dsl = ('project("x", unit="mm")\nlevel("1F", elevation=0, height=3000)\n'
               'grid_axis("A", x=0)\ngrid_axis("B", x=3000)\ngrid_axis("1", y=0)\n'
               'wall("W", ("A", "1"), ("B", "1"), 200, "未登记材料")\nemit()')
        out = asyncio.run(captured["build_3d_model"](script=dsl))
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertTrue(data["requires_human_decision"])

    def test_out_of_level_opening_blocks_geometry_output(self):
        """洞口竖向越界在 MCP 入口同样必须是 blocker，且不产出几何。"""
        from src.McpServer.tools import mesh_tools

        captured: Dict[str, Any] = {}

        class FakeMcp:
            def tool(self):
                def deco(fn):
                    captured[fn.__name__] = fn
                    return fn
                return deco

        mesh_tools.register_mesh_tools(FakeMcp())
        dsl = ('project("x", unit="mm")\nlevel("1F", elevation=0, height=3000)\n'
               'grid_axis("A", x=0)\ngrid_axis("B", x=3000)\ngrid_axis("1", y=0)\n'
               'wall("W", ("A", "1"), ("B", "1"), 200, "MU10-brick")\n'
               'window("C-01", "W", dist=1000, sill=3000, width=1000, height=1500, family="C1015")\n'
               'emit()')
        data = json.loads(asyncio.run(captured["build_3d_model"](script=dsl)))
        self.assertFalse(data["ok"])
        self.assertIn("洞口 C-01 越界", data["blockers"])


class TestPrintTool(unittest.TestCase):
    def test_plan_3d_print_emits_mm_and_reports_plates(self):
        from src.McpServer.tools import mesh_tools

        captured: Dict[str, Any] = {}

        class FakeMcp:
            def tool(self):
                def deco(fn):
                    captured[fn.__name__] = fn
                    return fn
                return deco

        mesh_tools.register_mesh_tools(FakeMcp())
        import tempfile
        from pathlib import Path as _P

        with tempfile.TemporaryDirectory() as d:
            out = asyncio.run(captured["plan_3d_print"](script=DSL_MCP, scale="1:50",
                                                       printer="voron_350", out_dir=d))
            data = json.loads(out)
            self.assertTrue(data["ok"], data.get("blockers"))
            self.assertEqual(data["units"], "mm")
            self.assertGreater(data["stats"]["pieces"], 30)
            self.assertTrue(data["stats"]["watertight_all"])
            plate0 = _P(d) / "model_plate01.3mf"
            self.assertTrue(plate0.exists())
            from src.Mesh3D import printing as MP

            rd = MP.read_3mf(plate0)
            self.assertEqual(rd["units"], "millimeter")
            self.assertEqual(rd["metadata"]["PrintScale"], "1:50")
            self.assertTrue(all(abs(t[1]) < 1e-9 for t in
                                [b["transform"] for b in rd["build"]]),
                            "排版旋转应已烘进几何，transform 只留平移")


class TestDslTool(unittest.TestCase):
    # 机电机房示例的 8 面墙 -> MockBridge 假模型里的真实 ElementId（101..108）
    WALL_IDS = {"W-A": 101, "W-B": 102, "W-C": 103, "W-D": 104,
                "W-E": 105, "W-F": 106, "W-G": 107, "W-H": 108}

    @staticmethod
    def _tool():
        from src.McpServer.tools import dsl_tools

        captured = {}

        class FakeMcp:
            def tool(self):
                def deco(fn):
                    captured["fn"] = fn
                    return fn
                return deco

        dsl_tools.register_dsl_tools(FakeMcp())
        return captured["fn"]

    def test_compile_and_validate_dsl_returns_plan(self):
        dsl = (ROOT / "examples" / "mecha_room.dsl").read_text(encoding="utf-8")
        out = asyncio.run(self._tool()(script=dsl, wall_id_map=self.WALL_IDS))
        data = json.loads(out)
        self.assertEqual(data["blocker_count"], 0)
        self.assertGreater(data["issue_count"], 0, "示例应暴露至少一条人工决策项")
        self.assertIn("plan_hash", data["revit_plan"])
        self.assertEqual(data["revit_plan"]["counts"]["openings"], 8)
        self.assertTrue(data["revit_plan"]["executable"])

    def test_unmapped_openings_refuse_executable_plan(self):
        """wallId=0 的洞口不能拿去 execute：必须报 blocker 且不给计划（更不给 plan_hash）。"""
        dsl = (ROOT / "examples" / "mecha_room.dsl").read_text(encoding="utf-8")
        data = json.loads(asyncio.run(self._tool()(script=dsl)))
        self.assertIsNone(data["revit_plan"])
        self.assertEqual(data["blocker_count"], 1)
        issue = data["issues"][-1]
        self.assertEqual(issue["item"], "洞口 wallId 映射")
        self.assertEqual(issue["severity"], "blocker")
        self.assertEqual(len(issue["measured"]), 8)

    def test_mcp_plan_passes_mock_bridge_plan_and_execute(self):
        """MCP 产出的计划必须原样被 BridgeServer 契约接受：plan 阶段的 planHash 就是计划里的
        plan_hash，execute 凭它直接入队（不必再换算或重新求哈希）。"""
        import time

        from src.McpServer import revit_api

        dsl = (ROOT / "examples" / "mecha_room.dsl").read_text(encoding="utf-8")
        data = json.loads(asyncio.run(self._tool()(script=dsl, wall_id_map=self.WALL_IDS)))
        plan = data["revit_plan"]
        items = plan["openings"]

        httpd, bridge = serve("127.0.0.1", 0, TOKEN)
        try:
            client = revit_api.RevitApiClient(host="127.0.0.1", port=bridge.http_port, token=TOKEN)
            dry = asyncio.run(client.post("/place_openings/plan", {"items": items}))
            self.assertEqual(dry["planHash"], plan["plan_hash"])
            self.assertEqual(dry["itemCount"], 8)
            self.assertEqual(len(bridge.model["openings"]), 0, "plan 竟然写了模型")

            res = asyncio.run(client.post("/place_openings/execute", {
                "items": items, "planHash": plan["plan_hash"], "taskId": "mcp-e2e"}))
            self.assertEqual(res["status"], "queued")
            self.assertEqual(res["batch_size"], 20)
            task = {}
            for _ in range(200):
                task = asyncio.run(client.get(f"/task/{res['task_id']}"))
                if task["status"] not in ("queued", "running"):
                    break
                time.sleep(0.05)
            # 逐条几何（墙长）取决于宿主墙，mock 假模型与示例墙长并不一致，所以可能有个别条目报错；
            # 这里只关心两阶段门禁：hash 被接受、任务入队并跑完，没有 planHash 类错误。
            self.assertIn(task["status"], ("completed", "partial"), task)
            self.assertEqual(task["completed"], 8)
            self.assertFalse(any("planHash" in e for e in task["errors"]), task["errors"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_resource_exhaustion_returns_structured_timeout(self):
        """静态上限抓不到的耗尽型脚本：MCP 工具必须在超时后返回结构化错误，而不是挂死。"""
        import time
        from unittest import mock

        from src.SemanticLayer import sandbox

        hog = ('project("p", unit="mm")\nlevel("1F", elevation=0, height=3000)\n'
               'for i in range(100):\n    x = 7 ** 5000000\nemit()\n')
        with mock.patch.object(sandbox, "DEFAULT_TIMEOUT_S", 1.0):
            t0 = time.time()
            data = json.loads(asyncio.run(self._tool()(script=hog)))
            elapsed = time.time() - t0
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], "timeout")
        self.assertIn("limits", data["error"])
        self.assertLess(elapsed, 8.0, "超时后必须返回，不能挂死 MCP 进程")

    def test_malicious_dsl_is_rejected_not_run(self):
        from src.McpServer.tools import dsl_tools

        captured = {}

        class FakeMcp:
            def tool(self):
                def deco(fn):
                    captured["fn"] = fn
                    return fn
                return deco

        dsl_tools.register_dsl_tools(FakeMcp())
        marker = Path("/tmp/ai_revit_mcp_escape_marker")
        if marker.exists():
            marker.unlink()
        with self.assertRaises(Exception):
            asyncio.run(captured["fn"](script=f'import os\nos.system("touch {marker}")\nemit()'))
        self.assertFalse(marker.exists(), "DSL 竟然逃逸出宿主进程")


if __name__ == "__main__":
    unittest.main(verbosity=2)
