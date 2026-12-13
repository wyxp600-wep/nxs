"""Codex app-server transport for the interactive executor."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class ApprovalRequest:
    request_id: int | str
    description: str
    trust_key: tuple[str, str] | None = None


class CodexSession:
    def __init__(self, cwd: Path, prompt: str, effort: str = ""):
        self.cwd = cwd
        self.prompt = prompt
        self.effort = {"max": "high", "xhigh": "high"}.get(effort, effort)
        self.thread_id = ""
        self.turn_id = ""
        self.exit_code: int | None = None
        self.answer = ""
        self.tokens: int | None = None
        self.context_percent: int | None = None
        self.approvals: list[ApprovalRequest] = []
        self.activity: list[str] = []
        self.output = None
        self.before_approval: Callable[[], object] | None = None
        self._items: dict[str, dict] = {}
        self._next_id = 4
        self._answer_delta = ""

    @property
    def partial(self) -> str:
        return self._answer_delta

    def _send(self, message: dict) -> None:
        self.output.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.output.flush()

    def bind(self, output) -> None:
        self.output = output
        self._send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "nxs", "title": "nxs", "version": "1.8.8"},
        }})

    def _resolve(self, request_id, decision: str) -> None:
        self._send({"id": request_id, "result": {"decision": decision}})

    def approve(self, request: ApprovalRequest, approved: bool) -> None:
        self._resolve(request.request_id, "accept" if approved else "decline")

    def steer(self, text: str) -> bool:
        if not (self.thread_id and self.turn_id and self.exit_code is None and text.strip()):
            return False
        self._send({"id": self._next_id, "method": "turn/steer", "params": {
            "threadId": self.thread_id, "expectedTurnId": self.turn_id,
            "input": [{"type": "text", "text": text, "text_elements": []}],
        }})
        self._next_id += 1
        return True

    def compact(self) -> bool:
        if not self.thread_id or self.exit_code is not None:
            return False
        self._send({"id": self._next_id, "method": "thread/compact/start",
                    "params": {"threadId": self.thread_id}})
        self._next_id += 1
        return True

    def _handle_reply(self, message: dict) -> list[str]:
        request_id = message["id"]
        if "error" in message:
            error = message["error"]
            detail = error.get("message", "") if isinstance(error, dict) else str(error)
            if request_id in (1, 2, 3):
                self.exit_code = 1
            return [f"Codex 请求失败 · {detail[:1200]}\n"]
        result = message.get("result") or {}
        if request_id == 1:
            self._send({"method": "initialized"})
            self._send({"id": 2, "method": "thread/start", "params": {
                "cwd": str(self.cwd), "approvalPolicy": "untrusted", "approvalsReviewer": "user",
                "sandbox": "workspace-write", "ephemeral": True,
                "developerInstructions": (
                    "Follow only the current assigned task and file scope. "
                    "Prioritize live user steering messages immediately without breaking safety guardrails. "
                    "Never run git commit/push/reset/stash/checkout/clean, never fabricate passing verification, "
                    "and ask before deleting project files, installing dependencies or writing outside the workspace."
                ),
            }})
        elif request_id == 2:
            self.thread_id = result["thread"]["id"]
            params = {
                "threadId": self.thread_id,
                "input": [{"type": "text", "text": self.prompt, "text_elements": []}],
                "sandboxPolicy": {"type": "workspaceWrite", "networkAccess": False,
                                  "excludeTmpdirEnvVar": True, "excludeSlashTmp": True},
            }
            if self.effort:
                params["effort"] = self.effort
            self._send({"id": 3, "method": "turn/start", "params": params})
        elif request_id == 3:
            self.turn_id = result["turn"]["id"]
        return []

    def _request(self, message: dict, params: dict) -> None:
        method = message["method"]
        request_id = message["id"]
        if params.get("threadId") != self.thread_id or (
                self.turn_id and params.get("turnId") != self.turn_id):
            self._send({"id": request_id, "error": {"code": -32600, "message": "Unexpected turn"}})
        elif method == "item/commandExecution/requestApproval":
            command = params.get("command")
            directory = params.get("cwd")
            kind = params.get("kind")
            key = None
            if (kind in (None, "command") and isinstance(command, str) and command and
                    isinstance(directory, str) and not any(params.get(field) for field in (
                        "networkApprovalContext", "proposedExecpolicyAmendment",
                        "proposedNetworkPolicyAmendments", "additionalPermissions",
                    ))):
                key = (directory, command)
            item = self._items.get(params.get("itemId"), {})
            command = command or item.get("command")
            detail = f"命令 {command or '未提供'}\n目录 {directory or self.cwd}"
            if params.get("reason"):
                detail += f"\n原因 {params['reason']}"
            if not command:
                self._resolve(request_id, "decline")
                return
            self.approvals.append(ApprovalRequest(request_id, detail, key))
        elif method == "item/fileChange/requestApproval":
            item = self._items.get(params.get("itemId"), {})
            changes = item.get("changes") or []
            paths = [change.get("path") for change in changes
                     if isinstance(change, dict) and change.get("path")]
            root = params.get("grantRoot")
            if not paths and not root:
                self._resolve(request_id, "decline")
                return
            detail = "\n".join(f"写入 {path}" for path in paths)
            if root:
                detail += f"\n授权目录 {root}"
            self.approvals.append(ApprovalRequest(request_id, detail))
        else:
            self._send({"id": request_id, "error": {"code": -32601, "message": "Unsupported request"}})

    def _event(self, method: str, params: dict) -> list[str]:
        if method in ("item/started", "item/completed"):
            item = params.get("item") or {}
            if item.get("type") == "reasoning":
                if method == "item/started":
                    self.activity.append("引擎正在推理")
                else:
                    self.activity.extend(f"推理摘要 · {summary[:1200]}"
                                         for summary in (item.get("summary") or ())
                                         if isinstance(summary, str) and summary.strip())
                return []
            if method == "item/started":
                self._items[item.get("id", "")] = item
                if item.get("type") == "commandExecution":
                    return [f"运行 {item.get('command', '')}\n"]
            else:
                self._items.pop(item.get("id", ""), None)
                if item.get("type") == "agentMessage":
                    self.answer = item.get("text", "")
                    self._answer_delta = ""
                    return [self.answer + "\n"]
                if item.get("type") == "commandExecution":
                    return [f"退出码 {item.get('exitCode')} · {item.get('command', '')}\n"]
                if item.get("type") == "fileChange":
                    return [f"文件 · {change.get('path', '')}\n" for change in item.get("changes", [])]
        elif method == "item/agentMessage/delta":
            self._answer_delta += params.get("delta", "")
            # The completed message supplies the authoritative text. Only complete
            # lines are sent here, so terminal wrapping does not split every token.
            lines = self._answer_delta.split("\n")
            self._answer_delta = lines.pop()
            return [line + "\n" for line in lines]
        elif method == "item/commandExecution/outputDelta":
            return [params.get("delta", "")]
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            total = usage.get("total") or {}
            last = usage.get("last") or {}
            self.tokens = total.get("outputTokens")
            window = usage.get("modelContextWindow")
            if isinstance(window, int) and window > 0:
                self.context_percent = round(100 * last.get("totalTokens", 0) / window)
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if self.turn_id and turn.get("id") != self.turn_id:
                return []
            self.exit_code = 0 if turn.get("status") == "completed" else 1
            error = turn.get("error") or {}
            if error:
                return [f"Codex 执行失败 · {error.get('message', '')}\n"]
        elif method == "thread/compacted":
            return ["Codex 上下文已压缩\n"]
        elif method == "error":
            error = params.get("error") or {}
            return [f"Codex · {error.get('message', '')}\n"]
        return []

    def feed(self, line: str) -> list[str]:
        try:
            message = json.loads(line)
        except (UnicodeError, json.JSONDecodeError):
            return [line]
        if not isinstance(message, dict):
            return [line]
        method = message.get("method")
        if method:
            params = message.get("params") or {}
            if "id" in message:
                self._request(message, params)
                return []
            return self._event(method, params)
        if "id" in message:
            return self._handle_reply(message)
        return []

