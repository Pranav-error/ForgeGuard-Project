"""Self-check: python3 -m signature_verification.test_module"""
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage

from .cleaner import INPUT, clean, prepare, thin
from .dataset import SignatureTripletDataset, render_style_sample
from .detector import detect
from .encoder import SignatureEncoder
from .evaluate import compute_eer
from .service import SignatureService


def test_detector_finds_drawn_blob():
    page = Image.new("L", (300, 400), 255)
    draw = ImageDraw.Draw(page)
    draw.line([(50, 350), (90, 330), (130, 360), (170, 320)], fill=0, width=3)
    found = detect(page.convert("RGB"))
    assert found is not None
    x, y, w, h = found["bbox"]
    assert w > 0 and h > 0
    assert y >= 400 * 0.5  # within the bottom search band


def test_detector_returns_the_whole_signature():
    # three separate strokes above a signature line, with a caption further down
    page = Image.new("L", (500, 650), 255)
    draw = ImageDraw.Draw(page)
    for x in (70, 115, 160):
        draw.line([(x, 520), (x + 15, 560), (x + 30, 530)], fill=0, width=3)
    draw.line([(50, 575), (300, 575)], fill=0, width=2)
    draw.text((60, 620), "Signature", fill=0)
    x, y, w, h = detect(page)["bbox"]
    assert abs(x - 70) <= 3 and abs(x + w - 190) <= 3, (x, w)
    assert y >= 515 and y + h <= 566, (y, h)


def test_signature_matches_itself_at_any_crop():
    service = SignatureService()
    signature = render_style_sample(style_seed=1, sample_seed=1)
    page = Image.new("RGB", (500, 650), (255, 255, 255))
    page.paste(signature, (200, 450))
    x, y, w, h = detect(page)["bbox"]
    # compare the embeddings, not their similarity: an untrained encoder finds everything similar
    assert np.allclose(service.embed(page.crop((x, y, x + w, y + h))), service.embed(signature), atol=1e-6)


def test_detector_none_on_blank_page():
    page = Image.new("RGB", (300, 400), (255, 255, 255))
    assert detect(page) is None


def test_cleaner_removes_long_line_keeps_signature():
    img = Image.new("L", (128, 128), 255)
    draw = ImageDraw.Draw(img)
    draw.line([(0, 100), (128, 100)], fill=0, width=1)  # ruled line
    draw.line([(20, 40), (40, 60), (60, 30), (80, 50)], fill=0, width=3)  # signature-like stroke
    out = clean(img)
    arr = np.asarray(out)
    assert arr.shape == (128, 128)
    assert (arr < 255).sum() > 0  # something survived (the stroke)


def test_cleaner_keeps_a_long_straight_stroke():
    img = Image.new("L", (200, 100), 255)
    ImageDraw.Draw(img).line([(100, 15), (100, 85)], fill=0, width=3)
    ImageDraw.Draw(img).line([(20, 50), (140, 50)], fill=0, width=3)
    out = np.asarray(clean(img)) == 0
    assert out[20:80, 100].all() and out[50, 25:135].all()


def test_thinning_keeps_every_stroke():
    for angle in range(0, 180, 5):
        for width in range(1, 13):
            img = Image.new("L", (160, 160), 0)
            dx, dy = 60 * np.cos(np.radians(angle)), 60 * np.sin(np.radians(angle))
            ImageDraw.Draw(img).line([(80 - dx, 80 - dy), (80 + dx, 80 + dy)], fill=255, width=width)
            line = thin(np.asarray(img) > 0)
            ys, xs = np.nonzero(line)
            length = np.hypot(np.ptp(xs), np.ptp(ys))
            assert length > 120 - 1.5 * width - 3, (angle, width, length)
            assert line.sum() <= 2 * 121, (angle, width, line.sum())
            assert ndimage.label(line, np.ones((3, 3)))[1] == 1, (angle, width)


