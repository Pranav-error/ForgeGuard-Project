"""Request validation -- trust boundary checks on user-supplied uploads.

Before this, an invalid doc_type silently fell through (ocr_validation already handles an
unknown doc_type gracefully, by design), and a non-image upload crashed Image.open() into an
unhandled 500 instead of a clear 400. Neither is acceptable at a trust boundary (a user upload)
even though nothing downstream was actually unsafe.
"""
import io

from fastapi import HTTPException, UploadFile
from PIL import Image

MAX_PIXELS = 40_000_000  # A4 at 600 dpi is 35 million; a few kilobytes can claim far more
ALLOWED_DOC_TYPES = {"identity", "certificate", "invoice", "legal"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10MB -- generous for a scanned page, not for abuse


def require_doc_type(doc_type: str) -> str:
    if doc_type not in ALLOWED_DOC_TYPES:
        raise HTTPException(400, f"doc_type must be one of {sorted(ALLOWED_DOC_TYPES)}")
    return doc_type


def _rasterize_pdf(data: bytes, filename: str | None) -> Image.Image:
    """Render the first page of a PDF to an RGB PIL Image using pypdfium2."""
    import pypdfium2 as pdfium

    pdf = None
    try:
        pdf = pdfium.PdfDocument(data)
        if len(pdf) == 0:
            raise HTTPException(400, f"'{filename}' contains no pages")
        page = pdf[0]
        scale = 2.0  # ~144 DPI: crisp enough for OCR without excessive RAM
        w_pt, h_pt = page.get_size()
        if (w_pt * scale) * (h_pt * scale) > MAX_PIXELS:
            raise HTTPException(413, f"page too large (max {MAX_PIXELS // 1_000_000} megapixels)")
        bitmap = page.render(scale=scale)
        img = bitmap.to_pil().convert("RGB")
        if img.width * img.height > MAX_PIXELS:
            raise HTTPException(413, f"page too large (max {MAX_PIXELS // 1_000_000} megapixels)")
        return img
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, f"'{filename}' is not a readable PDF")
    finally:
        if pdf is not None:
            pdf.close()


async def load_image(upload: UploadFile) -> Image.Image:
    """Read, size-check, and decode an image or PDF upload -- the one place this happens, so
    every route that accepts a file gets the same 400/413s instead of a 500 on bad input."""
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"file too large (max {MAX_UPLOAD_BYTES // (1024*1024)}MB)")
    if not data:
        raise HTTPException(400, "empty file")
    is_pdf = data[:5] == b"%PDF-" or (upload.filename or "").lower().endswith(".pdf")
    if is_pdf:
        return _rasterize_pdf(data, upload.filename)
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:  # from the header, before any pixel is decoded
            raise HTTPException(413, f"page too large (max {MAX_PIXELS // 1_000_000} megapixels)")
        return img.convert("RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        # OSError also covers UnidentifiedImageError: the header isn't a format PIL recognises.
        # OSError: the header looked valid but the pixel data is truncated/corrupt --
        # PIL only decodes pixels lazily in .load() (triggered here by .convert()), so a
        # truncated file passes Image.open() and only fails here. Found live: a PNG sliced
        # off mid-stream 500'd instead of returning a clean 400.
        # ValueError, SyntaxError: some PIL decoders raise these on corrupt chunks (found by
        # fuzzing PNG, PPM and TIFF files).
        # DecompressionBombError: a tiny file claiming a gigantic pixel size.
        raise HTTPException(400, f"'{upload.filename}' is not a readable image")
