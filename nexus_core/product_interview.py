"""Three-question intake, with an optional bounded planning model and explicit user confirmation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from nexus_core.product_runtime import Runtime, AdmissionError
from nexus_core.model_pool import invoke


def propose(root, answers):
    if (
        not isinstance(answers, list)
        or len(answers) != 3
        or any(not isinstance(s, str) or not 0 < len(s.strip()) <= 2000 for s in answers)
    ):
        raise ValueError("请提供三个简短回答")
    fields = ("title", "goal", "platform", "core", "excluded", "milestones", "references")
    keys = ("task", "current", "friction", "comparison")
    text, _ = invoke(
        Runtime(root),
        "plan",
        "将访谈回答整理成可验证的项目蓝图。仅返回 JSON 对象，字段 title 名称、"
        "goal 用户任务、platform 设备、core 关键体验、excluded 禁做、milestones 阶段与验收、"
        "references 真实参照（无明确来源写待查），均为文字。另附 advantages 数组，"
        "包含一至两个含 task 任务、current 现行做法、friction 主要困难、comparison 亲手比较方法的对象。"
        "写明关键技术风险和证伪方法。禁止补造实测数字、授权、引用。"
        "回答按设备、痛点、反例排列。\n" + json.dumps(answers, ensure_ascii=False),
        "proposal-" + uuid4().hex,
    )
    value = json.loads(text)

    def valid(item, fields):
        return isinstance(item, dict) and all(
            isinstance(item.get(k), str) and 0 < len(item[k].strip()) <= 1500 for k in fields
        )

    if (
        not valid(value, fields)
        or not isinstance(value.get("advantages"), list)
        or not 1 <= len(value["advantages"]) <= 2
        or not all(valid(item, keys) for item in value["advantages"])
    ):
        raise ValueError("模型返回的蓝图不完整，未改动现有内容")
    return {
        **{k: value[k] for k in fields},
        "advantages": [{k: item[k] for k in keys} for item in value["advantages"]],
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(propose(args.root, json.loads(sys.stdin.buffer.read(40000))), ensure_ascii=False))
    except (OSError, ValueError, sqlite3.Error, AdmissionError) as exc:
        parser.exit(1, str(exc) + "\n")
    return 0
