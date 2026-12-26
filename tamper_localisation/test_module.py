"""Self-check: run with `python3 -m tamper_localisation.test_module`.

No pytest, no fixtures -- asserts against an untrained model and a few
synthetic samples, just enough to catch a broken shape or a broken metric.
"""
import numpy as np
import torch
from PIL import Image

from .dataset import SyntheticTamperDataset
from .evaluate import pixel_metrics
from .infer import TamperLocalisationService
from .model import TamperLocaliser, TamperLocaliserV2
from .preprocess import align_mask, preprocess


def test_model_forward_shape():
    model = TamperLocaliser(img_size=64)
    rgb = torch.rand(2, 3, 64, 64)
    ela = torch.rand(2, 1, 64, 64)
    out = model(rgb, ela)
    assert out.shape == (2, 1, 64, 64), out.shape
    assert TamperLocaliserV2()(rgb, ela).shape == (2, 1, 64, 64)


def test_dataset_sample_shapes():
    ds = SyntheticTamperDataset(length=3, size=64, seed=1)
    rgb, ela, mask = ds[0]
    assert rgb.shape == (3, 64, 64)
    assert ela.shape == (1, 64, 64)
    assert mask.shape == (1, 64, 64)
    assert set(np.unique(mask.numpy())) <= {0.0, 1.0}


def test_service_predict_contract():
    service = TamperLocalisationService(img_size=64)
    img = Image.new("RGB", (300, 200), (255, 255, 255))
    out = service.predict(img)
    assert out["mask"].shape == (64, 64)
    assert out["heatmap"].shape == (64, 64)
    assert 0 <= out["score"] <= 100
    assert isinstance(out["regions"], list)
    assert len(out["regions"]) <= 5


def test_pixel_metrics_known_values():
    # 2x2 map: 1 true positive, 1 false positive, 1 false negative, 1 true negative
    probs = np.array([[0.9, 0.9], [0.1, 0.1]])
    targets = np.array([[1, 0], [1, 0]])
    m = pixel_metrics(probs, targets, threshold=0.5)
    assert abs(m["precision"] - 0.5) < 1e-9
    assert abs(m["recall"] - 0.5) < 1e-9
    assert abs(m["iou"] - 1 / 3) < 1e-9


def test_mask_turns_with_the_page():
    """a black bar on a tilted page must still lie under its mask after deskewing"""
    page = Image.new("RGB", (256, 256), (255, 255, 255))
    page.paste((0, 0, 0), (30, 60, 226, 80))
    page = page.rotate(6, resample=Image.BILINEAR, fillcolor=(255, 255, 255))
    ink = (np.asarray(page.convert("L")) < 128).astype(np.float32)
    after = preprocess(page, size=256)["rgb"].mean(axis=0) < 0.5
    aligned = align_mask(ink, page) > 0.5
    assert (after & aligned).sum() / (after | aligned).sum() > 0.8
    assert (after & (ink > 0.5)).sum() / (after | (ink > 0.5)).sum() < 0.7


def main():
    test_mask_turns_with_the_page()
    test_model_forward_shape()
    test_dataset_sample_shapes()
    test_service_predict_contract()
    test_pixel_metrics_known_values()
    print("all demo checks passed")


if __name__ == "__main__":
    main()
