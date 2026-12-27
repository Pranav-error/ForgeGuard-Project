"""HTTP tests against a real uvicorn server on 127.0.0.1, with a throwaway data directory.

    python3 -m unittest discover -s tests -t .

Every document is generated here; no real document or dataset is needed.
"""
import functools
import hashlib
import io
import os
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

import requests
import uvicorn
from PIL import Image, ImageDraw, ImageFont

_tmp = tempfile.TemporaryDirectory()
os.environ["FORGEGUARD_DATA_DIR"] = _tmp.name  # read by api.main at import time
os.environ["FORGEGUARD_REGISTER_LIMIT"] = "10000"  # every test registers from 127.0.0.1

from api import auth, db, main  # noqa: E402
from api.validation import MAX_UPLOAD_BYTES  # noqa: E402

PASSWORD = "correct horse"


def setUpModule():
    global server, thread, BASE
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=0, log_level="critical"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 120
    while not server.started:
        if not thread.is_alive() or time.time() > deadline:
            raise RuntimeError("the API server did not start")
        time.sleep(0.05)
    BASE = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]


def tearDownModule():
    server.should_exit = True
    thread.join()
    _tmp.cleanup()


def png(*lines: str, size=(500, 420)) -> bytes:
    page = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(page)
    for i, line in enumerate(lines):
        draw.text((40, 50 + 60 * i), line, fill=(0, 0, 0), font=ImageFont.load_default(size=24))
    buf = io.BytesIO()
    page.save(buf, "PNG")
    return buf.getvalue()


