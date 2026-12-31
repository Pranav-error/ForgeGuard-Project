"""Pre-processing pipeline for the tamper-localisation module -- FR-D1.

Deskew, resize/normalise, and compute the ELA map used as a supporting
signal alongside the SRM stream (Gap 4 of the Literature Survey Report:
ELA/compression cues alone are not enough, so they are one channel among
several, not the sole signal).
"""
import io

import numpy as np
from PIL import Image, ImageChops


def skew_angle(img: Image.Image, max_angle: float = 10.0, step: float = 1.0) -> float:
    """Rotation that gives the sharpest row-wise ink profile (largest variance of row sums).

    Cheap stand-in for a Hough-line deskew: good enough for small scan tilts
    and needs no extra dependency (no OpenCV).
    """
    gray = img.convert("L")
    best_angle, best_score = 0.0, -1.0
    angle = -max_angle
    while angle <= max_angle:
        rotated = np.asarray(gray.rotate(angle, resample=Image.BILINEAR, fillcolor=255), dtype=np.float32)
        score = rotated.sum(axis=1).var()
        if score > best_score:
            best_score, best_angle = score, angle
        angle += step
    return best_angle


def rotate_page(img: Image.Image, angle: float) -> Image.Image:
    return img.rotate(angle, resample=Image.BICUBIC, fillcolor=(255, 255, 255)) if img.mode == "RGB" else img.rotate(angle)


def deskew(img: Image.Image, max_angle: float = 10.0, step: float = 1.0) -> Image.Image:
    return rotate_page(img, skew_angle(img, max_angle, step))


def align_mask(mask: np.ndarray, img: Image.Image) -> np.ndarray:
    """preprocess() deskews the page, so its label mask has to turn by the same angle."""
    m = Image.fromarray((mask * 255).astype(np.uint8)).rotate(skew_angle(img), resample=Image.NEAREST, fillcolor=0)
    return (np.asarray(m) > 127).astype(np.float32)


def resize_and_normalise(img: Image.Image, size: int = 256) -> np.ndarray:
    """Resize to size x size and scale to [0, 1], shape (3, H, W)."""
    img = img.convert("RGB").resize((size, size), Image.BILINEAR)
    arr = np.asarray(img, dtype=np.float32) / 255.0
    return np.transpose(arr, (2, 0, 1))


def compute_ela(img: Image.Image, quality: int = 90, peak: float | None = None) -> np.ndarray:
    """Error Level Analysis: re-save at `quality` and diff against the original.

    Scaled by the image's own maximum, or by a fixed `peak`: tiles of one page need the same
    scale, and the maximum of an empty tile would blow its noise up to 1."""
    img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    buf.seek(0)
    resaved = Image.open(buf)
    diff = ImageChops.difference(img, resaved)
    arr = np.asarray(diff, dtype=np.float32)
    arr = np.minimum(arr / peak, 1) if peak else arr / (arr.max() + 1e-6)
    return arr.mean(axis=2)  # (H, W), single channel


def preprocess(img: Image.Image, size: int = 256) -> dict:
    """Full FR-D1 pipeline: deskew, resize/normalise, SRM-ready RGB tensor, ELA map."""
    img = deskew(img)
    rgb = resize_and_normalise(img, size)
    ela = compute_ela(img.resize((size, size), Image.BILINEAR))
    return {"rgb": rgb, "ela": ela}
