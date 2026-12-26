"""Signature crop cleaning -- FR-S2: remove ruled lines, stamps, background noise."""
import numpy as np
from PIL import Image
from scipy import ndimage

MIN_BLOB_AREA = 15  # drop specks smaller than this after line removal


INPUT = (224, 96)  # width, height of the encoder's input: signatures are wide


def fit(cleaned: Image.Image) -> Image.Image:
    """Cut to the ink and centre it on a white INPUT canvas.

    A reference is registered from an arbitrary crop, a page's signature from the detector's
    tight box. Without this the two reach the encoder at different scales and proportions, and
    the same signature doesn't match itself."""
    box = Image.eval(cleaned, lambda v: 255 - v).getbbox()
    out = Image.new("L", INPUT, 255)
    if box is None:
        return out
    ink = cleaned.crop(box)
    s = min(INPUT[0] / ink.width, INPUT[1] / ink.height)
    ink = ink.resize((max(round(ink.width * s), 1), max(round(ink.height * s), 1)), Image.BILINEAR)
    out.paste(ink, ((INPUT[0] - ink.width) // 2, (INPUT[1] - ink.height) // 2))
    return out


def thin(ink: np.ndarray) -> np.ndarray:
    """Guo-Hall thinning: True pixels -> lines one pixel wide. (Zhang-Suen erases some diagonal strokes.)"""
    a = np.pad(ink, 1)
    while True:
        before = a.sum()
        for first in (True, False):
            n, ne, e, se, s, sw, w, nw = (np.roll(a, d, (0, 1)) for d in ((1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1)))
            add = lambda *m: sum(x.astype(np.int8) for x in m)
            parts = add(~n & (ne | e), ~e & (se | s), ~s & (sw | w), ~w & (nw | n))
            near = np.minimum(add(nw | n, ne | e, se | s, sw | w), add(n | ne, e | se, s | sw, w | nw))
            keep = (s | sw | ~nw) & w if first else (n | ne | ~se) & e
            a = a & ~((parts == 1) & (near >= 2) & (near <= 3) & ~keep)
        if a.sum() == before:
            return a[1:-1, 1:-1]


def prepare(crop: Image.Image) -> np.ndarray:
    """Crop -> the encoder's input: clean, one scale, every stroke redrawn at one width.

    Only the shape is left. The pen must not decide: in ChiSig the forgeries were written with other
    ink, and a model that sees darkness or stroke width learns that instead of the handwriting."""
    ink = np.pad(np.asarray(fit(clean(crop))) < 160, 1)
    lines = ndimage.binary_dilation(thin(ink)[1:-1, 1:-1], np.ones((3, 3)))
    return np.where(lines, 0, 255).astype(np.uint8)


def clean(crop: Image.Image) -> Image.Image:
    gray = np.asarray(crop.convert("L"), dtype=np.float32)
    thresh = gray.mean() - 0.5 * gray.std()
    ink = gray < thresh

    # remove ruled lines: straight and across nearly the whole crop. Shorter ones are strokes of the signature
    h_line = np.ones((1, max(int(ink.shape[1] * 0.8), 3)), dtype=bool)
    v_line = np.ones((max(int(ink.shape[0] * 0.95), 3), 1), dtype=bool)
    lines = ndimage.binary_opening(ink, structure=h_line) | ndimage.binary_opening(ink, structure=v_line)
    cleaned = ink & ~lines

    # drop small disconnected specks (noise / stamp fragments)
    labeled, n = ndimage.label(cleaned)
    if n > 0:
        sizes = ndimage.sum(cleaned, labeled, range(1, n + 1))
        keep = np.zeros(n + 1, dtype=bool)
        keep[1:] = sizes >= MIN_BLOB_AREA
        cleaned = keep[labeled]

    out = np.where(cleaned, 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode="L")
