using AiRevitAddin.Data;
using AiRevitAddin.Models;
using AiRevitAddin.Services;
using Autodesk.Revit.DB;
using Autodesk.Revit.UI;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace AiRevitAddin.Core
{
    /// <summary>
    /// 线程安全的分片任务执行器：
    /// 1) 绝不在 ExternalEvent 内开 Task.Run 碰 Document，每片通过 RevitTaskScheduler 在 UI 线程同步执行；
    /// 2) 每项级 checkpoint + SHA256 内容指纹，防止换列表后跳过错误项；
    /// 3) 读写共用同一实例锁，避免半写读取。
    /// </summary>
    public class BatchedTaskExecutor
    {
        private readonly RevitTaskScheduler _scheduler;
        private readonly WebSocketHub _wsHub;
        private readonly TaskHistoryDb _historyDb;
        private readonly string _checkpointDir;
        private readonly object _checkpointLock = new object();

        public int BatchSize { get; set; } = DefaultBatchSize;
        public event Action<int, int> OnProgressChanged;

        public const int MinBatchSize = 1;
        public const int MaxBatchSize = 200;
        public const int DefaultBatchSize = 20;

        /// <summary>API 层入参钳制：null 用默认值，越界一律夹到 [1, 200]。</summary>
        public static int ClampBatchSize(int? requested)
        {
            int v = requested ?? DefaultBatchSize;
            if (v < MinBatchSize) return MinBatchSize;
            if (v > MaxBatchSize) return MaxBatchSize;
            return v;
        }

        /// <summary>执行器自保：BatchSize &lt;= 0 会让 offset += BatchSize 永不前进（死循环），必须拒绝。</summary>
        public static void EnsureBatchSize(int batchSize)
        {
            if (batchSize < MinBatchSize)
                throw new ArgumentOutOfRangeException(nameof(batchSize), batchSize,
                    "BatchSize 必须 >= " + MinBatchSize + "：否则分片循环永不前进");
        }

        public BatchedTaskExecutor(
            RevitTaskScheduler scheduler,
            WebSocketHub wsHub = null,
            TaskHistoryDb historyDb = null,
            string checkpointDir = null)
        {
            _scheduler = scheduler ?? throw new ArgumentNullException(nameof(scheduler));
            _wsHub = wsHub;
            _historyDb = historyDb;
            _checkpointDir = checkpointDir ?? Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "AiRevitAddin",
                "Checkpoints");
            Directory.CreateDirectory(_checkpointDir);
        }

        public async Task<BatchResult> ExecuteAsync<TItem>(
            string taskId,
            List<TItem> items,
            Func<UIApplication, List<TItem>, int, CancellationToken, (List<int> okIndices, List<string> errors)> sliceActionOnUiThread,
            CancellationToken ct = default)
        {
            EnsureBatchSize(BatchSize);

            var startTime = DateTime.UtcNow;
            var result = new BatchResult
            {
                TaskId = taskId,
                TotalItems = items.Count
            };

            string contentHash = ComputeContentHash(items);
            HashSet<int> completedIndices = LoadCheckpoint(taskId, contentHash);
            result.SkippedCount = completedIndices.Count;

            int batchesProcessed = 0;
            bool timedOut = false;

            for (int offset = 0; offset < items.Count; offset += BatchSize)
            {
                ct.ThrowIfCancellationRequested();

                var slice = new List<TItem>();
                var sliceGlobalIndices = new List<int>();
                int end = Math.Min(offset + BatchSize, items.Count);
                for (int idx = offset; idx < end; idx++)
                {
                    if (!completedIndices.Contains(idx))
                    {
                        slice.Add(items[idx]);
                        sliceGlobalIndices.Add(idx);
                    }
                }

                if (slice.Count == 0) continue;

                try
                {
                    int currentOffset = offset;
                    var (okLocalIndices, errors) = await _scheduler.RunAsync(
                        uiApp => sliceActionOnUiThread(uiApp, slice, currentOffset, ct),
                        TaskPriority.Low,
                        timeoutMs: 120000,
                        ct: ct).ConfigureAwait(false);

                    batchesProcessed++;
                    var okGlobals = okLocalIndices.Select(li => sliceGlobalIndices[li]).ToList();
                    result.SuccessIndices.AddRange(okGlobals);
                    result.SuccessCount += okGlobals.Count;
                    result.Errors.AddRange(errors);

                    SaveCheckpointItems(taskId, contentHash, okGlobals);
                }
                catch (TimeoutException ex)
                {
                    timedOut = true;
                    result.Errors.Add($"分片 {offset} 超时已回滚: {ex.Message}");
                    break;
                }
                catch (OperationCanceledException)
                {
                    result.Status = BatchStatus.Cancelled;
                    result.Errors.Add($"分片 {offset} 被取消并回滚");
                    break;
                }

                int done = result.SkippedCount + result.SuccessCount;
                OnProgressChanged?.Invoke(done, items.Count);
                if (_wsHub != null)
                {
                    await _wsHub.BroadcastAsync($"task:{taskId}", new
                    {
                        type = "progress",
                        task_id = taskId,
                        completed = done,
                        total = items.Count,
                        percentage = items.Count > 0 ? 100.0 * done / items.Count : 100.0
                    }).ConfigureAwait(false);
                }
            }

            result.BatchesProcessed = batchesProcessed;
            if (timedOut)
            {
                result.Status = result.SuccessCount > 0 ? BatchStatus.PartialCommitted : BatchStatus.RolledBack;
            }
            else if (result.Status != BatchStatus.Cancelled)
            {
                result.Status = result.Errors.Count == 0
                    ? BatchStatus.Completed
                    : (result.SuccessCount > 0 ? BatchStatus.Partial : BatchStatus.Failed);
            }

            _historyDb?.SaveTask(new TaskRecord
            {
                Id = taskId,
                Type = "batch",
                Status = result.Status.ToString().ToLowerInvariant(),
                TotalItems = result.TotalItems,
                SuccessCount = result.SuccessCount,
                Errors = result.Errors,
                CreatedAt = startTime,
                CompletedAt = DateTime.UtcNow,
                DurationMs = (int)(DateTime.UtcNow - startTime).TotalMilliseconds,
                Metadata = new Dictionary<string, object> { ["batch_size"] = BatchSize }
            });

            return result;
        }

        private static string ComputeContentHash<TItem>(List<TItem> items)
        {
            var json = JsonSerializer.Serialize(items);
            using (var sha = SHA256.Create())
            {
                var hash = sha.ComputeHash(Encoding.UTF8.GetBytes(json));
                return BitConverter.ToString(hash).Replace("-", "").Substring(0, 16);
            }
        }

        private string GetCheckpointPath(string taskId)
        {
            var safe = Path.GetFileName(taskId);
            return Path.Combine(_checkpointDir, $"{safe}.chk");
        }

        private HashSet<int> LoadCheckpoint(string taskId, string expectedHash)
        {
            var path = GetCheckpointPath(taskId);
            lock (_checkpointLock)
            {
                if (!File.Exists(path)) return new HashSet<int>();
                var lines = File.ReadAllLines(path);
                if (lines.Length == 0 || lines[0].Trim() != expectedHash)
                    throw new InvalidOperationException($"任务 {taskId} 的 items 内容已变化，拒绝复用旧 checkpoint");

                var set = new HashSet<int>();
                for (int i = 1; i < lines.Length; i++)
                {
                    if (int.TryParse(lines[i].Trim(), out int idx)) set.Add(idx);
                }
                return set;
            }
        }

        private void SaveCheckpointItems(string taskId, string contentHash, List<int> okIndices)
        {
            if (okIndices == null || okIndices.Count == 0) return;
            var path = GetCheckpointPath(taskId);
            lock (_checkpointLock)
            {
                if (!File.Exists(path))
                    File.WriteAllText(path, contentHash + Environment.NewLine);
                File.AppendAllLines(path, okIndices.Select(i => i.ToString()));
            }
        }
    }
}
