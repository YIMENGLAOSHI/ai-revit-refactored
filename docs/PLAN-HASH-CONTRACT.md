# PBH2 · plan_hash 跨语言契约（v2）

`plan_hash` 是两阶段写入门禁的唯一凭据：`/place_openings/plan` 生成并返回，
`/place_openings/execute` 必须回传**同一** hash，否则 400 拒绝。
因此 **C# BridgeServer 与任何客户端/mock 必须逐字节算出同一个串**。

PBH1（旧实现）直接对 `JsonSerializer.Serialize(List<OpeningItem>)` 取 SHA-256。
它把 hash 绑定在 .NET 序列化器的隐式行为上：

- 默认输出 PascalCase 属性名、按声明顺序；
- `double 1000.0` 输出 `1000`，而 Python `json.dumps(1000.0)` 输出 `1000.0`；
- 字段增删、属性声明顺序调整、`JsonSerializerOptions` 变更都会静默改变 hash。

结果是 mock / 脚本 / 其他语言客户端无法可靠复现，护栏"看起来能过"其实只在一台机器上成立。
**PBH2 把规范化写成显式规则，不再依赖任何语言的 JSON 默认行为。**

## 1. 输入

`items` 为**有序**列表（执行顺序影响 hash，不做排序）。每项先按类型默认值补全缺失字段：

| 字段 | 类型 | 缺省值 | 编码 |
|---|---|---|---|
| `WallId` | int | `0` | 十进制整数 |
| `LinkInstanceId` | int | `0` | 十进制整数 |
| `DistFromStart` | double | `0` | 数字（见 §2） |
| `SillHeight` | double | `0` | 数字（见 §2） |
| `Category` | string | `"Windows"` | 长度前缀串（见 §3） |
| `TypeName` | string | `""` | 长度前缀串 |
| `Mark` | string | `""` | 长度前缀串 |
| `FlipFacing` | bool | `false` | `1` / `0` |
| `FlipHand` | bool | `false` | `1` / `0` |

## 2. 数字编码 `NUM(v)`

最短往返十进制表示（shortest round-trip），且整数值不带小数点：

- `1000.0` → `1000`
- `900.5` → `900.5`
- `0.1` → `0.1`
- `-0.0` → `0`

实现要求：C# 用 `d.ToString("R", CultureInfo.InvariantCulture)`（.NET Core 3.0+ / net48 均满足 `R`
即最短往返）；Python 用 `repr(float(v))`，并在 `float.is_integer()` 时输出 `str(int(v))`。

## 3. 字符串编码 `STR(s)`

`s` 视为 **UTF-8 字节串**，输出 `f"{len(utf8_bytes(s))}:{s}"`。
长度前缀消除内嵌分隔符（`;`、`|`）造成的歧义。`null` 等同空串 `""` → `0:`。

## 4. 串接

```
canonical = "PBH2|" + join(";", [ item_blob_1, item_blob_2, ... ]) + "|"
item_blob = "w" INT(WallId)
          + ";l" INT(LinkInstanceId)
          + ";d" NUM(DistFromStart)
          + ";s" NUM(SillHeight)
          + ";c" STR(Category)
          + ";t" STR(TypeName)
          + ";m" STR(Mark)
          + ";ff" BOOL(FlipFacing)
          + ";fh" BOOL(FlipHand)
```
空列表仍产出 `"PBH2||"`（合法，hash 固定）。

## 5. 摘要

`plan_hash = lowercase_hex( SHA-256( utf8(canonical) ) )[0:16]` —— 16 位十六进制，与手册 §2.2 的判据一致。

## 6. 一致性向量

`contracts/plan_hash_golden.json` 是唯一真相：

- Python `src.Contract.planhash.plan_hash()` 在测试里逐个断言；
- C# `tests/unit/TestPlanHash.cs`（`AiRevitAddin.Tests`）读同一文件逐个断言；
- `tools/mock_bridge/server.py` 用 Python 实现，故 mock 与真实 Add-in 的护栏可互换验证。

任何一侧改动 `OpeningItem` 字段或格式化规则，都必须同时更新本文件与 golden 向量，
否则两侧测试至少有一侧变红。这就是该契约存在的目的。

## 7. 单源：全仓只有这一种计划哈希

离线侧同样只用 PBH2：`src/SemanticLayer/adapters.py` 的 `compile_to_revit_plan()` 直接调用
`src.Contract.planhash.plan_hash(openings)`，不再自带"对整份 plan 做 sha256"的私有算法
（那种 hash 端侧无法复算，离线阶段算出的计划到 `/place_openings/execute` 必然 400）。
因此 MCP 产出的 `revit_plan["openings"]` 可以原样 POST 给 plan/execute；
`plan_hash` 必须等于 `plan_hash(openings)`，由 `tests/unit/test_plan_hash_contract.py` 锁定。

`wallId=0` 的洞口（未映射到 Revit ElementId）不能执行：计划会列出 `unmapped_openings`
并置 `executable=false`，MCP 工具 `compile_and_validate_dsl` 则直接报 blocker、不给可执行计划。
