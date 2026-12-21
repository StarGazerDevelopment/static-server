"""Static HTTP file server with range requests, ETag and optional gzip."""
from __future__ import annotations

import datetime
import gzip
import http.server
import io
import mimetypes
import os
import socketserver
import sys
import time
import urllib.parse
from html import escape

MIME_FALLBACK = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".map": "application/json",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".txt": "text/plain; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".xml": "application/xml",
    ".csv": "text/csv; charset=utf-8",
}


class ServerError(ValueError):
    pass


class StaticHandler(http.server.SimpleHTTPRequestHandler):
    server_version = "static-server/1.0"
    protocol_version = "HTTP/1.1"

    # class-level configuration (set by make_server via handler factory)
    root = "."
    index_files = ["index.html", "index.htm"]
    allow_listing = True
    enable_gzip = False
    enable_cors = False
    cache_max_age = 3600

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=self.root, **kwargs)

    def do_GET(self):
        self._serve("GET")

    def do_HEAD(self):
        self._serve("HEAD")

    def do_OPTIONS(self):
        if self.enable_cors:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Range, If-None-Match, If-Modified-Since, Accept-Encoding")
            self.send_header("Access-Control-Max-Age", "86400")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_error(405, "Method Not Allowed")

    def do_POST(self):
        self.send_error(405, "Method Not Allowed")
    do_PUT = do_POST
    do_DELETE = do_POST
    do_PATCH = do_POST

    # ---- core ------------------------------------------------------------
    def _safe_path(self, raw_path):
        # returns (fs_path, is_dir_request) or (None, None) on traversal
        parsed = urllib.parse.urlsplit(raw_path)
        path = urllib.parse.unquote(parsed.path)
        # reject backslashes and null bytes
        if "\x00" in path or "\\" in path:
            return None
        # normalise
        parts = []
        for segment in path.split("/"):
            if segment in ("", "."):
                continue
            if segment == "..":
                return None
            parts.append(segment)
        rel = os.path.join(*parts) if parts else ""
        # resolve and ensure within root
        root = os.path.realpath(self.root)
        target = os.path.realpath(os.path.join(root, rel))
        try:
            common = os.path.commonpath([root, target])
        except ValueError:
            return None
        if common != root:
            return None
        return target, path

    def _serve(self, method):
        result = self._safe_path(self.path)
        if result is None:
            self.send_error(403, "Forbidden")
            return
        target, raw_path = result
        if not os.path.exists(target):
            self.send_error(404, "Not Found")
            return
        if os.path.isdir(target):
            # index file?
            for name in self.index_files:
                candidate = os.path.join(target, name)
                if os.path.isfile(candidate):
                    target = candidate
                    break
            else:
                if self.allow_listing:
                    self._serve_directory(target, method)
                    return
                self.send_error(403, "Forbidden")
                return
        self._serve_file(target, method, raw_path)

    def _mime_type(self, path):
        ext = os.path.splitext(path)[1].lower()
        if ext in MIME_FALLBACK:
            return MIME_FALLBACK[ext]
        mime, _ = mimetypes.guess_type(path)
        return mime or "application/octet-stream"

    def _etag(self, st):
        return f'W/"{st.st_size:x}-{int(st.st_mtime)}"'

    def _last_modified(self, st):
        return self.date_time_string(st.st_mtime)

    def _serve_file(self, path, method, raw_path):
        try:
            st = os.stat(path)
        except OSError:
            self.send_error(404, "Not Found")
            return
        if not os.path.isfile(path):
            self.send_error(404, "Not Found")
            return
        size = st.st_size
        mtime = st.st_mtime
        etag = self._etag(st)
        last_mod = self._last_modified(st)
        mime = self._mime_type(path)

        # conditional requests
        inm = self.headers.get("If-None-Match")
        if inm and (inm.strip() == "*" or etag in [v.strip() for v in inm.split(",")]):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", last_mod)
            self._cors_headers()
            self.end_headers()
            self._log(method, raw_path, 304, 0)
            return
        ims = self.headers.get("If-Modified-Since")
        if ims and not inm:
            try:
                import calendar
                import email.utils
                parsed = email.utils.parsedate(ims)
                if parsed is not None:
                    # parsedate returns a 9-tuple; only the first 6 fields matter
                    ims_time = calendar.timegm(parsed[:6])
                    if ims_time is not None and st.st_mtime <= ims_time + 1:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.send_header("Last-Modified", last_mod)
                        self._cors_headers()
                        self.end_headers()
                        self._log(method, raw_path, 304, 0)
                        return
            except (ValueError, OverflowError, TypeError):
                pass

        # range
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if range_header:
            if not range_header.startswith("bytes="):
                self.send_error(416, "Range Not Satisfiable")
                return
            spec = range_header[len("bytes="):].strip()
            if "," in spec:
                # multi-range not supported -> ignore range, serve whole
                spec = spec.split(",")[0].strip()
            if "-" not in spec:
                self.send_error(416, "Range Not Satisfiable")
                return
            left, right = spec.split("-", 1)
            try:
                if left == "":
                    # suffix range
                    suffix = int(right)
                    if suffix <= 0:
                        raise ValueError
                    start = max(0, size - suffix)
                    end = size - 1
                else:
                    start = int(left)
                    end = int(right) if right != "" else size - 1
            except ValueError:
                self.send_error(416, "Range Not Satisfiable")
                return
            if start < 0 or end < start or start >= size:
                self.send_error(416, "Range Not Satisfiable")
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                self._log(method, raw_path, 416, 0)
                return
            end = min(end, size - 1)
            partial = True

        # gzip negotiation
        accept_encoding = self.headers.get("Accept-Encoding", "")
        use_gzip = (self.enable_gzip and "gzip" in accept_encoding.lower()
                    and mime.startswith(("text/", "application/javascript",
                                         "application/json", "application/xml",
                                         "image/svg+xml")))

        if partial:
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            start, end = 0, size - 1
            length = size
            self.send_response(200)

        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", last_mod)
        if self.cache_max_age > 0:
            self.send_header("Cache-Control", f"public, max-age={self.cache_max_age}")
        else:
            self.send_header("Cache-Control", "no-cache")
        self._cors_headers()

        if method == "HEAD":
            self.send_header("Content-Length", str(length))
            if use_gzip and not partial:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            self._log(method, raw_path, 206 if partial else 200, 0)
            return

        # read body slice
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(length)

        if use_gzip and not partial:
            buf = io.BytesIO()
            with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
                gz.write(data)
            data = buf.getvalue()
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")

        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self._log(method, raw_path, 206 if partial else 200, len(data))

    def _serve_directory(self, path, method):
        # path is already the resolved directory
        entries = []
        try:
            names = sorted(os.listdir(path))
        except OSError:
            self.send_error(403, "Forbidden")
            return
        for name in names:
            full = os.path.join(path, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            is_dir = os.path.isdir(full)
            size = st.st_size if not is_dir else 0
            entries.append((name, is_dir, size))
        # build html
        rel = os.path.relpath(path, self.root)
        if rel == ".":
            rel = "/"
        else:
            rel = "/" + rel.replace(os.sep, "/") + "/"
        rows = []
        if rel != "/":
            rows.append('<li><a href="../">../</a></li>')
        for name, is_dir, size in entries:
            href = name + ("/" if is_dir else "")
            label = escape(name) + ("/" if is_dir else "")
            size_str = "-" if is_dir else _human_size(size)
            rows.append(f'<li><a href="{escape(href, quote=True)}">{label}</a>  {size_str}</li>')
        body = ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
                f"<title>Index of {escape(rel)}</title></head><body>"
                f"<h1>Index of {escape(rel)}</h1><ul>" + "".join(rows) +
                "</ul></body></html>").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors_headers()
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)
        self._log(method, self.path, 200, len(body) if method != "HEAD" else 0)

    def _cors_headers(self):
        if self.enable_cors:
            self.send_header("Access-Control-Allow-Origin", "*")

    def _log(self, method, path, status, nbytes):
        sys.stderr.write(f"{method} {path} -> {status} ({nbytes} bytes)\n")

    def log_message(self, *args):
        # suppress default stderr noise
        pass


def _human_size(size):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024:
            return f"{size} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def make_server(directory=".", host="0.0.0.0", port=8000, index_files=None,
                allow_listing=True, enable_gzip=False, enable_cors=False,
                cache_max_age=3600):
    root = os.path.realpath(directory)
    if not os.path.isdir(root):
        raise ServerError(f"not a directory: {directory}")
    if index_files is None:
        index_files = ["index.html", "index.htm"]

    class Handler(StaticHandler):
        pass

    Handler.root = root
    Handler.index_files = list(index_files)
    Handler.allow_listing = bool(allow_listing)
    Handler.enable_gzip = bool(enable_gzip)
    Handler.enable_cors = bool(enable_cors)
    Handler.cache_max_age = int(cache_max_age)

    httpd = socketserver.ThreadingTCPServer((host, port), Handler)
    httpd.allow_reuse_address = True
    return httpd
