"""Unit tests for PDF upload rasterization and auth sliding-window rate limiting."""
import asyncio
import io
import unittest

from fastapi import HTTPException, UploadFile
from reportlab.pdfgen import canvas

from api.ratelimit import RateLimiter
from api.validation import load_image


def _make_pdf(text: str = "Total: INR 1,250.00", pagesize=(595, 842)) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=pagesize)
    c.drawString(72, 720, text)
    c.save()
    return buf.getvalue()


class PdfAndRateLimitTest(unittest.TestCase):
    def test_valid_pdf_rasterizes_to_rgb_image(self):
        upload = UploadFile(filename="invoice.pdf", file=io.BytesIO(_make_pdf()))
        img = asyncio.run(load_image(upload))
        self.assertEqual(img.mode, "RGB")
        self.assertGreater(img.width, 500)
        self.assertGreater(img.height, 500)

    def test_corrupt_pdf_is_rejected_with_400(self):
        upload = UploadFile(filename="broken.pdf", file=io.BytesIO(b"%PDF-1.4\nnot a real pdf"))
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(load_image(upload))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_oversized_pdf_page_is_rejected_with_413(self):
        # 5000 x 5000 pt rendered at scale=2.0 -> 100 megapixels (> MAX_PIXELS = 40M)
        upload = UploadFile(filename="huge.pdf", file=io.BytesIO(_make_pdf(pagesize=(5000, 5000))))
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(load_image(upload))
        self.assertEqual(ctx.exception.status_code, 413)

    def test_rate_limiter_enforces_window_and_retry_after(self):
        limiter = RateLimiter(max_requests=3, window_seconds=60)
        for _ in range(3):
            limiter.check("1.2.3.4")
        with self.assertRaises(HTTPException) as ctx:
            limiter.check("1.2.3.4")
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertIn("Retry-After", ctx.exception.headers)
        # Another IP is unaffected
        limiter.check("5.6.7.8")
        # Reset clears state
        limiter.reset()
        limiter.check("1.2.3.4")


if __name__ == "__main__":
    unittest.main()
