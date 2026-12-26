"""Fine-tune the shipped checkpoints on the real datasets, in resumable slices.

    python -m scripts.train_real tamper --out DIR --minutes 25 --epochs 30     # repeat until "done"

Every epoch writes DIR/<model>_state.pt (resume) and DIR/<model>_best.pt (best validation score).
Model choice uses validation data only; the test parts are read by scripts.eval_real alone.
"""
import argparse
import json
import random
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from sklearn.metrics import roc_auc_score
from torch.utils.data import DataLoader, Dataset

from anomaly_detection.dataset import SIZE as PAGE, GenuineDocumentDataset
from anomaly_detection.model import ConvAutoencoder
from signature_verification.cleaner import clean, square
from signature_verification.dataset import render_style_sample
from signature_verification.encoder import SignatureEncoder
from tamper_localisation.dataset import SyntheticTamperDataset
from tamper_localisation.model import TamperLocaliserV2
from tamper_localisation.preprocess import compute_ela
from tamper_localisation.real_data import DATA_DIR, RealCardDataset, _cached_diff_mask
from tamper_localisation.train import dice_loss

from .real_sets import SEED, genuine_pages, ink_crop, rtm, signatures

ROOT = Path(__file__).resolve().parent.parent
ELA_PEAK = 15.0  # one scale for all tiles; differences on scans are mostly below 15


# ---------------------------------------------------------------- tamper, native-resolution crops
def to_input(img):
    return resize_free(img), torch.from_numpy(compute_ela(img, peak=ELA_PEAK))[None].float()


def resize_free(img):
    return torch.from_numpy(np.asarray(img.convert("RGB"), dtype=np.float32) / 255).permute(2, 0, 1)


def sidtd_pages():
    """(image path, name of the forged template or None); the last 40 pairs stay held out as in RealCardDataset"""
    man = json.loads((DATA_DIR / "manifest.json").read_text())[:-40]
    return ([(DATA_DIR / f"fakes/{m['fake']}.jpg", m["fake"]) for m in man] + [(DATA_DIR / "reals" / r, None) for r in sorted({m["src"] for m in man})]
            + [(p, None) for p in sorted((DATA_DIR / "clips_reals").glob("*.jpg"))[::2]])


class PageCrops(Dataset):
    """item (epoch, i) -> k crops of page i on the 8 px JPEG grid, no deskew, no resampling.
    Forged pages: half of the crops contain forged pixels, half are anywhere."""

    def __init__(self, size, k, sidtd=False):
        self.items, self.size, self.k = rtm("train") + (sidtd_pages() if sidtd else []), size, k

    def __len__(self):
        return len(self.items)

    def __getitem__(self, key):
        epoch, i = key
        path, src = self.items[i]
        img = Image.open(path).convert("RGB")
        S = self.size
        mask = np.zeros((img.height, img.width), np.uint8)
        if isinstance(src, str):
            mask = np.asarray(Image.fromarray(_cached_diff_mask(src) * 255).resize(img.size, Image.NEAREST))
        elif src:
            mask = np.asarray(Image.open(src).convert("L"))
        if img.width < S or img.height < S:  # pad with white, bottom and right
            big = Image.new("RGB", (max(img.width, S), max(img.height, S)), (255, 255, 255))
            big.paste(img)
            mask = np.pad(mask, ((0, big.height - mask.shape[0]), (0, big.width - mask.shape[1])))
            img = big
        rng = random.Random(f"{epoch}-{i}")
        ys, xs = np.nonzero(mask > 127) if src else ((), ())
        out = []
        for c in range(self.k):
            x, y = rng.randint(0, img.width - S), rng.randint(0, img.height - S)
            if len(xs) and c < (self.k + 1) // 2:
                j = rng.randrange(len(xs))
                x = min(max(int(xs[j]) - rng.randrange(S), 0), img.width - S)
                y = min(max(int(ys[j]) - rng.randrange(S), 0), img.height - S)
            x, y = x // 8 * 8, y // 8 * 8
            rgb, ela = to_input(img.crop((x, y, x + S, y + S)))
            t = torch.cat([rgb, ela, torch.from_numpy((mask[y:y + S, x:x + S] > 127).astype(np.float32))[None]])
            out.append(t.flip(2) if rng.random() < 0.5 else t)
        return torch.stack(out)


