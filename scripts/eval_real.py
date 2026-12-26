"""Before/after on the real TEST parts, through the same service classes the API uses.

    python -m scripts.eval_real tamper CKPT [--size 256] [--json out.json]
    python -m scripts.eval_real signature CKPT
    python -m scripts.eval_real anomaly CKPT [--threshold T]     # T from validation pages; default: recalibrate
"""
import argparse
import json
import random

import numpy as np
import torch
from PIL import Image
from sklearn.metrics import roc_auc_score

from anomaly_detection.model import ConvAutoencoder
from fusion.thresholds import SIGNATURE_SIMILARITY
from signature_verification.encoder import SignatureEncoder
from tamper_localisation.infer import TamperLocalisationService
from tamper_localisation.preprocess import skew_angle
from tamper_localisation.real_data import _diff_mask

from .real_sets import DATA, SEED, genuine_pages, rtm
from .train_real import eer, embedder, load_pages, load_signatures, page_errors, page_tensor, signature_scores

GRID = 512  # masks and heatmaps are compared on this grid whatever the network input size


def auc_ci(lab, s, n=1000):
    lab, s = np.asarray(lab), np.asarray(s, dtype=float)
    rng = np.random.default_rng(0)
    b = [roc_auc_score(lab[i], s[i]) for i in (rng.integers(0, len(lab), len(lab)) for _ in range(n)) if 0 < lab[i].mean() < 1]
    return [round(float(v), 3) for v in (roc_auc_score(lab, s), *np.percentile(b, [2.5, 97.5]))]


def tamper_report(svc, items):
    """items: (image, uint8/bool mask array or None). Pixel numbers over tampered pages only and over all pages."""
    c = np.zeros(4); per, score, peak, lab, flagged, area = [], [], [], [], [], []
    for img, mask in items:
        r = svc.predict(img)
        h = np.asarray(Image.fromarray(r["heatmap"].astype(np.float32)).resize((GRID, GRID), Image.BILINEAR)) >= 0.5
        lab.append(int(mask is not None)); score.append(r["score"]); peak.append(float(r["heatmap"].max()))
        flagged.append(bool(r["regions"])); area.append(float(h.mean()))
        if mask is None:
            c[3] += h.sum(); continue
        m = Image.fromarray((np.asarray(mask) > 0).astype(np.uint8) * 255).resize(img.size, Image.NEAREST)
        m = np.asarray(m.rotate(skew_angle(img)).resize((GRID, GRID), Image.BOX)) > 76  # heatmap lives in the deskewed frame
        tp, fp, fn = (h & m).sum(), (h & ~m).sum(), (~h & m).sum()
        c[:3] += tp, fp, fn; per.append(tp / max(tp + fp + fn, 1))
    lab, flagged, score, area = map(np.array, (lab, flagged, score, area))
    tp, fp, fn, fpg = c
    out = {"tampered": int(lab.sum()), "genuine": int((1 - lab).sum()), "pixel_iou": tp / max(tp + fp + fn, 1), "pixel_f1": 2 * tp / max(2 * tp + fp + fn, 1),
           "pixel_iou_incl_genuine": tp / max(tp + fp + fpg + fn, 1), "mean_page_iou": float(np.mean(per)),
           "detected_any_region": float(flagged[lab == 1].mean())}
    if (lab == 0).any():
        out |= {"image_auc_service_score": auc_ci(lab, score), "image_auc_peak": auc_ci(lab, peak), "false_alarm_any_region": float(flagged[lab == 0].mean()),
                "false_alarm_score_ge_50": float((score[lab == 0] >= 50).mean()), "genuine_flagged_area": float(area[lab == 0].mean())}
    return {k: round(float(v), 4) if not isinstance(v, (list, int)) else v for k, v in out.items()}


def tamper(a, dev):
    svc = TamperLocalisationService(a.checkpoint, device=dev, img_size=a.size)
    op = lambda p: Image.open(p).convert("RGB")
    res = {"rtm_test": tamper_report(svc, ((op(p), np.asarray(Image.open(m).convert("L")) if m else None) for p, m in rtm("test")))}
    S = DATA / "sidtd_test"
    man = json.loads((S / "manifest.json").read_text())
    def pairs():
        for m in man:
            r, f = S / "reals" / m["src"], S / f"fakes/{m['fake']}.jpg"
            if r.exists() and f.exists():
                real, fake = op(r), op(f)
                yield fake, _diff_mask(real, fake)
                yield real, None
    res["sidtd_new_templates"] = tamper_report(svc, pairs())
    # camera photos: only a page label exists, so an all-ones mask stands in and pixel numbers are dropped
    clips = [(op(p), None if d == "clips_reals" else np.ones((2, 2))) for d in ("clips_reals", "clips_fakes") for p in sorted((S / d).glob("*.jpg"))]
    if clips:
        res["sidtd_new_photos"] = {k: v for k, v in tamper_report(svc, clips).items() if "iou" not in k and "f1" not in k}
    return res


