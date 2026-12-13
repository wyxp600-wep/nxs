from __future__ import annotations

import gettext
import io
import json
import subprocess
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.error import HTTPError, URLError

import nexus_dispatch as dispatch


def pm_response(instruction: str = "写一个单元测试", reasoning: str = "覆盖正常路径") -> dict:
    content = json.dumps({"reasoning": reasoning, "codex_instruction": instruction})
    return {"choices": [{"message": {"content": content}}]}


class MemoryFileSystem:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self.files: dict[Path, str] = {}
        self.directories = {cwd}

    def resolve(self, path: Path) -> Path:
        return self.cwd / path

    def is_file(self, path: Path) -> bool:
        return path in self.files

    def read_text(self, path: Path) -> str:
        return self.files[path]

    def mkdir(self, path: Path) -> None:
        self.directories.update((path, *path.parents))

    def exists(self, path: Path) -> bool:
        return path in self.files or path in self.directories

    def write_text(self, path: Path, text: str) -> None:
        if path.parent not in self.directories:
            raise FileNotFoundError(path.parent)
        self.files[path] = text


class ExistingContractTests(unittest.TestCase):
    def test_parses_plain_fenced_and_surrounded_json(self) -> None:
        body = '{"reasoning": " 分析 ", "codex_instruction": " 任务正文 ", "extra": true}'
        fence = chr(96) * 3
        for raw in (body, f"{fence}json\n{body}\n{fence}", f"说明\n{body}\n结束"):
            with self.subTest(raw=raw):
                self.assertEqual(dispatch.parse_pm_json(raw), {
                    "reasoning": "分析", "codex_instruction": "任务正文",
                })

    def test_invalid_json_or_instruction_is_rejected(self) -> None:
        for raw, error in (
            ("", json.JSONDecodeError),
            ("{broken}", json.JSONDecodeError),
            ("[]", ValueError),
            ("{}", ValueError),
            ('{"codex_instruction": "  "}', ValueError),
        ):
            with self.subTest(raw=raw), self.assertRaises(error):
                dispatch.parse_pm_json(raw)

    def test_prompt_embeds_at_limit_and_uses_file_reference_above_limit(self) -> None:
        cwd = Path("workspace")
        task_file = cwd / "task.md"
        overhead = len(dispatch.build_prompt(task_file, "", cwd))
        instruction = "测" * (dispatch.PROMPT_ARG_LIMIT - overhead)
        exact = dispatch.build_prompt(task_file, instruction, cwd)
        self.assertEqual(len(exact), dispatch.PROMPT_ARG_LIMIT)
        self.assertIn(instruction, exact)

        over = dispatch.build_prompt(task_file, instruction + "测", cwd)
        self.assertIn(str(task_file), over)
        self.assertNotIn(instruction, over)

    def test_http_adapter_constructs_utf8_json_request(self) -> None:
        response = io.BytesIO('{"content": "测试"}'.encode("utf-8"))
        with mock.patch.object(dispatch.urllib.request, "urlopen", return_value=response) as opener:
            result = dispatch.http_post_json("https://example.invalid/chat", {"input": "中文"}, "test-key")

        self.assertEqual(result, {"content": "测试"})
        request = opener.call_args.args[0]
        self.assertEqual(opener.call_args.kwargs, {"timeout": 180})
        self.assertEqual(request.full_url, "https://example.invalid/chat")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(request.data.decode("utf-8")), {"input": "中文"})


class DispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        # argparse probes the host for optional translation files. Use its built-in text.
        catalog_lookup = mock.patch.object(gettext, "find", return_value=[])
        catalog_lookup.start()
        self.addCleanup(catalog_lookup.stop)

        self.shell_dir = Path("/") / "shell"
        self.cwd = self.shell_dir / "workspace"
        self.files = MemoryFileSystem(self.shell_dir)
        self.task = self.cwd / ".nexus" / "tasks" / "TASK-20261129-153045.md"
        self.ignore = self.cwd / ".nexus" / ".gitignore"
        self.env = {
            "DEEPSEEK_API_KEY": " test-key ",
            "DEEPSEEK_BASE_URL": "https://example.invalid/v1/",
            "DEEPSEEK_MODEL": "configured-model",
            "NEXUS_SANDBOX": "read-only",
        }
        self.console: list[str] = []
        self.codex = str(self.shell_dir / "bin" / "codex.cmd")
        self.post = mock.Mock(return_value=pm_response())
        self.sleep = mock.Mock()
        self.which = mock.Mock(side_effect={"codex": None, "codex.cmd": self.codex}.get)
        self.spawn = mock.Mock(return_value=0)
        self.piped_input = mock.Mock(return_value="")
        self.interactive_input = mock.Mock(return_value="")
        self.configure_console = mock.Mock()
        self.now = mock.Mock(return_value=datetime(2026, 11, 29, 15, 30, 45))
        self.deps = dispatch.DispatchDependencies(
            fs=self.files,
            post_json=self.post,
            now=self.now,
            sleep=self.sleep,
            which=self.which,
            run_process=self.spawn,
            environ=self.env,
            read_piped=self.piped_input,
            read_line=self.interactive_input,
            log=self.console.append,
            setup_console=self.configure_console,
        )

    def run_cli(self, *args: str) -> int:
        return dispatch.main(["--cwd", "workspace", *args], deps=self.deps)

    def assert_no_task_or_launch(self) -> None:
        self.assertNotIn(self.task, self.files.files)
        self.which.assert_not_called()
        self.spawn.assert_not_called()

    def test_prompt_generates_task_and_dispatches_with_cli_overrides(self) -> None:
        result = self.run_cli("  写测试  ", "--model", "override-model", "--sandbox", "workspace-write",
                              "--codex-arg=--color", "--codex-arg=never")
        self.assertEqual(result, 0)
        self.configure_console.assert_called_once_with()
        self.piped_input.assert_not_called()
        self.interactive_input.assert_not_called()
        self.post.assert_called_once()
        url, payload, api_key = self.post.call_args.args
        self.assertEqual((url, api_key), ("https://example.invalid/v1/chat/completions", "test-key"))
        self.assertEqual(payload["model"], "override-model")
        self.assertEqual(payload["messages"], [
            {"role": "system", "content": dispatch.SYSTEM_PROMPT},
            {"role": "user", "content": "写测试"},
        ])
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertFalse(payload["stream"])
        self.now.assert_called_once_with()
        self.assertEqual(self.files.files, {self.ignore: "*\n", self.task: "写一个单元测试\n"})
        self.assertEqual(self.which.call_args_list, [mock.call("codex"), mock.call("codex.cmd")])
        self.spawn.assert_called_once()
        command, cwd = self.spawn.call_args.args
        self.assertEqual(cwd, self.cwd)
        self.assertEqual(command[:-1], [
            self.codex, "exec", "-C", str(self.cwd), "-s", "workspace-write",
            "--skip-git-repo-check", "--color", "never",
        ])
        self.assertIn("===== 任务书开始 =====\n写一个单元测试\n===== 任务书结束 =====", command[-1])
        self.assertTrue(any("Codex 执行完毕" in line for line in self.console))

    def test_piped_input_and_environment_defaults(self) -> None:
        self.piped_input.return_value = "  来自管道  "
        self.assertEqual(self.run_cli(), 0)
        self.interactive_input.assert_not_called()
        payload = self.post.call_args.args[1]
        self.assertEqual(payload["messages"][1]["content"], "来自管道")
        self.assertEqual(payload["model"], "configured-model")
        self.assertEqual(self.spawn.call_args.args[0][5], "read-only")

    def test_interactive_input_can_generate_without_execution(self) -> None:
        self.interactive_input.return_value = "  来自提示输入  "
        self.assertEqual(self.run_cli("--no-exec"), 0)
        self.interactive_input.assert_called_once()
        self.assertEqual(self.post.call_args.args[1]["messages"][1]["content"], "来自提示输入")
        self.assertEqual(self.files.files[self.task], "写一个单元测试\n")
        self.spawn.assert_not_called()

    def test_eof_rejects_empty_input(self) -> None:
        self.interactive_input.side_effect = EOFError
        self.assertEqual(self.run_cli(), dispatch.EXIT_USAGE)
        self.post.assert_not_called()
        self.assert_no_task_or_launch()

    def test_blank_api_key_rejects_before_request(self) -> None:
        self.env["DEEPSEEK_API_KEY"] = "   "
        self.assertEqual(self.run_cli("写测试"), dispatch.EXIT_USAGE)
        self.post.assert_not_called()
        self.assert_no_task_or_launch()

    def test_existing_task_file_is_resolved_relative_to_shell_and_bypasses_model(self) -> None:
        source = self.shell_dir / "已有.md"
        self.files.files[source] = " \n# 自带任务\n "
        self.files.files[self.ignore] = "# 保留已有规则\n"
        self.env.clear()

        self.assertEqual(self.run_cli("忽略这段需求", "--task-file", source.name, "--no-exec"), 0)
        self.post.assert_not_called()
        self.sleep.assert_not_called()
        self.piped_input.assert_not_called()
        self.spawn.assert_not_called()
        self.assertEqual(self.files.files[source], " \n# 自带任务\n ")
        self.assertEqual(self.files.files[self.ignore], "# 保留已有规则\n")
        self.assertEqual(self.files.files[self.task], "# 自带任务\n")

    def test_missing_task_file_fails_before_network_or_writes(self) -> None:
        self.assertEqual(self.run_cli("--task-file", "缺失.md"), dispatch.EXIT_USAGE)
        self.assertEqual(self.files.files, {})
        self.post.assert_not_called()
        self.assert_no_task_or_launch()

    def test_dry_run_without_input_or_codex_writes_preview_only(self) -> None:
        self.env.clear()
        self.which.side_effect = None
        self.which.return_value = None

        self.assertEqual(self.run_cli("--dry-run"), 0)
        self.assertIn("（dry-run 占位需求）", self.files.files[self.task])
        self.assertTrue(any("<未找到:" in line for line in self.console))
        self.assertEqual(self.which.call_args_list, [
            mock.call("codex"), mock.call("codex.cmd"), mock.call("codex.exe"), mock.call("codex.bat"),
        ])
        self.post.assert_not_called()
        self.interactive_input.assert_not_called()
        self.spawn.assert_not_called()

    def test_retryable_response_waits_once_then_succeeds(self) -> None:
        for first in (
            {},
            {"choices": [{"message": {"content": "   "}}]},
            URLError("connection reset"),
            TimeoutError("request timed out"),
            json.JSONDecodeError("bad json", "", 0),
            HTTPError("https://example.invalid/", 503, "unavailable", None, io.BytesIO(b"try again")),
        ):
            with self.subTest(first=first):
                self.post.reset_mock()
                self.sleep.reset_mock()
                self.post.side_effect = [first, pm_response()]
                self.assertEqual(self.run_cli("测试", "--no-exec"), 0)
                self.assertEqual(self.post.call_count, 2)
                self.sleep.assert_called_once_with(2)
                self.assertEqual(self.files.files[self.task], "写一个单元测试\n")

    def test_retry_exhaustion_returns_planning_error_without_writes(self) -> None:
        self.post.side_effect = [TimeoutError("first timeout"), TimeoutError("second timeout")]
        self.assertEqual(self.run_cli("测试"), dispatch.EXIT_PM)
        self.assertEqual(self.post.call_count, 2)
        self.sleep.assert_called_once_with(2)
        self.assertTrue(any("second timeout" in line for line in self.console))
        self.assert_no_task_or_launch()

    def test_non_retryable_http_statuses_return_planning_error(self) -> None:
        for status in (400, 401, 403, 404):
            with self.subTest(status=status):
                self.post.reset_mock()
                self.post.side_effect = HTTPError(
                    "https://example.invalid/", status, "request rejected", None, io.BytesIO(b"rejected"),
                )
                self.assertEqual(self.run_cli("测试"), dispatch.EXIT_PM)
                self.post.assert_called_once()
                self.sleep.assert_not_called()
                self.assertTrue(any(f"HTTP {status}: rejected" in line for line in self.console))
                self.assert_no_task_or_launch()

    def test_missing_instruction_is_not_retried(self) -> None:
        self.post.return_value = pm_response(instruction="  ")
        self.assertEqual(self.run_cli("测试"), dispatch.EXIT_PM)
        self.post.assert_called_once()
        self.sleep.assert_not_called()
        self.assert_no_task_or_launch()

    def test_missing_codex_reports_distinct_exit_code_and_keeps_task(self) -> None:
        self.which.side_effect = None
        self.which.return_value = None
        self.assertEqual(self.run_cli("测试"), dispatch.EXIT_NO_CODEX)
        self.assertTrue(any("PATH 中找不到 codex" in line for line in self.console))
        self.assertEqual(self.files.files[self.task], "写一个单元测试\n")
        self.spawn.assert_not_called()

    def test_nonzero_child_exit_is_reported(self) -> None:
        self.spawn.return_value = 27
        self.assertEqual(self.run_cli("测试"), dispatch.EXIT_CODEX)
        self.assertTrue(any("Codex 退出码 27" in line for line in self.console))

    def test_child_start_error_is_reported(self) -> None:
        self.spawn.side_effect = FileNotFoundError("spawn failed")
        self.assertEqual(self.run_cli("测试"), dispatch.EXIT_CODEX)
        self.assertTrue(any("spawn failed" in line for line in self.console))

    def test_disk_error_propagates_before_process_lookup(self) -> None:
        with mock.patch.object(self.files, "write_text", side_effect=PermissionError("read-only")):
            with self.assertRaisesRegex(PermissionError, "read-only"):
                self.run_cli("测试")
        self.assert_no_task_or_launch()

    def test_process_adapter_disconnects_stdin(self) -> None:
        command = [self.codex, "exec"]
        with mock.patch.object(dispatch.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run:
            self.assertEqual(dispatch.run_codex_process(command, self.cwd), 7)
        run.assert_called_once_with(command, cwd=str(self.cwd), stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()

