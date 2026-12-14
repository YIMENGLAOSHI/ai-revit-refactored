"""Unit tests for Blender-free SemanticLayer (DSL compiler, AST sandbox, Shapely validator, Revit plan)."""

import unittest

from src.IFCPipeline import geomspec
from src.Mesh3D import tessellate
from src.SemanticLayer import (
    DslError,
    McpAdapter,
    RevitAdapter,
    canonical_hash,
    compile_dsl,
    compile_to_revit_plan,
    sandbox,
    static_check,
    validate_model,
)
from src.SemanticLayer import dsl_compiler as DC


VALID_ROOM_DSL = """
project("示例住宅", unit="mm", code=["GB 50016-2014(2018)", "GB 50096-2011"])
level("1F", elevation=0, height=3300)
grid_axis("1", x=0)
grid_axis("2", x=3600)
grid_axis("A", y=0)
grid_axis("B", y=5400)

wN = wall("W-01", from_axis=("1", "B"), to_axis=("2", "B"), thickness=200, material="AAC-A5.0")
wS = wall("W-02", from_axis=("1", "A"), to_axis=("2", "A"), thickness=200, material="AAC-A5.0")
wW = wall("W-03", from_axis=("1", "A"), to_axis=("1", "B"), thickness=200, material="AAC-A5.0")
wE = wall("W-04", from_axis=("2", "A"), to_axis=("2", "B"), thickness=200, material="AAC-A5.0")

door("M-01", host=wS, dist=1200, width=900, height=2100, family="M0921")
window("C-01", host=wN, dist=900, sill=900, width=1800, height=1500, family="C1515")
room("主卧", bounded_by=[wN, wS, wW, wE], min_area=9, window_floor_ratio_min=0.14)
emit()
"""

_SANDBOX_HEADER = ('project("probe", unit="mm")\nlevel("1F", elevation=0, height=3000)\n'
                   'grid_axis("A", x=0)\ngrid_axis("B", x=3000)\ngrid_axis("1", y=0)\n')


def _opening_dsl(**op) -> str:
    """层高 3000 的单墙 + 一个窗；op 决定洞口参数。"""
    return ('project("洞口", unit="mm")\nlevel("1F", elevation=0, height=3000)\n'
            'grid_axis("1", x=0)\ngrid_axis("2", x=3000)\ngrid_axis("A", y=0)\n'
            'wall("W-01", ("1", "A"), ("2", "A"), 200, "MU10-brick")\n'
            'window("C-01", "W-01", family="C1015", {})\nemit()\n').format(
                ", ".join(f"{k}={v}" for k, v in op.items()))


class TestDslCompilerAndSecurity(unittest.TestCase):
    def test_valid_room_compiles_and_passes_validator(self) -> None:
        model = compile_dsl(VALID_ROOM_DSL)
        issues = validate_model(model)
        self.assertEqual(issues, [], f"预期零违规，实际: {issues}")

        plan = compile_to_revit_plan(model, wall_id_map={"W-01": 101, "W-02": 102})
        self.assertEqual(plan["counts"], {"walls": 4, "openings": 2})
        self.assertEqual(len(plan["plan_hash"]), 16)
        by_mark = {op["mark"]: op["wallId"] for op in plan["openings"]}
        self.assertEqual(by_mark, {"C-01": 101, "M-01": 102})

    def test_ast_blocks_import_and_dunder_and_attribute(self) -> None:
        for bad in (
            "import os\nemit()",
            "__import__('os')\nemit()",
            "x = ().__class__\nemit()",
            "open('/etc/passwd')\nemit()",
        ):
            errs = static_check(bad)
            self.assertTrue(len(errs) > 0, f"应拦截危险脚本: {bad}")
            with self.assertRaises(DslError):
                compile_dsl(bad)

    def test_canonical_hash_ignores_mark_renaming(self) -> None:
        m1 = compile_dsl(VALID_ROOM_DSL)
        m2 = compile_dsl(VALID_ROOM_DSL.replace("W-01", "WALL-NORTH").replace("M-01", "DOOR-1"))
        self.assertEqual(canonical_hash(m1), canonical_hash(m2))

    def test_mep_gravity_pipe_slope_check(self) -> None:
        good_mep = """
project("mep", unit="mm")
level("1F", elevation=0, height=4200)
pipe("P-02", "SE", diameter=150, from_pt=[0, 2400, 3400], to_pt=[12000, 2400, 3360], slope=0.0033)
emit()
"""
        model = compile_dsl(good_mep)
        self.assertEqual(model["elements"][0]["system"], "SE")

        bad_zero_slope = """
pipe("P-03", "SE", diameter=150, from_pt=[0, 0, 3400], to_pt=[12000, 0, 3400], slope=0)
emit()
"""
        with self.assertRaises(DslError):
            compile_dsl(bad_zero_slope)


