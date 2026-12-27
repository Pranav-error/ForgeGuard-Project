"""More edge cases: accounts, signatures, access between users, ledger tampering, reports, retention."""
import contextlib
import io
import os
import sqlite3
import tempfile
import time
import unittest

import requests
from PIL import Image, ImageDraw

from . import test_api as t  # first: it sets the data directory
from api import auth, db, main
from api.validation import MAX_UPLOAD_BYTES
from ledger import GENESIS_HASH, make_block, verify_links

from .test_edge import image, setUpModule, tearDownModule  # noqa: F401


def scribble(seed=0):
    page = Image.new("L", (300, 120), 255)
    draw = ImageDraw.Draw(page)
    draw.line([(20 + 25 * i, 60 + (35 if (i + seed) % 2 else -35)) for i in range(11)], fill=0, width=4)
    buf = io.BytesIO()
    page.save(buf, "PNG")
    return buf.getvalue()


def get(path, head=None):
    return requests.get(t.BASE + path, headers=head)


def post(path, head=None, **kw):
    return requests.post(t.BASE + path, headers=head, **kw)


class Accounts(unittest.TestCase):
    def test_passwords(self):
        for password in ("a" * 10000, "pässwörd ✓ 密码", "  spaces  ", "'; DROP TABLE users; --", "a$b$c"):
            stored = auth.hash_password(password)
            self.assertTrue(auth.verify_password(password, stored))
            self.assertFalse(auth.verify_password(password + "x", stored))
        self.assertNotEqual(auth.hash_password("same"), auth.hash_password("same"))

    def test_sql_in_the_email_is_only_text(self):
        data = {"email": "x' OR '1'='1", "password": "whatever-long"}
        self.assertEqual(post("/auth/login", data=data).status_code, 401)

    def test_password_length(self):
        for password, code in (("1234567", 400), ("12345678", 200)):
            data = {"email": f"len{len(password)}@example.com", "password": password}
            self.assertEqual(post("/auth/register", data=data).status_code, code)

    def test_empty_fields(self):
        for data in ({}, {"email": "e@example.com"}, {"password": "x"}, {"email": "", "password": ""}):
            self.assertIn(post("/auth/register", data=data).status_code, (400, 422), data)

    def test_two_logins_both_work_and_a_role_cannot_be_chosen(self):
        data = {"email": "two@example.com", "password": t.PASSWORD, "role": "admin"}
        self.assertEqual(post("/auth/register", data=data).json()["role"], "verifier")
        tokens = [post("/auth/login", data=data).json()["token"] for _ in range(2)]
        self.assertNotEqual(*tokens)
        for token in tokens:
            head = {"Authorization": f"Bearer {token}"}
            self.assertEqual(get("/verifications", head).status_code, 200)
            self.assertEqual(get("/admin/ledger/verify", head).status_code, 403)


class Access(unittest.TestCase):
    ROUTES = ("verification", "report.pdf", "heatmap", "file", "anchor")

    def test_each_document_route_for_owner_stranger_admin_and_nobody(self):
        owner, other = t.headers("own@example.com"), t.headers("other@example.com")
        admin = t.headers("boss3@example.com", "admin")
        doc = t.upload(owner, image(), "legal").json()["document_id"]
        for route in self.ROUTES:
            path = f"/documents/{doc}/{route}"
            self.assertEqual(get(path, owner).status_code, 200, route)
            self.assertEqual(get(path, admin).status_code, 200, route)
            self.assertEqual(get(path, other).status_code, 404, route)
            self.assertEqual(get(path).status_code, 401, route)
        self.assertEqual(get("/verifications", other).json(), [])
        self.assertEqual(get("/analytics/summary", other).json()["total"], 0)

    def test_an_empty_history(self):
        got = get("/analytics/summary", t.headers("new@example.com")).json()
        self.assertEqual((got["total"], got["avg_score"], len(got["daily"])), (0, None, 14))


class Signatures(unittest.TestCase):
    def test_register_and_verify(self):
        head = t.headers("sig@example.com")
        data = {"signer_id": "Ramesh K / ರಮೇಶ್"}
        self.assertEqual(post("/signatures", head, data=data, files={"image": ("s.png", scribble())}).status_code, 200)
        same = t.upload(head, scribble(), "legal", **{"signer_id": data["signer_id"]}).json()
        self.assertIsNotNone(same["sub_scores"]["signature"])
        self.assertIn(same["sub_scores"]["signature"], range(101))

    def test_another_account_cannot_supply_the_reference(self):
        owner, forger = t.headers("sig@example.com"), t.headers("forger@example.com")
        data = {"signer_id": "principal"}
        post("/signatures", forger, data=data, files={"image": ("s.png", scribble(1))})
        got = t.upload(owner, scribble(1), "legal", signer_id="principal").json()
        self.assertIsNone(got["sub_scores"]["signature"])
        post("/signatures", owner, data=data, files={"image": ("s.png", scribble())})
        self.assertIsNotNone(t.upload(owner, scribble(), "legal", signer_id="principal").json()["sub_scores"]["signature"])

    def test_an_old_database_gets_the_owner_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            with contextlib.closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE signatures (id TEXT PRIMARY KEY, signer_id TEXT NOT NULL, embedding TEXT NOT NULL, created_at TEXT NOT NULL)")
                conn.execute("INSERT INTO signatures VALUES ('1', 'p', '[]', 'then')")
                conn.commit()
            with db.session(path) as conn:
                self.assertEqual(db.get_references(conn, "someone", "p"), [])

    def test_nothing_to_compare_with(self):
        head = t.headers("sig@example.com")
        unknown = t.upload(head, scribble(), "legal", signer_id="never registered").json()
        self.assertIsNone(unknown["sub_scores"]["signature"])
        self.assertNotEqual(unknown["label"], "Genuine")
        post("/signatures", head, data={"signer_id": "blank"}, files={"image": ("s.png", scribble(1))})
        blank = t.upload(head, image(), "legal", signer_id="blank").json()
        self.assertIsNone(blank["sub_scores"]["signature"])

    def test_bad_registrations(self):
        head = t.headers("sig@example.com")
        self.assertEqual(post("/signatures", head, data={"signer_id": "a"}).status_code, 400)
        for data, code in ((b"", 400), (b"not an image", 400), (b"x" * (MAX_UPLOAD_BYTES + 1), 413)):
            r = post("/signatures", head, data={"signer_id": "a"}, files={"image": ("s.png", data)})
            self.assertEqual(r.status_code, code)
        self.assertEqual(post("/signatures", data={"signer_id": "a"}, files={"image": ("s.png", scribble())}).status_code, 401)


