# -*- coding: utf-8 -*-
"""Local loopback-only tokenized HTTP preview server for multi-file and single-file builds."""
from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from nexus_core.bundles import is_bundle, normalize_rel_path
from nexus_core.product import Product

OFFLINE_BUNDLE_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' blob:; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; media-src 'self' data: blob:; "
    "worker-src 'self' blob:; connect-src 'self'; "
    "object-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'"
)


class _LoopbackHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        root: Path,
        token: str,
        *,
        inject_entry: Callable[[str, str], str] | None = None,
    ):
        self.project_root = Path(root).resolve()
        self.preview_token = token
        self.inject_entry = inject_entry
        super().__init__(("127.0.0.1", 0), _PreviewHandler)


class _PreviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_error_plain(self, status: HTTPStatus, message: str) -> None:
        body = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self, head_only: bool = False) -> None:
        client_host = self.client_address[0] if self.client_address else ""
        if client_host not in ("127.0.0.1", "::1"):
            self._send_error_plain(HTTPStatus.FORBIDDEN, "Loopback only")
            return

        parsed = urlsplit(self.path)
        raw_path = unquote(parsed.path or "")
        # Expected: /p/<token>/<build_id>/<rel_path...>
        parts = raw_path.split("/", 4)
        if len(parts) < 4 or parts[0] != "" or parts[1] != "p":
            self._send_error_plain(HTTPStatus.FORBIDDEN, "Invalid preview prefix")
            return
        token = parts[2]
        build_id = parts[3]
        rel = parts[4] if len(parts) == 5 else ""
        if not secrets.compare_digest(token, self.server.preview_token):
            self._send_error_plain(HTTPStatus.FORBIDDEN, "Invalid preview token")
            return
        if not build_id:
            self._send_error_plain(HTTPStatus.NOT_FOUND, "Missing build id")
            return

        try:
            product = Product(self.server.project_root)
            build = product.get(build_id)
        except Exception:
            self._send_error_plain(HTTPStatus.NOT_FOUND, "Build not found")
            return

        try:
            if is_bundle(build.candidate):
                entry = build.candidate.entry_path()
                target_rel = entry if not rel or rel.endswith("/") else normalize_rel_path(rel)
                data, mime = build.candidate.read_file(target_rel)
                if target_rel == entry and self.server.inject_entry is not None:
                    html = data.decode("utf-8-sig")
                    data = self.server.inject_entry(html, entry).encode("utf-8")
                    mime = "text/html; charset=utf-8"
            else:
                target_rel = "index.html" if not rel or rel.endswith("/") else normalize_rel_path(rel)
                if target_rel != "index.html":
                    self._send_error_plain(HTTPStatus.NOT_FOUND, "Not found")
                    return
                html = build.candidate.read()
                if self.server.inject_entry is not None:
                    html = self.server.inject_entry(html, target_rel)
                data = html.encode("utf-8")
                mime = "text/html; charset=utf-8"
        except FileNotFoundError:
            self._send_error_plain(HTTPStatus.NOT_FOUND, "Asset not found")
            return
        except ValueError:
            self._send_error_plain(HTTPStatus.BAD_REQUEST, "Invalid asset path")
            return
        except Exception:
            self._send_error_plain(HTTPStatus.INTERNAL_SERVER_ERROR, "Preview load error")
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", OFFLINE_BUNDLE_CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_GET(self) -> None:
        self._handle(head_only=False)

    def do_HEAD(self) -> None:
        self._handle(head_only=True)


class PreviewServer:
    """Managed loopback preview server bound to 127.0.0.1:0 with per-session random token."""

    def __init__(
        self,
        root: Path,
        *,
        inject_html: Callable[[str], str] | None = None,
        inject_entry: Callable[[str, str], str] | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self._inject_entry = inject_entry or ((lambda html, _path: inject_html(html)) if inject_html else None)
        self.token = secrets.token_urlsafe(32)
        self._httpd: _LoopbackHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def port(self) -> int:
        if self._httpd is None:
            return 0
        return int(self._httpd.server_port)

    @property
    def origin(self) -> str:
        if self._httpd is None:
            return ""
        return f"http://127.0.0.1:{self.port}"

    @property
    def url_prefix(self) -> str:
        if self._httpd is None:
            return ""
        return f"http://127.0.0.1:{self.port}/p/{self.token}/"

    def set_root(self, root: Path) -> None:
        resolved = Path(root).resolve()
        with self._lock:
            self.root = resolved
            if self._httpd is not None:
                self._httpd.project_root = resolved

    def start(self) -> "PreviewServer":
        with self._lock:
            if self._httpd is not None:
                return self
            httpd = _LoopbackHTTPServer(self.root, self.token, inject_entry=self._inject_entry)
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.1},
                name="nxs-preview-server",
                daemon=True,
            )
            thread.start()
            self._httpd = httpd
            self._thread = thread
            return self

    def url_for(self, build_id: str, entry: str = "index.html") -> str:
        if self._httpd is None:
            self.start()
        clean_entry = normalize_rel_path(entry) if entry else "index.html"
        return f"{self.url_prefix}{build_id}/{quote(clean_entry)}"

    def close(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def __enter__(self) -> "PreviewServer":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.close()
