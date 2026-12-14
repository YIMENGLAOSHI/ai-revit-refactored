using AiRevitAddin.Core;
using System;
using Xunit;

namespace AiRevitAddin.Tests.Unit
{
    /// <summary>
    /// batchSize 护栏：API 层钳制到 [1, 200]，执行器再拒掉 &lt;= 0。
    /// 背景：BatchSize=0 时 `for (offset = 0; offset < items.Count; offset += BatchSize)`
    /// 永不前进 —— 一次 400 之后任务会一直挂在 running。
    /// 这些用例不碰 Revit API 对象（不 new RevitTaskScheduler / ExternalEvent），
    /// 因此在只有 Revit API 桩的无头 runner 上也能跑。
    /// </summary>
    public class TestBatchSizeGuard
    {
        [Theory]
        [InlineData(null, 20)]
        [InlineData(0, 1)]
        [InlineData(-1, 1)]
        [InlineData(int.MinValue, 1)]
        [InlineData(1, 1)]
        [InlineData(20, 20)]
        [InlineData(200, 200)]
        [InlineData(201, 200)]
        [InlineData(int.MaxValue, 200)]
        public void ClampBatchSize_KeepsRequestWithinOneToTwoHundred(int? requested, int expected)
        {
            Assert.Equal(expected, BatchedTaskExecutor.ClampBatchSize(requested));
        }

        [Fact]
        public void ClampBatchSize_NeverReturnsNonPositive()
        {
            for (int i = -1000; i <= 1000; i++)
                Assert.InRange(BatchedTaskExecutor.ClampBatchSize(i), 1, 200);
        }

        [Theory]
        [InlineData(0)]
        [InlineData(-1)]
        [InlineData(int.MinValue)]
        public void EnsureBatchSize_RejectsNonPositive(int bad)
        {
            var ex = Assert.Throws<ArgumentOutOfRangeException>(() => BatchedTaskExecutor.EnsureBatchSize(bad));
            Assert.Equal("batchSize", ex.ParamName);
        }

        [Theory]
        [InlineData(1)]
        [InlineData(20)]
        [InlineData(200)]
        public void EnsureBatchSize_AcceptsClampedValues(int ok)
        {
            BatchedTaskExecutor.EnsureBatchSize(ok);
        }

        [Fact]
        public void ClampedValue_AlwaysPassesExecutorGuard()
        {
            foreach (int? requested in new int?[] { null, 0, -5, 1, 50, 200, 5000 })
                BatchedTaskExecutor.EnsureBatchSize(BatchedTaskExecutor.ClampBatchSize(requested));
        }
    }
}
