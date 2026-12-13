using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

internal static class Launcher
{
    private static string Quote(string value)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in value)
        {
            if (character == '\\')
            {
                slashes++;
                continue;
            }
            result.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            result.Append(character);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        var arguments = new StringBuilder(Quote(Path.Combine(root, "nxs_portable.py"))).Append(" --gui");
        foreach (string value in args)
            arguments.Append(' ').Append(Quote(value));

        try
        {
            using (Process process = Process.Start(new ProcessStartInfo {
                FileName = Path.Combine(root, "runtime", "pythonw.exe"),
                WorkingDirectory = root,
                Arguments = arguments.ToString(),
                UseShellExecute = false,
                CreateNoWindow = true
            })) { }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "nxs", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
