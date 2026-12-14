# -*- coding: utf-8 -*-
"""MockBridge 与 tools/verify_revit/ 脚本的契约测试（纯标准库，跨平台）。

覆盖 Verify-RevitBridge.ps1 的 7 个验收步骤在"非 Revit"意义上的等价断言，
并额外补上 PowerShell 端最难写对的三件事：
  - 错误 token / 缺 token 必须 401（且不能是"异常当作拒绝"造成的假 PASS）；
  - plan_hash 对 items 逐字段敏感（改 mm 数值、改顺序、改 mark 都会变）；
  - units=foot 只是追加字段，公制契约不可漂移。
"""

import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.Contract.planhash import plan_hash  # noqa: E402
from tools.mock_bridge import serve  # noqa: E402

TOKEN = "unit-test-token-abc"


def req(base, method, path, body=None, token=TOKEN):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(base + path, data=data, method=method)
    if token is not None:
        r.add_header("Authorization", "Bearer " + token)
    if data:
        r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


class TestBridgeContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.bridge = serve("127.0.0.1", 0, TOKEN)
        cls.base = f"http://127.0.0.1:{cls.bridge.http_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    # ---- ping / 鉴权
    def test_01_ping_ok_without_token(self):
        code, body = req(self.base, "GET", "/ping", token=None)
        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["port"], self.bridge.http_port)

    def test_02_wrong_or_missing_token_is_401(self):
        for tok in ("WRONG", ""):
            code, body = req(self.base, "GET", "/list_walls?limit=1", token=tok)
            self.assertEqual(code, 401, f"token={tok!r} 应 401，实得 {code}")
            self.assertIn("error", body)
        code, body = req(self.base, "GET", "/list_walls?limit=1", token=None)
        self.assertEqual(code, 401)

    def test_03_meta_requires_token_and_declares_units(self):
        self.assertEqual(req(self.base, "GET", "/meta", token=None)[0], 401)
        code, meta = req(self.base, "GET", "/meta")
        self.assertEqual(code, 200)
        self.assertEqual(meta["unit_contract"]["project_system"], "metric")
        self.assertEqual(meta["unit_contract"]["read_unit"], "meter")
        self.assertEqual(meta["unit_contract"]["input_unit"], "millimeter")
        self.assertTrue(meta["mock"], "mock 必须自报身份，绝不允许冒充 Revit")
        self.assertEqual(meta["field_units"]["length_m"], "meter")
        self.assertIn("PBH2", meta["plan_hash"]["canonicalization"])

    # ---- 读数与单位
    def test_04_list_walls_metric_contract(self):
        code, walls = req(self.base, "GET", "/list_walls?offset=0&limit=50")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(walls["total"], 5)
        self.assertEqual(len(walls["walls"]), walls["total"])
        for w in walls["walls"]:
            self.assertRegex(",".join(sorted(w.keys())), r"length_m")
        w101 = next(w for w in walls["walls"] if w["id"] == 101)
        self.assertAlmostEqual(w101["length_m"], 6.0, places=6)  # 6000mm 墙 -> 恰为 6.0 m
        self.assertEqual(walls["units"]["canonical_unit"], "meter")
        self.assertEqual(walls["units"]["input_unit"], "millimeter")
        self.assertEqual(walls["units"]["requested"], "m")
        arc = next(w for w in walls["walls"] if w["curve_type"] == "arc")
        self.assertAlmostEqual(arc["radius_m"], 2.0, places=6)
        # 弧墙弧长 = r * pi/2 ≈ 3.1416 m，必须大于其弦长 2.828 m
        self.assertGreater(arc["length_m"], 3.0)

    def test_05_foot_option_only_adds_fields(self):
        _, m = req(self.base, "GET", "/list_walls?limit=50")
        _, f = req(self.base, "GET", "/list_walls?limit=50&units=foot")
        for a, b in zip(m["walls"], f["walls"]):
            for k in a:
                self.assertIn(k, b)
                self.assertEqual(a[k], b[k], f"切到 foot 后公制字段 {k} 竟然变了")
            self.assertAlmostEqual(b["length_ft"] * 0.3048, b["length_m"], places=9)
        self.assertEqual(f["units"]["requested"], "foot")

    def test_06_pagination_bounds(self):
        _, p = req(self.base, "GET", "/list_walls?offset=3&limit=2")
        self.assertEqual(len(p["walls"]), 2)
        self.assertEqual(p["offset"], 3)
        _, huge = req(self.base, "GET", "/list_walls?limit=99999")
        self.assertLessEqual(huge["limit"], 200)
        _, tail = req(self.base, "GET", "/list_walls?offset=9999&limit=10")
        self.assertEqual(tail["walls"], [])

    def test_07_levels_in_meters(self):
        code, res = req(self.base, "GET", "/list_levels")
        self.assertEqual(code, 200)
        self.assertEqual(len(res["levels"]), 3)
        self.assertAlmostEqual(res["levels"][1]["elevation_m"], 3.4, places=6)

    # ---- 两阶段门禁
    def _items(self, n=2):
        return [
            {"wallId": 101 + i, "distFromStart": 1000 + 500 * i, "sillHeight": 900,
             "category": "Doors", "typeName": "M0921", "mark": f"CT-{i}"}
            for i in range(n)
        ]

    def test_10_plan_is_hash_of_items_and_readonly(self):
        items = self._items()
        before = len(self.bridge.model["openings"])
        code, plan = req(self.base, "POST", "/place_openings/plan", {"items": items})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.bridge.model["openings"]), before, "plan 竟然写了模型")
        self.assertRegex(plan["planHash"], r"^[0-9a-f]{16}$")
        self.assertEqual(plan["itemCount"], 2)
        self.assertEqual(plan["wallIds"], [101, 102])
        self.assertEqual(plan["planHash"], plan_hash(items))
        self.assertEqual(plan["modelVersion"], "PBH2")

    def test_11_plan_hash_sensitivity(self):
        base = self._items()
        h0 = req(self.base, "POST", "/place_openings/plan", {"items": base})[1]["planHash"]
        mutated = [
            [dict(base[0], distFromStart=base[0]["distFromStart"] + 1), base[1]],
            [base[0], dict(base[1], mark="OTHER")],
            [base[1], base[0]],                       # 顺序
            [dict(base[0], sillHeight=900.0), base[1]],  # int vs float 必须同 hash
            [dict(base[0], flipHand=True), base[1]],
        ]
        hashes = [req(self.base, "POST", "/place_openings/plan", {"items": m})[1]["planHash"]
                  for m in mutated]
        self.assertEqual(hashes[3], h0, "900 与 900.0 必须规范化为同一 token")
        self.assertNotIn(h0, hashes[:1] + hashes[1:2] + hashes[2:3] + hashes[4:5])
        self.assertEqual(len(set(hashes[0:3] + [hashes[4]])), 4, "敏感性不足：有变异没改 hash")

    def test_12_execute_rejects_bad_hash(self):
        items = self._items()
        for bad in ("0" * 16, "A" * 16, "", "deadbeefdeadbeef"):
            code, body = req(self.base, "POST", "/place_openings/execute",
                             {"items": items, "planHash": bad})
            self.assertEqual(code, 400, f"planHash={bad!r} 应被拒，实得 {code}")
            self.assertIn("error", body)
        self.assertEqual(len(self.bridge.model["openings"]), 0, "被拒的 execute 竟然写了模型")

    def test_13_execute_rejects_tampered_items(self):
        items = self._items()
        h = req(self.base, "POST", "/place_openings/plan", {"items": items})[1]["planHash"]
        code, _ = req(self.base, "POST", "/place_openings/execute",
                      {"items": [dict(items[0], distFromStart=10), items[1]], "planHash": h})
        # plan 与 execute 的 items 必须逐字一致；上面把第一根定位改了 25 倍
        self.assertEqual(code, 400, "改过 items 却复用旧 hash —— 两阶段护栏失效")

    def test_14_two_phase_happy_path_and_task(self):
        items = self._items(3)
        h = req(self.base, "POST", "/place_openings/plan", {"items": items})[1]["planHash"]
        code, res = req(self.base, "POST", "/place_openings/execute",
                        {"items": items, "planHash": h, "batchSize": 1, "taskId": "ct-happy"})
        self.assertEqual(code, 202)
        self.assertEqual(res["task_id"], "ct-happy")
        for _ in range(200):
            _, task = req(self.base, "GET", "/task/ct-happy")
            if task["status"] in ("completed", "partial", "failed"):
                break
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["completed"], 3)
        self.assertEqual(task["total"], 3)
        self.assertIn("3/3 (100.0%)", task["progress"])
        self.assertEqual(len(self.bridge.model["openings"]), 3)

    def test_15_out_of_range_distance_reports_per_item(self):
        items = [{"wallId": 101, "distFromStart": 999999, "sillHeight": 0,
                  "category": "Doors", "typeName": "M0921", "mark": "CT-OOR"}]
        h = req(self.base, "POST", "/place_openings/plan", {"items": items})[1]["planHash"]
        code, res = req(self.base, "POST", "/place_openings/execute",
                        {"items": items, "planHash": h, "taskId": "ct-oor"})
        self.assertEqual(code, 202)
        for _ in range(200):
            _, task = req(self.base, "GET", "/task/ct-oor")
            if task["status"] != "running" and task["status"] != "queued":
                break
        self.assertEqual(task["status"], "partial")
        self.assertTrue(any("超出墙长" in e for e in task["errors"]), task["errors"])

    def test_16_unknown_task_404_and_unknown_endpoint_404(self):
        self.assertEqual(req(self.base, "GET", "/task/nope")[0], 404)
        self.assertEqual(req(self.base, "POST", "/place_openings/rollback", {"items": []})[0], 404)

    def test_17_idempotent_repeat_is_skipped_not_duplicated(self):
        items = [{"wallId": 107, "distFromStart": 1000, "sillHeight": 900,
                  "category": "Doors", "typeName": "M0921", "mark": "CT-IDEM"}]
        h = req(self.base, "POST", "/place_openings/plan", {"items": items})[1]["planHash"]
        for tid in ("ct-i1", "ct-i2"):
            req(self.base, "POST", "/place_openings/execute",
                {"items": items, "planHash": h, "taskId": tid})
            for _ in range(200):
                _, task = req(self.base, "GET", f"/task/{tid}")
                if task["status"] in ("completed", "partial"):
                    break
            self.assertEqual(task["status"], "completed", task)
        same = [o for o in self.bridge.model["openings"] if o.get("mark") == "CT-IDEM"]
        self.assertEqual(len(same), 1, f"重复 execute 产生了 {len(same)} 个洞口")

    def test_18_malformed_json_becomes_400(self):
        import urllib.request as u
        r = u.Request(self.base + "/place_openings/plan", data=b"{not json", method="POST")
        r.add_header("Authorization", "Bearer " + TOKEN)
        r.add_header("Content-Type", "application/json")
        try:
            with u.urlopen(r, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as e:
            code = e.code
        self.assertEqual(code, 400)

    def test_19_batch_size_is_clamped_to_1_200(self):
        """batchSize=0 在真机上是死循环（offset += 0）：契约是钳制到 [1, 200]，不是照单全收。"""
        items = self._items(2)
        h = req(self.base, "POST", "/place_openings/plan", {"items": items})[1]["planHash"]
        for i, (requested, expected) in enumerate(
                ((0, 1), (-5, 1), (5000, 200), (7, 7), (None, 20), ("abc", 20))):
            code, res = req(self.base, "POST", "/place_openings/execute",
                            {"items": items, "planHash": h, "batchSize": requested,
                             "taskId": f"ct-bs-{i}"})
            self.assertEqual(code, 202, requested)
            self.assertEqual(res["batch_size"], expected, requested)
            self.assertEqual(self.bridge.model["tasks"][f"ct-bs-{i}"]["batchSize"], expected)


class TestCSharpGuardRailMirror(unittest.TestCase):
    """无 dotnet 时的文本级防线：mock 镜像的护栏必须在 C# 源码里真实存在。

    这些用例只做字符串级断言，**不等于编译通过**（本环境无 .NET SDK / RevitAPI.dll）。
    """

    def setUp(self):
        self.api = (ROOT / "src" / "BridgeServer" / "Api" / "BridgeServer.cs").read_text(encoding="utf-8")
        self.exec_ = (ROOT / "src" / "BridgeServer" / "Core" / "BatchedTaskExecutor.cs").read_text(encoding="utf-8")
        self.app = (ROOT / "src" / "BridgeServer" / "App.cs").read_text(encoding="utf-8")
        self.xunit = (ROOT / "tests" / "unit" / "TestBatchSizeGuard.cs").read_text(encoding="utf-8")

    def test_api_clamps_batch_size(self):
        self.assertIn("BatchedTaskExecutor.ClampBatchSize(req.BatchSize)", self.api)
        self.assertNotIn("req.BatchSize ?? 20", self.api)

    def test_executor_rejects_non_positive_batch_size(self):
        self.assertIn("EnsureBatchSize(BatchSize)", self.exec_)
        self.assertIn("ArgumentOutOfRangeException", self.exec_)

    def test_xunit_covers_clamp_and_guard(self):
        self.assertIn("ClampBatchSize", self.xunit)
        self.assertIn("EnsureBatchSize", self.xunit)

    def test_idling_sender_type_is_not_assumed(self):
        self.assertNotIn("sender is UIApplication", self.app)
        self.assertIn("ExternalEvent.Create", self.app)
        self.assertIn("IExternalEventHandler", self.app)
        self.assertIn("待真机验证", self.app)

    def test_listener_start_failure_is_diagnosed(self):
        self.assertIn("catch (HttpListenerException ex)", self.api)
        self.assertIn("DescribeListenerFailure", self.api)
        self.assertIn("netsh http add urlacl", self.api)


if __name__ == "__main__":
    unittest.main(verbosity=2)
