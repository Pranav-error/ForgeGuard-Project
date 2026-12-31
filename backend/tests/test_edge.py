"""Edge cases, over HTTP against a real server and directly against the scoring rules."""
import concurrent.futures as futures
import io
import shutil
import unittest

import requests
from PIL import Image

from fusion import score
from ocr_validation import arithmetic, fields

from . import test_api as t  # noqa: I001 -- first: it sets the data directory
from api import main


def setUpModule():
    # test_api removes the data directory when it finishes; this module may run after it
    main.UPLOADS.mkdir(parents=True, exist_ok=True)
    main.STORAGE.mkdir(parents=True, exist_ok=True)
    t.setUpModule()


def tearDownModule():
    t.server.should_exit = True
    t.thread.join()
    shutil.rmtree(main.DATA_DIR, ignore_errors=True)


def image(size=(300, 200), mode="RGB", fmt="PNG", color="white"):
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, fmt)
    return buf.getvalue()


class AmountsAndFields(unittest.TestCase):
    def test_subtotal_is_not_the_total(self):
        got = fields.extract_amounts("Subtotal: 200.00\nPretax: 9.00\nTax: 20.00\nTotal: 220.00")
        self.assertEqual(got, {"total": "220.00", "tax": "20.00"})

    def test_indian_currency(self):
        got = fields.extract_amounts("Net: Rs. 1,000.00\nTax: INR 180.00\nTotal: ₹1,180.00")
        self.assertEqual(got, {"net": "1000.00", "tax": "180.00", "total": "1180.00"})

    def test_rounding_passes_but_a_changed_amount_fails(self):
        check = lambda total: arithmetic.check({"net": "100000.00", "tax": "18000.00", "total": total})
        self.assertTrue(check("118000.00"))
        self.assertTrue(check("118000.50"))  # rounded to a whole rupee
        self.assertFalse(check("119000.00"))  # 1000 too much
        self.assertIsNone(arithmetic.check({"total": "1.00"}))

    def test_an_upper_case_word_is_not_an_id_number(self):
        self.assertNotIn("id_number", fields.extract_fields("CERTIFICATE OF MERIT", "certificate"))
        self.assertEqual(fields.extract_fields("CERTIFICATE ID: AB12345", "certificate")["id_number"], "AB12345")

    def test_only_real_dates(self):
        for text in ("31/12/2025", "12-31-2025", "1/4/25", "29/02/2024"):
            self.assertEqual(fields.extract_fields(text, "legal").get("date"), text)
        for text in ("99/99/9999", "31/02/2025", "29/02/2025", "00/01/2025", "13/13/2025"):
            self.assertNotIn("date", fields.extract_fields(text, "legal"), text)
        self.assertEqual(fields.extract_fields("ref 99/99/99, dated 01/04/2025", "legal")["date"], "01/04/2025")


class Fusion(unittest.TestCase):
    good = ({"similarity": 1.0, "decision": "genuine"}, {"score": 0, "regions": []},
            {"ocr_sub_score": 100, "arithmetic_ok": True}, {"score": 0})

    def test_labels(self):
        self.assertEqual(score(*self.good)["label"], "Genuine")
        self.assertEqual(score(None, None, None, None)["label"], "Failed")
        for i in range(4):  # one missing check never leaves "Genuine"
            got = score(*[None if j == i else v for j, v in enumerate(self.good)])
            self.assertEqual(got["label"], "Suspicious")

    def test_a_failed_check_is_not_outvoted(self):
        sig, tamper, ocr, anomaly = self.good
        for changed in ((dict(sig, decision="forged"), tamper, ocr, anomaly),
                        (sig, dict(tamper, regions=[1]), ocr, anomaly),
                        (sig, tamper, dict(ocr, arithmetic_ok=False), anomaly)):
            self.assertNotEqual(score(*changed)["label"], "Genuine")

    def test_scores_stay_in_range(self):
        for similarity in (-1.5, -1.0, 0.0, 1.0, 1.0000001):
            got = score({"similarity": similarity}, None, None, None)
            self.assertIn(got["score"], range(101))


class Uploads(unittest.TestCase):
    def test_unusual_images_are_verified(self):
        head = t.headers("edge@example.com")
        for data in (image((1, 1)), image((4000, 8)), image((8, 4000)), image(mode="L"), image(mode="RGBA", color=(0, 0, 0, 0)),
                     image(mode="P"), image(mode="1", color=1), image(fmt="JPEG"), image(fmt="BMP"), image(fmt="GIF"),
                     image(fmt="TIFF"), image(color=0)):
            r = t.upload(head, data, "identity")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIn(r.json()["score"], range(101))

    def test_uploads_at_the_same_time(self):
        head, admin = t.headers("edge2@example.com"), t.headers("boss2@example.com", "admin")
        with futures.ThreadPoolExecutor(8) as pool:
            done = list(pool.map(lambda i: t.upload(head, image((300 + i, 200)), "legal"), range(16)))
        self.assertEqual([r.status_code for r in done], [200] * 16)
        indexes = [r.json()["ledger_block"]["block_index"] for r in done]
        self.assertEqual(len(set(indexes)), 16)
        self.assertTrue(requests.get(f"{t.BASE}/admin/ledger/verify", headers=admin).json()["valid"])

    def test_same_email_registered_at_the_same_time(self):
        data = {"email": "race@example.com", "password": t.PASSWORD}
        with futures.ThreadPoolExecutor(8) as pool:
            codes = sorted(pool.map(lambda _: requests.post(f"{t.BASE}/auth/register", data=data).status_code, range(8)))
        self.assertEqual(codes, [200] + [409] * 7)

    def test_bad_requests_are_not_a_500(self):
        head = t.headers("edge@example.com")
        for url in ("/documents/x/file", "/documents/%2e%2e%2fforgeguard.db/file", "/documents/'%20OR%201=1--/heatmap"):
            self.assertLess(requests.get(t.BASE + url, headers=head).status_code, 500, url)
        for auth in ("Bearer ", "Bearer x", "bearer x", "Basic x"):
            self.assertEqual(requests.get(f"{t.BASE}/verifications", headers={"Authorization": auth}).status_code, 401, auth)
        self.assertEqual(requests.post(f"{t.BASE}/documents", headers=head, data={"doc_type": "legal"}).status_code, 422)
        r = requests.post(f"{t.BASE}/documents/batch", headers=head, data={"doc_type": "legal"})
        self.assertEqual(r.status_code, 422)