class Files(unittest.TestCase):
    def test_hostile_file_names(self):
        head = t.headers("names@example.com")
        for name in ("../../etc/passwd.png", "<script>.png", "नाम ✓.png", "a" * 300 + ".png", ""):
            r = post("/documents", head, data={"doc_type": "legal"}, files={"file": (name, image())})
            self.assertLess(r.status_code, 500, name)
            if r.status_code == 200:
                self.assertTrue((main.UPLOADS / r.json()["document_id"]).is_file())

    def test_a_batch_of_only_broken_files_records_nothing(self):
        head = t.headers("broken@example.com")
        files = [("files", ("a.png", b"")), ("files", ("b.png", b"junk")), ("files", ("c.png", image()[:40]))]
        got = post("/documents/batch", head, data={"doc_type": "legal"}, files=files).json()
        self.assertEqual([("error" in r) for r in got], [True] * 3)
        self.assertEqual(get("/verifications", head).json(), [])

    def test_the_report_opens_for_every_type_and_after_the_files_are_gone(self):
        head = t.headers("report@example.com")
        for doc_type in ("identity", "certificate", "invoice", "legal"):
            doc = t.upload(head, image(), doc_type).json()["document_id"]
            self.assertTrue(get(f"/documents/{doc}/report.pdf", head).content.startswith(b"%PDF"))
        old = time.time() - (main.RETENTION_DAYS + 1) * 86400
        for path in (main.UPLOADS / doc, main.STORAGE / f"{doc}.png"):
            os.utime(path, (old, old))
        main.delete_old_files()
        self.assertEqual(get(f"/documents/{doc}/file", head).status_code, 404)
        self.assertEqual(get(f"/documents/{doc}/heatmap", head).status_code, 404)
        self.assertIsNone(get(f"/documents/{doc}/verification", head).json()["heatmap_url"])
        self.assertTrue(get(f"/documents/{doc}/report.pdf", head).content.startswith(b"%PDF"))


class Tampering(unittest.TestCase):
    def test_every_stored_field_is_covered(self):
        head, admin = t.headers("tam@example.com"), t.headers("boss4@example.com", "admin")
        doc = t.upload(head, image(), "legal").json()["document_id"]
        t.upload(head, image((310, 200)), "legal")
        verify = lambda: get("/admin/ledger/verify", admin).json()["valid"]  # noqa: E731
        self.assertTrue(verify())
        conn = sqlite3.connect(main.DB_PATH)
        self.addCleanup(conn.close)
        edits = {"verifications": ("document_id", ["signature_sub_score", "tamper_sub_score", "ocr_sub_score",
                                                   "anomaly_sub_score", "final_score", "label", "reason_text", "created_at"]),
                 "documents": ("id", ["uploaded_by", "doc_type", "sha256_hash", "uploaded_at"]),
                 "ledger_blocks": ("document_id", ["document_hash", "prev_hash", "block_hash", "created_at", "record_hash"])}
        for table, (key, columns) in edits.items():
            for column in columns:
                old = conn.execute(f"SELECT {column} FROM {table} WHERE {key} = ?", (doc,)).fetchone()[0]
                conn.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", ("12345", doc))  # no real value is this
                conn.commit()
                self.assertFalse(verify(), f"{table}.{column}")
                conn.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", (old, doc))
                conn.commit()
                self.assertTrue(verify(), f"restored {table}.{column}")

    def test_links(self):
        self.assertEqual(verify_links([]), (True, None))
        a = make_block(0, "d0", "v0", "h0", GENESIS_HASH, "now")
        b = make_block(1, "d1", "v1", "h1", a.block_hash, "now")
        c = make_block(2, "d2", "v2", "h2", b.block_hash, "now")
        self.assertEqual(verify_links([a, b, c]), (True, None))
        self.assertEqual(verify_links([a, c]), (False, 2))
        self.assertEqual(verify_links([b, c]), (False, 1))
        self.assertEqual(verify_links([a, c, b]), (False, 2))