class TestShapelyValidatorAdversarial(unittest.TestCase):
    def test_catches_adversarial_violations(self) -> None:
        bad_dsl = """
project("bad", unit="mm")
level("1F", elevation=0, height=3300)
grid_axis("1", x=0)
grid_axis("2", x=2500)  # 非 300 模数
grid_axis("A", y=0)
grid_axis("B", y=2400)

wN = wall("W-01", ("1", "B"), ("2", "B"), thickness=173, material="AAC-A5.0")  # 非 50 模数
wS = wall("W-02", ("1", "A"), ("2", "A"), thickness=200, material="AAC-A5.0")
wW = wall("W-03", ("1", "A"), ("1", "B"), thickness=200, material="AAC-A5.0")
wE = wall("W-04", ("2", "A"), ("2", "B"), thickness=200, material="AAC-A5.0")

door("M-01", host=wS, dist=500, width=750, height=2100, family="M0721")  # < 900mm
window("C-01", host=wN, dist=600, sill=900, width=600, height=600, family="C0606")
window("C-02", host=wN, dist=900, sill=900, width=600, height=600, family="C0606")  # 重叠
room("小主卧", bounded_by=[wN, wS, wW, wE], min_area=9, window_floor_ratio_min=0.2)
emit()
"""
        model = compile_dsl(bad_dsl)
        issues = validate_model(model)
        items = " | ".join(i["item"] for i in issues)
        self.assertIn("横轴间距", items)
        self.assertIn("墙 W-01 厚度", items)
        self.assertIn("门 M-01 洞宽", items)
        self.assertIn("洞口重叠 C-01/C-02", items)
        self.assertIn("房间 小主卧 面积", items)
        self.assertIn("房间 小主卧 窗地比", items)
        self.assertTrue(all(i["requires_human_decision"] is True for i in issues))

    def test_mcp_adapter_blocks_mesh_producing_bim_walls(self) -> None:
        adapter = McpAdapter({"tool": "tripo", "semantic_level": "mesh"})
        with self.assertRaises(ValueError):
            adapter.ingest({"elements": [{"type": "wall", "mark": "W-1"}]})

        revit_norm = RevitAdapter().ingest(compile_dsl(VALID_ROOM_DSL))
        self.assertEqual(revit_norm.semantic_level, "bim")
        self.assertEqual(revit_norm.unit, "mm")