class Mixed(Dataset):
    """PageCrops plus the old synthetic splices and composited cards (as they are, 256 px only)"""

    def __init__(self, pages, n=600):
        self.p, self.n, self.size, self.k = pages, n, pages.size, pages.k

    def __len__(self):
        return len(self.p) + self.n

    def __getitem__(self, key):
        epoch, i = key
        if i < len(self.p):
            return self.p[key]
        d = SyntheticTamperDataset(10**9, self.size) if i % 2 else RealCardDataset(self.size)
        out = []
        for c in range(self.k):
            rgb, _, m = d[(epoch * 7919 + i * 31 + c) % len(d)]
            im = Image.fromarray((rgb.permute(1, 2, 0).numpy() * 255).round().astype(np.uint8))
            out.append(torch.cat([*to_input(im), m]))
        return torch.stack(out)


class EpochSampler(torch.utils.data.Sampler):
    epoch = 0

    def __init__(self, n):
        self.n = n

    def __len__(self):
        return self.n

    def __iter__(self):
        o = list(range(self.n))
        random.Random(self.epoch).shuffle(o)
        return iter([(self.epoch, i) for i in o])


def tamper_loader(a):
    ds = PageCrops(a.size, a.crops, a.mix == "sidtd")
    if a.mix == "synthetic":
        ds = Mixed(ds)
    sam = EpochSampler(len(ds))
    return sam, DataLoader(ds, max(a.batch // a.crops, 1), sampler=sam, num_workers=4, persistent_workers=True, drop_last=True, prefetch_factor=4, collate_fn=torch.cat)


def tamper_loss(logits, mask, pos_weight):
    bce = torch.nn.functional.binary_cross_entropy_with_logits(logits, mask, pos_weight=torch.tensor(pos_weight, device=mask.device))
    has = mask.sum(dim=(1, 2, 3)) > 0  # dice is meaningless on an empty mask
    return bce + (dice_loss(logits[has], mask[has]) if has.any() else 0)


def tamper_epoch(model, opt, epoch, a, dev, loader):
    sam, dl = loader
    sam.epoch = epoch
    loss_sum = n = wait = 0
    t0 = t = time.time()
    for x in dl:
        wait += time.time() - t
        x = x.to(dev)
        loss = tamper_loss(model(x[:, :3], x[:, 3:4]), x[:, 4:], a.pos_weight)
        opt.zero_grad(); loss.backward(); opt.step()
        loss_sum += loss.item(); n += 1
        t = time.time()
    print(f"  train {n} steps: waiting for data {wait:.0f}s, GPU {time.time() - t0 - wait:.0f}s", flush=True)
    return loss_sum / n


@torch.no_grad()
def tiled_probs(model, img, dev, tile=512, overlap=64, batch=8):
    """probability per pixel of the original image, from overlapping tiles (borders of a tile are dropped)"""
    W, H = img.size
    w, h = max((W + 7) // 8 * 8, tile), max((H + 7) // 8 * 8, tile)
    big = Image.new("RGB", (w, h), (255, 255, 255))
    big.paste(img)
    grid = lambda n: sorted({*range(0, n - tile, tile - overlap), n - tile})
    pos = [(x, y) for y in grid(h) for x in grid(w)]
    out, o = np.zeros((h, w), np.float32), overlap // 2
    for k in range(0, len(pos), batch):
        r, e = zip(*(to_input(big.crop((x, y, x + tile, y + tile))) for x, y in pos[k:k + batch]))
        p = torch.sigmoid(model(torch.stack(r).to(dev), torch.stack(e).to(dev)))[:, 0].float().cpu().numpy()
        for (x, y), q in zip(pos[k:k + batch], p):
            l, t = o if x else 0, o if y else 0
            out[y + t:y + tile, x + l:x + tile] = q[t:, l:]
    return out[:H, :W]


def page_score(p, k=200):
    """mean of the k highest pixel probabilities"""
    return float(np.partition(p.ravel(), -k)[-k:].mean())


def pixel_curve(pages):
    """pages: iterable of (probabilities, bool mask or None) -> AP, F1 at 0.5, best F1 and its threshold, page AUC"""
    B = 2000
    pos, neg, score, lab = np.zeros(B), np.zeros(B), [], []
    for p, m in pages:
        q = np.minimum((p * B).astype(int), B - 1)
        if m is None:
            neg += np.bincount(q.ravel(), minlength=B)
        else:
            pos += np.bincount(q[m], minlength=B); neg += np.bincount(q[~m], minlength=B)
        score.append(page_score(p)); lab.append(m is not None)
    tp, fp = pos[::-1].cumsum()[::-1], neg[::-1].cumsum()[::-1]
    prec, rec = tp / np.maximum(tp + fp, 1), tp / max(pos.sum(), 1)
    f1 = 2 * prec * rec / np.maximum(prec + rec, 1e-9)
    ap = float((prec * -np.diff(np.append(rec, 0))).sum())
    share = pos.sum() / (pos.sum() + neg.sum())
    b = int(f1.argmax())
    return {"ap": ap, "ap_lift": ap / share, "f1_05": float(f1[B // 2]), "f1_best": float(f1[b]), "thr": b / B, "auc": roc_auc_score(lab, score)}


def rtm_val(probs):
    for path, mp in rtm("val"):
        yield probs(Image.open(path).convert("RGB")), (np.asarray(Image.open(mp).convert("L")) > 127) if mp else None


def tamper_val(model, a, dev):
    t = time.time()
    r = pixel_curve(rtm_val(lambda im: tiled_probs(model, im, dev)))
    return r["ap"] + r["auc"], r | {"val_s": time.time() - t}


# ---------------------------------------------------------------- signature
def load_signatures(split):
    """signer -> {"genuine": uint8 (n,128,128), "forged": ...}, cleaned exactly like SignatureService.embed"""
    prep = lambda p: np.asarray(square(clean(ink_crop(Image.open(p)))).resize((128, 128)), dtype=np.uint8)
    return {s: {k: np.stack([prep(p) for p in v]) if v else np.zeros((0, 128, 128), np.uint8) for k, v in d.items()}
            for s, d in signatures(split).items()}


def warp(x):
    """small random rotation/scale/shift of white-background crops"""
    n = len(x)
    t, s = torch.randn(n) * 0.07, 1 + torch.randn(n) * 0.06
    th = torch.stack([torch.stack([s * t.cos(), -t.sin(), torch.randn(n) * 0.04], 1), torch.stack([t.sin(), s * t.cos(), torch.randn(n) * 0.04], 1)], 1)
    return 1 - torch.nn.functional.grid_sample(1 - x, torch.nn.functional.affine_grid(th, x.shape, align_corners=False), align_corners=False)


def signature_epoch(model, opt, epoch, a, dev, data):
    rng = random.Random(epoch); torch.manual_seed(epoch)
    signers = [s for s, d in data.items() if len(d["genuine"]) >= 2]
    tot = n = 0
    for step in range(10 if a.smoke else 200):
        xs, ys = [], []
        for c, s in enumerate(rng.sample(signers, 12)):
            for kind, off in (("genuine", 0), ("forged", 100)):  # a skilled forgery is another "signer"
                pool = data[s][kind]
                for i in rng.sample(range(len(pool)), min(4, len(pool))):
                    xs.append(torch.from_numpy(pool[i]).float() / 255); ys.append(c + off)
        for c in range(4):  # keep the old synthetic task alive
            st = epoch * 100_000 + step * 10 + c
            for j in range(4):
                xs.append(torch.from_numpy(np.asarray(render_style_sample(st, st * 7 + j), dtype=np.float32) / 255)); ys.append(1000 + c)
        x, y = warp(torch.stack(xs)[:, None]).to(dev), torch.tensor(ys, device=dev)
        e = model(x)
        d = (2 - 2 * e @ e.T).clamp_min(1e-6).sqrt()
        same = y[:, None] == y[None]
        eye = torch.eye(len(y), dtype=torch.bool, device=dev)
        pos = d.masked_fill(~same | eye, -1).amax(1)
        neg = d.masked_fill(same, 9).amin(1)
        ok = pos > 0
        loss = torch.nn.functional.softplus((pos - neg)[ok] * 8).mean() / 8  # batch-hard, soft margin
        opt.zero_grad(); loss.backward(); opt.step()
        tot += loss.item(); n += 1
    return tot / n


@torch.no_grad()
def signature_scores(embed, data, refs=3, seed=SEED):
    """Deployed rule: best similarity against `refs` registered genuine samples.
    Returns genuine, skilled-forgery and random-forgery (other signer's genuine) scores."""
    emb = {s: {k: embed(v) if len(v) else np.zeros((0, 64)) for k, v in d.items()} for s, d in data.items()}
    rng = random.Random(seed)
    use = [s for s in emb if len(emb[s]["genuine"]) > refs]
    out = {"genuine": [], "skilled": [], "random": []}
    for s in use:
        g = emb[s]["genuine"]
        order = rng.sample(range(len(g)), len(g))
        r = g[order[:refs]]
        out["genuine"] += (g[order[refs:]] @ r.T).max(1).tolist()
        out["skilled"] += (emb[s]["forged"] @ r.T).max(1).tolist()
        for o in rng.sample([t for t in use if t != s and t.rsplit("-", 1)[0] != s.rsplit("-", 1)[0] or (t != s and t[:3] == "men")], 5):
            og = emb[o]["genuine"]
            out["random"].append(float((og[rng.randrange(len(og))] @ r.T).max()))
    return {k: np.array(v) for k, v in out.items()}


def embedder(model, dev):
    def f(v):
        model.eval()
        with torch.no_grad():
            return torch.cat([model(torch.from_numpy(v[i:i + 256]).float()[:, None].to(dev) / 255).cpu() for i in range(0, len(v), 256)]).numpy()
    return f


def eer(gen, imp):
    t = np.unique(np.concatenate([gen, imp]))
    far, frr = np.array([(imp >= x).mean() for x in t]), np.array([(gen < x).mean() for x in t])
    i = int(np.argmin(abs(far - frr)))
    return float((far[i] + frr[i]) / 2), float(t[i])


def signature_val(model, dev, data):
    s = signature_scores(embedder(model, dev), data)
    sk, rn = eer(s["genuine"], s["skilled"]), eer(s["genuine"], s["random"])
    return -(sk[0] + rn[0]) / 2, {"eer_skilled": sk[0], "thr_skilled": sk[1], "eer_random": rn[0]}


# ---------------------------------------------------------------- anomaly
def page_tensor(img):
    return torch.from_numpy(np.asarray(img.convert("RGB").resize((PAGE, PAGE)), dtype=np.float32) / 255).permute(2, 0, 1)


def load_pages(split):
    return {k: torch.stack([page_tensor(Image.open(p)) for p in v]) for k, v in genuine_pages(split).items() if v}


def anomaly_epoch(model, opt, epoch, a, dev, data):
    torch.manual_seed(epoch); rng = np.random.default_rng(epoch)
    real = torch.cat(list(data.values()))
    syn = torch.stack([x for x in (GenuineDocumentDataset(len(real) // 3, PAGE, seed=5000 + epoch)[i] for i in range(len(real) // 3))])
    x = torch.cat([real, syn])
    tot = n = 0
    for ix in np.array_split(rng.permutation(len(x)), max(len(x) // 16, 1)):
        b = x[ix]
        b = (b * torch.empty(len(b), 1, 1, 1).uniform_(0.85, 1.1) + torch.randint(-3, 4, (1,)).item() / 255).clamp(0, 1)  # exposure
        b = torch.roll(b, (int(rng.integers(-4, 5)), int(rng.integers(-4, 5))), (2, 3)).to(dev)
        loss = ((model(b) - b) ** 2).mean()
        opt.zero_grad(); loss.backward(); opt.step()
        tot += loss.item(); n += 1
    return tot / n


@torch.no_grad()
def page_errors(model, x, dev):
    model.eval()
    return torch.cat([((model(b := x[i:i + 64].to(dev)) - b) ** 2).mean((1, 2, 3)).cpu() for i in range(0, len(x), 64)]).numpy()


# ---------------------------------------------------------------- loop
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", choices=["tamper", "signature", "anomaly"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--minutes", type=float, default=25)
    ap.add_argument("--size", type=int, default=256, help="tamper crop size")
    ap.add_argument("--crops", type=int, default=4, help="crops per page and epoch")
    ap.add_argument("--mix", choices=["none", "sidtd", "synthetic"], default="none")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--pos-weight", type=float, default=4.0)
    ap.add_argument("--patience", type=int, default=6)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    a.out.mkdir(parents=True, exist_ok=True)
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    torch.manual_seed(SEED); np.random.seed(SEED)
    model = {"tamper": TamperLocaliserV2, "signature": SignatureEncoder, "anomaly": ConvAutoencoder}[a.model]().to(dev)
    if a.model != "tamper":  # the tamper network is new and starts from scratch
        model.load_state_dict(torch.load(ROOT / f"{a.model}_checkpoint.pt", map_location=dev, weights_only=True))
    opt = torch.optim.Adam(model.parameters(), lr=a.lr)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, a.epochs, eta_min=a.lr / 50)
    state_f, best_f = a.out / f"{a.model}_state.pt", a.out / f"{a.model}_best.pt"
    start, best, best_ep = 0, -9e9, 0
    if state_f.exists():
        st = torch.load(state_f, map_location=dev, weights_only=True)
        model.load_state_dict(st["model"]); opt.load_state_dict(st["opt"]); sched.load_state_dict(st["sched"])
        start, best, best_ep = st["epoch"], st["best"], st.get("best_ep", 0)
    if a.model == "tamper":
        loader = tamper_loader(a)
    elif a.model == "signature":
        tr, va = load_signatures("train"), load_signatures("val")
    elif a.model == "anomaly":
        tr, va = load_pages("train"), load_pages("val")

    def validate():
        model.eval()
        if a.model == "tamper":
            return tamper_val(model, a, dev)
        if a.model == "signature":
            return signature_val(model, dev, va)
        e = {k: float(page_errors(model, v, dev).mean()) for k, v in va.items()}
        return -float(np.mean(list(e.values()))), e

    if start == 0 and a.model != "tamper":
        score, info = validate()
        print(f"before training: val {score:.4f} {info}", flush=True)
    for ep in range(start, a.epochs):
        t = time.time()
        model.train()
        loss = {"tamper": lambda: tamper_epoch(model, opt, ep, a, dev, loader), "signature": lambda: signature_epoch(model, opt, ep, a, dev, tr),
                "anomaly": lambda: anomaly_epoch(model, opt, ep, a, dev, tr)}[a.model]()
        sched.step()
        score, info = validate()
        if score > best:
            best, best_ep = score, ep + 1
            torch.save(model.state_dict(), best_f)
        tmp = state_f.with_suffix(".tmp")
        torch.save({"model": model.state_dict(), "opt": opt.state_dict(), "sched": sched.state_dict(), "epoch": ep + 1, "best": best, "best_ep": best_ep}, tmp)
        tmp.replace(state_f)
        took = time.time() - t
        print(f"epoch {ep + 1}/{a.epochs} loss {loss:.4f} val {score:.4f}{' *' if score == best else ''} {({k: round(v, 4) for k, v in info.items()})} {took:.0f}s", flush=True)
        if ep + 1 - best_ep >= a.patience:
            print(f"stop: no better validation score for {a.patience} epochs"); break
        if a.model == "tamper" and ep + 1 >= 8 and info["ap_lift"] < 3:
            print("stop: pixel AP below 3x the forged share after 8 epochs"); break
        if ep + 1 < a.epochs and time.time() - t0 + took > a.minutes * 60:
            print("time slice used, run again to continue"); return
    print("done")


if __name__ == "__main__":
    main()
