"""Every number that decides a label, in one place.

Recalibrate here, then rerun `python3 -m scripts.eval_decisions` and compare the false accepts
and false rejects before and after. Don't tune a number to make one document pass.
"""

# --- fusion/service.py
WEIGHTS = {"signature": 0.3, "tamper": 0.3, "ocr": 0.2, "anomaly": 0.2}
GENUINE = 80          # fused score from which a fully checked document is "Genuine"
SUSPICIOUS_FLOOR = 40  # below this it is "Forged"

# --- signature_verification/service.py
SIGNATURE_SIMILARITY = 0.75  # cosine similarity from which a signature counts as the signer's

# --- tamper_localisation/infer.py and api/visualize.py
TAMPER_PIXEL = 0.5  # heatmap confidence from which a pixel counts as tampered

# --- anomaly_detection/service.py
ANOMALY_ERROR = 0.00071  # mean + 2*std of genuine reconstruction error from a 15-epoch
                         # training run (see anomaly_detection.evaluate); recalibrate
                         # with the same command after retraining on new data
ANOMALY_SCALE = 6  # the score saturates at ANOMALY_SCALE * ANOMALY_ERROR
# ponytail: the autoencoder's genuine-error variance is tight (std 7e-5), so a
# score scaled against a narrow multiple of the threshold saturates almost any
# out-of-sample genuine page to 100, not just real forgeries -- observed live
# (0.0019, ~2.7x threshold, saturated under a 2x scale). A scale of 6 gives real
# forgeries (observed ~0.013, ~18x threshold) room to sit clearly above
# marginal genuine pages instead of both reading as "100". Re-tune it
# against a held-out, non-training-distribution genuine sample before
# trusting this on real documents -- the threshold itself only ever saw
# training-distribution data.
