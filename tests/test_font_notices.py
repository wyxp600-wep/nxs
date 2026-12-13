from pathlib import Path


def test_windows_payload_contains_font_licenses(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import build_windows

    payload = build_windows.app_payload("20261213.1")
    assert b"Version 3, 29 June 2007" in payload["LICENSE"]
    assert b"PyQt6" in payload["THIRD_PARTY_NOTICES.md"]
    for family in ("ibmplexmono", "instrumentserif", "newsreader"):
        notice = payload[f"gui/assets/fonts/OFL-{family}.txt"]
        assert b"SIL OPEN FONT LICENSE Version 1.1" in notice
