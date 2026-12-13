import hashlib
import json
import sys
from zipfile import ZipFile

import pytest


if sys.platform != "win32":
    pytest.skip("Windows portable updater", allow_module_level=True)

from scripts.nxs_portable import Installation, REQUIRED_FILES, RUNTIME_ABI, UpdateError


def release_files(release):
    data = {name: f"# {release}\n".encode() for name in REQUIRED_FILES}
    manifest = {
        "format": 1,
        "product": "nxs",
        "runtime": RUNTIME_ABI,
        "release": release,
        "files": {name: hashlib.sha256(contents).hexdigest() for name, contents in data.items()},
    }
    return data, json.dumps(manifest)


def initialize(root):
    initial = "20261210.1"
    target = root / "releases" / initial
    payload, manifest = release_files(initial)
    for name, data in payload.items():
        path = target / "app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (target / "manifest.json").write_text(manifest, encoding="utf-8")
    (root / "release-state.json").write_text(
        json.dumps({"current": initial, "previous": None, "pending": None}), encoding="utf-8")
    return Installation(root)


def update_archive(path, *, corrupt_file=False, unsafe_entry=False):
    payload, manifest = release_files("20261210.2")
    if corrupt_file:
        payload["nxs.py"] += b"# wrong bytes"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", manifest)
        for name, data in payload.items():
            archive.writestr(f"app/{name}", data)
        if unsafe_entry:
            archive.writestr("app/../../outside.txt", "unexpected archive entry")


def test_update_and_rollback_switch_only_on_activation(tmp_path):
    installation = initialize(tmp_path)
    archive = tmp_path / "next.nxsupdate"
    update_archive(archive)
    assert installation.stage(archive) == "20261210.2"
    assert installation.state() == {"current": "20261210.1", "previous": None, "pending": "20261210.2"}
    assert installation.activate() == ("20261210.2", "20261210.1")
    assert installation.queue_rollback() == "20261210.1"
    assert installation.state()["current"] == "20261210.2"
    assert installation.activate() == ("20261210.1", "20261210.2")


@pytest.mark.parametrize("options", [{"corrupt_file": True}, {"unsafe_entry": True}])
def test_invalid_archive_does_not_change_the_active_release(tmp_path, options):
    installation = initialize(tmp_path)
    archive = tmp_path / "invalid.nxsupdate"
    update_archive(archive, **options)
    with pytest.raises(UpdateError):
        installation.stage(archive)
    assert installation.state() == {"current": "20261210.1", "previous": None, "pending": None}
    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "releases" / "20261210.2").exists()
