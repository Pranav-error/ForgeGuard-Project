"""Every number that decides a label, in one place.

Recalibrate here, then rerun `python3 -m scripts.eval_decisions` and compare the false accepts
and false rejects before and after. Don't tune a number to make one document pass.
"""

# --- fusion/service.py
WEIGHTS = {"signature": 0.3, "tamper": 0.3, "ocr": 0.2, "anomaly": 0.2}
GENUINE = 80          # fused score from which a fully checked document is "Genuine"
SUSPICIOUS_FLOOR = 40  # below this it is "Forged"

# --- signature_verification/service.py
SIGNATURE_SIMILARITY = 0.854  # cosine similarity from which a signature counts as the signer's; equal error
                              # rate against skilled forgeries on the ChiSig validation signers. It belongs
                              # to this signature_checkpoint.pt: change both together

# --- tamper_localisation/infer.py and api/visualize.py
TAMPER_PIXEL = 0.5  # heatmap confidence from which a pixel counts as tampered

# --- anomaly_detection/service.py
ANOMALY_ERROR = 0.00827  # 95th percentile of the reconstruction error on 218 genuine validation pages
                         # (scripts/eval_real.py anomaly); belongs to this anomaly_checkpoint.pt
ANOMALY_SCALE = 6  # the score saturates at ANOMALY_SCALE * ANOMALY_ERROR
