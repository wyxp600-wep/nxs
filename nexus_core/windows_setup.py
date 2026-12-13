"""Build a per-user setup executable using the Windows .NET Framework compiler."""

from __future__ import annotations

from pathlib import Path

from nexus_core.windows_rebuild import build_setup

_SOURCE = r"""
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows.Forms;
using System.Diagnostics;
using System.Linq;

class Setup {
    const string Id = "Nxs-@IDENTITY@";
    static string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                      "Programs", Id);
    static string link = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Id+".lnk");

    static byte[] Digest(Stream input) {
        using (input) using (var hash = SHA256.Create()) return hash.ComputeHash(input);
    }
    static void Check(string path) {
        for (var p=path; !String.IsNullOrEmpty(p); p=Path.GetDirectoryName(p)) {
            if ((File.Exists(p) || Directory.Exists(p)) &&
                (File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("检测到重定向路径，已停止操作");
        }
    }
    static int Execute(bool remove, bool quiet) {
        Check(root);
        Check(link);
        var digest = Digest(Assembly.GetExecutingAssembly().GetManifestResourceStream("Bundle"));
        if (BitConverter.ToString(digest).Replace("-", "").ToLowerInvariant() != "@DIGEST@")
            throw new IOException("安装包校验失败。");
        if (!quiet && MessageBox.Show((remove ? "卸载程序并保留个人数据？" : "为当前账户安装应用？")
            + Environment.NewLine + root, Id, MessageBoxButtons.OKCancel) != DialogResult.OK) return 2;
        if (!remove) {
            if (File.Exists(root) || File.Exists(link) || Directory.Exists(link))
                throw new IOException("目标路径或快捷方式已被占用。");
            if (Directory.Exists(root)) {
                foreach (var item in Directory.EnumerateFileSystemEntries(root)) {
                    Check(item);
                    if (Path.GetFileName(item) != "AppData" || !Directory.Exists(item))
                        throw new IOException("检测到其他文件，未覆盖任何内容。");
                }
            }
        }
        string marker = Path.Combine(root,".nxs-installed");
        if (remove) {
            Check(marker);
            if (!File.Exists(marker) || File.ReadAllText(marker) != Id)
                throw new IOException("安装标识不匹配。");
        }
        var owned = new List<string>();
        var dirs = new HashSet<string>();
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Bundle"))
        using (var zip = new ZipArchive(stream, ZipArchiveMode.Read)) {
            foreach (var entry in zip.Entries) {
                var file = Path.GetFullPath(Path.Combine(root,entry.FullName));
                if (!file.StartsWith(root+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
                    throw new IOException("无效的安装路径");
                Check(file);
                for (var dir=Path.GetDirectoryName(file); dir!=root; dir=Path.GetDirectoryName(dir))
                    dirs.Add(dir);
                if (remove) {
                    if (File.Exists(file) && Digest(entry.Open()).SequenceEqual(Digest(File.OpenRead(file)))) {
                        using (File.Open(file,FileMode.Open,FileAccess.ReadWrite,FileShare.None)) {}
                        owned.Add(file);
                    }
                }
            }
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            dynamic shortcut = shell.CreateShortcut(link);
            string exe = Path.Combine(root,"@ENTRY@");
            if (remove) {
                foreach (string file in owned) File.Delete(file);
                if (File.Exists(link) && shortcut.TargetPath == exe) File.Delete(link);
                File.Delete(marker);
                dirs.Add(root);
                foreach (var dir in dirs.OrderByDescending(x => x.Length))
                    if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any())
                        Directory.Delete(dir);
            } else {
                try {
                    Directory.CreateDirectory(root);
                    foreach (var entry in zip.Entries) {
                        string path = Path.Combine(root,entry.FullName);
                        Directory.CreateDirectory(Path.GetDirectoryName(path));
                        using (var output = new FileStream(path,FileMode.CreateNew)) {
                            owned.Add(path);
                            using (var input = entry.Open()) input.CopyTo(output);
                        }
                    }
                    using (var writer = new StreamWriter(new FileStream(marker,FileMode.CreateNew)))
                        writer.Write(Id);
                    owned.Add(marker);
                    shortcut.TargetPath = exe;
                    shortcut.WorkingDirectory = root;
                    shortcut.Save();
                } catch {
                    foreach (var file in owned) File.Delete(file);
                    dirs.Add(root);
                    foreach (var dir in dirs.OrderByDescending(x => x.Length))
                        if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any())
                            Directory.Delete(dir);
                    throw;
                }
            }
        }
        if (!quiet) MessageBox.Show(remove ? "已卸载，个人数据和更改过的文件保留在原目录。" :
            "安装成功，已添加到开始菜单。再次运行本安装程序可卸载。", Id);
        return 0;
    }
    [STAThread] static int Main(string[] args) {
        bool quiet = args.Contains("--quiet");
        try {
            return Execute(args.Contains("--uninstall") || (!args.Contains("--install") &&
                File.Exists(Path.Combine(root,".nxs-installed"))),quiet);
        } catch(Exception e) {
            if (!quiet) MessageBox.Show(e.Message,Id);
            return 1;
        }
    }
}
"""


def compile_setup(package: Path, target: Path, *, expected_digest: str | None = None):
    return build_setup(package.resolve(), target.absolute(), _SOURCE, expected_digest=expected_digest)
