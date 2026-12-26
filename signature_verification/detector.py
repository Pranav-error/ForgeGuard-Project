"""Signature region detection -- FR-S1.

# ponytail: heuristic largest-ink-group detector (no training data available for a
# real object detector yet). Swap for a trained detector (paper [13]'s approach)
# once signature-on-page training data exists; keep the same detect() contract.
"""
import numpy as np
from PIL import Image
from scipy import ndimage

INK_THRESHOLD = 180       # pixels darker than this (0-255 grayscale) count as ink
MIN_AREA = 60              # reject specks; genuine pen strokes are thin, so this stays low --
                           # the aspect filter below is what actually rejects ruled lines
MAX_ASPECT = 8.0           # reject long thin ruled lines (width/height or height/width)
MAX_GAP = 0.04             # of the page width: strokes closer than this belong to one signature --
                           # people lift the pen, so a signature is rarely one connected blob
SEARCH_BAND = (0.5, 1.0)   # fraction of page height to search (signatures sit low on a page)


def _drop_ruled_lines(ink: np.ndarray) -> None:
    """Clear long thin components in place, so a signature line can't join the signature above it."""
    labeled, _ = ndimage.label(ink)
    for i, (ys, xs) in enumerate(ndimage.find_objects(labeled), start=1):
        if xs.stop - xs.start > MAX_ASPECT * (ys.stop - ys.start) and xs.stop - xs.start > ink.shape[1] * MAX_GAP:
            part = ink[ys, xs]
            part[labeled[ys, xs] == i] = False


def detect(page: Image.Image) -> dict | None:
    """Return {"bbox": [x, y, w, h]} for the best signature candidate, or None."""
    gray = np.asarray(page.convert("L"), dtype=np.uint8)
    h, w = gray.shape
    y0 = int(h * SEARCH_BAND[0])
    band = gray[y0:, :]

    ink = band < INK_THRESHOLD
    _drop_ruled_lines(ink)
    if not ink.any():
        return None
    # label the ink after bridging gaps, then measure each group on its own ink only
    gap = max(int(w * MAX_GAP), 1)
    labeled, _ = ndimage.label(ndimage.maximum_filter(ink, size=gap + 1))
    labeled[~ink] = 0

    best, best_score = None, -1.0
    slices = ndimage.find_objects(labeled)
    for i, sl in enumerate(slices, start=1):
        ys, xs = sl
        bh, bw = ys.stop - ys.start, xs.stop - xs.start
        area = int((labeled[sl] == i).sum())
        if area < MIN_AREA:
            continue
        aspect = max(bw / max(bh, 1), bh / max(bw, 1))
        if aspect > MAX_ASPECT:
            continue  # looks like a ruled line, not a signature
        # score favours blobs with irregular (non-line) shape and reasonable size
        fill_ratio = area / (bw * bh)
        score = area * fill_ratio
        if score > best_score:
            best_score = score
            best = (int(xs.start), int(ys.start + y0), bw, bh)

    if best is None:
        return None
    return {"bbox": list(best)}
