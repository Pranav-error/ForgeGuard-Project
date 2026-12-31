"""OCR extraction -- FR-D3.

Shells out to the installed `tesseract` binary rather than adding a Python
OCR dependency (ladder rule: use what's already installed).

# ponytail: single engine. The System Design Document calls for a 3-engine
# consensus on financial documents (FORENSIQ, paper [39]); add Tesseract +
# EasyOCR + PaddleOCR majority-vote once those are available, same
# OCREngine.extract_text() contract.
"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image


def _find_tesseract() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


TESSERACT = _find_tesseract()


def extract_text(image: Image.Image) -> str:
    if TESSERACT is None:
        raise RuntimeError("tesseract binary not found on PATH")
    with tempfile.TemporaryDirectory() as tmp:
        img_path = Path(tmp) / "page.png"
        image.convert("RGB").save(img_path)
        result = subprocess.run(
            [TESSERACT, str(img_path), "stdout"],
            capture_output=True, text=True, check=True,
        )
        return result.stdout
