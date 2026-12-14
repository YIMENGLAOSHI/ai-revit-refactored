# -*- coding: utf-8 -*-
"""MockBridge —— 契约级仿真 Revit BridgeServer（仅标准库）。

用途：在没有 Revit、没有 Windows 的机器上，让 tools/verify_revit/Verify-RevitBridge.ps1
和 tools/verify_revit/mcp_smoke.py 的每一步都能真实执行并给出可信判据，从而回归验证
"鉴权 / 单位自描述 / 两阶段 plan_hash 护栏 / 任务查询"这些与 Revit 无关的契约。

它镜像 src/BridgeServer/Api/BridgeServer.cs 的路由与错误码：
  GET  /ping                    200 无鉴权
  GET  /meta                    需 token，返回 unit_contract / field_units / endpoints / plan_hash
  GET  /list_levels             需 token，elevation_m
  GET  /list_walls              需 token，length_m 等；?units=foot 追加 *_ft
  POST /place_openings/plan     需 token，PBH2 plan_hash，只算不改
  POST /place_openings/execute  需 token，hash 不符 400；相符 202 queued
  GET  /task/{id}               需 token
未知端点 404，错误 token 401。

它不镜像的东西（明确声明，避免假装覆盖）：/export*、/ws、
任何真实几何与 Transaction 行为。
注意 /rollback、/delete 在真实 BridgeServer 里同样**没有路由**
（BulkExecutors/RollbackExecutor 只是类）—— 这不是 mock 的缺口，见 docs/REVIEW-NOTES.md。

内置假模型（sample_model）的单位事实：内部一律按 Revit 的方式存英尺，
读侧 ×0.3048→米，写侧入参按毫米解释 → 与 C# 侧完全同构，因此单位断言不会因走 mock 而变松。
"""

from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.Contract.planhash import is_plan_hash, plan_hash  # noqa: E402

FT_TO_M = 0.3048  # 与 UnitUtils 一致的定义常量
MAX_LIMIT = 200
DEFAULT_LIMIT = 50
# 与 C# BatchedTaskExecutor 的 Min/Max/DefaultBatchSize 同值（src/BridgeServer/Core/BatchedTaskExecutor.cs）
MIN_BATCH_SIZE = 1
MAX_BATCH_SIZE = 200
DEFAULT_BATCH_SIZE = 20


def clamp_batch_size(value: Any) -> int:
    """镜像 C# BatchedTaskExecutor.ClampBatchSize：缺失/非法用默认值，越界夹到 [1, 200]。

    batchSize=0 在真机上是死循环（offset += 0 永不前进），所以 API 层必须钳制而不是"照单全收"。
    """
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BATCH_SIZE
    return min(MAX_BATCH_SIZE, max(MIN_BATCH_SIZE, v))


# --------------------------------------------------------------------------- 假模型
def sample_model() -> Dict[str, Any]:
    """8 面直墙 + 1 面弧墙 + 3 个标高；几何以英尺存储（Revit 内部单位）。"""
    levels = [
        {"id": 4, "name": "1F", "elevation_ft": 0.0},
        {"id": 5, "name": "2F", "elevation_ft": 3400.0 / 1000.0 / FT_TO_M},
        {"id": 6, "name": "3F", "elevation_ft": 7000.0 / 1000.0 / FT_TO_M},
    ]
    # (id, [x1,y1], [x2,y2], thickness_ft, type_name, level_id) —— 坐标先按 mm 写再转英尺
    segs = [
        (101, [0, 0], [6000, 0], 200, "外墙"),
        (102, [6000, 0], [6000, 4000], 200, "外墙"),
        (103, [6000, 4000], [0, 4000], 200, "外墙"),
        (104, [0, 4000], [0, 0], 200, "外墙"),
        (105, [0, 2000], [3000, 2000], 100, "内墙"),
        (106, [3000, 0], [3000, 2000], 100, "内墙"),
        (107, [3000, 2000], [6000, 2000], 100, "内墙"),
        (108, [0, 0], [6000, 0], 200, "外墙_2F"),
    ]
    walls: List[Dict[str, Any]] = []
    for wid, a, b, th, tname in segs:
        level_id = 5 if tname.endswith("_2F") else 4
        fa = [v / 1000.0 / FT_TO_M for v in a]
        fb = [v / 1000.0 / FT_TO_M for v in b]
        walls.append({
            "id": wid, "type": tname, "curve_type": "line",
            "start_ft": fa, "end_ft": fb,
            "length_ft": math.hypot(fb[0] - fa[0], fb[1] - fa[1]),
            "thickness_ft": th / 1000.0 / FT_TO_M, "level_id": level_id,
        })
    radius_ft = 2000.0 / 1000.0 / FT_TO_M
    walls.append({
        "id": 109, "type": "弧形外墙", "curve_type": "arc",
        "start_ft": [8000.0 / 1000.0 / FT_TO_M, 0.0],
        "end_ft": [(8000.0 + 2000.0) / 1000.0 / FT_TO_M, radius_ft],
        "center_ft": [(8000.0 + 2000.0) / 1000.0 / FT_TO_M, 0.0],
        "radius_ft": radius_ft,
        "length_ft": radius_ft * math.pi / 2.0,
        "thickness_ft": 200.0 / 1000.0 / FT_TO_M, "level_id": 4,
    })
    return {"levels": levels, "walls": walls, "openings": [], "tasks": {}}


