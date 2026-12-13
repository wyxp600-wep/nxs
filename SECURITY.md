# 安全与隐私

- 只在可信项目里运行真实任务。审查角色提示、任务书、执行命令和授权范围。模型 CLI 的权限、网络访问和计费取决于实际配置。
- 将凭据放在各 CLI 的受支持登录机制中。不要把密钥写进需求、角色、截图或测试样例。
- 本地运行目录 `.nexus/`、数据库、日志、差异、检查点和输出包都可能包含项目内容。分享前检查并脱敏。检查点无法撤销外部服务操作。
- 仅安装来源可信的便携包和更新包。校验文件哈希时请通过独立可信渠道确认预期值。

## 报告安全问题

请勿在公开 Issue 或 PR 中发布漏洞细节、真实日志或凭据。仓库启用私密漏洞报告后，请通过 Security 页私下提交受影响版本、影响范围和使用虚构数据的最小复现。没有私密入口时，先公开询问联系渠道，省略漏洞细节。

Please keep vulnerability details private. Use private reporting when available, or request a contact channel without disclosing the issue.
