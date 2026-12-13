"""User-approved, local-only experience cards. No conversation or credentials in the outbox."""
from __future__ import annotations

import http.client
import json
import os
import re
from urllib.parse import urlsplit

from nexus_core.deliveries import _DEVELOPMENT
from nexus_core.paths import now_iso

FIELDS = ("结论", "关键词", "适用范围", "依据", "行动", "状态")


def template(product, build_id):
    build = product.get(build_id)
    if not build.confirmed_at or not product.deliverable(build_id):
        raise ValueError("仅可整理已亲测定稿且证据仍完整的经验")
    proof = product.review(build_id)
    return "\n\n".join(f"{k}\n{v}" for k, v in zip(FIELDS, (
        "", "", "", f"构建 {build.id}，复核记录 {proof['id']}。", "",
        f"已验证，最后核验日期 {build.confirmed_at[:10]}",
    )))


def prepare(product, build_id, body):
    template(product, build_id)
    if len(body) > 8000 or _DEVELOPMENT.search(body) or re.search(
        r"(?i)bearer\s+|sk-[\w-]{12,}|password\s*[:=]|\.env\b|gh[pousr]_\w{16,}|-----BEGIN .*PRIVATE", body
    ):
        raise ValueError("经验包含敏感内容、开发机路径或长度超限")
    parts = body.strip().split("\n\n")
    fields = {}
    for key, block in zip(FIELDS, parts):
        title, _, value = block.partition("\n")
        if title.strip().rstrip("：:") != key or not value.strip():
            raise ValueError(f"请按六字段格式填写{key}")
        fields[key] = value.strip()
    if len(parts) != len(FIELDS) or fields["状态"] != template(product, build_id).splitlines()[-1]:
        raise ValueError("字段数量或实测日期不正确")
    words = [k.strip() for k in re.split("[;；]", fields["关键词"])]
    if not (3 <= len(words) <= 5 and len(set(words)) == len(words) and
            len(fields["关键词"]) <= 160 and all(0 < len(k) <= 80 for k in words)):
        raise ValueError("请用分号分隔 3 至 5 个不同的具体关键词")
    if build_id not in fields["依据"] or len(fields["依据"].split("。", 1)[-1].strip()) < 8:
        raise ValueError("请保留构建编号并补充真实任务的预期和实际结果")
    payload = dict(body=body, type="workflow", reason="architecture_decision",
                   features=words, domains=["test", "build"], conditions=fields["适用范围"],
                   trigger=fields["适用范围"], root_cause=fields["结论"],
                   evidence={"kind": "test", "outcome": "passed", "reference": build_id,
                             "observed": fields["依据"]})
    return payload


def endpoint():
    target = urlsplit(os.environ.get("NXS_MEMORYOS_MCP_URL", ""))
    if (target.scheme != "http" or target.hostname != "127.0.0.1" or not target.port or
            target.username is not None or target.password is not None or target.query or target.fragment):
        raise ValueError("请将 NXS_MEMORYOS_MCP_URL 配置为本机 127.0.0.1 的 MemoryOS HTTP MCP 入口")
    return target


def publish(product, build_id, body):
    from hashlib import sha256

    target = endpoint()
    payload = prepare(product, build_id, body)
    digest = sha256(body.strip().encode()).hexdigest()

    def reserve():
        with product._connect(write=True) as conn:
            row = conn.execute("SELECT state,receipt FROM knowledge_export WHERE digest=?", (digest,)).fetchone()
            if row:
                if row["state"] == "sent":
                    raise ValueError("此经验已分享，回执 " + json.loads(row["receipt"])["id"])
                raise ValueError("此经验已发起过分享，请到 MemoryOS 核对结果，未重复提交")
            conn.execute("INSERT INTO knowledge_export VALUES (?, ?, 'pending', NULL)", (digest, build_id))

    result = send(payload, target, reserve)
    with product._connect(write=True) as conn:
        conn.execute("UPDATE knowledge_export SET state='sent', receipt=? WHERE digest=?",
                     (json.dumps(result), digest))
    return "经验已分享至本机 MemoryOS · " + result["id"]


def send(payload, target, reserve):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if os.environ.get("NXS_MEMORYOS_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["NXS_MEMORYOS_TOKEN"]

    def rpc(index, method, params):
        conn = http.client.HTTPConnection("127.0.0.1", target.port, timeout=8)
        try:
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if index:
                message["id"] = index
            conn.request("POST", target.path or "/", json.dumps(message).encode(), headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise ValueError(f"MemoryOS 返回 HTTP {response.status}")
            if response.getheader("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = response.getheader("Mcp-Session-Id")
            if not index:
                return None
            if response.getheader("Content-Type", "").startswith("text/event-stream"):
                for _ in range(64):
                    line = response.readline(262145)
                    if not line:
                        break
                    if line.startswith(b"data:"):
                        data = json.loads(line[5:])
                        if data.get("id") == index:
                            break
                else:
                    raise ValueError("未取得有效的 MemoryOS 事件")
                if not line or not line.startswith(b"data:"):
                    raise ValueError("未收到 MemoryOS 回执")
            else:
                data = json.loads(response.read(262145))
            if data.get("id") != index or not isinstance(data.get("result"), dict):
                raise ValueError("MemoryOS 没有返回对应请求的结果")
            return data["result"]
        finally:
            conn.close()

    handshake = rpc(1, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                      "clientInfo": {"name": "nxs", "version": "1.8.8"}})
    headers["MCP-Protocol-Version"] = handshake["protocolVersion"]
    rpc(None, "notifications/initialized", {})
    tools = rpc(2, "tools/list", {})
    if not any(t.get("name") == "memory_card_write" for t in tools["tools"]):
        raise ValueError("本机服务未提供 memory_card_write")
    reserve()
    result = rpc(3, "tools/call", {"name": "memory_card_write", "arguments": payload})
    receipt = re.search(r"\bmem-[0-9a-fA-F-]{36}\b", json.dumps(result))
    if result.get("isError") or not receipt:
        raise ValueError("没有取得有效的记忆卡编号，请先核对共享库")
    return {"id": receipt[0], "at": now_iso()}