FIELD_UNITS = {
    "length_m": "meter", "radius_m": "meter", "thickness_m": "meter",
    "start_x_m": "meter", "start_y_m": "meter", "end_x_m": "meter", "end_y_m": "meter",
    "elevation_m": "meter",
}
FOOT_FIELD_UNITS = {
    "length_ft": "foot", "radius_ft": "foot", "thickness_ft": "foot",
    "start_x_ft": "foot", "start_y_ft": "foot", "end_x_ft": "foot", "end_y_ft": "foot",
}
UNIT_CONTRACT = {
    "project_system": "metric",
    "read_unit": "meter",
    "read_suffix": "_m",
    "input_unit": "millimeter",
    "revit_internal_unit": "foot",
    "conversion": "1 ft = 0.3048 m",
    "example": "length_m=3.6 即 3.6 m = 3600 mm = 11.811 ft",
    "authority": "docs/UNIT-CONTRACT.md",
    "deprecated_wording": "手册 §2.2『长度单位应为尺』已废弃：那是 Revit 内部单位，不是对外契约",
}
INPUT_UNITS = {
    "items[].wallId": "ElementId 整数",
    "items[].distFromStart": "millimeter",
    "items[].sillHeight": "millimeter",
    "items[].category": "Doors | Windows",
}
ENDPOINTS = {
    "GET /ping": "健康检查，无鉴权，不含模型数据",
    "GET /meta": "单位契约 + 端点表 + 版本（需 token）",
    "GET /list_levels": "标高：elevation_m 为米",
    "GET /list_walls": "墙：长度/坐标为米；可选 offset,limit,units=m|foot",
    "POST /place_openings/plan": "只算不改，返回 16 位 plan_hash（入参 mm）",
    "POST /place_openings/execute": "必须回传同一 plan_hash，否则 400",
    "GET /task/{id}": "任务状态与进度",
    "GET /ws": "mock 未实现",
}


def feet_to_m(v: float) -> float:
    return v * FT_TO_M


