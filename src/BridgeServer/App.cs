using AiRevitAddin.Api;
using Autodesk.Revit.UI;
using System;
using System.IO;
using System.Security.Cryptography;

namespace AiRevitAddin
{
    /// <summary>
    /// Revit 启动入口：自动拉起本地环回 BridgeServer，并在关闭时清理资源。
    /// </summary>
    public class App : IExternalApplication
    {
        public static BridgeServer ServerInstance { get; private set; }

        /// <summary>启动失败时的诊断文本（同时写入 startup_error.log）；null 表示已正常启动。</summary>
        public static string StartupError { get; private set; }

        // ExternalEvent 必须保活：被 GC 后 Raise() 不会触发 Execute。
        private static ExternalEvent _startEvent;
        private static int _startRequested;

        public Result OnStartup(UIControlledApplication application)
        {
            string token = LoadOrCreateToken();
            // UIApplication 的获取不依赖 Idling 的 sender：UIControlledApplication.Idling 的
            // sender 类型在 Revit API 文档里没有承诺（社区惯例是 UIApplication，但未写入契约）。
            // IExternalEventHandler.Execute(UIApplication app) 的入参则是文档保证的，
            // 所以 Idling 只负责 Raise 一次，真正的启动在 ExternalEvent 回调里做。
            // 待真机验证：本环境无 RevitAPI.dll / 无 Windows，未编译、未实机加载。
            _startEvent = ExternalEvent.Create(new BridgeStarter(token));
            application.Idling += OnIdling;
            return Result.Succeeded;
        }

        private static void OnIdling(object sender, IdlingEventArgs args)
        {
            if (ServerInstance != null || _startRequested != 0) return;
            _startRequested = 1;
            _startEvent.Raise();
        }

        public Result OnShutdown(UIControlledApplication application)
        {
            ServerInstance?.Dispose();
            ServerInstance = null;
            _startEvent = null;
            return Result.Succeeded;
        }

        private sealed class BridgeStarter : IExternalEventHandler
        {
            private readonly string _token;
            public BridgeStarter(string token) => _token = token;

            public void Execute(UIApplication app)
            {
                if (ServerInstance != null) return;
                try
                {
                    ServerInstance = new BridgeServer(app, _token, httpPort: 9876);
                    ServerInstance.Start();
                    StartupError = null;
                }
                catch (Exception ex)
                {
                    // ExternalEvent 回调里抛异常只会变成一条 Revit 报错弹窗，定位不到现场：
                    // 把诊断（含 URL ACL / 端口占用的处理办法）落到 token 旁边的日志里。
                    StartupError = ex.Message;
                    ServerInstance = null;
                    try
                    {
                        File.AppendAllText(
                            Path.Combine(TokenDir(), "startup_error.log"),
                            DateTime.Now.ToString("s") + " " + ex + Environment.NewLine);
                    }
                    catch { }
                }
            }

            public string GetName() => "AI Revit BridgeServer Starter";
        }

        private static string TokenDir() =>
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                         "AiRevitAddin");

        private static string LoadOrCreateToken()
        {
            var envToken = Environment.GetEnvironmentVariable("REVIT_TOKEN");
            if (!string.IsNullOrWhiteSpace(envToken))
                return envToken.Trim();

            var dir = TokenDir();
            Directory.CreateDirectory(dir);
            var tokenPath = Path.Combine(dir, "token.txt");
            if (File.Exists(tokenPath))
            {
                var saved = File.ReadAllText(tokenPath).Trim();
                if (!string.IsNullOrEmpty(saved)) return saved;
            }

            var bytes = new byte[32];
            using (var rng = RandomNumberGenerator.Create())
            {
                rng.GetBytes(bytes);
            }
            var generated = BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
            File.WriteAllText(tokenPath, generated);
            return generated;
        }
    }
}
