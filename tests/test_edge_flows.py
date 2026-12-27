"""Invoice wording, accounts, the reference limit, failing detectors, batch, audit log, analytics, the admin CLI."""
import contextlib
import io
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

from PIL import Image

from . import test_api as t  # first: it sets the data directory
from api import db, main
from api.visualize import overlay_heatmap
from fusion import score
from ocr_validation import arithmetic, fields

from .test_edge import image, setUpModule, tearDownModule  # noqa: F401
from .test_edge_more import get, post, scribble


def rows(sql, *args):
    with contextlib.closing(sqlite3.connect(main.DB_PATH)) as conn:
        return conn.execute(sql, args).fetchall()


class Invoices(unittest.TestCase):
    def test_common_wording(self):
        for text in ("Total: 236.00", "Total Amount: 236.00", "Total Due: 236.00", "Grand Total: Rs. 236.00",
                     "TOTAL - 236.00", "Total (INR): 236.00", "Total Amount Payable: ₹ 236.00"):
            self.assertEqual(fields.extract_amounts(text).get("total"), "236.00", text)
        for text in ("Tax: 36.00", "GST: 36.00", "Tax (18%): 36.00", "GST @ 18%: 36.00", "Tax Amount: 36.00"):
            self.assertEqual(fields.extract_amounts(text).get("tax"), "36.00", text)
        for text in ("Net: 200.00", "Net Amount: 200.00"):
            self.assertEqual(fields.extract_amounts(text).get("net"), "200.00", text)

    def test_indian_digit_grouping(self):
        self.assertEqual(fields.extract_amounts("Total: 1,18,000.00")["total"], "118000.00")

    def test_words_that_only_contain_a_label(self):
        self.assertEqual(fields.extract_amounts("Subtotal: 1.00\nNetwork: 2.00\nTaxi: 3.00\nInternet: 4.00"), {})

    def test_a_label_does_not_take_a_number_from_the_next_line(self):
        self.assertNotIn("total", fields.extract_amounts("Total items\n\n236.00"))

    def test_arithmetic_with_unusable_values(self):
        for bad in ({"total": ",", "net": "1", "tax": "1"}, {"total": "", "net": "1", "tax": "1"}, {}):
            self.assertIsNone(arithmetic.check(bad))
        self.assertFalse(arithmetic.check({"total": "-10.00", "net": "10.00", "tax": "0.00"}))

    def test_a_blank_page_fails_every_field(self):
        head = t.headers("blank@example.com")
        for doc_type in ("identity", "certificate", "invoice", "legal"):
            got = t.upload(head, image(), doc_type).json()
            self.assertEqual((got["sub_scores"]["ocr"], got["ocr_fields"]), (0, {}), doc_type)
            self.assertNotEqual(got["label"], "Genuine")


class Accounts(unittest.TestCase):
    def test_email_case_and_spaces_do_not_make_a_second_account(self):
        data = {"email": "Case.User@Example.com", "password": t.PASSWORD}
        self.assertEqual(post("/auth/register", data=data).status_code, 200)
        for email in ("case.user@example.com", "CASE.USER@EXAMPLE.COM", " Case.User@Example.com "):
            self.assertEqual(post("/auth/register", data=dict(data, email=email)).status_code, 409, email)
            self.assertEqual(post("/auth/login", data=dict(data, email=email)).status_code, 200, email)

    def test_not_an_email(self):
        for email in ("nobody", "@", "a@", "@b.com", "a b@c.com", "   "):
            r = post("/auth/register", data={"email": email, "password": t.PASSWORD})
            self.assertIn(r.status_code, (400, 422), repr(email))

    def test_the_admin_command(self):
        def run(*args):
            return subprocess.run([sys.executable, "-m", "api.create_admin", *args], capture_output=True, text=True,
                                  env={**os.environ, "FORGEGUARD_DATA_DIR": str(main.DATA_DIR)})
        self.assertEqual(run().returncode, 1)
        self.assertEqual(run("cli@example.com", "short").returncode, 1)
        self.assertEqual(run("cli@example.com", "long enough").returncode, 0)
        self.assertEqual(run("CLI@example.com", "long enough").returncode, 1)
        r = post("/auth/login", data={"email": "cli@example.com", "password": "long enough"})
        self.assertEqual(r.json()["role"], "admin")


class Signatures(unittest.TestCase):
    def register(self, head, signer, seed=0):
        return post("/signatures", head, data={"signer_id": signer}, files={"image": ("s.png", scribble(seed))})

    def test_only_the_newest_five_references_are_kept(self):
        head = t.headers("five@example.com")
        ids = [self.register(head, "five", i).json()["id"] for i in range(8)]
        kept = {r[0] for r in rows("SELECT id FROM signatures WHERE signer_id = 'five'")}
        self.assertEqual(kept, set(ids[-5:]))

    def test_a_blank_signer_name(self):
        head = t.headers("five@example.com")
        self.assertIn(self.register(head, "   ").status_code, (400, 422))

    def test_batch_compares_every_page(self):
        head = t.headers("batch@example.com")
        self.register(head, "b")
        files = [("files", (f"{i}.png", scribble())) for i in range(3)]
        got = post("/documents/batch", head, data={"doc_type": "legal", "signer_id": "b"}, files=files).json()
        self.assertEqual([r["sub_scores"]["signature"] is None for r in got], [False] * 3)


