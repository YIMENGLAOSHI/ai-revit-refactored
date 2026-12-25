# 单位契约（单一真相）

## 结论

桥接层对外是 **公制**：

| 方向 | 单位 | 出现位置 | 字段 |
|---|---|---|---|
| 读（Revit → 客户端） | **米 (m)** | `GET /list_walls`、`GET /list_levels` | `length_m`、`radius_m`、`start_x_m`、`elevation_m` … |
| 写（客户端 → Revit） | **毫米 (mm)** | `POST /place_openings/plan\|execute`、语义模型、shapes.json | `distFromStart`、`sillHeight`、`width`、`height` |
| Revit 内部存储 | 英尺 (ft) | 永不出现在对外字段 | 只作诊断说明 |
| IFC 文件 | 米 (m) | `IfcSIUnit METRE` | 由 mm 除以 1000 |

**Revit API 的内部单位是英尺**，这是 Autodesk 的事实，不是本项目的对外约定。
交接手册 §2.2 写"核对返回的墙长，长度单位应为尺"，把内部存储单位误写成了接口契约单位，
**该句作废**；`Verify-RevitBridge.ps1` 若继续断言 ft 会在真机上稳定 FAIL。

## 仓内依据（可核对，不是猜的）

- 读侧：`src/BridgeServer/Api/BridgeServer.cs` 的 `/list_walls`、`/list_levels`
  全部用 `UnitUtils.ConvertFromInternalUnits(…, UnitTypeId.Meters)`，字段一律 `_m` 后缀。
- 写侧：`src/BridgeServer/Core/WallGeometry.cs` 的
  `PointOnWallAny(Wall, double distFromStartMm, double sillMm)`
  用 `UnitUtils.ConvertToInternalUnits(v, UnitTypeId.Millimeters)` 解释入参。
  → 洞口定位本来就是按 mm 读进来的，与"读侧给米"同为公制，两条路径自洽。
- 语义层：`src/SemanticLayer/adapters.py` 的 `NormalizedModel.unit` 默认 `"mm"`，
  `Dsl.project(..., unit="mm")` 明确拒绝其它单位。

所以"米 or 英尺"并不是一个需要产品决策的问题：代码已经选择公制，
只有手册文字站在另一边。本文件的任务是把这件事变成**机器可判定**的，避免下次再靠记忆。

## 响应里怎么自描述

`/place_openings/plan`、`/list_walls`、`/list_levels`、`/meta` 都带 units 块：

```json
{
  "units": {
    "system": "metric",
    "requested": "m",
    "canonical_unit": "meter",
    "internal_unit": "foot",
    "input_unit": "millimeter",
    "fields": {"length_m": "meter", "radius_m": "meter", "elevation_m": "meter"}
  }
}
```

`GET /meta` 里的 `unit_contract` 是权威副本（与 `src/BridgeServer/Core/Units.cs` 同源）。
验收脚本从此**读出**判据，而不是把它写死在脚本里。

## 需要英制的场景

`GET /list_walls?units=foot` 在**保留全部 `_m` 字段原值**的前提下追加 `length_ft`、
`radius_ft` 等（`Units.FieldUnits` + `Units.FootFieldUnits`）。
`tests/unit/test_mock_bridge_contract.py` 断言"foot 只是追加"，
防止哪天有人把 `_m` 的数值改成英尺 —— 那是会静默毁掉所有既有客户端的改动。

换算比例固定 `1 ft = 0.3048 m`；脚本会顺带核对一次
`abs(length_m / length_ft - 0.3048) < 2e-4`。

## 相关代码 / 测试

- `src/BridgeServer/Core/Units.cs`（契约定义 + `ReadUnits` + `/meta` 能力表）
- `src/BridgeServer/Api/BridgeServer.cs`（`/list_*` 的 `units` 块、`/meta`、可选 foot 字段）
- `tools/mock_bridge/server.py`（同一契约的 Python 镜像）
- `tools/verify_revit/Verify-RevitBridge.ps1`（"单位=米"步骤 + 追加快照 + 比例核对）
- `tools/mock_bridge/selftest.py`（跨平台跑同一套判据）
- `tests/unit/test_mock_bridge_contract.py`
