# 本地开发

Windows x64、Python 3.10、Git。以下命令从源码根目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest -q tests
```

Docker 相关用例需要可用的 Docker 服务。用 `-rs` 检查跳过原因。不要给自动化测试配置真实模型凭据。

- 调度逻辑见 `nexus_core/`，桌面入口见 `gui/app.py`，角色模板见 `roles/`。
- 修复问题时先增加复现用例。说明行为变化、验证命令及跳过项。界面修改请提供使用演示数据的截图。
- 提交前检查暂存差异，排除个人路径、会话数据和生成物。安全问题请按[安全说明](SECURITY.md)处理。
