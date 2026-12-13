"""Build a guest-only acceptance recorder for Windows Sandbox, with no network."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile

from nexus_core.process_job import creation_flags


_GUEST = r"""
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Windows.Forms;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using System.Text;

class Probe : Form {
    const string Input = @"C:\NxsBuild";
    const string Output = @"C:\NxsEvidence";
    const string Identity = "@IDENTITY@";
    const string Digest = "@SHA@";
    const string Build = "@BUILD@";
    const string Html = "@HTML@";
    static readonly string Entry = "@ENTRY@";
    readonly string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                       "Programs", "Nxs-"+Identity);
    readonly string setup = Path.Combine(Input,"Setup.exe");
    readonly Button next = new Button();
    readonly Label message = new Label();
    readonly TextBox task = new TextBox();
    readonly Dictionary<string,object> facts = new Dictionary<string,object>();
    readonly Stopwatch watch = new Stopwatch();
    Process application;
    int phase=0;
    public Probe() {
        Text = "独立 Windows 验收";
        Width=550; Height=310;
        message.Dock = DockStyle.Fill;
        message.Text = "填写实际任务。安装后完成任务，返回此窗口记录结果。每次确认会保存沙盒屏幕截图。";
        task.Dock=DockStyle.Top; task.Multiline=true;task.Height=70;
        next.Dock=DockStyle.Bottom;next.Height=45;next.Text="安装并启动";
        next.Click += delegate { try { Step(); } catch(Exception e) {
            facts["failure"]=e.Message; Write(false); next.Enabled=false; message.Text="验收中止 "+e.Message;
        }};
        var fail = new Button { Dock=DockStyle.Bottom, Height=36, Text="记录失败并终止" };
        fail.Click += delegate {
            facts["failure"]="operator rejected phase "+phase; Write(false);
            next.Enabled=false; message.Text="失败已记录，可关闭沙盒。";
        };
        Controls.Add(message); Controls.Add(task); Controls.Add(next); Controls.Add(fail);
    }
    void Install(string op) {
        using(var p=Process.Start(new ProcessStartInfo(setup,op+" --quiet"){UseShellExecute=false})) {
            if(!p.WaitForExit(90000) || p.ExitCode!=0) throw new IOException("安装或卸载返回异常");
        }
    }
    void Launch(string label) {
        watch.Restart();
        bool tool=Entry=="Tool.exe";
        if(tool) Directory.CreateDirectory(Path.Combine(root,"AppData"));
        application=new Process();
        application.StartInfo = new ProcessStartInfo(Path.Combine(root,Entry),
            tool ? task.Text : ""){WorkingDirectory=tool ? Path.Combine(root,"AppData") : root,
                UseShellExecute=false, RedirectStandardOutput=tool, RedirectStandardError=tool,
                CreateNoWindow=tool};
        var text = new StringBuilder();
        DataReceivedEventHandler collect = delegate(object sender, DataReceivedEventArgs e) {
            if (e.Data!=null) lock(text) {
                if(text.Length<65536) text.AppendLine(e.Data.Substring(0,Math.Min(4096,e.Data.Length)));
            }
        };
        if(tool) {
            application.OutputDataReceived+=collect; application.ErrorDataReceived+=collect;
        }
        application.Start();
        if(tool) {
            application.BeginOutputReadLine(); application.BeginErrorReadLine();
            if(!application.WaitForExit(30000)) {StopApp();throw new IOException("工具运行超时");}
            application.WaitForExit();
            facts[label+"_exit"]=application.ExitCode;
            string output=text.ToString();
            File.WriteAllText(Path.Combine(Output,label+".txt"),output,Encoding.UTF8);
            if(application.ExitCode!=0) throw new IOException("工具退出异常，请核对输出");
            facts["output"]=output.Substring(0,Math.Min(output.Length,1200));
        } else {
            while(!application.HasExited && application.MainWindowHandle==IntPtr.Zero && watch.ElapsedMilliseconds<30000) {
                System.Threading.Thread.Sleep(80); application.Refresh();
            }
            if(application.HasExited || application.MainWindowHandle==IntPtr.Zero) throw new IOException("未发现运行窗口");
        }
        facts[label]=watch.ElapsedMilliseconds;
    }
    void CaptureFrame(string name) {
        var rect=Screen.PrimaryScreen.Bounds;
        using(var img=new Bitmap(rect.Width,rect.Height)) {
            Hide();
            try {
                System.Threading.Thread.Sleep(300);
                using(var g=Graphics.FromImage(img)) g.CopyFromScreen(rect.Location, Point.Empty,rect.Size);
                string file=Path.Combine(Output,name+".png");
                img.Save(file,ImageFormat.Png);
                using(var hash=SHA256.Create()) using(var stream=File.OpenRead(file))
                    facts[name]=BitConverter.ToString(hash.ComputeHash(stream)).Replace("-","").ToLowerInvariant();
            } finally { Show(); }
        }
    }
    void StopApp() {
        if(!application.HasExited) {
            using(var p=Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"taskkill.exe"),
                    "/pid "+application.Id+" /t /f"){UseShellExecute=false,CreateNoWindow=true})) {
                if(!p.WaitForExit(10000) || p.ExitCode!=0) throw new IOException("关闭应用进程树失败");
            }
            if(!application.WaitForExit(5000)) throw new IOException("应用仍在运行");
        } else if (Entry!="Tool.exe") throw new IOException("应用已提前退出");
        else if(phase==1) facts["interrupted"]=false;
    }
    void Write(bool ok) {
        var data=new { schema=1, environment="windows-sandbox", success=ok, build=Build,
            package_sha256=Digest, release_sha256=Html, utc=DateTime.UtcNow.ToString("o"),
            task=task.Text, facts=facts, entry=Entry };
        File.WriteAllText(Path.Combine(Output,"windows.json"),new JavaScriptSerializer().Serialize(data),Encoding.UTF8);
    }
    void Step() {
        if(phase==0) {
            if(String.IsNullOrWhiteSpace(task.Text)) {message.Text="请填写任务。控制台工具填写实际启动参数。";return;}
            task.ReadOnly=true;
            if(Directory.Exists(root)) throw new IOException("验收目录已有安装");
            Install("--install");
            facts["display"]=Screen.PrimaryScreen.Bounds.Size.ToString();
            using(var graphics=CreateGraphics()) facts["dpi"]=graphics.DpiX;
            Launch("cold_ms"); phase=1;
            message.Text="完成实际任务并保存数据。确认后关闭进程树，重启并核对恢复。";
            next.Text="任务已完成，记录画面并重启";
            if(Entry=="Tool.exe") {
                message.Text="确认输出。下一步中断另一次执行后重跑，极短任务可能在中断前结束。\r\n"+facts["output"];
                next.Text="核对输出并重跑";
            }
        } else if(phase==1) {
            CaptureFrame("before");
            if(Entry=="Tool.exe") {
                application=Process.Start(new ProcessStartInfo(Path.Combine(root,Entry),task.Text){
                    WorkingDirectory=Path.Combine(root,"AppData"),UseShellExecute=false});
                System.Threading.Thread.Sleep(100);
            }
            facts["interrupted"]=!application.HasExited;
            StopApp(); Launch("restart_ms"); phase=2;
            message.Text="检查重新启动后的数据、状态和错误提示。未恢复请记录失败。";
            next.Text="恢复正确，记录画面并卸载";
            if(Entry=="Tool.exe") message.Text="核对重跑输出和数据。\r\n"+facts["output"];
        } else {
            CaptureFrame("after"); StopApp(); Install("--uninstall");
            if(File.Exists(Path.Combine(root,Entry)) || File.Exists(Path.Combine(root,".nxs-installed")) ||
               File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs),"Nxs-"+Identity+".lnk")))
                throw new IOException("检测到程序或快捷方式残留");
            var left=new List<string>();
            if(Directory.Exists(root)) foreach(var file in Directory.GetFileSystemEntries(root)) {
                if(Path.GetFileName(file)!="AppData") throw new IOException("卸载后仍有非用户数据残留");
                left.Add(Path.GetFileName(file));
            }
            facts["retained"]=left; facts["removed"]=true;
            bool verified=(bool)facts["interrupted"];
            if(!verified) facts["failure"]="任务在中断前结束，未验证强杀恢复";
            Write(verified);next.Enabled=false;
            message.Text=verified ? "记录已保存到 NxsEvidence。可以关闭沙盒。" : "已保存输出，中断恢复未验证。";
        }
    }
    [STAThread] static void Main() {
        Application.EnableVisualStyles();Application.Run(new Probe());
    }
}
"""


def compile_probe(directory, identity, digest, build, release, entry):
    import re

    if (
        not re.fullmatch("[0-9a-f]{20}", identity)
        or not re.fullmatch("[0-9a-f]{64}", digest)
        or not re.fullmatch("[0-9a-f]{64}", release)
        or not re.fullmatch("[a-zA-Z0-9_-]{1,96}", build)
        or entry not in ("Tool.exe", "App.exe")
    ):
        raise ValueError("验收程序无法绑定此构建")
    text = (
        _GUEST.replace("@IDENTITY@", identity)
        .replace("@SHA@", digest)
        .replace("@BUILD@", build)
        .replace("@HTML@", release)
        .replace("@ENTRY@", entry)
    )
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "Probe.cs"
        source.write_text(text, encoding="utf-8-sig")
        cmd = [
            str(compiler),
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/reference:System.Windows.Forms.dll",
            "/reference:System.Drawing.dll",
            "/reference:System.IO.Compression.dll",
            "/reference:System.Web.Extensions.dll",
            f"/out:{directory / 'Probe.exe'}",
            str(source),
        ]
        result = subprocess.run(
            cmd, capture_output=True, timeout=60, creationflags=creation_flags(new_group=False)
        )
        if result.returncode:
            raise ValueError("沙盒记录程序编译失败 " + result.stdout.decode("utf-8", "replace")[-500:])
