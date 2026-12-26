"""Sanity check: can the network memorise 16 forged crops? F1 must pass 0.8, otherwise data, loss or model is broken."""
import sys
import time

import numpy as np
import torch
from PIL import Image

from tamper_localisation.model import TamperLocaliser, TamperLocaliserV2

from .train_real import ROOT, PageCrops, pixel_curve, tamper_loss

dev = "mps" if torch.backends.mps.is_available() else "cpu"
size = int(sys.argv[1]) if len(sys.argv) > 1 else 256
ds = PageCrops(size, 1)
forged = [i for i, (_, m) in enumerate(ds.items) if m][::50][:16]
x = torch.cat([ds[(0, i)] for i in forged])
if len(sys.argv) > 2:  # picture for the eye: crop, ELA, mask outline
    rows = []
    for t in x[:6]:
        rgb = (t[:3].permute(1, 2, 0).numpy() * 255).astype(np.uint8)
        over = rgb.copy(); over[t[4].numpy() > 0.5, 0] = 255
        rows.append(np.hstack([rgb, np.repeat((t[3:4].permute(1, 2, 0).numpy() * 255).astype(np.uint8), 3, 2), over]))
    Image.fromarray(np.vstack([np.hstack(rows[:3]), np.hstack(rows[3:])])).save(sys.argv[2])
print(f"16 crops, forged share {x[:, 4].mean():.3f}, ELA mean {x[:, 3].mean():.3f} max {x[:, 3].max():.2f}")
x = x.to(dev)
for init in ("shipped", "v2"):
    torch.manual_seed(0)
    model = (TamperLocaliser if init == "shipped" else TamperLocaliserV2)().to(dev)
    if init == "shipped":
        model.load_state_dict(torch.load(ROOT / "tamper_checkpoint.pt", map_location=dev, weights_only=True))
    opt, t = torch.optim.Adam(model.parameters(), lr=2e-3), time.time()
    for step in range(401):
        model.train()
        loss = tamper_loss(model(x[:, :3], x[:, 3:4]), x[:, 4:], 4.0)
        opt.zero_grad(); loss.backward(); opt.step()
        if step % 100 == 0:
            r = []
            for mode in (True, False):
                model.train(mode)
                with torch.no_grad():
                    p = torch.sigmoid(model(x[:, :3], x[:, 3:4]))[:, 0].cpu().numpy()
                tp = (p >= 0.5)[(m := x[:, 4].cpu().numpy() > 0.5)].sum()
                r.append(2 * tp / max((p >= 0.5).sum() + m.sum(), 1))
            print(f"{init:8} step {step:3} loss {loss.item():.3f} F1 train-mode {r[0]:.3f} eval-mode {r[1]:.3f} {time.time() - t:.0f}s", flush=True)
