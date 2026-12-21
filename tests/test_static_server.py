import gzip
import http.client
import io
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout

from static_server import ServerError, make_server
from static_server.cli import main


class ServerFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "hello.txt"), "w", encoding="utf-8") as fh:
            fh.write("hello world")
        with open(os.path.join(self.root, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<h1>home</h1>")
        os.makedirs(os.path.join(self.root, "sub"))
        with open(os.path.join(self.root, "sub", "data.json"), "w", encoding="utf-8") as fh:
            fh.write('{"a":1}')
        self.server = make_server(directory=self.root, host="127.0.0.1", port=0,
                                  enable_gzip=True, enable_cors=True, cache_max_age=60)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        for _ in range(50):
            try:
                c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
                c.request("GET", "/")
                c.getresponse().read()
                c.close()
                break
            except (OSError, http.client.HTTPException):
                time.sleep(0.05)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def conn(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)

    def get(self, path, headers=None):
        c = self.conn()
        c.request("GET", path, headers=headers or {})
        resp = c.getresponse()
        body = resp.read()
        c.close()
        return resp, body

    def head(self, path, headers=None):
        c = self.conn()
        c.request("HEAD", path, headers=headers or {})
        resp = c.getresponse()
        body = resp.read()
        c.close()
        return resp, body


class TestBasic(ServerFixture):
    def test_get_file(self):
        resp, body = self.get("/hello.txt")
        self.assertEqual(resp.status, 200)
        self.assertEqual(body, b"hello world")
        self.assertEqual(resp.getheader("Content-Type"), "text/plain; charset=utf-8")
        self.assertEqual(resp.getheader("Content-Length"), "11")
        self.assertIn("bytes", resp.getheader("Accept-Ranges"))

    def test_head(self):
        resp, body = self.head("/hello.txt")
        self.assertEqual(resp.status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(resp.getheader("Content-Length"), "11")

    def test_404(self):
        resp, body = self.get("/nope.txt")
        self.assertEqual(resp.status, 404)

    def test_index_file(self):
        resp, body = self.get("/")
        self.assertEqual(resp.status, 200)
        self.assertIn(b"<h1>home</h1>", body)

    def test_directory_listing(self):
        os.remove(os.path.join(self.root, "index.html"))
        resp, body = self.get("/")
        self.assertEqual(resp.status, 200)
        self.assertIn(b"hello.txt", body)
        self.assertIn(b"sub/", body)

    def test_no_listing(self):
        os.remove(os.path.join(self.root, "index.html"))
        server = make_server(directory=self.root, host="127.0.0.1", port=0, allow_listing=False)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        time.sleep(0.1)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/")
        resp = c.getresponse()
        self.assertEqual(resp.status, 403)
        c.close()
        server.shutdown()
        server.server_close()
        t.join(timeout=2)

    def test_mime_json(self):
        resp, body = self.get("/sub/data.json")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "application/json")

    def test_query_string_ignored(self):
        resp, body = self.get("/hello.txt?foo=bar")
        self.assertEqual(resp.status, 200)
        self.assertEqual(body, b"hello world")

    def test_path_traversal(self):
        for path in ["/../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd",
                     "/sub/../../hello.txt"]:
            resp, body = self.get(path)
            self.assertIn(resp.status, (400, 403, 404), msg=path)

    def test_backslash_rejected(self):
        resp, body = self.get("/sub\\..\\hello.txt")
        self.assertIn(resp.status, (400, 403, 404))

    def test_methods(self):
        c = self.conn()
        c.request("POST", "/hello.txt")
        resp = c.getresponse()
        resp.read()
        self.assertEqual(resp.status, 405)
        c.close()
        c = self.conn()
        c.request("OPTIONS", "/hello.txt")
        resp = c.getresponse()
        resp.read()
        self.assertEqual(resp.status, 204)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "*")
        c.close()

    def test_range(self):
        resp, body = self.get("/hello.txt", headers={"Range": "bytes=0-4"})
        self.assertEqual(resp.status, 206)
        self.assertEqual(body, b"hello")
        self.assertEqual(resp.getheader("Content-Range"), "bytes 0-4/11")
        resp, body = self.get("/hello.txt", headers={"Range": "bytes=-3"})
        self.assertEqual(resp.status, 206)
        self.assertEqual(body, b"rld")
        resp, body = self.get("/hello.txt", headers={"Range": "bytes=6-"})
        self.assertEqual(resp.status, 206)
        self.assertEqual(body, b"world")
        resp, body = self.get("/hello.txt", headers={"Range": "bytes=100-200"})
        self.assertEqual(resp.status, 416)

    def test_conditional_etag(self):
        resp, body = self.get("/hello.txt")
        etag = resp.getheader("ETag")
        self.assertIsNotNone(etag)
        resp2, body2 = self.get("/hello.txt", headers={"If-None-Match": etag})
        self.assertEqual(resp2.status, 304)
        self.assertEqual(body2, b"")

    def test_conditional_modified_since(self):
        import email.utils
        future = email.utils.formatdate(time.time() + 1000)
        resp2, body2 = self.get("/hello.txt", headers={"If-Modified-Since": future})
        self.assertEqual(resp2.status, 304)
        past = email.utils.formatdate(time.time() - 100000)
        resp3, body3 = self.get("/hello.txt", headers={"If-Modified-Since": past})
        self.assertEqual(resp3.status, 200)

    def test_gzip(self):
        big = os.path.join(self.root, "big.txt")
        with open(big, "w", encoding="utf-8") as fh:
            fh.write("a" * 5000)
        resp, body = self.get("/big.txt", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Encoding"), "gzip")
        decompressed = gzip.decompress(body)
        self.assertEqual(len(decompressed), 5000)
        resp2, body2 = self.get("/big.txt")
        self.assertIsNone(resp2.getheader("Content-Encoding"))
        self.assertEqual(len(body2), 5000)

    def test_cors_preflight(self):
        c = self.conn()
        c.request("OPTIONS", "/hello.txt",
                  headers={"Origin": "http://example.com",
                           "Access-Control-Request-Method": "GET"})
        resp = c.getresponse()
        resp.read()
        self.assertEqual(resp.status, 204)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "*")
        c.close()


class TestMakeServerErrors(unittest.TestCase):
    def test_bad_directory(self):
        with self.assertRaises(ServerError):
            make_server(directory="/no/such/dir/xyz", port=0)


class TestCli(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_help(self):
        rc, out, err = self.run_cli(["--help"])
        self.assertIn("static-server", out + err)

    def test_bad_directory(self):
        rc, out, err = self.run_cli(["--directory", "/no/such/dir/xyz", "--port", "0"])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
