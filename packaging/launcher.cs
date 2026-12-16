using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string runtime = Path.Combine(baseDir, "runtime");
        string python = Path.Combine(runtime, "python.exe");
        string script = Path.Combine(baseDir, "MySoftware", "combined_monitor.py");
        if (!File.Exists(python) || !File.Exists(script))
        {
            MessageBox.Show(
                "程序文件不完整：找不到 runtime\\python.exe 或 MySoftware\\combined_monitor.py。\r\n" +
                "请重新运行安装包。",
                "RGB 激光光谱仪",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
            return;
        }

        var start = new ProcessStartInfo
        {
            FileName = python,
            Arguments = "\"" + script + "\" --source image2spectrum --app-root \"" + runtime + "\"",
            WorkingDirectory = Path.Combine(baseDir, "MySoftware"),
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        start.EnvironmentVariables["PYTHONHOME"] = runtime;
        start.EnvironmentVariables["PYTHONPATH"] = Path.Combine(runtime, "site-packages");
        try
        {
            Process.Start(start);
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "启动失败：" + ex.Message,
                "RGB 激光光谱仪",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
        }
    }
}