def signature(a, dev):
    model = SignatureEncoder().to(dev)
    model.load_state_dict(torch.load(a.checkpoint, map_location=dev, weights_only=True))
    f = embedder(model, dev)
    val = signature_scores(f, {k: v for k, v in load_signatures("val").items() if k[:3] == "chi"})  # only ChiSig has forgeries
    thr = {"service": SIGNATURE_SIMILARITY, "val_skilled_eer": eer(val["genuine"], val["skilled"])[1], "val_random_eer": eer(val["genuine"], val["random"])[1]}
    data, res = load_signatures("test"), {}
    for name, d in (("all", data), ("chisig", {k: v for k, v in data.items() if k[:3] == "chi"}), ("mendeley", {k: v for k, v in data.items() if k[:3] == "men"})):
        if not d:
            continue
        s = signature_scores(f, d)
        r = {"signers": len(d), **{f"n_{k}": len(v) for k, v in s.items()}}
        for k in ("skilled", "random"):
            if len(s[k]):
                lab = np.r_[np.ones(len(s["genuine"])), np.zeros(len(s[k]))]
                r[f"eer_{k}"] = round(eer(s["genuine"], s[k])[0], 4); r[f"auc_{k}"] = auc_ci(lab, np.r_[s["genuine"], s[k]])
        for n, t in thr.items():
            r[f"at {n} ({t:.3f})"] = {"FRR": round(float((s["genuine"] < t).mean()), 4), **{f"FAR_{k}": round(float((s[k] >= t).mean()), 4) for k in ("skilled", "random") if len(s[k])}}
        res[name] = r
    return res


def spliced(img, rng):
    """content-level forgery: a piece of the page itself pasted elsewhere, 1/8 to 1/3 of each side"""
    img = img.convert("RGB"); w, h = img.size
    pw, ph = (rng.randint(n // 8, n // 3) for n in (w, h))
    sx, sy, dx, dy = rng.randint(0, w - pw), rng.randint(0, h - ph), rng.randint(0, w - pw), rng.randint(0, h - ph)
    copy, block = img.copy(), img.copy()
    copy.paste(img.crop((sx, sy, sx + pw, sy + ph)), (dx, dy))
    block.paste(tuple(rng.randint(0, 255) for _ in range(3)), (dx, dy, dx + pw, dy + ph))  # the old synthetic splice
    return copy, block


def anomaly(a, dev):
    model = ConvAutoencoder().to(dev)
    model.load_state_dict(torch.load(a.checkpoint, map_location=dev, weights_only=True))
    cal = np.concatenate([page_errors(model, v, dev) for v in load_pages("val").values()])
    t95 = float(np.quantile(cal, 0.95))
    use = {"given": a.threshold} if a.threshold else {}
    use |= {"shipped_0.00071": 0.00071, "val_p95": t95}
    res = {"thresholds": use, "calibration_pages": len(cal)}
    rng = random.Random(SEED)
    for name, files in genuine_pages("test").items():
        g = page_errors(model, torch.stack([page_tensor(Image.open(p)) for p in files]), dev)
        sets = {}
        cp, bl = zip(*(spliced(Image.open(p), rng) for p in files))
        sets["copy_move_patch"], sets["solid_patch"] = ([page_tensor(i) for i in x] for x in (cp, bl))
        if name == "rtm_good":
            sets["rtm_real_forgeries"] = [page_tensor(Image.open(p)) for p, m in rtm("test") if m]
        r = {"genuine_pages": len(g), "mean_error": round(float(g.mean()), 5), "false_alarms": {k: round(float((g > t).mean()), 3) for k, t in use.items()}}
        for k, x in sets.items():
            e = page_errors(model, torch.stack(x), dev)
            r[k] = {"auc": auc_ci(np.r_[np.zeros(len(g)), np.ones(len(e))], np.r_[g, e]), "detected": {n: round(float((e > t).mean()), 3) for n, t in use.items()}}
        res[name] = r
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", choices=["tamper", "signature", "anomaly"])
    ap.add_argument("checkpoint")
    ap.add_argument("--size", type=int, default=256)
    ap.add_argument("--threshold", type=float)
    ap.add_argument("--json")
    a = ap.parse_args()
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    res = {"tamper": tamper, "signature": signature, "anomaly": anomaly}[a.model](a, dev)
    txt = json.dumps(res, indent=1)
    print(txt)
    if a.json:
        open(a.json, "w").write(txt)


if __name__ == "__main__":
    main()