def huge_png() -> bytes:
    """A valid header claiming 30000x30000 pixels in a file of under 100 bytes."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", 30000, 30000, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")


def add_user(email: str, role: str = "verifier", password_hash: str | None = None) -> None:
    with db.session(main.DB_PATH) as conn:
        if db.get_user_by_email(conn, email) is None:
            db.add_user(conn, email, password_hash or auth.hash_password(PASSWORD), role)


def stored_hash(email: str) -> str:
    with db.session(main.DB_PATH) as conn:
        return db.get_user_by_email(conn, email)["password_hash"]


def login(email: str, password: str = PASSWORD) -> requests.Response:
    return requests.post(f"{BASE}/auth/login", data={"email": email, "password": password})


def headers(email: str, role: str = "verifier") -> dict:
    add_user(email, role)
    return {"Authorization": f"Bearer {login(email).json()['token']}"}


def upload(head: dict, data: bytes, doc_type: str = "identity", **form) -> requests.Response:
    return requests.post(f"{BASE}/documents", headers=head, files={"file": ("page.png", data)},
                         data={"doc_type": doc_type, **form})


class AuthTest(unittest.TestCase):
    def test_register_login_and_use_the_token_at_once(self):
        # the token has to be committed before the login answer reaches the client; the slow
        # commit makes the wrong order fail every time instead of now and then
        class SlowCommit(sqlite3.Connection):
            def commit(self):
                time.sleep(0.3)
                super().commit()

        slow = functools.partial(sqlite3.connect, factory=SlowCommit)
        with mock.patch.object(sqlite3, "connect", slow):
            form = {"email": "new@example.com", "password": PASSWORD}
            r = requests.post(f"{BASE}/auth/register", data=form)
            self.assertEqual((r.status_code, r.json()["role"]), (200, "verifier"))
            r = requests.post(f"{BASE}/auth/login", data=form)
            self.assertEqual(r.status_code, 200)
            head = {"Authorization": f"Bearer {r.json()['token']}"}
            self.assertEqual(requests.get(f"{BASE}/verifications", headers=head).status_code, 200)

    def test_duplicate_registration_and_role_escalation(self):
        form = {"email": "dup@example.com", "password": PASSWORD, "role": "admin"}
        self.assertEqual(requests.post(f"{BASE}/auth/register", data=form).json()["role"], "verifier")
        self.assertEqual(requests.post(f"{BASE}/auth/register", data=form).status_code, 409)

    def test_bad_credentials(self):
        add_user("known@example.com")
        self.assertEqual(login("known@example.com", "wrong").status_code, 401)
        self.assertEqual(login("unknown@example.com").status_code, 401)

    def test_passwords_are_salted_and_slow(self):
        first, second = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("scrypt$"))
        self.assertTrue(auth.verify_password(PASSWORD, first))
        self.assertFalse(auth.verify_password(PASSWORD + "x", first))
        self.assertFalse(auth.verify_password("", first))

    def test_old_sha256_account_is_rehashed_at_login(self):
        old = hashlib.sha256(PASSWORD.encode()).hexdigest()
        add_user("old@example.com", password_hash=old)
        self.assertEqual(login("old@example.com", "wrong").status_code, 401)
        self.assertEqual(login("old@example.com", old).status_code, 401)  # the digest is not a password
        self.assertEqual(stored_hash("old@example.com"), old)
        self.assertEqual(login("old@example.com").status_code, 200)
        upgraded = stored_hash("old@example.com")
        self.assertTrue(upgraded.startswith("scrypt$"))
        self.assertEqual(login("old@example.com").status_code, 200)
        self.assertEqual(stored_hash("old@example.com"), upgraded)


class AccessTest(unittest.TestCase):
    PUBLIC = {"/health", "/auth/register", "/auth/login", "/{full_path}",
              "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
    PER_DOCUMENT = ("verification", "heatmap", "report.pdf", "anchor", "file")

    @classmethod
    def setUpClass(cls):
        cls.owner = headers("owner@example.com")
        cls.other = headers("other@example.com")
        cls.admin = headers("boss@example.com", "admin")
        cls.document_id = upload(cls.owner, png("Date: 15/03/2025", "ID: AB987654")).json()["document_id"]

    def get(self, path, head=None):
        return requests.get(BASE + path, headers=head)

    def test_every_other_route_needs_a_token(self):
        # reads the live route list, so a new route without a login check fails here
        checked = 0
        for path, methods in requests.get(f"{BASE}/openapi.json").json()["paths"].items():
            if path in self.PUBLIC:
                continue
            for method in methods:
                url = BASE + path.replace("{document_id}", self.document_id)
                form = {"data": {"doc_type": "identity", "signer_id": "x"}, "files": {"file": b"x", "files": b"x"}}
                r = requests.request(method, url, **(form if method == "post" else {}))
                self.assertEqual(r.status_code, 401, f"{method} {path}")
                checked += 1
        self.assertGreaterEqual(checked, 11)
        self.assertEqual(self.get("/verifications", {"Authorization": "Bearer nope"}).status_code, 401)

    def test_only_owner_and_admin_read_a_document(self):
        for name in self.PER_DOCUMENT:
            path = f"/documents/{self.document_id}/{name}"
            self.assertEqual(self.get(path, self.owner).status_code, 200, name)
            self.assertEqual(self.get(path, self.admin).status_code, 200, name)
            denied = self.get(path, self.other)
            self.assertEqual(denied.status_code, 404, name)
            unknown = self.get(f"/documents/no-such-id/{name}", self.other)
            self.assertEqual((denied.status_code, denied.text), (unknown.status_code, unknown.text), name)

    def test_history_and_analytics_are_per_user(self):
        self.assertIn(self.document_id, self.get("/verifications", self.owner).text)
        self.assertEqual(self.get("/verifications", self.other).json(), [])
        self.assertEqual(self.get("/analytics/summary", self.other).json()["total"], 0)

    def test_admin_routes(self):
        for path in ("/admin/audit-log", "/admin/ledger/verify"):
            self.assertEqual(self.get(path, self.owner).status_code, 403)
            self.assertEqual(self.get(path, self.admin).status_code, 200)


class UploadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.head = headers("uploader@example.com")
        cls.page = png("Date: 15/03/2025")

    def test_broken_files_are_a_400(self):
        broken = {
            "empty": b"",
            "text": b"not an image",
            "truncated": self.page[: len(self.page) // 2],
            "header only": self.page[:33],
            "decompression bomb": huge_png(),
            "corrupt header value": b"P6 60 6x 255\n" + bytes(100),  # ValueError inside PIL
        }
        for name, data in broken.items():
            with self.subTest(name):
                self.assertEqual(upload(self.head, data).status_code, 400)

    def test_size_limit_is_exact(self):
        # bytes after the PNG's end marker are ignored by the decoder
        fits = self.page + b"\0" * (MAX_UPLOAD_BYTES - len(self.page))
        self.assertEqual(upload(self.head, fits).status_code, 200)
        self.assertEqual(upload(self.head, fits + b"\0").status_code, 413)

    def test_unknown_doc_type(self):
        self.assertEqual(upload(self.head, self.page, "passport").status_code, 400)

    def test_batch_isolates_a_broken_file(self):
        r = requests.post(f"{BASE}/documents/batch", headers=self.head, data={"doc_type": "identity"},
                          files=[("files", ("ok.png", self.page)), ("files", ("bad.png", b"junk"))])
        ok, bad = r.json()
        self.assertEqual(r.status_code, 200)
        self.assertIn("label", ok)
        self.assertIn("error", bad)

    def test_files_are_deleted_after_the_retention_period(self):
        old, new = (upload(self.head, self.page).json()["document_id"] for _ in range(2))
        day = 86400
        for document, age in ((old, main.RETENTION_DAYS + 1), (new, main.RETENTION_DAYS - 1)):
            for path in (main.UPLOADS / document, main.STORAGE / f"{document}.png"):
                os.utime(path, (time.time() - age * day,) * 2)
        upload(self.head, self.page)
        for name in ("file", "heatmap"):
            self.assertEqual(requests.get(f"{BASE}/documents/{old}/{name}", headers=self.head).status_code, 404)
            self.assertEqual(requests.get(f"{BASE}/documents/{new}/{name}", headers=self.head).status_code, 200)
        for name in ("verification", "anchor", "report.pdf"):  # the result outlives the document
            self.assertEqual(requests.get(f"{BASE}/documents/{old}/{name}", headers=self.head).status_code, 200)


class EndToEndTest(unittest.TestCase):
    def test_invoice(self):
        head = headers("e2e@example.com")
        page = png("Date: 01/04/2025", "Net: $200.00", "Tax: $20.00", "Total: $220.00")
        signature = {"image": ("sig.png", png("Jane", size=(128, 128)))}
        r = requests.post(f"{BASE}/signatures", headers=head, data={"signer_id": "jane"}, files=signature)
        self.assertEqual(r.status_code, 200)

        result = upload(head, page, "invoice").json()
        self.assertEqual(result["ocr_fields"],
                         {"total": "220.00", "net": "200.00", "tax": "20.00", "date": "01/04/2025"})
        self.assertEqual(result["sub_scores"]["ocr"], 100)
        self.assertIsNone(result["sub_scores"]["signature"])  # no signer_id given
        self.assertIn("missing evidence: signature", result["reason"])
        for name in ("tamper", "anomaly"):
            self.assertIn(result["sub_scores"][name], range(101))

        stored = requests.get(f"{BASE}/documents/{result['document_id']}/verification", headers=head).json()
        self.assertEqual((stored["final_score"], stored["label"]), (result["score"], result["label"]))
        heatmap = requests.get(BASE + result["heatmap_url"], headers=head)
        self.assertEqual(Image.open(io.BytesIO(heatmap.content)).size, (512, 430))  # the page's shape, 500x420
        original = requests.get(f"{BASE}/documents/{result['document_id']}/file", headers=head)
        self.assertEqual(original.content, page)
        self.assertEqual(original.headers["Content-Type"], "application/octet-stream")
        report = requests.get(f"{BASE}/documents/{result['document_id']}/report.pdf", headers=head)
        self.assertTrue(report.content.startswith(b"%PDF"))
        anchor = requests.get(f"{BASE}/documents/{result['document_id']}/anchor", headers=head).json()
        self.assertEqual(anchor["block_hash"], result["ledger_block"]["block_hash"])

        wrong = upload(head, png("Date: 01/04/2025", "Net: $200.00", "Tax: $20.00", "Total: $500.00"), "invoice")
        self.assertEqual(wrong.json()["sub_scores"]["ocr"], 50)

    def test_ledger_reports_an_edited_block(self):
        head, admin = headers("e2e@example.com"), headers("boss@example.com", "admin")
        index = upload(head, png("Date: 01/04/2025")).json()["ledger_block"]["block_index"]
        upload(head, png("Date: 02/04/2025"))
        verify = lambda: requests.get(f"{BASE}/admin/ledger/verify", headers=admin).json()  # noqa: E731
        self.assertTrue(verify()["valid"])

        conn = sqlite3.connect(main.DB_PATH)
        self.addCleanup(conn.close)
        select = "SELECT document_hash FROM ledger_blocks WHERE block_index = ?"
        original = conn.execute(select, (index,)).fetchone()[0]
        for value, expected in (("0" * 64, (False, index)), (original, (True, None))):
            conn.execute("UPDATE ledger_blocks SET document_hash = ? WHERE block_index = ?", (value, index))
            conn.commit()
            result = verify()
            self.assertEqual((result["valid"], result["broken_at"]), expected)


class LedgerTest(unittest.TestCase):
    """db.py alone, on a database in memory."""

    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.user = db.add_user(self.conn, "a@example.com", "x")

    def verification(self):
        document = db.add_document(self.conn, self.user, "identity", "a" * 64)
        verification = db.add_verification(self.conn, document, {
            "score": 43, "label": "Suspicious", "reason": "lowest-confidence check: tamper",
            "sub_scores": {"signature": None, "tamper": 33, "ocr": 100, "anomaly": 0}})
        return db.add_block(self.conn, document, verification, "a" * 64)

    def check(self):
        result = db.verify_chain(self.conn)
        return result["valid"], result["broken_at"]

    def test_an_edited_result_is_found(self):
        blocks = [self.verification() for _ in range(3)]
        self.assertEqual(self.check(), (True, None))
        edits = {"verifications": {"final_score": 94, "label": "Genuine", "reason_text": "", "tamper_sub_score": 100,
                                   "signature_sub_score": 90, "created_at": "2026-01-01"},
                 "documents": {"doc_type": "invoice", "sha256_hash": "b" * 64, "uploaded_by": "x"}}
        for table, columns in edits.items():
            row_id = blocks[1]["verification_id" if table == "verifications" else "document_id"]
            for column, value in columns.items():
                with self.subTest(column):
                    old = self.conn.execute(f"SELECT {column} FROM {table} WHERE id = ?", (row_id,)).fetchone()[0]
                    self.conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (value, row_id))
                    self.assertEqual(self.check(), (False, 1))
                    self.conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (old, row_id))
                    self.assertEqual(self.check(), (True, None))

    def test_a_deleted_result_or_block_is_found(self):
        blocks = [self.verification() for _ in range(3)]
        self.conn.execute("DELETE FROM ledger_blocks WHERE block_index = 2")
        self.assertEqual(self.check(), (False, 2))
        self.conn.execute("DELETE FROM verifications WHERE id = ?", (blocks[0]["verification_id"],))
        self.assertEqual(self.check(), (False, 0))

    def test_a_database_from_before_the_record_hash_stays_valid(self):
        path = os.path.join(_tmp.name, "old.db")
        with db.session(path) as conn:
            self.conn, self.user = conn, db.add_user(conn, "a@example.com", "x")
            with mock.patch.object(db, "_record_hash", return_value=""):
                self.verification()
            conn.execute("ALTER TABLE ledger_blocks DROP COLUMN record_hash")
        with db.session(path) as conn:
            self.conn = conn
            self.assertEqual(self.check(), (True, None))
            self.verification()
            self.assertEqual(self.check(), (True, None))


if __name__ == "__main__":
    unittest.main()