# --------------------------------------------------------------------------- 服务
class MockBridge:
    def __init__(self, model: Optional[Dict[str, Any]] = None, token: Optional[str] = None,
                 port: int = 9876) -> None:
        self.model = model if model is not None else sample_model()
        self.token = token or os.getenv("REVIT_TOKEN") or secrets.token_hex(16)
        self.http_port = port
        self.lock = threading.RLock()
        self.placed: set = set()
        self.last_plan: Optional[Dict[str, Any]] = None
        self.request_log: List[Tuple[str, str, int]] = []
        self.server: Optional[ThreadingHTTPServer] = None
        self.version = "0.0.0-mock"
        self.revit_version = "Revit 2024 (mock)"

    # ---- 单位/模型读取
    def level_name(self, level_id: int) -> str:
        return next((lv["name"] for lv in self.model["levels"] if lv["id"] == level_id), "")

    def wall_by_id(self, wall_id: int) -> Optional[Dict[str, Any]]:
        return next((w for w in self.model["walls"] if w["id"] == wall_id), None)

    @staticmethod
    def _norm_unit(requested: str) -> str:
        r = (requested or "m").strip().lower()
        return "foot" if r in ("foot", "feet", "imperial", "ft") else "m"

    def walls_payload(self, offset: int, limit: int, requested: str) -> Dict[str, Any]:
        want_feet = self._norm_unit(requested) == "foot"
        page = self.model["walls"][offset:offset + limit]
        rows: List[Dict[str, Any]] = []
        for w in page:
            row: Dict[str, Any] = {
                "id": w["id"],
                "type": w["type"],
                "curve_type": w["curve_type"],
                "length_m": feet_to_m(w["length_ft"]),
                "level": self.level_name(w["level_id"]),
                "thickness_m": feet_to_m(w["thickness_ft"]),
                "start_x_m": feet_to_m(w["start_ft"][0]),
                "start_y_m": feet_to_m(w["start_ft"][1]),
                "end_x_m": feet_to_m(w["end_ft"][0]),
                "end_y_m": feet_to_m(w["end_ft"][1]),
            }
            if w["curve_type"] == "arc":
                row["radius_m"] = feet_to_m(w["radius_ft"])
            if want_feet:
                row["length_ft"] = w["length_ft"]
                row["thickness_ft"] = w["thickness_ft"]
                row["start_x_ft"] = w["start_ft"][0]
                row["start_y_ft"] = w["start_ft"][1]
                row["end_x_ft"] = w["end_ft"][0]
                row["end_y_ft"] = w["end_ft"][1]
                row["revit_internal_note"] = "Revit 内部即以英尺存储"
                if w["curve_type"] == "arc":
                    row["radius_ft"] = w["radius_ft"]
            rows.append(row)
        fields = dict(FIELD_UNITS)
        if want_feet:
            fields.update(FOOT_FIELD_UNITS)
        return {
            "total": len(self.model["walls"]),
            "offset": offset,
            "limit": limit,
            "walls": rows,
            "units": {
                "system": "metric",
                "requested": "foot" if want_feet else "m",
                "canonical_unit": "meter",
                "internal_unit": "foot",
                "fields": fields,
                "input_unit": "millimeter",
            },
        }

    def meta(self) -> Dict[str, Any]:
        return {
            "bridge_version": self.version,
            "mock": True,
            "revit_version": self.revit_version,
            "document_title": "MockBridge.sample_model",
            "unit_contract": dict(UNIT_CONTRACT),
            "field_units": dict(FIELD_UNITS),
            "suffix_units": {"_m": "meter", "_ft": "foot (仅在请求 units=foot 时附加)"},
            "input_units": dict(INPUT_UNITS),
            "endpoints": dict(ENDPOINTS),
            "plan_hash": {"canonicalization": "PBH2",
                          "algorithm": "sha256(utf8(canonical))[:16] lowercase hex",
                          "spec": "docs/PLAN-HASH-CONTRACT.md",
                          "vectors": "contracts/plan_hash_golden.json"},
            # mock 刻意没实现的路由（真 Add-in 有）
            "notImplemented": ["/export", "/export/download/{id}", "/ws"],
            # 真 Add-in 里也**没有路由**的实现类：批量删除/改参/回滚只有类，调不到。
            # 列在这里是为了别让人以为 mock 缺功能是 mock 的问题。
            "unroutedInRealServer": ["BulkDeleteExecutor", "BulkUpdateExecutor",
                                     "RollbackExecutor (Core/BulkExecutors.cs, Core/RollbackExecutor.cs)"],
        }

    # ---- 鉴权
    def authorized(self, headers: Dict[str, str], query: Dict[str, List[str]]) -> Tuple[bool, str]:
        header = headers.get("authorization") or ""
        candidate = ""
        if header.lower().startswith("bearer "):
            candidate = header[7:].strip()
        elif "token" in query:
            candidate = (query["token"] or [""])[0]
        if not candidate:
            return False, "缺少 Authorization: Bearer <token>"
        if not hmac.compare_digest(candidate.encode("utf-8"), self.token.encode("utf-8")):
            return False, "token 不匹配"
        return True, ""

    # ---- 路由
    def handle(self, method: str, path: str, query: Dict[str, List[str]],
               headers: Dict[str, str], body: bytes) -> Tuple[int, Any]:
        if method == "GET" and path == "/ping":
            return 200, {"status": "ok", "port": self.http_port}

        ok, why = self.authorized(headers, query)
        if not ok:
            return 401, {"error": "Unauthorized", "reason": why}

        if method == "GET" and path in ("/meta", "/capabilities"):
            return 200, self.meta()

        if method == "GET" and path == "/list_levels":
            return 200, {
                "levels": [
                    {"id": lv["id"], "name": lv["name"], "elevation_m": feet_to_m(lv["elevation_ft"])}
                    for lv in self.model["levels"]
                ],
                "units": {"system": "metric", "requested": "m", "canonical_unit": "meter",
                          "internal_unit": "foot", "fields": dict(FIELD_UNITS),
                          "input_unit": "millimeter"},
            }

        if method == "GET" and path == "/list_walls":
            offset = int((query.get("offset") or ["0"])[0] or 0)
            limit = min(int((query.get("limit") or [str(DEFAULT_LIMIT)])[0] or DEFAULT_LIMIT), MAX_LIMIT)
            return 200, self.walls_payload(max(0, offset), max(1, limit),
                                           (query.get("units") or ["m"])[0])

        if method == "POST" and path == "/place_openings/plan":
            req = self._json(body)
            if req is None:
                return 400, {"error": "请求体不是合法 JSON"}
            items = req.get("items") if isinstance(req, dict) else None
            if not isinstance(items, list):
                return 400, {"error": "请求体缺少 items 数组"}
            h = plan_hash(items)
            with self.lock:
                self.last_plan = {"items": items, "planHash": h}
            return 200, {
                "planHash": h,
                "itemCount": len(items),
                "wallIds": sorted({int(i.get("wallId", i.get("WallId", 0)) or 0) for i in items}),
                "inputUnit": "millimeter",
                "modelVersion": "PBH2",
                "message": "只读预览，未修改模型；请核对影响墙体并回传同一 planHash 执行",
            }

        if method == "POST" and path == "/place_openings/execute":
            req = self._json(body)
            if req is None or not isinstance(req.get("items"), list):
                return 400, {"error": "请求体缺少 items 数组"}
            items = req["items"]
            expected = plan_hash(items)
            given = str(req.get("planHash") or "").strip().lower()
            if not given or not hmac.compare_digest(given.encode(), expected.encode()):
                return 400, {
                    "error": "planHash 缺失或不匹配，拒绝执行写操作",
                    "hint": "先调 /place_openings/plan 取 planHash；execute 的 items 必须与 plan 阶段完全一致（含顺序与 mm 数值）",
                }
            if not is_plan_hash(given):
                return 400, {"error": "planHash 形态非法（需 16 位小写十六进制）"}
            task_id = str(req.get("taskId") or secrets.token_hex(8))
            batch_size = clamp_batch_size(req.get("batchSize"))
            tracker = {
                "taskId": task_id, "status": "queued", "completed": 0, "total": len(items),
                "errors": [], "startedAt": time.time(), "batchSize": batch_size,
                "items": items,
            }
            with self.lock:
                self.model["tasks"][task_id] = tracker
            threading.Thread(target=self._run_task, args=(task_id,), daemon=True).start()
            return 202, {"task_id": task_id, "status": "queued", "batch_size": batch_size}

        if method == "GET" and path.startswith("/task/"):
            task_id = path[len("/task/"):]
            with self.lock:
                tracker = self.model["tasks"].get(task_id)
            if tracker is None:
                return 404, {"error": "任务不存在"}
            total = tracker["total"]
            done = tracker["completed"]
            return 200, {
                "taskId": task_id,
                "status": tracker["status"],
                "completed": done,
                "total": total,
                "errors": list(tracker["errors"]),
                "progress": (f"{done}/{total} ({100.0 * done / total:.1f}%)" if total else "0/0"),
            }

        return 404, {"error": f"未知端点: {method} {path}"}

    # ---- 后台执行（镜像 WallGeometry 的 mm 语义与越界报错）
    def _run_task(self, task_id: str) -> None:
        with self.lock:
            tracker = self.model["tasks"][task_id]
            tracker["status"] = "running"
            items, size = tracker["items"], tracker["batchSize"]
        for start in range(0, len(items), size):
            for it in items[start:start + size]:
                wid = int(it.get("wallId", it.get("WallId", 0)) or 0)
                mark = str(it.get("mark", it.get("Mark", "")) or "")
                wall = self.wall_by_id(wid)
                if wall is None:
                    with self.lock:
                        tracker["errors"].append(f"[{mark}] 宿主墙 {wid} 不存在或不可达")
                        tracker["completed"] += 1
                    continue
                d = float(it.get("distFromStart", it.get("DistFromStart", 0)) or 0)
                length_mm = feet_to_m(wall["length_ft"]) * 1000.0
                if d < 0 or d > length_mm + 1e-6:
                    with self.lock:
                        tracker["errors"].append(
                            f"[{mark}] 洞口定位 {d:.0f}mm 超出墙长 {length_mm:.0f}mm")
                        tracker["completed"] += 1
                    continue
                key = (wid, mark, round(d))
                with self.lock:
                    if mark and key in self.placed:
                        tracker["completed"] += 1  # 幂等跳过（镜像 IsDuplicate）
                        continue
                    self.placed.add(key)
                    self.model["openings"].append(dict(it, wallLengthMm=round(length_mm, 3)))
                    tracker["completed"] += 1
            time.sleep(0.01)
        with self.lock:
            tracker["status"] = "completed" if not tracker["errors"] else "partial"

    @staticmethod
    def _json(body: bytes) -> Optional[Any]:
        if not body:
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except Exception:
            return None


