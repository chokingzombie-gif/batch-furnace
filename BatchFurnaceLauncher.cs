using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class BatchFurnaceLauncher
{
    private const string InstallLine = "irm https://assetfurnace.com/install.ps1 | iex";

    [STAThread]
    private static void Main()
    {
        string app = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(app, "batch_furnace.py");
        string root = Environment.GetEnvironmentVariable("ASSETFURNACE_HOME");
        if (String.IsNullOrWhiteSpace(root))
            root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "image-to-3dlab");
        string pythonw = Path.Combine(root, ".venv", "Scripts", "pythonw.exe");
        string python = Path.Combine(root, ".venv", "Scripts", "python.exe");
        string interpreter = File.Exists(pythonw) ? pythonw : (File.Exists(python) ? python : null);

        if (!File.Exists(script))
        {
            MessageBox.Show("Batch Furnace could not find its program files. Reinstall Batch Furnace and try again.",
                "Batch Furnace", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        if (interpreter == null)
        {
            // A new user: offer AssetFurnace's free, official installer (in a window they can watch).
            var answer = MessageBox.Show("Batch Furnace needs AssetFurnace, the free app that makes the 3D models " +
                "on your own PC (Windows with an NVIDIA graphics card).\n\nIt wasn't found here:\n" + root +
                "\n\nInstall it now? A PowerShell window opens and runs AssetFurnace's official installer:\n" +
                InstallLine + "\n\nWhen it has finished, open Batch Furnace again and press " +
                "\"Set up the free model\" for the last step.\n\n" +
                "(Installed it somewhere else? Press No and set ASSETFURNACE_HOME to its folder.)",
                "AssetFurnace not found", MessageBoxButtons.YesNo, MessageBoxIcon.Information);
            if (answer == DialogResult.Yes)
            {
                var install = new ProcessStartInfo("powershell.exe",
                    "-NoExit -NoProfile -ExecutionPolicy Bypass -Command \"" + InstallLine + "\"");
                install.UseShellExecute = true;
                try { Process.Start(install); }
                catch (Exception ex)
                {
                    MessageBox.Show("Couldn't open PowerShell.\n\n" + ex.Message, "Batch Furnace",
                        MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
            }
            return;
        }

        var start = new ProcessStartInfo();
        start.FileName = interpreter;
        start.Arguments = "\"" + script + "\"";
        start.WorkingDirectory = app;
        start.UseShellExecute = false;
        try { Process.Start(start); }
        catch (Exception ex)
        {
            MessageBox.Show("Batch Furnace could not start.\n\n" + ex.Message,
                "Batch Furnace", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}