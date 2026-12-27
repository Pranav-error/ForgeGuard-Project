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


async def load_image(upload: UploadFile) -> Image.Image:
    """Read, size-check, and decode an upload -- the one place this happens, so every route
    that accepts a file gets the same 400s instead of a 500 on bad input."""
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"file too large (max {MAX_UPLOAD_BYTES // (1024*1024)}MB)")
    if not data:
        raise HTTPException(400, "empty file")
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
