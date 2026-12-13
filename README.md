# nxs

[English](README.en.md) · [使用手册](docs/usage.md) · [工作台](gui/README.md) · [调度核心](nexus_core/README.md)

nxs 是 Windows 上的多模型开发调度器。你提出需求，军师梳理目标，指挥拆分任务，执行者修改代码。你可以在终端或桌面工作台查看分工、日志和文件差异，在需要判断的地方接手。

## 先试一次

在 Windows x64 上安装 Python 3.10 和 Git，在源码根目录打开 PowerShell。下面的命令创建独立环境，启动使用示例数据的工作台，无需登录模型服务。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r scripts/windows-runtime-requirements.txt
.\.venv\Scripts\python.exe nxs_entry.py --gui --demo
```

只想看终端参数，可以直接运行 `python nxs_entry.py --help`。

## 在自己的项目里运行

1. 根据角色配置安装并登录所需的模型 CLI，如 Codex、Claude Code、agy 或 Gemini CLI。模型调用可能产生费用。
2. 在 nxs 源码目录执行下列命令，选择一个已备份、可测试的项目。

```powershell
$nxs = (Resolve-Path .\nxs_entry.py).Path
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
Set-Location C:\work\demo  # 换成目标项目目录
& $python $nxs --doctor
& $python $nxs --gui
```

工作目录决定 nxs 操作哪个项目。真实任务可能把上下文发送给模型服务、运行命令并修改文件。请先阅读[安全说明](SECURITY.md)。

| 你想做什么 | 命令参数 |
| --- | --- |
| 按依赖拆分任务并执行 | `--dag "为导出功能补齐测试"` |
| 旁观当前运行 | `--attach` |
| 继续中断的任务 | `--resume` |

## 开发与授权

[本地测试与贡献](CONTRIBUTING.md) · [第三方许可](THIRD_PARTY_NOTICES.md)

## 许可证

nxs 项目源码采用 [GNU 通用公共许可证第 3 版](LICENSE)（仅第 3 版，`GPL-3.0-only`）。字体和其他第三方组件保留各自的许可。
