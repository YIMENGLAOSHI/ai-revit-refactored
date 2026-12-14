# -*- coding: utf-8 -*-
"""§4 加固台架的自检：沙盒探针 + DSL 生成基准。

这两个工具本身也必须有回归测试，否则它们会在某次重构后悄悄"永远打印 PASS"。
"""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PROBES = ROOT / "tools" / "probes" / "sandbox_probes.py"
BENCH = ROOT / "tools" / "bench" / "bench.py"


class TestSandboxProbes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.probes import sandbox_probes

        cls.mod = sandbox_probes

    def test_probe_set_covers_every_escape_class(self):
        cats = {p["category"] for p in sandbox_probes_PROBES(self.mod)}
        for need in ("import", "dunder", "escape", "call", "semantic", "resource"):
            self.assertIn(need, cats)

    def test_no_leaks_on_fast_probes(self):
        res = self.mod.run_all(with_resource=False)
        self.assertEqual(res["tally"].get("leaked", 0), 0,
                         [r for r in res["rows"] if r["outcome"] == "leaked"])
        self.assertGreaterEqual(res["tally"].get("blocked", 0), 14)

    def test_marker_file_never_created(self):
        marker = Path("/tmp/ai_revit_probe_should_not_exist")
        if marker.exists():
            marker.unlink()
        self.mod.run_all(with_resource=False)
        self.assertFalse(marker.exists(), "沙盒被逃逸，探针写出了文件")

    def test_resource_probes_are_contained_not_unbounded(self):
        """资源类探针只有两种合法结局：静态/语义上限拦下，或被 MCP 层子进程超时终止。

        跑得完却没有任何上限生效（unbounded）才是漏洞；超时后必须返回而不是挂死。
        """
        res = self.mod.run_all(with_resource=True)
        rows = [r for r in res["rows"] if r["category"] == "resource"]
        self.assertTrue(rows)
        self.assertEqual(res["tally"].get("unbounded", 0), 0,
                         [r for r in rows if r["outcome"] == "unbounded"])
        self.assertEqual(res["unexpected"], [])
        for r in rows:
            self.assertIn(r["outcome"], ("blocked", "timeout"), r)
            self.assertTrue(r["resource_isolated"])
        self.assertTrue(any(r["outcome"] == "blocked" for r in rows), "静态上限应拦下长循环/超长表达式")
        self.assertTrue(any(r["outcome"] == "timeout" for r in rows),
                        "静态上限抓不到的耗尽必须由子进程超时兜底")
        self.assertLess(max(r["elapsed_ms"] for r in rows), 15000, "超时探针必须返回而不是挂死")

    def test_cli_and_exit_codes(self):
        r = subprocess.run([sys.executable, str(PROBES)], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-500:])
        self.assertIn("[probes]", r.stdout)

    def test_cli_with_resource_exits_zero_and_reports_timeout(self):
        r = subprocess.run([sys.executable, str(PROBES), "--with-resource"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-500:])
        self.assertIn("timeout", r.stdout)


class TestBenchHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("bench_mod", str(BENCH))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.mod = mod

    def test_tasks_exist_with_expected_counts(self):
        files = sorted((ROOT / "tools" / "bench" / "tasks").glob("*.task.json"))
        self.assertGreaterEqual(len(files), 3)
        for p in files:
            t = json.loads(p.read_text(encoding="utf-8"))
            self.assertIn("requirement", t)
            self.assertIn("expected", t)

    def test_rules_backend_passes_all_tasks(self):
        files = sorted((ROOT / "tools" / "bench" / "tasks").glob("*.task.json"))
        tasks = [json.loads(p.read_text(encoding="utf-8")) for p in files]
        res = self.mod.run(tasks, "rules")
        self.assertEqual(res["metrics"]["static_ok_rate"], 1.0, res["rows"])
        self.assertEqual(res["metrics"]["compile_ok_rate"], 1.0, res["rows"])
        self.assertEqual(res["metrics"]["pass_rate"], 1.0,
                         [r for r in res["rows"] if not r["scores"]["pass"]])

    def test_grader_rejects_known_bad_dsl(self):
        """评分器自检：坏样本必须判 FAIL，否则上面那些 1.0 没有意义。"""
        for bad in self.mod.BAD_SAMPLES:
            self.assertFalse(self.mod.scores(bad["dsl"], {})["pass"], bad["why"])

    def test_grader_flags_ast_escapes(self):
        self.assertFalse(self.mod.scores('import os\nemit()', {})["static_ok"])

    def test_llm_backend_requires_command(self):
        with self.assertRaises(SystemExit):
            self.mod.run([{"id": "x", "requirement": "1 间房间", "expected": {}}], "llm", None)

    def test_selftest_cli(self):
        r = subprocess.run([sys.executable, str(BENCH), "--selftest"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("评分器可信", r.stdout)


def sandbox_probes_PROBES(mod):
    return mod.PROBES


if __name__ == "__main__":
    unittest.main(verbosity=2)