class TestOpeningVerticalBounds(unittest.TestCase):
    """洞口竖向校验与体积口径统一（层高 3000 / sill=3000 / height=1500 回归）。"""

    def test_out_of_level_opening_is_blocker_and_deducts_nothing(self) -> None:
        model = compile_dsl(_opening_dsl(dist=1000, sill=3000, width=1000, height=1500))
        issues = validate_model(model)
        blockers = [i for i in issues if i["severity"] == "blocker"]
        self.assertEqual([i["item"] for i in blockers], ["洞口 C-01 越界"])
        self.assertTrue(blockers[0]["requires_human_decision"])

        spec = geomspec.build_spec(model)
        wall = spec["walls"][0]
        gross = 3000.0 * 200.0 * 3000.0  # 长×厚×层高
        self.assertEqual(wall["cuts"], [])
        self.assertEqual(wall["void_volume_mm3"], 0.0)
        self.assertAlmostEqual(wall["volume_mm3"], gross)
        self.assertEqual(spec["counts"]["rejected_openings"], 1)
        self.assertEqual(len(spec["blockers"]), 1)
        self.assertEqual(spec["blockers"][0]["severity"], "blocker")
        self.assertEqual(len(spec["warnings"]), 1)
        # 旧口径会把整块洞口（1000×1500×200 = 0.3 m³）从净体积里扣掉
        self.assertAlmostEqual(wall["volume_mm3"] / 1e9, gross / 1e9)
        self.assertNotAlmostEqual(wall["void_volume_mm3"] / 1e9, 0.3)

        scene = tessellate.build_scene(model)
        meshed = sum(n["volume_m3"] for n in scene["nodes"] if n["kind"] == "wall")
        self.assertAlmostEqual(meshed, wall["volume_mm3"] / 1e9, delta=1e-9)
        self.assertEqual([n["id"] for n in scene["nodes"] if n["kind"] == "window"], [],
                         "越界洞口不应再作为门窗薄体出现在网格里")
        self.assertEqual(len(scene["warnings"]), 1)

    def test_s1_document_carries_the_blocker(self) -> None:
        from src.IFCPipeline.s1_compile import build_model

        doc = build_model(_opening_dsl(dist=1000, sill=3000, width=1000, height=1500))
        self.assertEqual(doc["counts"]["blockers"], 1)
        self.assertIsNone(doc["revit_plan"])
        self.assertEqual(doc["opening_plan_hash"], "")

    def test_validator_and_geometry_never_disagree(self) -> None:
        """校验器报 blocker ⟺ geomspec 拒绝扣减 ⟺ 网格不出洞口；三个口径不许各走各的。"""
        cases = [
            dict(dist=1000, sill=900, width=1000, height=1500),   # 正常
            dict(dist=1000, sill=3000, width=1000, height=1500),  # sill+height > 层高
            dict(dist=1000, sill=1800, width=1000, height=1500),  # sill+height = 3300 > 3000
            dict(dist=1000, sill=-100, width=1000, height=1500),  # sill < 0
            dict(dist=1000, sill=900, width=0, height=1500),      # 宽非正
            dict(dist=1000, sill=900, width=1000, height=0),      # 高非正
            dict(dist=2500, sill=900, width=1000, height=1500),   # 沿轴越界
        ]
        for op in cases:
            model = compile_dsl(_opening_dsl(**op))
            blocked = any(i["severity"] == "blocker" and i["item"] == "洞口 C-01 越界"
                          for i in validate_model(model))
            spec = geomspec.build_spec(model)
            wall = spec["walls"][0]
            deducted = bool(wall["cuts"])
            scene = tessellate.build_scene(model)
            meshed = sum(n["volume_m3"] for n in scene["nodes"] if n["kind"] == "wall")
            has_opening_node = any(n["kind"] == "window" for n in scene["nodes"])
            self.assertEqual(blocked, not deducted, op)
            self.assertEqual(has_opening_node, deducted, op)
            self.assertAlmostEqual(meshed, wall["volume_mm3"] / 1e9, delta=1e-9, msg=str(op))
            if blocked:
                self.assertEqual(wall["void_volume_mm3"], 0.0, op)


