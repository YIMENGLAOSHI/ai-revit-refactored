using AiRevitAddin.Core;
using AiRevitAddin.Data;
using AiRevitAddin.Models;
using AiRevitAddin.Services;
using Autodesk.Revit.DB;
using Autodesk.Revit.UI;
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace AiRevitAddin.Api
{
    /// <summary>
    /// 跨 net48 / net8.0-windows 的本地环回 HTTP + WebSocket 桥接服务器（基于 HttpListener）。
    /// </summary>
    public class BridgeServer : IDisposable
    {
        private readonly RevitTaskScheduler _scheduler;
        private readonly TaskHistoryDb _historyDb;
        private readonly WebSocketHub _wsHub;
        private readonly ExportService _exportService;
        private readonly string _token;
        private readonly int _httpPort;
        private readonly HttpListener _listener = new HttpListener();
        private readonly ConcurrentDictionary<string, BatchTaskTracker> _activeTasks = new ConcurrentDictionary<string, BatchTaskTracker>();
        private CancellationTokenSource _cts;

        public BridgeServer(UIApplication uiApp, string token, int httpPort = 9876)
        {
            if (string.IsNullOrWhiteSpace(token))
                throw new ArgumentException("必须配置非空安全 Token，拒绝裸奔启动", nameof(token));

            _token = token;
            _httpPort = httpPort;
            _scheduler = new RevitTaskScheduler(uiApp);
            _historyDb = new TaskHistoryDb();
            _wsHub = new WebSocketHub();
            _exportService = new ExportService(_historyDb);
        }

        public void Start()
        {
            _cts = new CancellationTokenSource();
            // 严格仅监听 127.0.0.1，拒绝 0.0.0.0 暴露局域网
            string prefix = $"http://127.0.0.1:{_httpPort}/";
            _listener.Prefixes.Add(prefix);
            try
            {
                _listener.Start();
            }
            catch (HttpListenerException ex)
            {
                // 启动失败最常见的是 URL ACL 未授权 / 端口被占：给可执行的诊断，而不是一句 Win32 错误码。
                throw new InvalidOperationException(DescribeListenerFailure(prefix, ex), ex);
            }
            _ = AcceptLoopAsync(_cts.Token);
        }

        /// <summary>HttpListener 启动失败的诊断（URL ACL / 端口占用 / 权限）。</summary>
        private string DescribeListenerFailure(string prefix, HttpListenerException ex)
        {
            string user = Environment.UserDomainName + "\\" + Environment.UserName;
            string hint;
            switch (ex.ErrorCode)
            {
                case 5:    // ERROR_ACCESS_DENIED：URL ACL 未授权
                case 10013: // WSAEACCES
                    hint = "当前用户没有该 URL 的监听权限。以管理员执行一次：netsh http add urlacl url="
                           + prefix + " user=" + user;
                    break;
                case 32:   // ERROR_SHARING_VIOLATION
                case 183:  // ERROR_ALREADY_EXISTS
                    hint = "端口已被占用（另一个 Revit/进程在监听）。关闭占用者或改用其他 httpPort。";
                    break;
                default:
                    hint = "检查 URL ACL（netsh http show urlacl）与端口占用（netstat -ano | findstr :"
                           + _httpPort + "）。";
                    break;
            }
            return "BridgeServer 无法监听 " + prefix + "（Win32 错误码 " + ex.ErrorCode + "：" + ex.Message
                   + "）。" + hint;
        }

        private async Task AcceptLoopAsync(CancellationToken ct)
        {
            while (!ct.IsCancellationRequested && _listener.IsListening)
            {
                try
                {
                    var ctx = await _listener.GetContextAsync().ConfigureAwait(false);
                    _ = Task.Run(() => HandleContextAsync(ctx, ct), ct);
                }
                catch when (ct.IsCancellationRequested) { break; }
                catch { /* ignore transient listener errors */ }
            }
        }

        private async Task HandleContextAsync(HttpListenerContext ctx, CancellationToken ct)
        {
            string path = ctx.Request.Url.AbsolutePath.TrimEnd('/');
            if (string.IsNullOrEmpty(path)) path = "/";

            // /ping 允许无鉴权健康检查（仅返回在线状态，不泄露模型数据）
            if (ctx.Request.HttpMethod == "GET" && path == "/ping")
            {
                await WriteJsonAsync(ctx.Response, 200, new { status = "ok", port = _httpPort }).ConfigureAwait(false);
                return;
            }

            // 所有其余 HTTP 与 WebSocket 端点必须通过常量时间 Token 校验
            if (!IsAuthorized(ctx.Request))
            {
                await WriteJsonAsync(ctx.Response, 401, new { error = "Unauthorized" }).ConfigureAwait(false);
                return;
            }

            if (ctx.Request.IsWebSocketRequest && path == "/ws")
            {
                var wsCtx = await ctx.AcceptWebSocketAsync(null).ConfigureAwait(false);
                await _wsHub.AcceptAsync(wsCtx.WebSocket, ct).ConfigureAwait(false);
                return;
            }

            try
            {
                await RouteHttpAsync(ctx, path, ct).ConfigureAwait(false);
            }
            catch (TimeoutException ex)
            {
                await WriteJsonAsync(ctx.Response, 408, new { error = ex.Message }).ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                await WriteJsonAsync(ctx.Response, 500, new { error = ex.Message }).ConfigureAwait(false);
            }
        }

        private async Task RouteHttpAsync(HttpListenerContext ctx, string path, CancellationToken ct)
        {
            string method = ctx.Request.HttpMethod;

            if (method == "GET" && (path == "/meta" || path == "/capabilities"))
            {
                var meta = await _scheduler.RunAsync<object>(uiApp =>
                {
                    var doc = uiApp.ActiveUIDocument.Document;
                    string error;
                    var caps = Units.BuildCapabilities(uiApp.Application, doc, out error);
                    if (caps == null)
                        return new
                        {
                            error = error,
                            unit_contract = Units.UnitContract,
                            endpoints = Units.Endpoints,
                            plan_hash = Units.PlanHashContract
                        };
                    return caps;
                }, TaskPriority.High, 30000, ct).ConfigureAwait(false);
                await WriteJsonAsync(ctx.Response, 200, meta).ConfigureAwait(false);
                return;
            }

            if (method == "GET" && path == "/list_levels")
            {
                var data = await _scheduler.RunAsync(uiApp =>
                {
                    var doc = uiApp.ActiveUIDocument.Document;
                    var levels = new FilteredElementCollector(doc)
                        .OfClass(typeof(Level)).Cast<Level>()
                        .Select(l => new
                        {
                            id = l.Id.IntegerValue,
                            name = l.Name,
                            elevation_m = UnitUtils.ConvertFromInternalUnits(l.Elevation, UnitTypeId.Meters)
                        }).ToList();
                    return new
                    {
                        levels,
                        units = Units.ReadUnits("m", Units.FieldUnits)
                    };
                }, TaskPriority.High, 30000, ct).ConfigureAwait(false);
                await WriteJsonAsync(ctx.Response, 200, data).ConfigureAwait(false);
                return;
            }

            if (method == "GET" && path == "/list_walls")
            {
                int offset = int.TryParse(ctx.Request.QueryString["offset"], out var o) && o >= 0 ? o : 0;
                int limit = int.TryParse(ctx.Request.QueryString["limit"], out var l) && l > 0 ? Math.Min(l, 200) : 50;
                // 单位请求：默认（或 m/metric）只出公制契约字段；foot/imperial 时**追加** *_ft 字段，
                // 已有 length_m 等键名与语义绝不改动 —— 追加是二进制兼容的唯一方向。
                string requestedUnit = (ctx.Request.QueryString["units"] ?? "m").Trim().ToLowerInvariant();
                bool wantFeet = requestedUnit == "foot" || requestedUnit == "feet" || requestedUnit == "imperial";

                var data = await _scheduler.RunAsync(uiApp =>
                {
                    var doc = uiApp.ActiveUIDocument.Document;
                    var allWalls = new FilteredElementCollector(doc).OfClass(typeof(Wall)).Cast<Wall>().ToList();
                    var page = allWalls.Skip(offset).Take(limit).Select(w =>
                    {
                        var c = (w.Location as LocationCurve)?.Curve;
                        var p0 = c != null ? c.GetEndPoint(0) : null;
                        var p1 = c != null ? c.GetEndPoint(1) : null;
                        double lenFt = c != null ? c.Length : 0.0;
                        var metric = new Dictionary<string, object>
                        {
                            { "id", w.Id.IntegerValue },
                            { "type", w.WallType != null ? w.WallType.Name : "" },
                            { "curve_type", c is Arc ? "arc" : "line" },
                            { "length_m", UnitUtils.ConvertFromInternalUnits(lenFt, UnitTypeId.Meters) },
                            { "level", (doc.GetElement(w.LevelId) as Level) != null ? (doc.GetElement(w.LevelId) as Level).Name : "" },
                            { "start_x_m", p0 != null ? UnitUtils.ConvertFromInternalUnits(p0.X, UnitTypeId.Meters) : 0.0 },
                            { "start_y_m", p0 != null ? UnitUtils.ConvertFromInternalUnits(p0.Y, UnitTypeId.Meters) : 0.0 },
                            { "end_x_m", p1 != null ? UnitUtils.ConvertFromInternalUnits(p1.X, UnitTypeId.Meters) : 0.0 },
                            { "end_y_m", p1 != null ? UnitUtils.ConvertFromInternalUnits(p1.Y, UnitTypeId.Meters) : 0.0 }
                        };
                        var arc = c as Arc;
                        if (arc != null)
                            metric["radius_m"] = UnitUtils.ConvertFromInternalUnits(arc.Radius, UnitTypeId.Meters);
                        if (wantFeet)
                        {
                            metric["length_ft"] = lenFt;
                            if (arc != null) metric["radius_ft"] = arc.Radius;
                            if (p0 != null) { metric["start_x_ft"] = p0.X; metric["start_y_ft"] = p0.Y; }
                            if (p1 != null) { metric["end_x_ft"] = p1.X; metric["end_y_ft"] = p1.Y; }
                            metric["revit_internal_note"] = "Revit 内部即以英尺存储";
                        }
                        return metric;
                    }).ToList();
                    string normUnit = wantFeet ? "foot" : "m";
                    var fields = wantFeet
                        ? new Dictionary<string, string>(Units.FieldUnits.Concat(Units.FootFieldUnits)
                            .ToDictionary(kvp => kvp.Key, kvp => kvp.Value))
                        : new Dictionary<string, string>(Units.FieldUnits);
                    return new
                    {
                        total = allWalls.Count,
                        offset,
                        limit,
                        walls = page,
                        units = Units.ReadUnits(normUnit, fields)
                    };
                }, TaskPriority.High, 30000, ct).ConfigureAwait(false);
                await WriteJsonAsync(ctx.Response, 200, data).ConfigureAwait(false);
                return;
            }

            if (method == "POST" && path == "/place_openings/plan")
            {
                var req = await ReadJsonAsync<PlacementRequest>(ctx.Request).ConfigureAwait(false);
                if (req == null || req.Items == null)
                {
                    await WriteJsonAsync(ctx.Response, 400, new { error = "请求体缺少 items 数组" }).ConfigureAwait(false);
                    return;
                }
                string hash = PlanHash.Compute(req.Items);
                var resp = new PlanResponse
                {
                    PlanHash = hash,
                    ItemCount = req.Items.Count,
                    WallIds = req.Items.Select(i => i.WallId).Distinct().ToList(),
                    InputUnit = "millimeter",
                    Message = "只读预览，未修改模型；请核对影响墙体并回传同一 planHash 执行"
                };
                await WriteJsonAsync(ctx.Response, 200, resp).ConfigureAwait(false);
                return;
            }

            if (method == "POST" && path == "/place_openings/execute")
            {
                var req = await ReadJsonAsync<PlacementRequest>(ctx.Request).ConfigureAwait(false);
                if (req == null || req.Items == null)
                {
                    await WriteJsonAsync(ctx.Response, 400, new { error = "请求体缺少 items 数组" }).ConfigureAwait(false);
                    return;
                }
                string expected = PlanHash.Compute(req.Items);
                string provided = string.IsNullOrEmpty(req.PlanHash)
                    ? null
                    : req.PlanHash.Trim().ToLowerInvariant();
                if (string.IsNullOrEmpty(provided) || !ConstantTimeEquals(provided, expected))
                {
                    await WriteJsonAsync(ctx.Response, 400, new
                    {
                        error = "planHash 缺失或不匹配，拒绝执行写操作",
                        hint = "先调 /place_openings/plan 取 planHash；execute 的 items 必须与 plan 阶段完全一致（含顺序与 mm 数值）"
                    }).ConfigureAwait(false);
                    return;
                }

                string taskId = string.IsNullOrEmpty(req.TaskId) ? Guid.NewGuid().ToString("N") : req.TaskId;
                var tracker = new BatchTaskTracker { TaskId = taskId, Total = req.Items.Count, Status = "queued" };
                _activeTasks[taskId] = tracker;

                // batchSize 钳制到 [1, 200]：0/负数会让执行器的分片循环永不前进，巨值等于"一次事务吃掉全部 items"。
                int batchSize = BatchedTaskExecutor.ClampBatchSize(req.BatchSize);
                _ = Task.Run(async () =>
                {
                    tracker.Status = "running";
                    var exec = new BatchedTaskExecutor(_scheduler, _wsHub, _historyDb)
                    {
                        BatchSize = batchSize
                    };
                    exec.OnProgressChanged += (done, tot) => { tracker.Completed = done; tracker.Total = tot; };

                    var res = await exec.ExecuteAsync(taskId, req.Items, (uiApp, slice, _, token) =>
                    {
                        var doc = uiApp.ActiveUIDocument.Document;
                        var okIdx = new List<int>();
                        var errs = new List<string>();
                        using (var tr = new Transaction(doc, $"AI 批量放门窗 ({slice.Count})"))
                        {
                            tr.Start();
                            for (int i = 0; i < slice.Count; i++)
                            {
                                token.ThrowIfCancellationRequested();
                                try
                                {
                                    if (!OpeningPlacer.IsDuplicate(doc, slice[i]))
                                        OpeningPlacer.PlaceSingle(doc, slice[i], req.TypeMapping);
                                    okIdx.Add(i);
                                }
                                catch (Exception ex) { errs.Add($"[{slice[i].Mark}] {ex.Message}"); }
                            }
                            tr.Commit();
                        }
                        return (okIdx, errs);
                    }, ct).ConfigureAwait(false);

                    tracker.Status = res.Status.ToString().ToLowerInvariant();
                    tracker.Completed = res.SuccessCount + res.SkippedCount;
                    tracker.Errors = res.Errors;
                }, ct);

                await WriteJsonAsync(ctx.Response, 202, new { task_id = taskId, status = "queued", batch_size = batchSize }).ConfigureAwait(false);
                return;
            }

            if (method == "GET" && path.StartsWith("/task/"))
            {
                string taskId = path.Substring("/task/".Length);
                if (_activeTasks.TryGetValue(taskId, out var tracker))
                    await WriteJsonAsync(ctx.Response, 200, tracker).ConfigureAwait(false);
                else
                {
                    var saved = _historyDb.GetTask(taskId);
                    if (saved == null) await WriteJsonAsync(ctx.Response, 404, new { error = "任务不存在" }).ConfigureAwait(false);
                    else await WriteJsonAsync(ctx.Response, 200, saved).ConfigureAwait(false);
                }
                return;
            }

            if (method == "POST" && path == "/export")
            {
                var req = await ReadJsonAsync<ExportRequest>(ctx.Request).ConfigureAwait(false);
                var res = await _exportService.ExportAsync(req, ct).ConfigureAwait(false);
                await WriteJsonAsync(ctx.Response, 200, res).ConfigureAwait(false);
                return;
            }

            if (method == "GET" && path.StartsWith("/export/download/"))
            {
                string exportId = path.Substring("/export/download/".Length);
                // 修复：严格校验 32 位十六进制 GUID，杜绝路径穿越与通配符枚举
                if (!Guid.TryParseExact(exportId, "N", out _))
                {
                    await WriteJsonAsync(ctx.Response, 400, new { error = "非法 exportId" }).ConfigureAwait(false);
                    return;
                }
                var exportDir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "AiRevitAddin", "Exports");
                var matches = Directory.Exists(exportDir)
                    ? Directory.GetFiles(exportDir, $"*_{exportId}.*")
                    : Array.Empty<string>();
                if (matches.Length == 0)
                {
                    await WriteJsonAsync(ctx.Response, 404, new { error = "导出文件不存在" }).ConfigureAwait(false);
                    return;
                }
                var bytes = File.ReadAllBytes(matches[0]);
                ctx.Response.StatusCode = 200;
                ctx.Response.ContentType = matches[0].EndsWith(".zip") ? "application/zip"
                    : matches[0].EndsWith(".json") ? "application/json" : "text/csv";
                ctx.Response.ContentLength64 = bytes.Length;
                await ctx.Response.OutputStream.WriteAsync(bytes, 0, bytes.Length, ct).ConfigureAwait(false);
                ctx.Response.Close();
                return;
            }

            await WriteJsonAsync(ctx.Response, 404, new { error = $"未知端点: {method} {path}" }).ConfigureAwait(false);
        }

        private bool IsAuthorized(HttpListenerRequest req)
        {
            string header = req.Headers["Authorization"];
            string candidate = null;
            if (!string.IsNullOrEmpty(header) && header.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase))
                candidate = header.Substring("Bearer ".Length).Trim();
            else if (req.IsWebSocketRequest)
                candidate = req.QueryString["token"];

            return !string.IsNullOrEmpty(candidate) && ConstantTimeEquals(candidate, _token);
        }

        private static bool ConstantTimeEquals(string a, string b)
        {
            var ba = Encoding.UTF8.GetBytes(a);
            var bb = Encoding.UTF8.GetBytes(b);
            if (ba.Length != bb.Length) return false;
            int diff = 0;
            for (int i = 0; i < ba.Length; i++) diff |= ba[i] ^ bb[i];
            return diff == 0;
        }


        private static async Task<T> ReadJsonAsync<T>(HttpListenerRequest req)
        {
            using (var sr = new StreamReader(req.InputStream, Encoding.UTF8))
            {
                var body = await sr.ReadToEndAsync().ConfigureAwait(false);
                return JsonSerializer.Deserialize<T>(body, new JsonSerializerOptions { PropertyNameCaseInsensitive = true });
            }
        }

        private static async Task WriteJsonAsync(HttpListenerResponse resp, int statusCode, object payload)
        {
            var json = JsonSerializer.Serialize(payload);
            var bytes = Encoding.UTF8.GetBytes(json);
            resp.StatusCode = statusCode;
            resp.ContentType = "application/json; charset=utf-8";
            resp.ContentLength64 = bytes.Length;
            await resp.OutputStream.WriteAsync(bytes, 0, bytes.Length).ConfigureAwait(false);
            resp.Close();
        }

        public void Dispose()
        {
            _cts?.Cancel();
            try { _listener.Stop(); _listener.Close(); } catch { }
            _wsHub?.Dispose();
            _scheduler?.Dispose();
            _historyDb?.Dispose();
        }
    }
}
