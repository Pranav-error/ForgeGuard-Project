"""How many genuine and forged documents get which label, through the whole pipeline.

    python3 -m scripts.eval_decisions [--samples 20] [--sidtd data/sidtd]

Rerun it after any change to a checkpoint, a detector or fusion/service.py. Two sample sets:

- generated: pages with a date, an ID or amounts, and a signature of a registered signer, so
  all four checks have evidence. The forgeries are one change each to the same page: another
  signer's signature, a pasted patch, or a total that doesn't add up.
- sidtd: the pairs held out from tamper training (see tamper_localisation/README_REAL_DATA.md),
  genuine sources the training never used, and genuine camera photos (those *were* trained on).
  No reference signature exists for them, so signature evidence is always missing.

"false accept" = a forged document labelled Genuine; "false reject" = a genuine one labelled
Forged. Genuine documents left at Suspicious are reported separately, as "not cleared".
"""
import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from api import db
from api.orchestrator import Orchestrator
from signature_verification.dataset import render_style_sample
from tamper_localisation.dataset import _splice_patch

ROOT = Path(__file__).resolve().parent.parent
LABELS = ("Genuine", "Suspicious", "Forged", "Failed")


def _page(lines: list[str], signer: int, sample: int) -> Image.Image:
    page = Image.new("RGB", (500, 650), (255, 255, 255))
    draw = ImageDraw.Draw(page)
    for i, line in enumerate(lines):
        draw.text((40, 60 + 50 * i), line, fill=(0, 0, 0), font=ImageFont.load_default(size=24))
    page.paste(render_style_sample(signer, sample).convert("RGB"), (60, 490))
    return page


def generated(n: int):
    """Yields (group, forged, page, doc_type, signer)."""
    for i in range(n):
        rng = random.Random(i)
        # far outside the seeds SignatureTripletDataset uses, so the encoder never saw these signers
        signer, impostor = 10**9 + 2 * i, 10**9 + 2 * i + 1
        date = f"Date: {rng.randint(10, 28)}/{rng.randint(10, 12)}/2025"
        identity = [date, f"ID: AB{rng.randint(100000, 999999)}"]
        net, tax = rng.randint(100, 900), rng.randint(10, 90)
        invoice = [date, f"Net: ${net}.00", f"Tax: ${tax}.00", f"Total: ${net + tax}.00"]
        padded = invoice[:3] + [f"Total: ${net + tax + 300}.00"]

        yield "generated genuine identity", False, _page(identity, signer, 1), "identity", signer
        yield "generated genuine invoice", False, _page(invoice, signer, 1), "invoice", signer
        yield "generated other signer", True, _page(identity, impostor, 1), "identity", signer
        yield "generated pasted patch", True, _splice_patch(_page(identity, signer, 1), rng)[0], "identity", signer
        yield "generated wrong total", True, _page(padded, signer, 1), "invoice", signer


def sidtd(root: Path, n: int):
    manifest = json.loads((root / "manifest.json").read_text())
    train, held_out = manifest[:-40], manifest[-40:]
    unseen = sorted({m["src"] for m in held_out} - {m["src"] for m in train})
    groups = [
        ("sidtd genuine template", False, [root / "reals" / s for s in unseen]),
        ("sidtd genuine photo", False, random.Random(0).sample(sorted((root / "clips_reals").glob("*.jpg")), 2 * n)),
        ("sidtd forged template", True, [root / "fakes" / f"{m['fake']}.jpg" for m in held_out]),
    ]
    for name, forged, paths in groups:
        for path in paths[: 2 * n]:
            yield name, forged, Image.open(path).convert("RGB"), "identity", None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=20)
    ap.add_argument("--sidtd", type=Path, default=ROOT / "data" / "sidtd")
    args = ap.parse_args()

    orchestrator = Orchestrator(*(str(ROOT / f"{m}_checkpoint.pt") for m in ("tamper", "signature", "anomaly")))
    conn = db.connect(":memory:")
    user = db.add_user(conn, "eval@example.com", "unused")

    samples = list(generated(args.samples))
    if (args.sidtd / "manifest.json").exists():
        samples += sidtd(args.sidtd, args.samples)
    else:
        print(f"no {args.sidtd}/manifest.json: generated pages only")

    labels, scores, forged_groups, registered = defaultdict(Counter), defaultdict(list), {}, set()
    for group, forged, page, doc_type, signer in samples:
        if signer is not None and signer not in registered:
            db.add_signature(conn, user, str(signer), orchestrator.signature.embed(render_style_sample(signer, 0)))
            registered.add(signer)
        result = orchestrator.verify(conn, page, doc_type, str(signer) if signer else None, user)
        labels[group][result["label"]] += 1
        scores[group].append({"fused": result["score"], **result["sub_scores"]})
        forged_groups[group] = forged

    print(f"{'group':<28}{'n':>4}" + "".join(f"{x:>12}" for x in LABELS) + "   mean fused/signature/tamper/ocr/anomaly")
    for group, counts in labels.items():
        means = []
        for key in ("fused", "signature", "tamper", "ocr", "anomaly"):
            values = [s[key] for s in scores[group] if s[key] is not None]
            means.append(f"{sum(values) / len(values):.0f}" if values else "-")
        print(f"{group:<28}{sum(counts.values()):>4}" + "".join(f"{counts[x]:>12}" for x in LABELS) + "   " + "/".join(means))

    for family in ("generated", "sidtd"):
        genuine, forged = Counter(), Counter()
        for group, counts in labels.items():
            if group.startswith(family):
                (forged if forged_groups[group] else genuine).update(counts)
        if genuine:
            g, f = sum(genuine.values()), sum(forged.values())
            print(f"{family}: false accept {forged['Genuine']}/{f}, false reject {genuine['Forged']}/{g}, "
                  f"genuine not cleared {genuine['Suspicious']}/{g}, forged called Forged {forged['Forged']}/{f}")


if __name__ == "__main__":
    main()
