# static-server

Zero-dependency **static HTTP file server** (Python 3.8+ stdlib only): a
hardened `http.server` with directory listings, correct MIME types, HTTP
range requests (206 Partial Content), conditional requests (`ETag`,
`Last-Modified`, `If-None-Match`, `If-Modified-Since` → 304), optional
on-the-fly gzip for text types, path-traversal protection, configurable
index files, CORS headers, request logging, and a CLI.

## Usage

```bash
python -m static_server --directory ./public --port 8000
python -m static_server --directory ./public --port 8080 --bind 127.0.0.1 --cors
python -m static_server --directory ./public --gzip --index index.html,index.htm
```

```python
from static_server import StaticHandler, make_server

server = make_server(directory="./public", host="127.0.0.1", port=8000, gzip=True, cors=True)
server.serve_forever()
```

## Features

- **`StaticHandler`** (subclass of `http.server.SimpleHTTPRequestHandler`):
  - Serves files under a configured root; `..`, absolute paths and URL-encoded
    traversal (`%2e%2e`, `%2f`) are rejected with 403.
  - `HEAD` and `GET`; `POST`/`PUT`/`DELETE` → 405.
  - Directory requests serve the first existing index file
    (default `index.html`, `index.htm`); otherwise a plain HTML directory
    listing with escaped names and sizes.
  - MIME types from `mimetypes` plus a built-in fallback table for common
    web assets (`.js .mjs .css .json .svg .wasm .map .webp .avif`).
  - `Range: bytes=start-end` → `206 Partial Content` with
    `Content-Range`; unsatisfiable ranges → 416; multi-range not supported
    (returns the whole file with a warning header).
  - `ETag` (weak, size-mtime based) and `Last-Modified`; `If-None-Match`
    and `If-Modified-Since` → 304 Not Modified (no body).
  - Optional gzip (`--gzip`): compresses text-like responses when the client
    sends `Accept-Encoding: gzip`, sets `Content-Encoding: gzip` and
    `Vary: Accept-Encoding`.
  - `--cors` adds `Access-Control-Allow-Origin: *` and handles `OPTIONS`
    preflight with allowed methods/headers.
  - Query strings are ignored for file resolution; trailing slashes handled.
  - Request log line: `METHOD path -> status (bytes)`.

## CLI

- `--directory DIR` (default `.`), `--port PORT` (default `8000`),
  `--bind HOST` (default `0.0.0.0`), `--index NAMES` (comma list),
  `--cors`, `--gzip`, `--no-listing` (403 on directory without index),
  `--cache-max-age SECONDS` (default `0` → `no-cache`? Actually default 3600
  for static assets; 0 disables `Cache-Control` max-age), `--quiet`.

## Honest scope

- Single-process threaded server (`ThreadingHTTPServer`); no TLS (put behind a
  reverse proxy or use `stunnel`), no HTTP/2, no WebSocket.
- No authentication, no upload endpoint, no virtual hosts, no rewrite rules.
- Range requests support a single byte range only; multipart/byteranges not
  implemented.
- gzip is computed per request (no caching of compressed bytes); fine for
  small files, not for high-traffic large assets.
- Directory listing HTML is minimal and not styled; filenames are HTML-escaped.
- `ETag` is weak and based on size+mtime (mtime resolution is filesystem
  dependent); not suitable as a strong validator for byte-range caching.
- No rate limiting or request size limits beyond what the stdlib provides.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests spin up an in-process server on an ephemeral port and exercise: GET file
content and status, HEAD, 404, path traversal (raw `..`, encoded, absolute),
directory index, directory listing, MIME types, query string, Range request
(206 + Content-Range + body slice), unsatisfiable range (416), conditional
304 via If-None-Match and If-Modified-Since, OPTIONS preflight with CORS,
gzip negotiation, no-listing 403, and CLI `--help`/argument parsing.

## License

MIT
