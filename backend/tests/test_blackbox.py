"""Black box: the server as a separate process, reached only over HTTP. Restarts and hostile requests."""
import io
import os
import random
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import requests
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent


def png(size=(300, 200), text="Date: 01/04/2025"):
    page = Image.new("RGB", size, "white")
    ImageDraw.Draw(page).text((20, 20), text, fill="black")
    buf = io.BytesIO()
    page.save(buf, "PNG")
    return buf.getvalue()


class Server:
    def __init__(self, data_dir):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.log = open(os.path.join(data_dir, "server.log"), "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(port)], cwd=ROOT,
                                     env={**os.environ, "FORGEGUARD_DATA_DIR": data_dir}, stdout=self.log, stderr=self.log)
        for _ in range(1200):
            if self.proc.poll() is not None:
                raise RuntimeError("the server exited")
            try:
                requests.get(self.url + "/health", timeout=1)
                return
            except requests.ConnectionError:
                time.sleep(0.1)
        raise RuntimeError("the server did not start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(30)
        self.log.close()


def setUpModule():
    global tmp, server, head
    tmp = tempfile.TemporaryDirectory()
    server = Server(tmp.name)
    data = {"email": "bb@example.com", "password": "black box pass"}
    requests.post(server.url + "/auth/register", data=data).raise_for_status()
    head = {"Authorization": "Bearer " + requests.post(server.url + "/auth/login", data=data).json()["token"]}


def tearDownModule():
    server.stop()
    tmp.cleanup()


def call(method, path, **kw):
    kw.setdefault("headers", head)
    return requests.request(method, server.url + path, timeout=120, **kw)


def upload(data, doc_type="legal", **form):
    return call("POST", "/documents", files={"file": ("p.png", data)}, data={"doc_type": doc_type, **form})


class Restart(unittest.TestCase):
    def test_accounts_results_and_ledger_survive_a_restart(self):
        global server
        doc = upload(png()).json()
        server.stop()
        server = Server(tmp.name)
        got = call("GET", f"/documents/{doc['document_id']}/verification")  # the old token still works
        self.assertEqual(got.json()["final_score"], doc["score"])
        again = upload(png()).json()
        self.assertEqual(again["ledger_block"]["block_index"], doc["ledger_block"]["block_index"] + 1)
        self.assertEqual(again["score"], doc["score"])  # the same page scores the same


class Hostile(unittest.TestCase):
    ROUTES = ("/health", "/auth/register", "/auth/login", "/signatures", "/documents", "/documents/batch",
              "/verifications", "/analytics/summary", "/admin/audit-log", "/admin/ledger/verify",
              "/documents/x/verification", "/documents/x/report.pdf", "/nothing", "/assets/x", "/assets/..%2f..%2fREADME.md")

    def test_no_method_on_any_route_is_a_500(self):
        for path in self.ROUTES:
            for method in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
                self.assertLess(call(method, path).status_code, 500, f"{method} {path}")

    def test_junk_in_every_field(self):
        junk = ["", " ", "\x00", "a\x00b", "'\"<>;--", "%s%n", "ü" * 5000, "../" * 50, "null", "-1", "\r\nX: y"]
        for value in junk:
            for path, fields in (("/auth/register", ("email", "password")), ("/auth/login", ("email", "password"))):
                r = call("POST", path, data={f: value for f in fields})
                self.assertLess(r.status_code, 500, (path, value[:20]))
            self.assertLess(upload(png(), value).status_code, 500, value[:20])
            self.assertLess(upload(png(), signer_id=value).status_code, 500, value[:20])
            r = call("POST", "/signatures", data={"signer_id": value}, files={"image": ("s.png", png())})
            self.assertLess(r.status_code, 500, value[:20])

    def test_damaged_files(self):
        rng = random.Random(7)
        seeds = []
        for fmt in ("PNG", "JPEG", "TIFF", "GIF", "BMP", "WEBP", "PPM"):
            buf = io.BytesIO()
            Image.open(io.BytesIO(png((64, 48)))).save(buf, fmt)
            seeds.append(buf.getvalue())
        for i in range(350):
            data = bytearray(seeds[i % len(seeds)])
            for _ in range(rng.randint(1, 8)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            if rng.random() < 0.4:
                data = data[: rng.randrange(1, len(data))]
            r = upload(bytes(data))
            self.assertIn(r.status_code, (200, 400, 413), f"file {i}: {r.text[:200]}")

    def test_a_small_file_with_a_huge_page_is_refused(self):
        buf = io.BytesIO()
        Image.new("1", (9000, 9000), 1).save(buf, "PNG")  # 81 megapixels in a few kilobytes
        self.assertEqual(upload(buf.getvalue()).status_code, 413)

    def test_the_server_is_still_well(self):
        self.assertEqual(call("GET", "/health").json(), {"status": "ok"})
        self.assertEqual(upload(png()).status_code, 200)