class Degraded(unittest.TestCase):
    def test_each_detector_may_fail_alone(self):
        head = t.headers("degraded@example.com")
        o = main.orchestrator
        for service, method, key in ((o.tamper, "predict", "tamper"), (o.ocr, "check", "ocr"), (o.anomaly, "predict", "anomaly")):
            with mock.patch.object(service, method, side_effect=RuntimeError("broken")):
                r = t.upload(head, image(), "legal")
            self.assertEqual(r.status_code, 200, key)
            self.assertIsNone(r.json()["sub_scores"][key])
            self.assertNotEqual(r.json()["label"], "Genuine")
            self.assertIn(key, r.json()["reason"])

    def test_every_detector_failing_is_recorded_as_failed(self):
        head = t.headers("dead@example.com")
        o = main.orchestrator
        with mock.patch.object(o.tamper, "predict", side_effect=RuntimeError), \
                mock.patch.object(o.ocr, "check", side_effect=RuntimeError), \
                mock.patch.object(o.anomaly, "predict", side_effect=RuntimeError):
            r = t.upload(head, image(), "legal")
        self.assertEqual((r.status_code, r.json()["label"], r.json()["score"]), (200, "Failed", None))
        doc = r.json()["document_id"]
        self.assertTrue(get(f"/documents/{doc}/report.pdf", head).content.startswith(b"%PDF"))
        self.assertIsNone(get("/analytics/summary", head).json()["avg_score"])

    def test_a_crash_in_a_batch_leaves_no_half_record(self):
        head = t.headers("half@example.com")
        with mock.patch.object(db, "add_block", side_effect=sqlite3.OperationalError("disk full")):
            got = post("/documents/batch", head, data={"doc_type": "legal"}, files=[("files", ("a.png", image()))]).json()
        self.assertIn("disk full", got[0]["error"])
        self.assertEqual(get("/verifications", head).json(), [])


class Records(unittest.TestCase):
    def test_audit_log(self):
        head, admin = t.headers("audit@example.com"), t.headers("boss5@example.com", "admin")
        v = t.upload(head, image(), "legal").json()["verification_id"]
        actions = {r["action"] for r in get("/admin/audit-log", admin).json() if r["verification_id"] == v}
        self.assertGreaterEqual(actions, {"verify", "anchored"})

    def test_analytics_add_up(self):
        head = t.headers("sum@example.com")
        results = [t.upload(head, image((300 + i, 200)), "legal").json() for i in range(3)]
        got = get("/analytics/summary", head).json()
        self.assertEqual(got["total"], 3)
        self.assertEqual(sum(got["by_label"].values()), 3)
        self.assertEqual(got["avg_score"], round(sum(r["score"] for r in results) / 3, 1))
        self.assertEqual(sum(d["count"] for d in got["daily"]), 3)

    def test_weights_are_shared_out_when_a_check_is_missing(self):
        got = score(None, {"score": 0}, {"ocr_sub_score": 50}, {"score": 0})
        self.assertEqual(got["score"], round((0.3 * 100 + 0.2 * 50 + 0.2 * 100) / 0.7))

    def test_the_overlay(self):
        import numpy as np
        page = Image.new("RGB", (100, 80), "white")
        for heat in (np.zeros((256, 256), np.float32), np.ones((256, 256), np.float32)):
            self.assertEqual(overlay_heatmap(page, heat, []).size, (512, 410))


class Explained(unittest.TestCase):
    def test_the_reason_says_why_there_is_no_signature_score(self):
        head = t.headers("why@example.com")
        self.assertIn("no reference signature", t.upload(head, scribble(), "legal", signer_id="x").json()["reason"])
        post("/signatures", head, data={"signer_id": "x"}, files={"image": ("s.png", scribble())})
        self.assertIn("no signature found", t.upload(head, image(), "legal", signer_id="x").json()["reason"])

    def test_history_and_analytics_show_everything(self):
        head = t.headers("many@example.com")
        with db.session(main.DB_PATH) as conn:
            user = db.get_user_by_email(conn, "many@example.com")["id"]
            for i in range(1100):
                doc = db.add_document(conn, user, "legal", str(i))
                db.add_verification(conn, doc, {"sub_scores": {}, "score": 50, "label": "Suspicious", "reason": ""})
        self.assertEqual(len(get("/verifications", head).json()), 1100)
        self.assertEqual(get("/analytics/summary", head).json()["total"], 1100)
        with contextlib.closing(sqlite3.connect(main.DB_PATH)) as conn:  # they have no ledger blocks
            conn.execute("DELETE FROM verifications WHERE document_id IN (SELECT id FROM documents WHERE uploaded_by = ?)", (user,))
            conn.commit()


class Limits(unittest.TestCase):
    def test_a_token_stops_working(self):
        head = t.headers("old-token@example.com")
        self.assertEqual(get("/verifications", head).status_code, 200)
        with contextlib.closing(sqlite3.connect(main.DB_PATH)) as conn:
            conn.execute("UPDATE sessions SET created_at = '2000-01-01T00:00:00+00:00' WHERE token = ?",
                         (head["Authorization"].split()[1],))
            conn.commit()
        self.assertEqual(get("/verifications", head).status_code, 401)

    def test_five_wrong_passwords_block_that_account_only(self):
        t.headers("guessed@example.com"), t.headers("bystander@example.com")
        codes = [t.login("guessed@example.com", "wrong password").status_code for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual(t.login("Guessed@example.com").status_code, 429)  # even with the right one
        self.assertEqual(t.login("bystander@example.com").status_code, 200)

    def test_new_accounts_are_limited(self):
        with mock.patch.object(main, "REGISTER_LIMIT", 0):
            r = post("/auth/register", data={"email": "over@example.com", "password": t.PASSWORD})
        self.assertEqual(r.status_code, 429)

    def test_a_batch_has_a_size_limit(self):
        head = t.headers("big-batch@example.com")
        files = [("files", (f"{i}.png", image())) for i in range(main.MAX_BATCH_FILES + 1)]
        self.assertEqual(post("/documents/batch", head, data={"doc_type": "legal"}, files=files).status_code, 413)
        self.assertEqual(get("/verifications", head).json(), [])
