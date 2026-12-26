"""Writer-independent signature embedding model (metric learning, FR-S3, NFR-6).

Small CNN, L2-normalised output, trained with a triplet loss so that distance in
embedding space reflects "same signer vs different signer" rather than any one
signer's class -- a new signer needs no retraining, only new reference
embeddings (NFR-6).
"""
import torch
import torch.nn as nn

EMBED_DIM = 128
CHANNELS = (24, 48, 96, 160)
GRID = 4  # the pooled map keeps where the strokes are, not only how much of each kind


def _block(in_ch: int, out_ch: int) -> list[nn.Module]:
    return [
        nn.Conv2d(in_ch, out_ch, 3, padding=1, bias=False), nn.BatchNorm2d(out_ch), nn.ReLU(True),
        nn.Conv2d(out_ch, out_ch, 3, padding=1, bias=False), nn.BatchNorm2d(out_ch), nn.ReLU(True),
        nn.MaxPool2d(2),
    ]


class SignatureEncoder(nn.Module):
    def __init__(self, embed_dim: int = EMBED_DIM):
        super().__init__()
        self.features = nn.Sequential(*(m for i, o in zip((1, *CHANNELS), CHANNELS) for m in _block(i, o)))
        self.drop = nn.Dropout(0.3)
        self.fc = nn.Linear(CHANNELS[-1] * GRID * GRID, embed_dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        f = nn.functional.interpolate(self.features(x), (GRID * 2, GRID * 2), mode="bilinear", align_corners=False)
        f = nn.functional.avg_pool2d(f, 2)  # MPS can't pool adaptively to sizes that don't divide
        return nn.functional.normalize(self.fc(self.drop(f.flatten(1))), dim=1)
