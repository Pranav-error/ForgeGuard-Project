"""Train the signature encoder on real signatures (ChiSig, Mendeley) and on the synthetic styles.

    python3 -m scripts.train_signature --out DIR [--steps 2500] [--smoke]
    python3 -m scripts.train_signature --out DIR --checkpoint signature_checkpoint.pt --split test   # measure only

Everything is chosen on the validation signers. The input is the app's own prepare(): stroke shape only.
"""
import argparse
import copy
import json
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from signature_verification.cleaner import prepare
from signature_verification.dataset import render_style_sample
from signature_verification.encoder import SignatureEncoder

from .real_sets import SEED, ink_crop, signatures
from .train_real import eer, warp


def load(split):
    one = lambda p: prepare(ink_crop(Image.open(p)))
    with ThreadPoolExecutor(6) as pool:
        return {s: {k: np.stack(list(pool.map(one, v))) if v else None for k, v in d.items()} for s, d in signatures(split).items()}


@torch.no_grad()
def measure(model, data, dev, seeds=5, refs=3, thr=None):
    """mean over `seeds` draws of the reference samples: one draw alone moves the EER by a point or more"""
    model.eval()
    f = lambda v: torch.cat([model(torch.from_numpy(v[i:i + 128]).float()[:, None].to(dev) / 255).cpu() for i in range(0, len(v), 128)]).numpy()
    emb = {s: {k: f(v) if v is not None else None for k, v in d.items()} for s, d in data.items()}
    use = [s for s in emb if emb[s]["genuine"] is not None and len(emb[s]["genuine"]) > refs]
    out = {}
    for rule, agg in (("max", lambda m: m.max(1)), ("mean", lambda m: m.mean(1))):
        rows = []
        for seed in range(seeds):
            rng = random.Random(SEED + seed); g, sk, rn = [], [], []
            for s in use:
                e = emb[s]["genuine"]; o = rng.sample(range(len(e)), len(e)); r = e[o[:refs]].T
                g += agg(e[o[refs:]] @ r).tolist()
                if emb[s]["forged"] is not None:
                    sk += agg(emb[s]["forged"] @ r).tolist()
                for t in rng.sample([t for t in use if t != s and (s[:3] == "men" or t.rsplit("-", 1)[0] != s.rsplit("-", 1)[0])], 5):
                    x = emb[t]["genuine"]; rn += agg(x[[rng.randrange(len(x))]] @ r).tolist()
            g, sk, rn = map(np.array, (g, sk, rn))
            a, b = eer(g, sk) if len(sk) else (float("nan"), thr[rule]), eer(g, rn)
            rows.append((a[0], a[1], b[0], (g < a[1]).mean(), (sk >= a[1]).mean() if len(sk) else float("nan"), (rn >= a[1]).mean()))
        out[rule] = dict(zip(("eer_skilled", "thr", "eer_random", "frr", "far_skilled", "far_random"), np.round(np.mean(rows, 0), 4).tolist()))
        out[rule]["eer_skilled_sd"] = round(float(np.std([r[0] for r in rows])), 4)
    return out


def measure_all(model, data, dev):
    """ChiSig (has skilled forgeries, sets the threshold) and Mendeley (genuine only) apart"""
    m = measure(model, {s: d for s, d in data.items() if s[:3] == "chi"}, dev)
    men = {s: d for s, d in data.items() if s[:3] == "men"}
    if men:
        for rule, v in measure(model, men, dev, thr={k: v["thr"] for k, v in m.items()}).items():
            m[rule] |= {"men_eer_random": v["eer_random"], "men_frr": v["frr"], "men_far_random": v["far_random"]}
    return m


def batch(data, signers, rng, step):
    xs, ys = [], []
    for c, s in enumerate(rng.sample(signers, 12)):
        for kind, off in (("genuine", 0), ("forged", 100)):
            pool = data[s][kind]
            if pool is not None:
                for i in rng.sample(range(len(pool)), min(4, len(pool))):
                    xs.append(pool[i]); ys.append(c + off)
    for c in range(3):
        st = step * 10 + c
        for j in range(4):
            xs.append(prepare(render_style_sample(st, st * 7 + j).convert("L"))); ys.append(1000 + c)
    return warp(torch.from_numpy(np.stack(xs)).float()[:, None] / 255), torch.tensor(ys)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--checkpoint"); ap.add_argument("--split", default="val")
    ap.add_argument("--steps", type=int, default=2500); ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args(); a.out.mkdir(parents=True, exist_ok=True)
    dev = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(0); val = load(a.split)
    net = SignatureEncoder().to(dev)
    if a.checkpoint:
        net.load_state_dict(torch.load(a.checkpoint, map_location=dev, weights_only=True))
        print(json.dumps({"split": a.split, **measure_all(net, val, dev)})); return
    train = load("train"); signers = [s for s, d in train.items() if d["genuine"] is not None and len(d["genuine"]) >= 2]
    ema, opt, rng = copy.deepcopy(net), torch.optim.AdamW(net.parameters(), lr=1e-3, weight_decay=1e-3), random.Random(0)
    print("signers", len(signers), "val signers", len(val), "parameters", sum(p.numel() for p in net.parameters()), flush=True)
    t0, step, best, bad, done = time.time(), 0, 9, 0, False
    while not done:
        net.train(); tot = 0; n = 5 if a.smoke else 150
        for _ in range(n):
            frac = min(step / a.steps, 1)  # steps, not minutes: a busy machine must not shorten a run
            for g in opt.param_groups:
                g["lr"] = 1e-3 * min((step + 1) / 200, 1) * (0.5 + 0.5 * math.cos(math.pi * frac)) + 1e-5
            x, y = batch(train, signers, rng, step); x, y = x.to(dev), y.to(dev)
            e = net(x); d = (2 - 2 * e @ e.T).clamp_min(1e-6).sqrt()
            same = y[:, None] == y[None]; eye = torch.eye(len(y), dtype=torch.bool, device=dev)
            pos, neg = d.masked_fill(~same | eye, -1).amax(1), d.masked_fill(same, 9).amin(1)
            ok = pos > 0; loss = torch.nn.functional.softplus((pos - neg)[ok] * 8).mean() / 8
            opt.zero_grad(); loss.backward(); opt.step(); step += 1; tot += loss.item()
            with torch.no_grad():
                k = min(0.998, step / (step + 10))
                for p, q in zip(ema.state_dict().values(), net.state_dict().values()):
                    p.lerp_(q, 1 - k) if p.is_floating_point() else p.copy_(q)
        m = measure_all(ema, val, dev); r = min(m.values(), key=lambda v: v["eer_skilled"])
        print(f"{(time.time() - t0) / 60:.1f} min step {step} loss {tot / n:.4f} {json.dumps(m)}", flush=True)
        bad += 1
        score = r["eer_skilled"] + r["eer_random"] + r.get("men_eer_random", 0)
        if score < best:
            best, bad = score, 0
            torch.save(ema.state_dict(), a.out / "signature_best.pt"); (a.out / "signature_best.json").write_text(json.dumps(m))
        done = a.smoke or step >= a.steps or bad >= 12
    print("done best", (a.out / "signature_best.json").read_text())


if __name__ == "__main__":
    main()
