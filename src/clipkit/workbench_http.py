"""Loopback HTTP adapter for the browser workbench."""

import json
import os
import re
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .workbench import BusyRun, InvalidRun, MissingRun, PageChoiceRequired, RunStorageError, Workbench
from .workbench_trim import BusyTrim, InvalidTrim, UnknownTrim

_ASSETS = Path(__file__).with_name("workbench_ui")
_PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/workbench.css": ("workbench.css", "text/css; charset=utf-8"),
    "/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
    "/workbench-trim.css": ("workbench-trim.css", "text/css; charset=utf-8"),
    "/workbench-trim.js": ("workbench-trim.js", "text/javascript; charset=utf-8"),
    "/workbench-history.css": ("workbench-history.css", "text/css; charset=utf-8"),
    "/workbench-history.js": ("workbench-history.js", "text/javascript; charset=utf-8"),
}
_RUN_ROUTE = re.compile(r"/api/runs/([0-9a-f]{32})")
_ACTION_ROUTE = re.compile(r"/api/runs/([0-9a-f]{32})/(stop|resume)")
_MEDIA_ROUTE = re.compile(r"/media/([0-9a-f]{32})/([0-9a-f]{32})\.mp4(/download)?")
_SOURCE_ROUTE = re.compile(r"/media/([0-9a-f]{32})/source/([0-9a-f]{32})\.mp4")
_EDIT_ROUTE = re.compile(r"/api/(source|trim)/([0-9a-f]{32})")
_POST_FIELDS = {
    "/api/run": {"link", "count"}, "/api/source": {"link"},
    "/api/trim": {"source_id", "source_ranges"},
}
_MAX_BODY_BYTES = 4096
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "media-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


class _Server(ThreadingHTTPServer):
    def __init__(self, workbench: Workbench, port: int):
        self.workbench = workbench
        super().__init__(("127.0.0.1", port), _Handler)
        self.authority = "127.0.0.1" if self.server_port == 80 else f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"