class TestSandboxResourceLimits(unittest.TestCase):
    """DSL 沙箱资源上限：脚本大小 / AST 规模 / 循环 / 元素数量 + 子进程超时兜底。"""

    def test_script_size_limit(self) -> None:
        big = 'project("x", unit="mm")\n' + "#" * (DC.MAX_SCRIPT_BYTES + 1) + "\nemit()"
        self.assertTrue(any("脚本长度" in e for e in static_check(big)))
        with self.assertRaises(DslError):
            compile_dsl(big)

    def test_ast_node_limit(self) -> None:
        # 用"很多条平铺语句"触发节点上限：一条超长表达式链会先让解析器栈溢出
        # （py3.11 / Windows 上如此），那是另一条用例的事，这里不依赖解析器能吃下多深。
        src = (_SANDBOX_HEADER + "".join(f"x{i} = {i}\n" for i in range(DC.MAX_AST_NODES // 2))
               + "emit()")
        errs = static_check(src)
        self.assertTrue(any("AST 节点数" in e for e in errs), errs)
        with self.assertRaises(DslError):
            compile_dsl(src)

    def test_deep_expression_chain_is_rejected_not_crashing(self) -> None:
        """长表达式链：解析器先栈溢出的环境里也必须是正常拒绝，不能抛 RecursionError。"""
        src = _SANDBOX_HEADER + "x = " + "+".join("1" for _ in range(DC.MAX_AST_NODES)) + "\nemit()"
        errs = static_check(src)
        self.assertTrue(any("AST 节点数" in e or "嵌套过深" in e for e in errs), errs)
        with self.assertRaises(DslError):
            compile_dsl(src)

    def test_parser_overflow_becomes_a_normal_rejection(self) -> None:
        """解析阶段的 RecursionError/MemoryError 必须是 DSL 拒绝（不依赖某个 Python 版本才会溢出）。"""
        from unittest import mock

        for exc, word in ((RecursionError(), "嵌套过深"), (MemoryError(), "内存不足")):
            with mock.patch.object(DC.ast, "parse", side_effect=exc):
                errs = static_check("emit()")
            self.assertTrue(any(word in e for e in errs), errs)

    def test_while_and_unbounded_for_are_rejected(self) -> None:
        for src in (
            _SANDBOX_HEADER + "while True:\n    x = 1\nemit()",
            _SANDBOX_HEADER + "xs = [1, 2]\nfor i in xs:\n    x = i\nemit()",
            _SANDBOX_HEADER + "n = 3\nfor i in range(n):\n    x = i\nemit()",
            _SANDBOX_HEADER + "for i in range(100000):\n    x = i\nemit()",
            _SANDBOX_HEADER + "xs = [x for x in range(100000)]\nemit()",
        ):
            self.assertTrue(static_check(src), f"应被静态上限拦下: {src[-60:]!r}")
            with self.assertRaises(DslError):
                compile_dsl(src)

    def test_bounded_for_is_still_allowed(self) -> None:
        model = compile_dsl(_SANDBOX_HEADER + 'for i in range(3):\n'
                            '    grid_axis(f"X{i}", x=i * 300)\nemit()')
        self.assertEqual(sorted(model["axes"]), ["1", "A", "B", "X0", "X1", "X2"])

    def test_element_count_limit(self) -> None:
        src = (_SANDBOX_HEADER + f'for i in range({DC.MAX_ELEMENTS + 10}):\n'
               '    wall(f"W{i}", ("A", "1"), ("B", "1"), 200, "C30")\nemit()')
        with self.assertRaises(DslError) as ctx:
            compile_dsl(src)
        self.assertIn("上限", str(ctx.exception))

    def test_sandbox_timeout_returns_structured_error(self) -> None:
        import time

        hog = (_SANDBOX_HEADER + "for i in range(100):\n    x = 7 ** 5000000\nemit()")
        t0 = time.time()
        res = sandbox.compile_model_sandboxed(hog, timeout_s=1.0)
        self.assertLess(time.time() - t0, 8.0, "超时必须返回而不是挂死")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "timeout")
        self.assertEqual(res["error"]["timeout_s"], 1.0)

    def test_sandbox_passes_results_and_dsl_errors_through(self) -> None:
        ok = sandbox.compile_model_sandboxed(VALID_ROOM_DSL)
        self.assertTrue(ok["ok"])
        self.assertEqual(len(ok["result"]["elements"]), 4)
        bad = sandbox.compile_model_sandboxed("import os\nemit()")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "dsl_error")
        self.assertIn("import", bad["error"]["message"])


if __name__ == "__main__":
    unittest.main()
