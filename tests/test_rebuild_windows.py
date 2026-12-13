from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from nexus_core.windows_rebuild import _files, _source_tree, _verify_runtime, build


@pytest.fixture
def sources(tmp_path):
    files = {"rebuild_windows.py", "manifest.json", "Setup.cs.in", "README.txt",
             "LICENSES.md", "index.html", "main.js", "package.json", "rebuild.py"}
    for name in files:
        (tmp_path / name).write_bytes(name.encode())
    (tmp_path / "manifest.json").write_text(json.dumps({"adapter": "windows-electron"}))
    hashes = {name: sha256((tmp_path / name).read_bytes()).hexdigest() for name in files}
    (tmp_path / "recipe.json").write_text(json.dumps({"schema": 1, "files": hashes}))
    return tmp_path


@pytest.mark.parametrize("file", ["main.js", "Setup.cs.in", "index.html", "LICENSES.md", "rebuild.py"])
def test_changed_source_rejected_before_tool_execution(sources, file):
    assert file in _source_tree(sources)[1]
    (sources / file).write_bytes(b"changed")
    with pytest.raises(ValueError, match="校验不一致"):
        build(sources, sources / "runtime.zip", sources / "target.zip")
    assert not (sources / "target.zip").exists()


def test_unexpected_source_path_rejected(sources):
    path = sources / "recipe.json"
    recipe = json.loads(path.read_text())
    recipe["files"]["../extra.js"] = recipe["files"].pop("main.js")
    path.write_text(json.dumps(recipe))
    with pytest.raises(ValueError, match="清单与源码"):
        _source_tree(sources)


@pytest.mark.parametrize("suffix", [".zip", ".exe"])
def test_rebuild_never_overwrites_existing_outputs(sources, suffix):
    existing = sources / ("result" + suffix)
    existing.write_bytes(b"preserve")
    with pytest.raises(ValueError, match="尚不存在"):
        build(sources, sources / "runtime.zip", sources / "result.zip", setup=True)
    assert existing.read_bytes() == b"preserve"


def test_runtime_mismatch_and_duplicate_files(tmp_path):
    path = tmp_path / "runtime.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("bin/Data", b"A")
        archive.writestr("bin/data", b"B")
    with pytest.raises(ValueError, match="校验值不一致"):
        _verify_runtime(path, sha256(b"different").hexdigest())
    with ZipFile(path) as archive, pytest.raises(ValueError, match="重复路径"):
        _files(archive)