def create_server(workbench: Workbench, *, port: int = 8765) -> ThreadingHTTPServer:
    return _Server(workbench, port)


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def do_GET(self) -> None:
        if not self._allow():
            return
        if self.path == "/api/run":
            self._send_json(200, self.server.workbench.overview())
            return
        match = _RUN_ROUTE.fullmatch(self.path)
        if match:
            run = self.server.workbench.get_run(match[1])
            if run is None:
                self._send_json(404, {"error": "找不到此任务。"})
            else:
                self._send_json(200, {"run": run})
            return
        match = _EDIT_ROUTE.fullmatch(self.path)
        if match:
            kind, resource_id = match.groups()
            workbench = self.server.workbench
            try:
                if kind == "source":
                    result = {"source": workbench.trim_source(resource_id)}
                else:
                    result = {"edit": workbench.trim.edit(resource_id)}
            except UnknownTrim as exc:
                self._send_json(404, {"error": str(exc)})
            else:
                self._send_json(200, result)
            return
        if self.path in _PAGES:
            filename, content_type = _PAGES[self.path]
            self._send(200, content_type, (_ASSETS / filename).read_bytes())
            return
        match = _MEDIA_ROUTE.fullmatch(self.path)
        if match:
            run_id, clip_id, download = match.groups()
            path = self.server.workbench.media_path(run_id, clip_id)
            self._serve_mp4(path, f"clip-{clip_id[:8]}.mp4" if download else None)
            return
        match = _SOURCE_ROUTE.fullmatch(self.path)
        if match:
            self._serve_mp4(self.server.workbench.source_path(*match.groups()))
            return
        self._send_json(404, {"error": "找不到此剪辑台资源。"})

    do_HEAD = do_GET

    def do_POST(self) -> None:
        lengths = self.headers.get_all("Content-Length") or []
        if (
            len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
            or self.headers.get("Transfer-Encoding") is not None
        ):
            self._send_json(400, {"error": "无效的请求长度。"})
            return
        length = int(lengths[0])
        if length > _MAX_BODY_BYTES:
            self._send_json(413, {"error": "请求内容太大。"})
            return
        # Read bounded bodies before replying so a Windows TCP close does not
        # reset a connection with unread request bytes, even for rejected POSTs.
        body = self.rfile.read(length)
        if not self._allow():
            return
        action = _ACTION_ROUTE.fullmatch(self.path)
        fields = set() if action else _POST_FIELDS.get(self.path)
        if fields is None:
            self._send_json(404, {"error": "找不到此剪辑台资源。"})
            return
        if (
            len(self.headers.get_all("Content-Type") or []) != 1
            or self.headers.get_content_type() != "application/json"
        ):
            self._send_json(415, {"error": "需要 application/json。"})
            return
        try:
            if len(body) != length:
                raise ValueError
            payload = json.loads(body)
            if not isinstance(payload, dict) or set(payload) != fields:
                raise ValueError
        except (ValueError, RecursionError):
            self._send_json(400, {"error": "请求须为空对象。" if action else "请求字段不正确。"})
            return
        workbench = self.server.workbench
        try:
            if action:
                run_id, operation = action.groups()
                result = {"run": workbench.stop(run_id) if operation == "stop" else workbench.resume(run_id)}
            elif self.path == "/api/run":
                result = {"run": workbench.start(payload["link"], payload["count"])}
            elif self.path == "/api/source":
                result = {"source": workbench.prepare_source(payload["link"])}
            else:
                result = {"edit": workbench.trim.export(payload["source_id"], payload["source_ranges"])}
        except PageChoiceRequired as exc:
            self._send_json(422, {"pages": [asdict(page) for page in exc.pages], "error": str(exc)})
        except (InvalidRun, InvalidTrim) as exc:
            self._send_json(400, {"error": str(exc)})
        except (MissingRun, UnknownTrim) as exc:
            self._send_json(404, {"error": str(exc)})
        except (BusyRun, BusyTrim) as exc:
            self._send_json(409, {"error": str(exc)})
        except RunStorageError as exc:
            self._send_json(503, {"error": str(exc)})
        else:
            self._send_json(202, result)

    def _allow(self) -> bool:
        # Reject DNS rebinds and off-origin browser requests to the local service.
        origins = self.headers.get_all("Origin")
        fetch_site = self.headers.get_all("Sec-Fetch-Site")
        if (
            self.headers.get_all("Host") != [self.server.authority]
            or (origins is not None and origins != [self.server.origin])
            or (fetch_site is not None and fetch_site not in (["same-origin"], ["none"]))
        ):
            self._send_json(403, {"error": "仅允许从本机剪辑台访问。"})
            return False
        return True

    def _serve_mp4(self, path: Path | None, download_name: str | None = None) -> None:
        if path is None:
            self._send_json(404, {"error": "此媒体文件不可用。"})
            return
        try:
            media = path.open("rb")
        except OSError:
            self._send_json(404, {"error": "此媒体文件不可用。"})
            return
        with media:
            size = os.fstat(media.fileno()).st_size
            ranges = self.headers.get_all("Range") if self.command == "GET" else None
            if ranges is None:
                self._headers(200, "video/mp4", size)
                start, length = 0, size
            else:
                bounds = _parse_range(ranges[0], size) if len(ranges) == 1 else None
                if bounds is None:
                    self._headers(416, "video/mp4", 0)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                start, end = bounds
                length = end - start + 1
                self._headers(206, "video/mp4", length)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            if download_name:
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.end_headers()
            if self.command == "HEAD":
                return
            media.seek(start)
            while length > 0 and (block := media.read(min(length, 256 * 1024))):
                self.wfile.write(block)
                length -= len(block)

    def _send_json(self, status: int, data: dict) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode())

    def _send(self, status: int, content_type: str, data: bytes) -> None:
        self._headers(status, content_type, len(data))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _headers(self, status: int, content_type: str, length: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def log_message(self, *_args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            # Navigation/seek can close a response without affecting the run.
            pass


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", header, re.IGNORECASE)
    if not match or size == 0:
        return None
    first, last = match.groups()
    if not first:
        suffix = int(last or "0")
        return (max(0, size - suffix), size - 1) if suffix else None
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    return (start, end) if start <= end else None
