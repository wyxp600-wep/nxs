# nxs

[中文](README.md) · [CLI guide (Chinese)](docs/usage.md) · [Desktop guide (Chinese)](gui/README.md)

nxs coordinates coding agents on Windows. A strategist clarifies the request, a commander splits it into dependent tasks, and executors work on the code. Follow the run in the terminal or desktop app, inspect diffs, and resume interrupted work.

## Try the demo

Use PowerShell from the source directory on Windows x64 with Python 3.10 and Git. The demo uses sample data and needs no model account.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r scripts/windows-runtime-requirements.txt
.\.venv\Scripts\python.exe nxs_entry.py --gui --demo
```

Run `python nxs_entry.py --help` for CLI options. For real work, install and sign in to the model CLIs assigned to your roles. Run the entry point from the target project's directory with `--doctor` first. Agents may send context to providers, incur charges, run commands and edit files. Start with a disposable project.

[Security](SECURITY.md) · [Development](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## License

nxs source code is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). Fonts and other third-party components retain their respective licenses.
