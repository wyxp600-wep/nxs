"""闲聊识别、/task 强制前缀与主目录/根目录保护。"""
import argparse
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nxs


def _args(**kw):
    base = dict(resume=False, stage=0, dry_run=False, fast=False, effort="",
                auto=False, skip_strategist=False, with_skills=False)
    base.update(kw)
    return argparse.Namespace(**base)


SLOTS = {"strategist": ["agy"], "commander": ["claude"], "worker": ["codex"]}


def _stages_with_cli():
    return mock.patch.object(
        nxs, "STAGES",
        [dict(st, cli=SLOTS[st["slot"]][0]) for st in nxs.STAGES])


class ClassifyTest(unittest.TestCase):
    def test_greetings_are_chat(self):
        for text in ("你好", "您好！", "Hello~", "hi", "在吗？", "在么",
                     "早上好呀", "谢谢啦", "thanks", "你是谁？", "拜拜~", "ping"):
            self.assertEqual(nxs.classify_input(text), "chat", text)

    def test_tasks_stay_task(self):
        for text in ("创建 a.txt", "你好，帮我改个bug", "fix the login bug",
                     "写一个脚本", "部署到正式版", "优化这个界面",
                     "这是一段明显超过四十个字符长度的需求描述，应该被当成具体任务来处理才对"):
            self.assertEqual(nxs.classify_input(text), "task", text)

    def test_empty_is_task(self):
        self.assertEqual(nxs.classify_input("   "), "task")


class ProtectedWorkspaceTest(unittest.TestCase):
    def test_home_and_drive_root(self):
        self.assertTrue(nxs._protected_workspace(Path.home()))
        self.assertTrue(nxs._protected_workspace(Path(Path.home().anchor)))

    def test_project_dir_allowed(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(nxs._protected_workspace(Path(td)))


class ExecuteChatTest(unittest.TestCase):
    def test_chat_skips_pipeline_and_run_dir(self):
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            with mock.patch.object(nxs, "_chat_reply", return_value=0) as chat:
                rc = nxs._execute(_args(), SLOTS, cwd, "你好")
            self.assertEqual(rc, 0)
            chat.assert_called_once()
            self.assertEqual(chat.call_args[0][2], "你好")
            self.assertFalse((cwd / ".nexus" / "runs").exists())

    def test_task_prefix_forces_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            with mock.patch.object(nxs, "_chat_reply", return_value=0) as chat, \
                    _stages_with_cli():
                rc = nxs._execute(_args(dry_run=True), SLOTS, cwd, "/task 你好")
            self.assertEqual(rc, 0)
            chat.assert_not_called()
            self.assertFalse((cwd / ".nexus").exists())

    def test_dry_run_greeting_not_chat(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(nxs, "_chat_reply", return_value=0) as chat, \
                    _stages_with_cli():
                rc = nxs._execute(_args(dry_run=True), SLOTS, Path(td), "你好")
            self.assertEqual(rc, 0)
            chat.assert_not_called()

    def test_skill_text_not_chat(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(nxs, "_chat_reply", return_value=0) as chat, \
                    _stages_with_cli():
                rc = nxs._execute(_args(dry_run=True), SLOTS, Path(td),
                                  "你好", skill_text="技能正文")
            self.assertEqual(rc, 0)
            chat.assert_not_called()

    def test_home_refused_before_run_dir(self):
        with mock.patch.object(nxs, "_chat_reply", return_value=0) as chat:
            rc = nxs._execute(_args(), SLOTS, Path.home(), "创建 x.txt")
        self.assertEqual(rc, 2)
        chat.assert_not_called()

    def test_home_chat_still_allowed(self):
        with mock.patch.object(nxs, "_chat_reply", return_value=0) as chat:
            rc = nxs._execute(_args(), SLOTS, Path.home(), "你好")
        self.assertEqual(rc, 0)
        chat.assert_called_once()


if __name__ == "__main__":
    unittest.main()