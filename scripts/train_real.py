"""Fine-tune the shipped checkpoints on the real datasets, in resumable slices.

    python -m scripts.train_real tamper --out DIR --minutes 25 --epochs 30     # repeat until "done"

Every epoch writes DIR/<model>_state.pt (resume) and DIR/<model>_best.pt (best validation score).
Model choice uses validation data only; the test parts are read by scripts.eval_real alone.
"""
import argparse
import random
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from sklearn.metrics import roc_auc_score
from torch.utils.data import ConcatDataset, DataLoader, Dataset

from anomaly_detection.dataset import SIZE as PAGE, GenuineDocumentDataset
from anomaly_detection.model import ConvAutoencoder
from signature_verification.cleaner import clean
from signature_verification.dataset import render_style_sample
from signature_verification.encoder import SignatureEncoder
from tamper_localisation.dataset import SyntheticTamperDataset
from tamper_localisation.model import TamperLocaliser
from tamper_localisation.preprocess import compute_ela, resize_and_normalise, rotate_page, skew_angle
from tamper_localisation.real_data import RealCardDataset, RealGenuinePhotoDataset
from tamper_localisation.train import dice_loss

from .real_sets import SEED, genuine_pages, ink_crop, rtm, signatures

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- tamper
class RTMPages(Dataset):
    def __init__(self, split: str, size: int, epoch: int | None):
        self.items, self.size, self.epoch = rtm(split), size, epoch  # epoch None: no augmentation

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        path, mask_path = self.items[i]
        img = Image.open(path).convert("RGB")
        img.thumbnail((1024, 1024), Image.LANCZOS)
        mask = Image.open(mask_path).convert("L").resize(img.size, Image.BOX) if mask_path else Image.new("L", img.size)
        angle = skew_angle(img.resize((img.width // 2, img.height // 2)))
        img, mask = rotate_page(img, angle), mask.rotate(angle)
        rng = random.Random(f"{self.epoch}-{i}")
        if self.epoch is not None and rng.random() < 0.6:  # zoom in; keep some tampered pixels in view
            f = rng.uniform(0.35, 0.9)
            w, h = int(img.width * f), int(img.height * f)
            ys, xs = np.nonzero(np.asarray(mask) > 127)
            cx, cy = (lambda k: (int(xs[k]), int(ys[k])))(rng.randrange(len(xs))) if len(xs) else (rng.randrange(img.width), rng.randrange(img.height))
            x = min(max(cx - rng.randrange(w), 0), img.width - w)
            y = min(max(cy - rng.randrange(h), 0), img.height - h)
            img, mask = img.crop((x, y, x + w, y + h)), mask.crop((x, y, x + w, y + h))
        img = img.resize((self.size, self.size), Image.BILINEAR)
        m = np.asarray(mask.resize((self.size, self.size), Image.BOX), dtype=np.float32) / 255 > 0.3
        return (torch.from_numpy(resize_and_normalise(img, self.size)), torch.from_numpy(compute_ela(img))[None].float(),
                torch.from_numpy(m.astype(np.float32))[None])


def tamper_loss(logits, mask, pos_weight):
    bce = torch.nn.functional.binary_cross_entropy_with_logits(logits, mask, pos_weight=torch.tensor(pos_weight, device=mask.device))
    has = mask.sum(dim=(1, 2, 3)) > 0  # dice is meaningless on an empty mask
    return bce + (dice_loss(logits[has], mask[has]) if has.any() else 0)


def tamper_epoch(model, opt, epoch, a, dev):
    k = epoch * 10_000
    n_syn = 160 if not a.smoke else 16
    sets = [RTMPages("train", a.size, epoch), SyntheticTamperDataset(n_syn, a.size, seed=k)]
    cards = RealCardDataset(a.size, seed=k)
    photos = RealGenuinePhotoDataset(a.size, seed=k)
    rng = random.Random(k)
    sets += [torch.utils.data.Subset(d, rng.sample(range(len(d)), min(len(d), n))) for d, n in ((cards, 240), (photos, 160)) if len(d)]
    ds = ConcatDataset(sets)
    if a.smoke:
        ds = torch.utils.data.Subset(ds, rng.sample(range(len(ds)), 48))
    loss_sum = n = 0
    for rgb, ela, mask in DataLoader(ds, a.batch, shuffle=True, num_workers=4, drop_last=True, generator=torch.Generator().manual_seed(k)):
        rgb, ela, mask = rgb.to(dev), ela.to(dev), mask.to(dev)
        loss = tamper_loss(model(rgb, ela), mask, a.pos_weight)
        opt.zero_grad(); loss.backward(); opt.step()
        loss_sum += loss.item(); n += 1
    return loss_sum / n


@torch.no_grad()
def tamper_val(model, a, dev):
    tp = fp = fn = 0
    peak, lab = [], []
    ds = RTMPages("val", a.size, None)
    if a.smoke:
        ds = torch.utils.data.Subset(ds, list(range(0, len(ds), 8)))
    for rgb, ela, mask in DataLoader(ds, a.batch, num_workers=4):
        p = torch.sigmoid(model(rgb.to(dev), ela.to(dev))).cpu()
        q, m = p >= 0.5, mask > 0.5
        tp += (q & m).sum().item(); fp += (q & ~m).sum().item(); fn += (~q & m).sum().item()
        peak += p.flatten(1).topk(20).values.mean(1).tolist(); lab += (m.flatten(1).sum(1) > 0).tolist()
    f1 = 2 * tp / max(2 * tp + fp + fn, 1)
    auc = roc_auc_score(lab, peak) if len(set(lab)) > 1 else 0.5
    return f1 + auc, {"f1": f1, "auc": auc}


# ---------------------------------------------------------------- signature
def load_signatures(split):
    """signer -> {"genuine": uint8 (n,128,128), "forged": ...}, cleaned exactly like SignatureService.embed"""
    prep = lambda p: np.asarray(clean(ink_crop(Image.open(p))).resize((128, 128)), dtype=np.uint8)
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
    ap.add_argument("--size", type=int, default=256, help="tamper input size; 256 is what the service uses")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--pos-weight", type=float, default=4.0)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    a.out.mkdir(parents=True, exist_ok=True)
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    torch.manual_seed(SEED); np.random.seed(SEED)
    model = {"tamper": TamperLocaliser, "signature": SignatureEncoder, "anomaly": ConvAutoencoder}[a.model]().to(dev)
    model.load_state_dict(torch.load(ROOT / f"{a.model}_checkpoint.pt", map_location=dev, weights_only=True))
    opt = torch.optim.Adam(model.parameters(), lr=a.lr)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, a.epochs, eta_min=a.lr / 50)
    state_f, best_f = a.out / f"{a.model}_state.pt", a.out / f"{a.model}_best.pt"
    start, best = 0, -9e9
    if state_f.exists():
        st = torch.load(state_f, map_location=dev, weights_only=True)
        model.load_state_dict(st["model"]); opt.load_state_dict(st["opt"]); sched.load_state_dict(st["sched"])
        start, best = st["epoch"], st["best"]
    if a.model == "signature":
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

    if start == 0:
        score, info = validate()
        print(f"before training: val {score:.4f} {info}", flush=True)
    for ep in range(start, a.epochs):
        t = time.time()
        model.train()
        loss = {"tamper": lambda: tamper_epoch(model, opt, ep, a, dev), "signature": lambda: signature_epoch(model, opt, ep, a, dev, tr),
                "anomaly": lambda: anomaly_epoch(model, opt, ep, a, dev, tr)}[a.model]()
        sched.step()
        score, info = validate()
        if score > best:
            best = score
            torch.save(model.state_dict(), best_f)
        tmp = state_f.with_suffix(".tmp")
        torch.save({"model": model.state_dict(), "opt": opt.state_dict(), "sched": sched.state_dict(), "epoch": ep + 1, "best": best}, tmp)
        tmp.replace(state_f)
        took = time.time() - t
        print(f"epoch {ep + 1}/{a.epochs} loss {loss:.4f} val {score:.4f}{' *' if score == best else ''} {({k: round(v, 4) for k, v in info.items()})} {took:.0f}s", flush=True)
        if ep + 1 < a.epochs and time.time() - t0 + took > a.minutes * 60:
            print("time slice used, run again to continue"); return
    print("done")


if __name__ == "__main__":
    main()
