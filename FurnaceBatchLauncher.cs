using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class FurnaceBatchLauncher
{
    [STAThread]
    private static void Main()
    {
        string app = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(app, "furnace_batch.py");
        string root = Environment.GetEnvironmentVariable("ASSETFURNACE_HOME");
        if (String.IsNullOrWhiteSpace(root))
            root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "image-to-3dlab");
        string pythonw = Path.Combine(root, ".venv", "Scripts", "pythonw.exe");
        string python = Path.Combine(root, ".venv", "Scripts", "python.exe");
        string interpreter = File.Exists(pythonw) ? pythonw : (File.Exists(python) ? python : null);

        if (!File.Exists(script))
        {
            MessageBox.Show("Furnace Batch could not find its program files. Reinstall Furnace Batch and try again.",
                "Furnace Batch", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        if (interpreter == null)
        {
            MessageBox.Show("Furnace Batch needs the AssetFurnace installation to make 3D models.\n\n" +
                "Expected it here:\n" + root + "\n\nInstall AssetFurnace there, or set ASSETFURNACE_HOME to its folder.",
                "AssetFurnace not found", MessageBoxButtons.OK, MessageBoxIcon.Information);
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
            MessageBox.Show("Furnace Batch could not start.\n\n" + ex.Message,
                "Furnace Batch", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}