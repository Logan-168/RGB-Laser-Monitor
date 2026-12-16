using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;

internal static class Installer
{
    [STAThread]
    private static void Main(string[] args)
    {
        Log("==== installer start ====");
        bool noLaunch = false;
        string target = null;
        foreach (string arg in args)
        {
            if (string.Equals(arg, "--no-launch", StringComparison.OrdinalIgnoreCase))
                noLaunch = true;
            else if (!arg.StartsWith("-"))
                target = arg;
        }

        bool explicitTarget = !string.IsNullOrWhiteSpace(target);
        string stamp = DateTime.Now.ToString("yyyyMMdd_HHmmss");
        var bases = new List<string>();
        if (explicitTarget)
        {
            bases.Add(target);
        }
        else
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string user = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            bases.Add(Path.Combine(local, "Programs", "RGB_Laser_Monitor"));
            bases.Add(Path.Combine(local, "RGB_Laser_Monitor"));
            bases.Add(Path.Combine(user, "RGB_Laser_Monitor"));
            bases.Add(Path.Combine(desktop, "RGB_Laser_Monitor"));
            bases.Add(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "RGB_Laser_Monitor"));
        }

        try
        {
            Exception lastError = null;
            string installedTarget = null;
            foreach (string baseTarget in bases)
            {
                string attempt = baseTarget;
                Log("try base: " + baseTarget);
                // 不直接覆盖旧目录：旧版可能还在运行或文件被锁。
                // 先尝试把旧目录改名备份；改名失败就装到带时间戳的新目录。
                if (Directory.Exists(baseTarget))
                {
                    string backup = baseTarget + "_old_" + stamp;
                    try { Directory.Move(baseTarget, backup); }
                    catch { attempt = baseTarget + "_" + stamp; }
                }
                if (Directory.Exists(attempt))
                    attempt = attempt + "_" + Guid.NewGuid().ToString("N").Substring(0, 6);

                foreach (string candidate in new[] { attempt, baseTarget + "_new_" + stamp })
                {
                    try
                    {
                        Log("  extract -> " + candidate);
                        Directory.CreateDirectory(candidate);
                        ExtractPayloadTo(candidate);
                        installedTarget = candidate;
                        Log("  success: " + candidate);
                        break;
                    }
                    catch (Exception ex)
                    {
                        Log("  failed: " + candidate + " :: " + ex);
                        lastError = ex;
                    }
                }
                if (installedTarget != null)
                    break;
            }
            if (installedTarget == null)
                throw lastError ?? new IOException("所有候选目录都无法写入。");
            target = installedTarget;
            Log("installed target: " + target);

            string launcher = Path.Combine(target, "RGB_Laser_Monitor.exe");
            if (!File.Exists(launcher))
                throw new FileNotFoundException("安装后找不到 RGB_Laser_Monitor.exe", launcher);

            CreateShortcut(launcher, target);
            Log("shortcut/launch: " + launcher);
            if (!noLaunch)
                Process.Start(new ProcessStartInfo(launcher) { WorkingDirectory = target, UseShellExecute = true });
        }
        catch (Exception ex)
        {
            Log("FATAL: " + ex);
            MessageBox.Show(
                "安装失败：\r\n" + ex.Message,
                "RGB Laser Monitor",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
        }
    }

    private static void Log(string message)
    {
        try
        {
            string dir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            string path = Path.Combine(dir, "install_debug.log");
            File.AppendAllText(
                path,
                DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + message + "\r\n"
            );
        }
        catch
        {
        }
    }

    private static void ExtractPayloadTo(string target)
    {
        string root = Path.GetFullPath(target);
        using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
        {
            if (resource == null)
                throw new InvalidOperationException("安装包缺少 payload.zip 资源。");
            using (var archive = new ZipArchive(resource, ZipArchiveMode.Read))
            {
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                    string destination = Path.GetFullPath(Path.Combine(root, relative));
                    if (!destination.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                        throw new IOException("安装包包含非法路径：" + entry.FullName);
                    if (string.IsNullOrEmpty(entry.Name))
                    {
                        Directory.CreateDirectory(destination);
                        continue;
                    }
                    string parent = Path.GetDirectoryName(destination);
                    if (!string.IsNullOrEmpty(parent))
                        Directory.CreateDirectory(parent);
                    entry.ExtractToFile(destination, true);
                }
            }
        }
    }

    private static void CreateShortcut(string launcher, string target)
    {
        try
        {
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string link = Path.Combine(desktop, "RGB激光光谱仪.lnk");
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            dynamic shell = Activator.CreateInstance(shellType);
            dynamic shortcut = shell.CreateShortcut(link);
            shortcut.TargetPath = launcher;
            shortcut.WorkingDirectory = target;
            shortcut.IconLocation = launcher + ",0";
            shortcut.Save();
        }
        catch
        {
            // 没有桌面权限时也允许安装，用户可直接运行安装目录里的 exe
        }
    }
}
