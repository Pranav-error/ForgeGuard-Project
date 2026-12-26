"""Real datasets for the three learned detectors: loading, leak-free splits, near-duplicate check.

Images live outside git (FORGEGUARD_DATA); licences forbid or limit redistribution.
Splits: tamper by source document, signatures by signed name / person, pages by near-duplicate group.
"""
import csv
import json
import os
import random
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image

DATA = Path(os.environ.get("FORGEGUARD_DATA", Path.home() / "pgbuild/forgeguard-data"))
SEED = 2026


def dhash(path: Path, n: int = 16) -> np.ndarray:
    a = np.asarray(Image.open(path).convert("L").resize((n + 1, n), Image.BILINEAR), dtype=np.int16)
    return (a[:, 1:] > a[:, :-1]).ravel()


def near_duplicates(a: list[Path], b: list[Path], max_bits: int = 20) -> list[tuple[int, int]]:
    """Index pairs whose 256-bit difference hashes differ in at most max_bits (unrelated pages: far more)."""
    if not a or not b:
        return []
    ha, hb = (np.stack([dhash(p) for p in x]).astype(np.int32) for x in (a, b))
    dist = ha.sum(1)[:, None] + hb.sum(1)[None] - 2 * ha @ hb.T
    return [(int(i), int(j)) for i, j in zip(*np.nonzero(dist <= max_bits))]


def rtm(split: str) -> list[tuple[Path, Path | None]]:
    """(image, mask or None when genuine). Training pages close to a val/test page are dropped."""
    names = json.loads((DATA / "rtm/split.json").read_text())
    # training pages at original resolution live in rtm/native; rtm/img holds val and test (original) and reduced training copies
    img = lambda s: [p for n in names[s] if (p := DATA / f"rtm/{'native' if s == 'train' else 'img'}/{n}.jpg").exists() and (DATA / f"rtm/mask/{n}.png").exists()]
    cache = DATA / "rtm/leaks.json"
    if not cache.exists():
        test, val, train = img("test"), img("val"), img("train")
        bad_val = {val[i].stem for i, _ in near_duplicates(val, test)}
        bad_train = {train[i].stem for i, _ in near_duplicates(train, test + val)}
        cache.write_text(json.dumps({"val": sorted(bad_val), "train": sorted(bad_train), "test": []}))
    bad = set(json.loads(cache.read_text())[split])
    return [(p, None if p.stem.startswith("good") else DATA / f"rtm/mask/{p.stem}.png") for p in img(split) if p.stem not in bad]


def signatures(split: str) -> dict[str, dict[str, list[Path]]]:
    """{signer: {"genuine": [...], "forged": [...]}}. 60/20/20 by name (ChiSig) and by person (Mendeley)."""
    out: dict = defaultdict(lambda: {"genuine": [], "forged": []})
    chi = [re.match(r"(\d+)-(\d+)-(\d+)\.jpg", p.name) for p in sorted((DATA / "chisig").glob("*.jpg"))]
    names = sorted({m[1] for m in chi})
    men = [r for r in csv.reader(open(DATA / "mendeley_sig/files.csv"))] if (DATA / "mendeley_sig/files.csv").exists() else []
    people = sorted({"men" + r[4] for r in men})  # ChiSig names are bare numbers too
    part = {}
    for group in (names, people):
        g = group[:]
        random.Random(SEED).shuffle(g)
        a, b = int(0.6 * len(g)), int(0.8 * len(g))
        part |= {k: s for s, ks in (("train", g[:a]), ("val", g[a:b]), ("test", g[b:])) for k in ks}
    for m in chi:
        if part[m[1]] == split:
            fid = int(m[2])
            out[f"chi-{m[1]}-{fid - 100 if fid > 100 else fid}"]["forged" if fid > 100 else "genuine"].append(DATA / "chisig" / m[0])
    for r in men:
        if part["men" + r[4]] == split:
            out[f"men-{r[4]}"]["genuine"].append(DATA / "mendeley_sig" / r[3])
    return dict(out)


def genuine_pages(split: str) -> dict[str, list[Path]]:
    """Genuine pages per source, 60/20/20; near-duplicates always land in the same part."""
    res = {}
    for name in ("rvl_cdip", "cord_v2"):
        files = sorted(p for p in (DATA / name).iterdir() if p.suffix in (".tif", ".jpg"))
        root = list(range(len(files)))

        def find(i):
            while root[i] != i:
                i = root[i]
            return i

        for i, j in near_duplicates(files, files):
            root[find(i)] = find(j)
        groups = defaultdict(list)
        for i, p in enumerate(files):
            groups[find(i)].append(p)
        gs = [groups[k] for k in sorted(groups)]
        random.Random(SEED).shuffle(gs)
        a, b = int(0.6 * len(gs)), int(0.8 * len(gs))
        res[name] = [p for g in {"train": gs[:a], "val": gs[a:b], "test": gs[b:]}[split] for p in g]
    res["rtm_good"] = [p for p, m in rtm(split) if m is None]
    return res


def ink_crop(img: Image.Image) -> Image.Image:
    """Tight crop around the pen strokes, as the page detector would hand over."""
    g = np.asarray(img.convert("L"), dtype=np.float32)
    ink = g < g.mean() - 1.5 * g.std()
    ys, xs = np.nonzero(ink)
    if len(ys) < 20:
        return img
    x0, x1 = np.percentile(xs, [0.5, 99.5]).astype(int)
    y0, y1 = np.percentile(ys, [0.5, 99.5]).astype(int)
    return img.crop((max(x0 - 4, 0), max(y0 - 4, 0), x1 + 5, y1 + 5))


if __name__ == "__main__":  # leak check on whatever is downloaded
    for load in (rtm, signatures, genuine_pages):
        parts = {s: load(s) for s in ("train", "val", "test")}
        flat = {}
        for s, v in parts.items():
            if load is rtm:
                flat[s] = [p for p, _ in v]
            elif load is signatures:
                flat[s] = [p for x in v.values() for p in x["genuine"] + x["forged"]]
            else:
                flat[s] = [p for x in v.values() for p in x]
        print(load.__name__, {s: (len(parts[s]), len(f)) for s, f in flat.items()}, "(groups, images)")
        for s, t in (("train", "test"), ("train", "val"), ("val", "test")):
            assert not set(flat[s]) & set(flat[t])
            if load is not signatures:  # thin strokes on white hash alike, so only names/persons are checked there
                assert not near_duplicates(flat[s], flat[t]), (load.__name__, s, t)
            else:
                assert not set(parts[s]) & set(parts[t])
    print("no leaks")
