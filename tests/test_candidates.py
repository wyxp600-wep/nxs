from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus_core.candidates import ENTRY, LIMIT, capture, history, set_stable, stable_candidate


def test_candidates_keep_each_run_and_check_contents(tmp_path):
    for name, body in [("first", "旧版"), ("second", "新版")]:
        run = tmp_path / ".nexus" / "runs" / name
        run.mkdir(parents=True)
        (tmp_path / ENTRY).write_text(body, encoding="utf-8")
        assert capture(tmp_path, run) == capture(tmp_path, run)
    items = history(tmp_path)
    assert {item.file.parent.name: item.read() for item in items} == {"first": "旧版", "second": "新版"}
    items[0].file.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError):
        items[0].read()


@pytest.mark.parametrize("body", [b"", b"x" * (LIMIT + 1), b"\xff"], ids=["empty","oversized","encoding"])
def test_invalid_candidate_does_not_enter_history(tmp_path, body):
    run = tmp_path / ".nexus" / "runs" / "one"
    run.mkdir(parents=True)
    (tmp_path / ENTRY).write_bytes(body)
    with pytest.raises(ValueError):
        capture(tmp_path, run)
    assert not history(tmp_path)


def test_confirmed_candidate_becomes_readable_stable_archive(tmp_path):
    run = tmp_path / ".nexus" / "runs" / "approved-run"
    run.mkdir(parents=True)
    (tmp_path / ENTRY).write_text("<main>已确认</main>", encoding="utf-8")
    capture(tmp_path, run)
    original = history(tmp_path)[0]

    approved = set_stable(tmp_path, original)

    assert approved.file.parent.name == "candidates"
    assert approved.read() == "<main>已确认</main>"
    assert stable_candidate(tmp_path) == approved
    assert any(item == approved for item in history(tmp_path))


def test_stable_candidate_survives_run_cleanup(tmp_path):
    import shutil

    run = tmp_path / ".nexus" / "runs" / "approved-run"
    run.mkdir(parents=True)
    (tmp_path / ENTRY).write_text("<main>稳定内容</main>", encoding="utf-8")
    capture(tmp_path, run)
    approved = set_stable(tmp_path, history(tmp_path)[0])
    shutil.rmtree(run)

    assert stable_candidate(tmp_path) == approved
    assert [item.file for item in history(tmp_path)] == [approved.file]


def test_stable_candidate_rejects_path_traversal(tmp_path):
    state = tmp_path / ".nexus" / "candidates" / "stable.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        '{"version":1,"candidate":"../runs/run/candidate-' + "0" * 64 + '.html",'
        '"sha256":"' + "0" * 64 + '"}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="记录内容无效"):
        stable_candidate(tmp_path)


def test_tampered_candidate_cannot_be_confirmed(tmp_path):
    run = tmp_path / ".nexus" / "runs" / "approved-run"
    run.mkdir(parents=True)
    (tmp_path / ENTRY).write_text("<main>原内容</main>", encoding="utf-8")
    capture(tmp_path, run)
    candidate = history(tmp_path)[0]
    candidate.file.write_text("<main>篡改内容</main>", encoding="utf-8")

    with pytest.raises(ValueError, match="内容不一致"):
        set_stable(tmp_path, candidate)
    assert stable_candidate(tmp_path) is None
