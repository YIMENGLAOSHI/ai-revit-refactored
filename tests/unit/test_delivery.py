"""交付包生成的回归测试。"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.delivery.build_package import build, classify_evidence
from tools.delivery.render_index import build_index


class DeliveryTests(unittest.TestCase):
    def test_build_manifest_has_real_statuses(self):
        with tempfile.TemporaryDirectory() as d:
            m = build(Path(d))
        self.assertEqual(m["schema"], "ai-revit.delivery/1")
        # 不写死文件数：total_files 必须等于各组中真实 OK 的文件计数（随分组增减自适应）
        real_ok = sum(1 for g in m["groups"] for f in g["files"] if f["status"] == "OK")
        self.assertEqual(m["total_files"], real_ok)
        self.assertGreaterEqual(len(m["groups"]), 9)  # 至少 9 组（含无头验证/IFC渲染/成本报告）
        for key in ("工程量清单对账", "加工清单体积守恒", "打印件可制造性"):
            self.assertEqual(m["checks"][key], "PASS", f"{key} 应从真实产物读出 PASS")
        # 渲染与 C# 是环境相关证据：只有本次实跑/本 commit 的证据才可能是 PASS，
        # 库里那份历史证据只能 STALE（无 Blender / 无 dotnet 时这是正确状态，不是缺陷）。
        for key in ("渲染视觉门禁", "无头C#验证"):
            self.assertIn(m["checks"][key], ("PASS", "STALE", "NOT_VERIFIED"), key)
            self.assertIn(m["evidence"][key]["state"], ("FRESH", "STALE", "MISSING"))
            self.assertTrue(m["evidence"][key]["reason"])
        if not m["source_tree_clean"]:
            self.assertNotEqual(m["checks"]["渲染视觉门禁"], "PASS")
            self.assertNotEqual(m["checks"]["无头C#验证"], "PASS")
        # 三张新卡片的验收项必须存在且非 MISSING（从真实文件读取）
        self.assertEqual(m["checks"].get("IFC几何渲染"), "OK")
        self.assertEqual(m["checks"].get("成本报告"), "OK")

    def test_historical_evidence_is_not_reported_as_pass(self):
        """本仓库入库的 render_evidence.json / HEADLESS-CI-RUN.log 早于本次构建：
        除非有人刚在本工作树里复跑过，否则绝不能显示 PASS。"""
        with tempfile.TemporaryDirectory() as d:
            m = build(Path(d))
        for key in ("渲染视觉门禁", "无头C#验证"):
            if m["evidence"][key]["state"] == "STALE":
                self.assertEqual(m["checks"][key], "STALE", key)
            if m["evidence"][key]["state"] == "MISSING":
                self.assertEqual(m["checks"][key], "NOT_VERIFIED", key)

    def test_build_copies_all_files_with_sha256(self):
        with tempfile.TemporaryDirectory() as d:
            m = build(Path(d))
            root = Path(d)
            copied = 0
            for g in m["groups"]:
                for f in g["files"]:
                    p = root / g["dir"] / f["name"]
                    self.assertTrue(p.exists(), f"缺文件 {p}")
                    self.assertEqual(len(f["sha256"]), 64, "SHA256 应为 64 十六进制")
                    copied += 1
            self.assertEqual(copied, m["total_files"])
            self.assertTrue((root / "index.html").exists())
            self.assertTrue((root / "README.md").exists())

    def test_index_links_all_resolve(self):
        import re
        with tempfile.TemporaryDirectory() as d:
            m = build(Path(d))
            root = Path(d)
            html = (root / "index.html").read_text(encoding="utf-8")
            links = set(re.findall(r'href="([^"#]+)"', html))
            self.assertGreater(len(links), 20)
            for link in links:
                self.assertTrue((root / link).exists(), f"首页断链: {link}")
            self.assertIn("能力边界", html)

    def test_render_index_standalone(self):
        with tempfile.TemporaryDirectory() as d:
            m = build(Path(d))
            out = Path(d) / "again.html"
            out.write_text(build_index(Path(d) / "MANIFEST.json"), encoding="utf-8")
            self.assertIn("甲方交付包", out.read_text(encoding="utf-8"))


class EvidenceFreshnessTests(unittest.TestCase):
    """classify_evidence：历史证据不算 PASS 的判据本身必须可单测。"""

    HEAD = "a" * 40
    PAST = time.time() - 3600.0

    def _write(self, d: str, name: str, payload: dict, mtime: float) -> Path:
        p = Path(d) / name
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        import os

        os.utime(p, (mtime, mtime))
        return p

    def test_missing_evidence(self):
        v = classify_evidence(Path("/no/such/evidence.json"), self.HEAD, True, time.time())
        self.assertEqual(v["state"], "MISSING")

    def test_old_unstamped_evidence_is_stale(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "e.json", {"status": "PASS"}, self.PAST)
            v = classify_evidence(p, self.HEAD, True, time.time())
        self.assertEqual(v["state"], "STALE")

    def test_source_commit_matching_head_is_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "e.json", {"status": "PASS", "source_commit": self.HEAD[:12]},
                            self.PAST)
            v = classify_evidence(p, self.HEAD, True, time.time())
            self.assertEqual(v["state"], "FRESH")
            other = classify_evidence(p, "b" * 40, True, time.time())
        self.assertEqual(other["state"], "STALE", "别的 commit 的证据不算数")

    def test_dirty_tree_invalidates_commit_bound_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "e.json", {"status": "PASS", "source_commit": self.HEAD}, self.PAST)
            v = classify_evidence(p, self.HEAD, False, time.time())
        self.assertEqual(v["state"], "STALE")

    def test_evidence_written_in_this_run_is_fresh_even_if_tree_dirty(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "e.json", {"status": "NOT_VERIFIED"}, now + 1.0)
            v = classify_evidence(p, self.HEAD, False, now)
        self.assertEqual(v["state"], "FRESH")

    def test_explicit_manifest_declaration_is_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "run.log", {}, self.PAST)
            v = classify_evidence(p, self.HEAD, True, time.time(), declared_commit=self.HEAD)
            wrong = classify_evidence(p, self.HEAD, True, time.time(), declared_commit="c" * 40)
        self.assertEqual(v["state"], "FRESH")
        self.assertEqual(wrong["state"], "STALE")


if __name__ == "__main__":
    unittest.main()