def test_input_ignores_the_pen():
    # the same strokes with a thin gray pen and with a thick black one
    def draw(fill, width):
        img = Image.new("L", (300, 130), 255)
        d = ImageDraw.Draw(img)
        d.line([(20, 90), (80, 30), (140, 100), (200, 40), (270, 80)], fill=fill, width=width, joint="curve")
        return prepare(img) == 0
    a, b = draw(120, 4), draw(0, 9)
    near = lambda m: np.asarray(Image.fromarray(m).convert("L").filter(ImageFilter.MaxFilter(7))) > 0
    assert (a & near(b)).sum() > 0.95 * a.sum() and (b & near(a)).sum() > 0.95 * b.sum()
    assert abs(a.sum() / b.sum() - 1) < 0.1
    assert prepare(Image.new("L", (50, 30), 255)).min() == 255  # a blank crop stays blank


def test_encoder_output_shape_and_norm():
    model = SignatureEncoder()
    x = torch.rand(4, 1, *INPUT[::-1])
    out = model(x)
    assert out.shape == (4, 128)
    norms = out.norm(dim=1)
    assert torch.allclose(norms, torch.ones(4), atol=1e-4)


def test_dataset_triplet_shapes_and_style_consistency():
    ds = SignatureTripletDataset(length=2, seed=1)
    a, p, n = ds[0]
    assert a.shape == p.shape == n.shape == (1, 128, 128)
    # two renders of the same style should be more similar (lower MSE) than different styles
    s1 = np.asarray(render_style_sample(style_seed=10, sample_seed=1), dtype=np.float32)
    s2 = np.asarray(render_style_sample(style_seed=10, sample_seed=2), dtype=np.float32)
    s3 = np.asarray(render_style_sample(style_seed=20, sample_seed=3), dtype=np.float32)
    same_style_diff = np.mean((s1 - s2) ** 2)
    diff_style_diff = np.mean((s1 - s3) ** 2)
    assert same_style_diff < diff_style_diff


def test_eer_known_values():
    genuine = np.array([0.9, 0.85, 0.95, 0.8])
    impostor = np.array([0.1, 0.2, 0.05, 0.15])
    m = compute_eer(genuine, impostor)
    assert m["eer"] < 0.1
    assert m["accuracy"] > 0.9


def test_service_verify_contract():
    service = SignatureService()
    page = Image.new("RGB", (300, 400), (255, 255, 255))
    draw = ImageDraw.Draw(page)
    draw.line([(50, 350), (90, 330), (130, 360), (170, 320)], fill=(0, 0, 0), width=3)

    ref = service.embed(page.crop((40, 310, 190, 370)))
    out = service.verify(page, references=[ref])
    assert out["decision"] in ("genuine", "forged")
    assert -1.0 <= out["similarity"] <= 1.0
    assert len(out["bbox"]) == 4

    old = service.verify(page, references=[np.ones(64, dtype=np.float32)])
    assert old["decision"] == "no_references"  # stored by the previous, 64-dimensional model

    out_empty = service.verify(page, references=[])
    assert out_empty["decision"] == "no_references"

    blank = Image.new("RGB", (300, 400), (255, 255, 255))
    out_none = service.verify(blank, references=[ref])
    assert out_none["decision"] == "not_found"


def main():
    test_detector_finds_drawn_blob()
    test_detector_returns_the_whole_signature()
    test_signature_matches_itself_at_any_crop()
    test_detector_none_on_blank_page()
    test_cleaner_removes_long_line_keeps_signature()
    test_cleaner_keeps_a_long_straight_stroke()
    test_thinning_keeps_every_stroke()
    test_input_ignores_the_pen()
    test_encoder_output_shape_and_norm()
    test_dataset_triplet_shapes_and_style_consistency()
    test_eer_known_values()
    test_service_verify_contract()
    print("all demo checks passed")


if __name__ == "__main__":
    main()