# --------------------------------------------------------------------------- HTTP 包装
class _Handler(BaseHTTPRequestHandler):
    bridge: MockBridge = None  # type: ignore[assignment]
    quiet = True

    def log_message(self, fmt: str, *args: Any) -> None:
        if not _Handler.quiet:
            sys.stderr.write("[mock] %s - %s\n" % (self.address_string(), fmt % args))

    def _run(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"
        headers = {k.lower(): v for k, v in self.headers.items()}
        status, payload = self.bridge.handle(method, path, parse_qs(url.query), headers, raw)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.bridge.request_log.append((method, path, status))

    def do_GET(self) -> None:  # noqa: N802
        self._run("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._run("POST")


def serve(host: str = "127.0.0.1", port: int = 9876, token: Optional[str] = None,
          quiet: bool = True) -> Tuple[ThreadingHTTPServer, MockBridge]:
    bridge = MockBridge(token=token, port=port)
    _Handler.bridge = bridge
    _Handler.quiet = quiet
    httpd = ThreadingHTTPServer((host, port), _Handler)
    bridge.server = httpd
    bridge.http_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, bridge


def main() -> int:
    ap = argparse.ArgumentParser(description="契约级仿真 Revit BridgeServer（不是 Revit）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9876)
    ap.add_argument("--token", default=os.getenv("REVIT_TOKEN", ""))
    ap.add_argument("--print-env", action="store_true", help="打印环境变量导出行后退出")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    token = (args.token or secrets.token_hex(16)).strip()
    if args.print_env:
        print(f"REVIT_HOST={args.host}\nREVIT_HTTP_PORT={args.port}\nREVIT_TOKEN={token}")
        return 0
    httpd, bridge = serve(args.host, args.port, token, quiet=not args.verbose)
    print(f"MockBridge 监听 http://{args.host}:{bridge.http_port}/")
    print(f"  token = {token}")
    print("  用法: pwsh -File tools/verify_revit/Verify-RevitBridge.ps1 "
          f"-Host_ 127.0.0.1 -Port {bridge.http_port} -Token {token}")
    print("        python tools/verify_revit/mcp_smoke.py --port", bridge.http_port, "--token", token)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        httpd.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
