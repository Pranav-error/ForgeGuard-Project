"""Module-facing interface -- Phase 2, Gap 8 / O8, NFR-7.

AnomalyDetectionService.predict() follows the same fixed-interface pattern
as every other detector (TamperLocalisationService.predict(),
SignatureService.verify(), OCRService.check()): image in, a small dict out.
It slots into fusion as a fourth, optional sub-score without changing the
orchestrator, FR-D5, or any other detector (NFR-7) -- which is exactly what
Gap 8 asked for: a way to add coverage for unseen forgery types later
without redesigning the pipeline. "Later" is now.
"""
import numpy as np
import torch
from PIL import Image

from fusion.thresholds import ANOMALY_ERROR, ANOMALY_SCALE

from .dataset import SIZE
from .model import ConvAutoencoder


class AnomalyDetectionService:
    def __init__(self, checkpoint: str | None = None, device: str | None = None, threshold: float = ANOMALY_ERROR):
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.threshold = threshold
        self.model = ConvAutoencoder().to(self.device)
        if checkpoint:
            self.model.load_state_dict(torch.load(checkpoint, map_location=self.device))
        self.model.eval()

    @torch.no_grad()
    def predict(self, image: Image.Image) -> dict:
        arr = np.asarray(image.convert("RGB").resize((SIZE, SIZE)), dtype=np.float32) / 255.0
        x = torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).to(self.device)
        recon = self.model(x)
        error = float(((recon - x) ** 2).mean().cpu())
        score = int(round(100 * min(error / (ANOMALY_SCALE * self.threshold), 1.0))) if self.threshold > 0 else 0
        return {"score": score, "reconstruction_error": error}
