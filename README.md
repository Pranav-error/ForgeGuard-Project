# ForgeGuard

**ForgeGuard** is an AI-based document forgery detection and verification system. It accepts a
scanned or photographed document — an identity card, academic certificate, transcript, invoice,
bank statement, or signed legal page — and returns an explainable, evidence-based authenticity
decision: a 0–100 score, a label (**Genuine / Suspicious / Forged**), a plain-language reason, a
visual heatmap of any tampered region, and a tamper-evident record of which document was verified.

It is a college major project (REVA University, School of Computer Science & Engineering,
REVA Internship Opportunities program), built around five independent evidence sources combined
by one fusion stage, rather than a single end-to-end classifier — a design decision made directly
in response to gaps found in a 52-paper literature survey (see [Project documents](#project-documents)
below). **Both phases of the project plan are complete**: every service described in the design
documents is implemented, trained, tested, and verified working end to end through a real REST API.

---

## Table of contents

- [What ForgeGuard does](#what-forgeguard-does)
- [Architecture](#architecture)
- [Project documents](#project-documents)
- [Repository layout](#repository-layout)
- [The five services, in detail](#the-five-services-in-detail)
  1. [Tamper Detection and Localisation](#1-tamper-detection-and-localisation-tamper_localisation)
  2. [Signature Verification](#2-signature-verification-signature_verification)
  3. [OCR / Field Validation](#3-ocr--field-validation-ocr_validation)
  4. [Anomaly Detection (Phase 2)](#4-anomaly-detection-phase-2-anomaly_detection)
  5. [Fusion & Scoring](#5-fusion--scoring-fusion)
- [The Ledger (Phase 2 — blockchain-style anchoring)](#the-ledger-phase-2--blockchain-style-anchoring-ledger)
- [The Orchestrator and API (`api/`)](#the-orchestrator-and-api-api)
- [The Web Frontend (`web/`)](#the-web-frontend-web)
- [Competitive research behind this round](#competitive-research-behind-this-round)
- [Data design](#data-design)
- [Setup and running the system](#setup-and-running-the-system)
- [Results on real data](#results-on-real-data)
- [Training results on synthetic data](#training-results-on-synthetic-data)
- [Real-data fine-tuning (Phase 2)](#real-data-fine-tuning-phase-2)
- [Testing](#testing)
- [What's real vs. what's a documented stand-in](#whats-real-vs-whats-a-documented-stand-in)
- [Status](#status)
- [License](#license)

---

## What ForgeGuard does

A forged document often looks entirely normal to a human reviewer while carrying one altered
field — a date, a grade, a total, a pasted signature. Manual verification is slow, inconsistent,
and a single missed forgery can cause real financial or legal harm. ForgeGuard automates this by
combining four independent checks, because the literature survey found that no single technique
catches every forgery type:

1. **Is the page itself edited?** A dual-stream neural network looks for pixel-level tampering —
   splicing, copy-move, inpainting — using both noise-residual and semantic visual cues.
2. **Is the signature genuine?** A metric-learning model compares the signature on the page
   against stored reference signatures for the claimed signer.
3. **Do the text fields make sense?** OCR extracts the text; field-format rules and (for financial
   documents) an arithmetic check look for inconsistencies.
4. **Does the page look like a forgery type nobody trained the model on?** An autoencoder trained
   only on genuine documents flags pages that reconstruct poorly — a safety net for forgery types
   outside the other three checks' training distribution.

A fifth stage, **fusion**, combines all available evidence into one score, label, and reason —
never reaching "Genuine" if any check is missing or found a forgery — and every verification is
written to an append-only audit log and **anchored on a local hash-chain ledger**, so a later
change to a past document's stored hash, score, label or reason is detectable, see [The Ledger](#the-ledger-phase-2--blockchain-style-anchoring-ledger).

## Architecture

```
                         Client (web page / any HTTP client)
                                     |
                              API Gateway (auth, RBAC)
                                     |
                        Verification Orchestrator (api/orchestrator.py)
                     /        |             |              \
          Signature      Tamper         OCR / Field      Anomaly
          Verification   Localisation   Validation       Detection
          (writer-ind.   (SRM + RGB     (Tesseract +     (autoencoder,
           metric         dual-stream    regex rules +    genuine-only
           learning)      U-Net-style)   arithmetic       training)
                \              |         gate)           /
                 \             |             |          /
                  \____________|_____________|_________/
                               |
                      Fusion & Scoring (fusion/)
                     (weighted score, label, reason)
                               |
              ____________________________________
             |                                     |
     SQLite persistence                    Ledger (hash-chain anchor)
  (documents, verifications,              (every verification's document
   signatures, audit_log)                  hash becomes a tamper-evident
                                            block)
```

Every detector sits behind one fixed interface — image in, a small evidence dict out — so any one
of them can be replaced (a better model, a different algorithm, a real pretrained network once
labelled data exists) without touching the orchestrator, the API, or any other detector. This was
a deliberate response to a literature gap (Gap 8: supervised models only catch forgery types they
were trained on) and is the same property that let the anomaly detector and the ledger be added in
Phase 2 without changing a single line of the Phase 1 orchestrator's detector-calling logic beyond
adding one more call.

## Project documents

The project followed a four-stage design process before any service was implemented; each
document is both a PDF/DOCX deliverable and traceable, identifier-for-identifier, into the next:

| Document | Contents |
|---|---|
| **`Literature_Survey_Report.pdf`** | A survey of 52 IEEE papers (2018–2026) across four themes — signature verification, image tampering localisation, document/financial/legal forgery detection, and blockchain-anchored credential verification. Ends in **9 literature gaps** and the functional/non-functional requirements (`FR-*`, `NFR-*`) derived from them. |
| **`Project_Objectives.pdf` / `.docx`** | **Objectives O1–O9**, one per literature gap, each traced to the requirement IDs it is implemented through. The `.docx` is a fully editable native Word document. |
| **`System_Design_Document.pdf` / `.docx`** | The architecture above: four (now five) detector services behind one orchestrator, one REST API, one data model — implements O1–O9. Includes an SVG architecture diagram, the data schema, and an NFR-to-design-decision mapping table. |
| **`Detailed_Design_Document.pdf` / `.docx`** | Class/component breakdown, algorithms, data structures, and interface specs for every service — down to real code excerpts for the assigned module — plus a message-level sequence diagram and system-wide error handling. |
| **`ForgeGuard_IEEE_Paper.docx` / `.pdf`** | An IEEE-format paper draft summarising the survey and approach, with the full 5-author byline. |

All five are generated from HTML source (`report.html`, `objectives.html`, `design.html`,
`detailed_design.html`, `paper.html`) via headless-Chrome PDF printing and a pandoc→python-docx
pipeline for the editable `.docx` versions — see [Building the documents](#building-the-documents).

## Repository layout

```
ForgeGuard-Project/
├── tamper_localisation/     # Service 1 — assigned module (see below)
├── signature_verification/  # Service 2
├── ocr_validation/          # Service 3
├── anomaly_detection/       # Service 4 (Phase 2)
├── fusion/                  # Service 5 — combines all of the above
├── ledger/                  # Phase 2 — hash-chain anchoring (pure logic)
├── api/                     # Orchestrator, SQLite persistence, auth/RBAC, REST routes
├── web/                     # React + Vite + TypeScript + Tailwind frontend (see below)
├── scripts/                 # train_signature.py -- the signature model on real signatures
│                             #   train_real.py -- the anomaly (and trial tamper) models on real pages
│                             #   eval_real.py -- each model on the real test images
│                             #   real_sets.py -- loading and leak-free train/validation/test parts
│                             #   eval_decisions.py -- false accepts / false rejects of the whole pipeline
│                             #   fetch_sidtd.py, eval_real_data.py -- SIDTD images for the tamper model
│                             #   overfit_tamper.py -- can the tamper network learn at all?
├── demo_documents/          # Five documents to try, with the results to expect (TESTING.md)
├── tests/                   # HTTP test suite, also runs every service's self-check
├── *_checkpoint.pt          # The three trained models the API loads
├── data/sidtd/              # Real SIDTD/MIDV-2020 images (gitignored, not ours to redistribute;
│                             #   re-fetch with scripts/fetch_sidtd.py)
├── storage/heatmaps/        # Rendered heatmap overlays (generated at runtime, gitignored)
├── papers/, txt/            # The 52 literature-survey source papers (PDF) and text extracts
├── *.html, *_build.py       # Source templates + build scripts for the 5 project documents
├── *.pdf, *.docx            # The built project documents themselves
└── requirements.txt         # Full-system Python dependencies
```

Every one of the first six directories is real, working Python with its own self-check — there is
no directory in this list that is still just a design document. (An earlier version of this
repository also tracked five *generated* HTML build artifacts, which briefly made the repo's
language breakdown look HTML-heavy; those were removed from version control since they're fully
regenerable from the five real `.html` templates.)

## The five services, in detail

### 1. Tamper Detection and Localisation (`tamper_localisation/`)

The **assigned module** — the one the Detailed Design Document documents down to real code
excerpts. Detects and localises pixel-level image tampering (splicing, inpainting, copy-move).

- **`srm.py`** — 3 fixed, non-trainable Spatial Rich Model (SRM) high-pass filter kernels
  (horizontal residual, vertical residual, Laplacian-style), applied depthwise to every RGB
  channel. These expose noise-residual artefacts from editing that survive re-saving and are
  invisible to the eye — a classic forensic steganalysis technique.
- **`preprocess.py`** — deskew (a cheap row-variance angle search over ±10°, no OpenCV needed),
  resize/normalise to 256×256, and compute an Error Level Analysis (ELA) map (JPEG re-save at
  quality 90, pixel-wise diff) as one *supporting* signal alongside the SRM stream — not the sole
  signal, because the literature survey found ELA alone fails on clean, high-quality scans.
- **`model.py`** — `TamperLocaliser`: two independent encoders (an RGB+ELA stream, an SRM-residual
  stream, 32→64→128 channels each), fused with a 1×1 conv at the bottleneck, decoded back up with
  3 transpose-conv stages to a per-pixel tamper logit map. U-Net-style skip connections run from
  the RGB+ELA encoder to the matching decoder stage (added in Phase 2's real-data fine-tuning
  Round 2, after held-out real-edit IoU came back at 0.0000 without them — see
  [Real-data fine-tuning](#real-data-fine-tuning-phase-2)); the SRM stream fuses only at the
  bottleneck, as noise-residual evidence rather than spatial detail. ~436K trainable parameters
  — small enough to run on CPU or one consumer GPU.
- **`dataset.py`** — a synthetic splice generator (a document-like page with a randomly pasted
  patch and a pixel-accurate ground-truth mask), with rotation/blur/noise/JPEG-recompression
  augmentation standing in for real print-scan degradation.
- **`real_data.py`** (added in Phase 2, after a real false positive) — real document images from
  the public **SIDTD** dataset (built on MIDV-2020), composited onto a synthetic background with
  perspective warp and specular glare (`compose_on_background`) so the model sees a document *as
  a photographed object*, not just a rendered page. See
  [Real-data fine-tuning](#real-data-fine-tuning-phase-2) below and
  `tamper_localisation/README_REAL_DATA.md` for the full story, provenance and how to reproduce it.
- **`train.py` / `evaluate.py`** — a training loop (BCE + soft-Dice loss) and an evaluation script
  reporting precision/recall/F1/IoU/AUC on held-out data (never accuracy alone, per the
  literature's class-imbalance warning). `train.py --real-data` mixes `real_data.py`'s dataset
  in alongside the synthetic generator; `scripts/eval_real_data.py` is the before/after check
  against a real photo plus held-out SIDTD pairs.
- **`infer.py`** — `TamperLocalisationService`, the module's only external surface:
  `predict(image) -> {mask, heatmap, score, regions}`. `score` is a 0–100 tamper-confidence value
  (`round(100 × (0.6 × peak-confidence + 0.4 × flagged-area-coverage))`); `regions` are the top 5
  suspicious connected components (via `scipy.ndimage.label`), each with a bounding box and
  confidence, for the visual explanation a reviewer sees.

### 2. Signature Verification (`signature_verification/`)

- **`detector.py`** — a heuristic signature-region detector: finds the largest group of
  neighbouring ink strokes in the lower half of the page (connected-component analysis with small
  gaps bridged, filtered by area and aspect ratio to reject ruled lines). No object-detector training data exists yet, so this is a documented stand-in
  behind the exact same `detect()` contract a trained detector would use.
- **`cleaner.py`** — removes ruled lines (straight and across nearly the whole crop) and small noise
  specks, scales the ink to a 224x96 canvas and redraws every stroke at one width. The encoder sees
  only the shape of the strokes, not the pen: see [Results on real data](#results-on-real-data) for why.
- **`encoder.py`** — `SignatureEncoder`: a small CNN (4 blocks, 24→48→96→160 channels) that keeps a
  4x4 map of where the strokes are, with an L2-normalised 128-dimensional embedding output. It is
  trained with **triplet loss** so that distance in embedding space reflects "same signer vs. different
  signer" rather than any one signer's identity — a new signer needs no retraining, only new
  reference embeddings.
- **`dataset.py`** — synthetic "signer styles": a seeded set of stroke control points rendered
  with small jitter for genuine variation, a different seed entirely for an impostor.
- **`train.py` / `evaluate.py`** — triplet-margin-loss training on those styles, and an **Equal Error
  Rate (EER)** evaluation (the metric the literature survey's signature papers actually report).
- The shipped checkpoint was trained from scratch on **real signatures** (ChiSig with skilled
  forgeries, Mendeley without) and on those styles, by `scripts/train_signature.py`; see [Results on real data](#results-on-real-data).
- **`service.py`** — `SignatureService.verify(page, references) -> {similarity, decision, bbox}`.
  Storage-agnostic by design: it takes a list of reference embeddings in, not a `signer_id` —
  looking a signer up in the `signatures` table is the orchestrator's job, keeping this module
  swappable without touching the data layer.

### 3. OCR / Field Validation (`ocr_validation/`)

- **`engine.py`** — shells out to the installed `tesseract` binary directly (no Python OCR
  dependency added — the ladder rule: use what's already installed).
- **`fields.py`** — per-document-type regex rules: date and ID-number patterns for
  identity/certificate/legal documents; currency-amount extraction (`total`/`net`/`tax`) for
  financial documents.
- **`arithmetic.py`** — the financial arithmetic gate: `|total − (net + tax)| ≤ tolerance`.
- **`service.py`** — `OCRService.check(page, doc_type) -> {fields, flags, arithmetic_ok, ocr_sub_score}`.
  An unrecognised `doc_type` skips field validation rather than silently scoring it as a pass or
  a fail — logged as a gap in rule coverage, not hidden.

### 4. Anomaly Detection (Phase 2) (`anomaly_detection/`)

Directly answers **Gap 8** of the literature survey ("supervised classifiers only learn the
forgery types they were trained on") and **Objective O8** ("add an anomaly detector later without
redesigning the pipeline") — Phase 2's "later" is now.

- **`model.py`** — `ConvAutoencoder`: a small convolutional encoder-decoder (16→32→64→128 channels
  down, mirrored back up) trained to reconstruct genuine documents.
  The shipped checkpoint also learned from real letters, forms, receipts and pages; see
  [Results on real data](#results-on-real-data).
- **`dataset.py`** — a genuine-only synthetic document generator, deliberately independent of
  `tamper_localisation`'s generator (no shared private helpers) so this module can be replaced
  without touching the tamper module.
- **`train.py`** — trains on **genuine pages only** — the autoencoder never sees a single forged
  example, so it carries no assumptions about what a forgery looks like. A forgery type nobody
  anticipated should still reconstruct poorly, simply because it doesn't look like what "genuine"
  looks like.
- **`evaluate.py`** — reports the AUC separating genuine reconstruction error from an unseen
  forgery type (reusing `tamper_localisation`'s splice generator purely as an evaluation stand-in,
  never for training) and calibrates a detection threshold as `mean + 2·std` of genuine error.
- **`service.py`** — `AnomalyDetectionService.predict(image) -> {score, reconstruction_error}`.
  `score` is scaled against the calibrated threshold: it reaches 100 at `ANOMALY_SCALE` (6) times
  `ANOMALY_ERROR`. Both are in `fusion/thresholds.py` and belong to the shipped checkpoint.

### 5. Fusion & Scoring (`fusion/`)

The stage every other service's evidence flows into. **No end-to-end classifier** — a direct
response to Gap 5/6 of the survey (single-modality and opaque-decision systems miss forgeries and
can't be defended to a reviewer).

- Every sub-score is normalised to a common direction (0 = forged, 100 = genuine) before weighting.
  Signature similarity and the OCR pass-fraction are already genuine-direction; the tamper
  module's and the anomaly detector's scores are **forgery/anomaly-confidence** (higher = worse),
  so both are inverted (`100 − score`) — a real directional bug caught and fixed while building
  the fusion layer, now covered by a dedicated regression test
  (`test_tamper_direction_inverted`, `test_anomaly_direction_inverted`).
- `WEIGHTS = {signature: 0.3, tamper: 0.3, ocr: 0.2, anomaly: 0.2}`. All weights and thresholds of
  every service live in `fusion/thresholds.py`; changing one needs a redeploy.
- **A missing sub-score never lets the result reach "Genuine"**: its weight is redistributed
  across whatever evidence *is* available, and the label is capped at "Suspicious" (or lower).
  This applies uniformly to all four sources, including the Phase 2 anomaly score.
- **A check that found a forgery can't be outvoted**: a signature below the similarity threshold, a
  flagged tamper region or a total that doesn't add up caps the label at "Suspicious" as well,
  whatever the average is.
- The returned `reason` names any failed check, the lowest-confidence available check and any missing evidence —
  e.g. *"lowest-confidence check: tamper (28/100); missing evidence: signature"* — so a verifier
  can see exactly why a document was flagged, not just that it was.

## The Ledger (Phase 2 — blockchain-style anchoring) (`ledger/`)

Answers **Gap 9** of the literature survey (blockchain anchoring proves integrity only for
documents issued through the system, and few detectors keep an auditable record of their own
decisions) and **Objective O9**.

This is a **local, permissioned hash chain** — not a public/distributed blockchain. There's no
network, no consensus, no smart contract. What it does give, which is the actual property Gap 9
asked for: **every verification becomes tamper-evident, the document's hash and the decision.** Each block
stores `{document_id, verification_id, document_hash, record_hash, prev_hash, block_hash}`. `record_hash` is the
SHA-256 of everything stored about the verification (score, label, reason, sub-scores, times, document type and
uploader), so editing one of them in the database is detected, and so is deleting a result or the newest block.
What it doesn't cover: someone who can write to the database can delete the newest result together with its block, or
rebuild the whole chain; only an external anchor prevents that. Blocks from before `record_hash` was added still
cover the document's hash only. In each block, `block_hash` is the
SHA-256 of everything in the block including `prev_hash` — exactly the hash-linking mechanism a
real blockchain uses internally. `ledger/chain.py` holds the pure hash-chain math (no storage);
`api/db.py` persists blocks into a `ledger_blocks` table and anchors one new block per verification
from inside the orchestrator, right after the fused result is written.

**This was verified for real, not just unit-tested**: after anchoring two verifications, I edited
one block's stored `document_hash` directly in the SQLite file with a raw `UPDATE` statement —
bypassing the application entirely — and called `GET /admin/ledger/verify`. It correctly reported
`{"valid": false, "broken_at": 0}`, identifying the exact tampered block.

```python
# ponytail: a local hash chain, not a public ledger. Anchoring to a real chain
# (Ethereum/Hyperledger, papers [50], [51]) means swapping append()'s storage
# call for a transaction call; the block shape and verify_chain() contract
# stay the same.
```

## The Orchestrator and API (`api/`)

`api/orchestrator.py`'s `Orchestrator.verify()` is the only place that calls all five services:
pre-process once, run signature/tamper/OCR/anomaly, fuse, persist, anchor. If any one detector
raises an exception, the orchestrator catches it, logs it, and treats that evidence as *missing*
(not a failed request) — so a broken detector degrades the result instead of crashing the upload.

**Data layer** (`api/db.py`): SQLite (the already-installed stdlib option — Postgres is what the
System Design Document specifies for production; swapping the connection layer later changes
nothing about the schema or the query functions). Tables: `users`, `sessions`, `signatures`,
`documents`, `verifications`, `ledger_blocks`, `audit_log`.

**Auth & RBAC** (`api/auth.py`, NFR-9): every route except `/auth/*` and `/health` requires
`Authorization: Bearer <token>` from `/auth/login`; `/admin/*` routes additionally require the
`admin` role. The `/documents/{id}/*` routes answer only the user who uploaded the document, or an
admin; anyone else gets the same 404 as for an unknown id. Self-registration only ever creates a `verifier` account — `api/create_admin.py`
bootstraps an admin for testing. Passwords are stored as salted scrypt; accounts from
before that (plain SHA-256) are rehashed at their next login. Tokens are opaque and stop working 12 hours after login.
Five wrong passwords block that account from that address for 15 minutes, one address can create 20 accounts an hour
(`FORGEGUARD_REGISTER_LIMIT`), and a batch holds at most 20 files. The counters are in memory, so a restart clears them;
behind a proxy that hides the client address, everyone shares them.

**Input validation at trust boundaries** (`api/validation.py`): every route that accepts an
upload (`/signatures`, `/documents`, `/documents/batch`) routes through `load_image()`, which
caps upload size (10MB), rejects empty bodies, and decodes the file through PIL — a non-image
upload now returns a clean `400` instead of an unhandled `500` crashing out of `Image.open()`.
`require_doc_type()` allowlists `doc_type` the same way, so an unrecognized value is rejected
up front instead of silently falling through downstream. Batch upload validates `doc_type` once
for the whole request, then isolates per-file failures into that file's result row instead of
failing the entire batch.

**Routes:**

| Route | Auth | Description |
|---|---|---|
| `POST /auth/register` | — | Create a `verifier` account |
| `POST /auth/login` | — | Get a bearer token |
| `POST /signatures` | verifier | Register a reference signature for a signer; only the account that registered it is compared against it |
| `POST /documents` | verifier | Upload a document; runs the full 5-service pipeline synchronously and returns the fused result |
| `POST /documents/batch` | verifier | Same pipeline, one `doc_type` applied to any number of files in one request — competing products (Onfido, Jumio, AU10TIX) all offer bulk processing; this is the minimal real version |
| `GET /documents/{id}/verification` | owner or admin | Re-fetch a past result from SQLite |
| `GET /documents/{id}/file` | owner or admin | The original upload, as a download; 404 once its retention period is over |
| `GET /documents/{id}/heatmap` | owner or admin | The rendered tamper-heatmap overlay (PNG) |
| `GET /documents/{id}/report.pdf` | owner or admin | A downloadable PDF verification report (`api/report.py`, reportlab) — declared as FR-U3 from the first design draft, not actually built until now |
| `GET /documents/{id}/anchor` | owner or admin | The ledger block anchoring this document and its result |
| `GET /admin/audit-log` | admin | The append-only audit trail |
| `GET /admin/ledger/verify` | admin | Re-derive every ledger block's hash, compare every stored result with its block, and report the first broken one |
| `GET /verifications` | verifier | The signed-in user's own past verifications (History page) |
| `GET /analytics/summary` | verifier | Label breakdown, score averages, 14-day activity series (Analytics page) — not bare `/analytics`, see below |
| `GET /{anything-else}` | — | Falls through to the React app's `index.html` (client-side routing) — see [The Web Frontend](#the-web-frontend-web) |

A `POST /documents` response looks like:

```json
{
  "document_id": "...", "verification_id": "...",
  "score": 61, "label": "Suspicious",
  "reason": "lowest-confidence check: ocr (50/100); missing evidence: signature",
  "sub_scores": {"signature": null, "tamper": 72, "ocr": 50, "anomaly": 55},
  "tamper_regions": [{"bbox": [0, 0, 256, 256], "confidence": 0.53}],
  "signature_bbox": null,
  "ocr_fields": {"date": "01/02/2026"},
  "anomaly_reconstruction_error": 0.0019,
  "ledger_block": {"block_index": 3, "block_hash": "..."},
  "heatmap_url": "/documents/.../heatmap"
}
```

## The Web Frontend (`web/`)

A real React app — Vite + React + TypeScript + Tailwind CSS v4, React Router for client-side
routing, no CDN dependency at runtime (everything is compiled at build time). It replaced an
earlier single-page vanilla-HTML version after that version both looked unconvincing (one long
scrolling form, no real navigation) and had a real bug: it loaded Tailwind from
`cdn.tailwindcss.com`, which never loaded in the browser-automation environment used to test it,
silently breaking the entire layout. A real build step has no such runtime dependency to fail.

**Pages**, each a real route (`/`, `/login`, `/dashboard`, `/verify`, `/history`, `/analytics`, `/admin`):

| Route | Purpose |
|---|---|
| `/` | Public landing page — what ForgeGuard is, the four services, a "Get started" CTA. |
| `/login` | Sign in / create account (tab-switched), stores the session in `sessionStorage`. |
| `/dashboard` | Signed-in home — links to Verify, History and Analytics (and Admin, if the role is `admin`). |
| `/verify` | Register a reference signature, upload a document, see the full result (score, label, reason, four sub-score bars, heatmap overlay, raw JSON, a PDF report download) — and a third card for batch-verifying several documents at once, results in a table. |
| `/history` | Every document *this user* has verified (needs `documents.uploaded_by`, added for this), each row expandable with a report-download button. |
| `/analytics` | Total verifications, average score, label-breakdown bars, average sub-scores, and a 14-day activity chart — hand-rolled SVG/CSS, no charting library pulled in for four small visualisations. |
| `/admin` | Audit log table + a button that runs the ledger integrity check live. Guarded client-side; the API enforces the real guard (`auth.require_admin`). |

**Auth across pages:** the bearer token, role and email live in `sessionStorage` (not just a JS
variable — that would lose the session on every navigation in a real multi-page app), read into a
React context (`src/lib/auth.tsx`) that every page consumes via `useAuth()`. `ProtectedRoute` and
`AdminRoute` (`src/components/ProtectedRoute.tsx`) redirect to `/login` (or show a "for
administrators only" message) before rendering anything that needs a session.

**Heatmap images are fetched, not `<img src>`'d directly** — `GET /documents/{id}/heatmap`
requires the same bearer token every other route does, and `<img>` can't attach custom headers.
Caught this live (broken-image icon in the browser); fixed by fetching the PNG with the header and
handing the `<img>` a `URL.createObjectURL()` blob instead (`api.fetchHeatmap` in `src/lib/api.ts`).

**The heatmap visualisation itself was also fixed.** The first version blended the continuous
heatmap over the whole page; on a genuinely out-of-distribution input (a random photo, tried live
while reviewing this) the model's output saturates almost everywhere and the overlay became a
solid red wash — reads as "broken," not "here's the suspicious region." `api/visualize.py` now
tints only the thresholded mask and draws numbered boxes around the actual top regions, so it
stays legible even on nonsense input.

**Build/serve:** `npm run build` in `web/` produces `web/dist/`; `api/main.py` serves it from the
same FastAPI process (`/assets/*` for the hashed JS/CSS bundles, everything else falls through to
`index.html` so React Router's own client-side routes work on a hard refresh — a plain
`StaticFiles(html=True)` mount only does that fallback for `/` itself, not for `/dashboard` etc.,
which 404'd until this was added). One Docker image, one Render service, same as before — see
[Deploying to Render](#deploying-to-render); the Dockerfile now multi-stage builds the frontend
with `node:20-slim` before the Python stage copies in `web/dist/`.

For local development: run the backend (`uvicorn api.main:app --reload`) and, separately,
`npm run dev` in `web/` — its dev server proxies `/auth`, `/signatures`, `/documents`,
`/verifications`, `/admin/audit-log`, `/admin/ledger/*` and `/health` back to the backend (see
`web/vite.config.ts`). That proxy config deliberately does **not** use a bare `/admin` prefix —
it would also swallow requests to the SPA's own `/admin` *page* route, which shares the prefix
with the `/admin/*` API routes (caught live: a hard refresh on `/admin` returned the backend's
raw 404 JSON instead of the page). The same collision bit `/analytics` directly: the API route
was originally bare `GET /analytics`, *identical* to the page's own path, so a hard refresh there
always hit the API handler first and showed `{"detail":"missing bearer token"}` instead of the
page — caught live after reconnecting the browser mid-session. Fixed by moving the API route to
`/analytics/summary`, matching the `/admin/audit-log` pattern: the bare path is always the page.

## Competitive research behind this round

Every major competitor in this space (Onfido, Jumio, Veriff, AU10TIX) converges on the same
feature set: document authenticity + biometric/liveness checks + configurable risk scoring +
downloadable compliance reports + analytics dashboards + batch processing. ForgeGuard already had
strong document authenticity (four fused detectors) and configurable risk scoring (fusion
weights); the honestly-missing pieces were a downloadable report (declared as FR-U3 since the
first design draft, never built), analytics, and batch processing — all three closed this round.
Biometric/liveness checks (selfie-to-ID face matching) remain explicitly out of scope: building
one honestly needs real face data this project doesn't have.

## Data design

| Table | Columns |
|---|---|
| `users` | `id`, `email` (unique), `password_hash`, `role` (`verifier`\|`admin`), `created_at` |
| `sessions` | `token` (PK), `user_id`, `created_at` |
| `signatures` | `id`, `owner_id`, `signer_id`, `embedding` (JSON float array), `created_at` — 1–5 rows per account and signer |
| `documents` | `id`, `uploaded_by`, `doc_type`, `sha256_hash`, `uploaded_at` |
| `verifications` | `id`, `document_id`, `signature_sub_score`, `tamper_sub_score`, `ocr_sub_score`, `anomaly_sub_score`, `final_score`, `label`, `reason_text`, `created_at` |
| `ledger_blocks` | `block_index` (PK), `document_id`, `verification_id`, `document_hash`, `prev_hash`, `block_hash`, `created_at`, `record_hash` |
| `audit_log` | `id`, `action`, `verification_id`, `detail_json`, `created_at` — append-only, no `UPDATE`/`DELETE` path in application code |

Files live next to the database under `FORGEGUARD_DATA_DIR`: the original uploads in `storage/documents/` and
the heatmaps in `storage/heatmaps/`. Both are deleted after `FORGEGUARD_RETENTION_DAYS` (default 30; checked at
startup and on each upload), while hashes, scores and ledger blocks stay (NFR-3). The files are not encrypted by
the application; use an encrypted disk for real documents.

## Setup and running the system

```bash
pip install -r requirements.txt      # torch, fastapi, uvicorn, scipy, scikit-learn, etc.
brew install tesseract               # OCR binary, shelled out to directly (no Python wrapper)

# run all tests — no dataset needed
python3 -m unittest discover -s tests -t .

# run the backend
uvicorn api.main:app --reload

# in a second terminal: run the frontend dev server (proxies API calls to the backend above)
cd web && npm install && npm run dev
# open http://localhost:5173 -- register an account, sign in, register a reference
# signature, then upload a document

# bootstrap an admin account (self-registration only ever creates "verifier")
python3 -m api.create_admin admin@example.com somepassword
```

To run it the way it's actually deployed — one process, no separate dev server — build the
frontend and let the backend serve it:

```bash
cd web && npm install && npm run build && cd ..
uvicorn api.main:app --reload
# open http://127.0.0.1:8000
```

`api/main.py` automatically loads `tamper_checkpoint.pt`, `signature_checkpoint.pt`, and
`anomaly_checkpoint.pt` from the repo root if present. The three checkpoints trained for this
project (see [Results on real data](#results-on-real-data)) are committed to the repo — small enough
(~6.6MB total) that there's no reason to make a hosted deployment retrain on boot. To train your
own, see [Training each model](#training-each-model).

**Try it:** `demo_documents/` has five documents and a reference signature.
[`demo_documents/TESTING.md`](demo_documents/TESTING.md) lists the score and label each one should get.

### Deploying to Render

The app is Dockerised (`Dockerfile`) because it needs the `tesseract` binary installed alongside
the Python/torch stack, and `render.yaml` describes it as a Render **Blueprint**: an always-on web
service with a 1GB persistent disk mounted at `/data`, so the SQLite DB, uploaded documents,
heatmaps, and the ledger survive restarts and redeploys — not just the container's own filesystem.

This needs a paid plan: Render's **free tier has no persistent-disk support and spins the service
down after 15 minutes of inactivity**, which fails both "always-on" and "persistent." The
Blueprint requests the **Starter** plan (~$7/month) plus the disk's own small monthly cost — both
billed to whoever connects the repo, since that requires a Render account and payment method.

1. Push this repo to GitHub (already done) and sign in to Render with that GitHub account.
2. **New** → **Blueprint**, select this repo. Render reads `render.yaml` and proposes the
   `forgeguard` web service with its disk already configured — review and **Apply**.
3. First boot builds the Docker image (a few minutes, mostly the torch install) and starts
   `uvicorn` bound to Render's `$PORT`. Check `https://<your-service>.onrender.com/health`.
4. Create an admin account on the deployed instance — Render's dashboard has a **Shell** tab for
   the running service:
   ```bash
   python3 -m api.create_admin admin@example.com somepassword
   ```
   (`FORGEGUARD_DATA_DIR=/data` is already set from `render.yaml`, so this writes to the
   persistent disk, not the container's throwaway filesystem.)
5. Open the service URL — the same React app as local dev, now talking to the hosted API.

Local development is unaffected: `FORGEGUARD_DATA_DIR` defaults to the repo root when unset, which
is what running `uvicorn api.main:app --reload` on your own machine still does.

### Training each model

**The committed checkpoints were trained on real images.** The synthetic commands at the end of this section
give weaker models, so write them to another file and not over the committed ones. Every checkpoint has its own
threshold in `fusion/thresholds.py`: change both together.

Real images (set `FORGEGUARD_DATA` to the folder described in [Image folder](#image-folder)):

```bash
mkdir -p runs

# signatures: ChiSig and Mendeley, about 25 minutes on an Apple Silicon laptop
python3 -m scripts.train_signature --out runs/signature --steps 3000
python3 -m scripts.eval_real signature runs/signature/signature_best.pt      # test part, and the threshold

# unusual pages: letters, forms, receipts and document pages, about 2 minutes
python3 -m scripts.train_real anomaly --out runs/anomaly --epochs 80
python3 -m scripts.eval_real anomaly runs/anomaly/anomaly_best.pt

# edited regions: SIDTD templates and photos plus the synthetic generator
python3 -m scripts.fetch_sidtd
python3 -m tamper_localisation.train --real-data --epochs 10 --steps-per-epoch 30 --out runs/tamper.pt

# after any change: labels of complete documents, then all tests
python3 -m scripts.eval_decisions
python3 -m unittest discover -s tests -t .
```

After a new signature model, register every reference signature again. The same applies once after the update that made references private to the account: references stored before it match no account. New passwords need at least 8 characters.

Synthetic pages only, no dataset needed:

```bash
python3 -m tamper_localisation.train --epochs 15 --out runs/tamper_synthetic.pt
python3 -m tamper_localisation.evaluate --checkpoint runs/tamper_synthetic.pt --samples 128

python3 -m signature_verification.train --epochs 15 --out runs/signature_synthetic.pt
python3 -m signature_verification.evaluate --checkpoint runs/signature_synthetic.pt --samples 256

python3 -m anomaly_detection.train --epochs 15 --out runs/anomaly_synthetic.pt
python3 -m anomaly_detection.evaluate --checkpoint runs/anomaly_synthetic.pt --samples 150
```

### Building the documents

```bash
python3 build.py                      # -> Literature_Survey_Report.pdf
python3 objectives_build.py           # -> Project_Objectives.pdf
python3 objectives_docx_build.py      # -> Project_Objectives.docx (editable)
python3 design_build.py               # -> System_Design_Document.pdf
python3 design_docx_build.py          # -> System_Design_Document.docx (editable)
python3 detailed_design_build.py      # -> Detailed_Design_Document.pdf
python3 detailed_design_docx_build.py # -> Detailed_Design_Document.docx (editable)
python3 paper_build.py                # -> ForgeGuard_IEEE_Paper.pdf
python3 docx_build.py                 # -> ForgeGuard_IEEE_Paper.docx
```

Each `*_docx_build.py` must run after its matching `*_build.py` (it converts that script's
HTML output). All of these require Google Chrome installed at the default macOS path, and the
`.docx` builds additionally require `pandoc` and `python-docx`.

## Results on real data

Measured on real images the models never saw in training. The threshold of each model was chosen on
separate validation images, never on the test images. "Before" is the checkpoint trained on
synthetic pages only.

**Signatures** (test part, 3 references each. ChiSig: 330 signers, 645 genuine signatures, 440 skilled
forgeries, 1,630 signatures of other people. Mendeley: 82 signers, 1,967 genuine, 410 of other people, no
forgeries). "Sees the pen" is the previous checkpoint, "shape only" the shipped one:

| | Synthetic only | Sees the pen | **Shape only (shipped)** |
|---|---|---|---|
| EER, skilled forgeries, ChiSig (lower is better) | 38.9% | 13.2% | **22.3%** |
| EER, another person, ChiSig | 15.6% | 2.5% | **0.9%** |
| EER, another person, Mendeley | - | 15.1% | **10.0%** |
| Threshold | | 0.893 | **0.854** |
| Skilled forgeries accepted, ChiSig | | 13.2% | **20.5%** |
| Genuine signatures rejected, ChiSig / Mendeley | | 14.0% / 18.8% | **26.2% / 20.0%** |
| Another person accepted, ChiSig / Mendeley | | 0.25% / 12.9% | **0% / 2.2%** |

**Why a model with a worse forgery number is shipped.** The skilled forgeries in ChiSig were written with
other ink: on 75 validation signers, ink darkness alone separates them from genuine signatures (AUC 1.0),
and stroke width partly does (AUC 0.71). A model that sees the pen can score well without looking at the
handwriting (shortcut learning); a trial with gray values reached 6.7% on the validation signers that way.
A real forger can use the right pen, so the shipped model gets only the stroke shape. How much of the 13.2%
came from the pen is not known, and small traces may remain in the shape as well (AUC 0.60 to 0.66).

**How the signature model was trained:**

- 1,241 signers: 996 of ChiSig (237 of them with skilled forgeries, 1,185 images) and 245 people of Mendeley.
  Validation has 415 other signers, the test part 412. Signers are split by name (ChiSig) and by person
  (Mendeley), so no name or person is in two parts.
- Each step takes 12 signers, up to 4 genuine and 4 forged images each, and 3 synthetic styles. A skilled
  forgery counts as a different signer. Images are rotated, scaled and shifted at random.
- 3,000 steps; the weights with the best validation result (step 2,250) are shipped.
- Of the Mendeley set, 1,399 repeated images were left out, and people whose images also appear under another
  person.
- A second round with forgeries in half of every batch and randomly bent strokes gave no gain (26.2% on
  validation, the same as before) and is not used. On signers it trained on the model reaches 10%, on
  comparable new ones 20%: it needs more real forgeries, not more training.

**Unusual pages** (120 scanned letters and forms, 40 receipts, 200 document pages):

| | Before | Now |
|---|---|---|
| Genuine pages flagged by mistake, at the shipped threshold | 100% | **3.5 to 5%** |
| Telling a copied-and-moved patch from a genuine page (AUC, 0.5 = guessing) | 0.50 | 0.51 to 0.53 |
| Really edited pages (RTM) flagged | - | 4.7% |

**Edited regions** (RTM test part: 300 edited and 200 genuine pages): pixel IoU 0.003, page AUC 0.57,
and 55% of the genuine pages get a false region. **On real edits this detector is close to guessing.**
Four training attempts on real edited pages did not change that, so its checkpoint is unchanged.

What this means in use:

- A signature result is a reason to look closer, not proof: about 1 in 5 skilled forgeries is accepted,
  and 1 in 4 (ChiSig) to 1 in 5 (Mendeley) genuine signatures is rejected.
- All skilled forgeries are of Chinese signatures; Indian signatures are untested. One volunteer may have
  written signatures in both the training and the test part, because ChiSig doesn't name its writers.
- **After an update to this version every reference signature must be registered again.** The new model
  can't compare with references stored by the old one.

Reproduce: `python3 -m scripts.eval_real signature signature_checkpoint.pt` and
`python3 -m scripts.eval_real anomaly anomaly_checkpoint.pt` (set `FORGEGUARD_DATA` to the image folder).

### Data used

This is an academic project; the images are not ours.

| Dataset | Used for | Terms | Where |
|---|---|---|---|
| [ChiSig](https://github.com/dskezju/ChiSig) | signatures | non-commercial purposes only | from its authors |
| [Offline Handwriting Signature](https://data.mendeley.com/datasets/ghvhwcpkbg/1) (Mendeley) | signatures, genuine only; repeated images left out | CC BY 4.0 | from its authors |
| [RTM](https://github.com/DrLuo/RTM) | genuine pages, tests on edited pages | non-commercial academic research only | from its authors |
| [RVL-CDIP](https://huggingface.co/datasets/aharley/rvl_cdip) | genuine pages | no open license | from its authors |
| [CORD v2](https://huggingface.co/datasets/naver-clova-ix/cord-v2) | genuine receipts | CC BY 4.0 | Releases page of this repository |
| [SIDTD](https://tc11.cvc.uab.es/datasets/SIDTD_1) | edited ID templates and photos | CC BY-SA 3.0 | Releases page of this repository |

Because of these terms, use the signature and anomaly checkpoints for academic, non-commercial work only.

### Image folder

The scripts read `FORGEGUARD_DATA`. Images that may be shared are on the Releases page; get the others from
their authors. The scripts expect these names, converting the originals is not automated here:

| Folder | Contents |
|---|---|
| `chisig/` | `NAME-ID-N.jpg`, all numbers. `ID` up to 100 is a genuine writer, `ID` + 100 the forgeries of that writer |
| `mendeley_sig/` | images, and `files.csv` with the image name in column 4 and the person in column 5 |
| `rtm/` | `split.json`, `native/` (training), `img/` (validation and test), `mask/` |
| `rvl_cdip/`, `cord_v2/` | page images, `.tif` or `.jpg` |
| `sidtd_test/` | `reals/`, `fakes/`, `clips_reals/`, `clips_fakes/`, `manifest.json` |

## Training results on synthetic data

A 15-epoch run on each of the three learned models, on their respective synthetic generators:

| Model | Metrics |
|---|---|
| Tamper localisation | precision 0.929, recall 0.966, **F1 0.947**, **IoU 0.900**, AUC 0.997 |
| Signature verification | **EER 1.6%**, accuracy 98.4% at the EER threshold (0.88) for the first checkpoint |
| Anomaly detection | **AUC 1.000** separating genuine reconstruction error from an unseen (spliced) forgery type |

These numbers describe how well each model learned its *synthetic* task, not real-document
accuracy — see [What's real vs. what's a documented stand-in](#whats-real-vs-whats-a-documented-stand-in).
What they did confirm, **verified live through the real API with those first checkpoints loaded**,
not just the offline eval scripts:

- Through the full detect→clean→embed→compare path on generated pages, signers the model never saw
  are told apart with an EER of 9.0% (300 signers), not the 1.6% the encoder reaches on clean
  training-style renders.
- A tampered page scores below a genuine one on tamper evidence (21 vs. 45).
- A spliced page's anomaly reconstruction error is ~7× a genuine page's (0.0133 vs. 0.0019), and
  after recalibrating the score's dynamic range against that live observation, the genuine page
  reads as uncertain (55/100) while the tampered page reads as fully flagged (0/100) — not both
  saturated to the same value, which the first calibration attempt did.
- The ledger anchors every verification, and tampering a past block's stored hash directly in the
  database — bypassing the API — is detected by `GET /admin/ledger/verify` at the exact block.

### What the whole pipeline decides

The numbers above are per model. `python3 -m scripts.eval_decisions` runs complete documents through
the pipeline and counts the labels (`--samples 20`). "Before" has the same code with the old
signature and anomaly checkpoints and thresholds:

| Documents | n | Genuine | Suspicious | Forged | Before: Genuine / Suspicious / Forged |
|---|---|---|---|---|---|
| Generated, genuine, signed by the registered signer | 40 | **26** | 14 | 0 | 3 / 37 / 0 |
| Generated, forged (other signer, pasted patch, wrong total) | 60 | **0** | 60 | 0 | 0 / 59 / 1 |
| SIDTD, genuine (28 flat templates, 40 camera photos) | 68 | 0 | 66 | **2** | 0 / 23 / 45 |
| SIDTD, forged templates held out from training | 40 | **0** | 39 | 1 | 0 / 9 / 31 |

So the system accepts no forgery in this set, clears 26 of 40 genuine documents instead of 3, and calls
2 of 68 genuine ID images forged instead of 45. The price: forged ID templates now come out as
"Suspicious" too, where 31 of 40 used to be "Forged". That was not skill, the old thresholds called
genuine ID images forged almost as often. On real ID images the pipeline still can't tell genuine from
forged: the tamper score is the same for both (50 and 52 of 100), and without a signature reference
"Genuine" is ruled out by design.

## Real-data fine-tuning (Phase 2)

Found live, not in the literature survey: a real photo of a physical, laminated REVA University
ID card — background behind it, a camera angle, glare — was scored **"Forged", 14/100**, with
the tamper heatmap flagging **95% of the frame at 100% confidence**. The root cause, confirmed by
running the model directly: `tamper_localisation/dataset.py`'s synthetic generator always fills
the *entire* frame edge-to-edge with a flat page. It never once showed the model a document as a
physical object on a background, at an angle, under uneven light — so any real phone photo was
wildly out-of-distribution, and the model reacted by flagging almost everything.

**The fix** (`tamper_localisation/real_data.py`):

- Pulled real images from the public **SIDTD** dataset (Ramos Terrades et al., built on
  **MIDV-2020**) — 328 real + 400 forged ID-template images, and 509 actual camera photos of
  printed mock documents on real backgrounds. Only the files actually used were downloaded (via
  `remotezip`'s ranged HTTP reads), not the full 1.3GB/23GB source archives.
- Real/fake template pairs are pixel-aligned (same template, one field edited), so a thresholded
  pixel diff *is* an accurate ground-truth tamper mask — no manual annotation needed.
- `compose_on_background()` places a document on a synthetic background with a PIL-only
  perspective warp and a soft specular-glare overlay, carrying the tamper mask through the exact
  same transform so supervision stays pixel-accurate in the final composited frame.
- The real camera photos (genuine, zero-mask) are the more direct fix: the model had never seen
  a *genuine* example that looked photographed, only flat synthetic pages — so anything
  photographed read as anomalous. These teach it what a genuine photographed document looks like
  directly, no synthetic compositing involved.
- **Round 2**: after Round 1 left held-out real-edit IoU at a dead 0.0000, added U-Net-style
  skip connections to `model.py` (its own `ponytail:` note already named this as the fix for
  exactly this situation), and roughly doubled the real data above. Retrained from scratch —
  the architecture change means Round 1's checkpoint doesn't load into it.

**Result, verified live through the actual running API** on the exact photo that exposed the bug:

| | Original | Round 1 | Round 2 |
|---|---|---|---|
| Fusion score / label | 14 / **Forged** | 43 / **Suspicious** | 51 / **Suspicious** |
| Tamper sub-score (genuine-direction) | ~0 | 68 | 86 |
| Flagged area of the frame | 95% | ~0% | 0% |
| Held-out real-edit pixel IoU (40 pairs) | — | 0.0000 | **0.0282** |
| Synthetic-benchmark IoU (unaffected check) | 0.900 | 0.770 | 0.790 — still clearly functional |

**Reported honestly, not papered over**: 0.0282 IoU is a real, measured step off zero — the
model can now localise *some* real, subtle edits it previously missed entirely — but it's still
far below a localiser you'd want to rely on for a precise boundary. Pixel-precise localisation
of small real-world edits (a single changed digit or date, under 1% of pixels) remains the
weakest part of this module. A Round-1 attempt to fix this by upweighting the rare
positive-pixel class (`--pos-weight`) made the real-photo result *worse* without improving IoU,
so it wasn't kept; Round 2's architecture change (skip connections) is what actually moved the
number. Full writeup, per-forgery-type breakdown and reproduction steps in
`tamper_localisation/README_REAL_DATA.md`.

Signature verification and anomaly detection were trained on real images later; see
[Results on real data](#results-on-real-data).

## Testing

Every service ships a dependency-free self-check runnable with no dataset and no trained
checkpoint (`python3 -m <module>.test_module`), asserting real behaviour, not just "does it
import" — shape/contract checks, known-value checks (EER on a hand-computed example, pixel metrics
on a hand-computed 2×2 mask, hash-chain tampering detection, strokes surviving at 36 angles and 12 pen widths, the same signature
written with a thin gray and a thick black pen), and directional checks (genuine >
impostor, tamper-direction inversion, anomaly-direction inversion). All six currently pass:
`tamper_localisation`, `signature_verification`, `ocr_validation`, `fusion`, `anomaly_detection`,
`ledger`.

Beyond the self-checks, the full system has been exercised live end to end multiple times through
a running `uvicorn` server with real HTTP requests — registration, login, role-based 401/403s,
signature registration, document upload with and without a registered signer, heatmap retrieval,
audit-log listing, ledger anchoring, and ledger-tampering detection.

`tests/` automates this: `python3 -m unittest discover -s tests -t .` starts the real server on
127.0.0.1 with a throwaway data directory and checks login and password storage, who may read which
route, upload boundaries (byte-exact size limit, truncated and corrupt files, invalid `doc_type`),
batch isolation, one complete invoice verification, the retention period and the ledger check (an edited score,
label or block is found), and runs all six
self-checks. GitHub Actions runs the same command on every push (`.github/workflows/tests.yml`).

`python3 -m scripts.report_cases` reruns the 16 test cases of the Phase-1 report on the demo documents and
measures the time per page.

The live testing has
caught and fixed real bugs along the way, not just the two originally documented here (a SQLite
thread-affinity crash under FastAPI's threadpool, and an overly-strict signature-detector area
threshold that rejected genuine thin pen strokes): a truncated-but-header-valid upload that 500'd
instead of returning a clean 400 (PIL only decodes pixels lazily, so the existing exception
handler didn't catch it), a signature sub-score that could go negative (cosine similarity ranges
over [-1, 1], not [0, 1] as the scoring code assumed), and — the most consequential — a real
photo of a genuine, physical ID card scoring "Forged" at 14/100 because the tamper model had
never once been trained on anything but a flat, full-bleed synthetic page; see
[Real-data fine-tuning](#real-data-fine-tuning-phase-2) for how that one was actually fixed, not
just patched around.

## What's real vs. what's a documented stand-in

Every simplification in this codebase is marked inline with a `# ponytail:` comment naming the
ceiling and what to upgrade to. The short version:

| Real, not a stand-in | Documented stand-in (training data) |
|---|---|
| Tesseract OCR (actual binary, actual text extraction) | The signature region detector (a heuristic, not a trained detector) |
| SQLite persistence (actual writes/reads) | Copy-moved patches made from genuine pages, to test the anomaly detector |
| The hash-chain ledger and its tamper-detection property | `tamper_localisation`'s real-world *tampered* examples — real for genuine-but-photographed inputs (SIDTD/MIDV-2020), still synthetically-composited for tampered-and-photographed ones; see below |
| Auth/RBAC role separation | |
| Fusion's scoring/weighting/missing-evidence logic | |
| Every detector's fixed interface and the orchestrator's failure isolation | |

All three learned models have now seen real images, and
[Results on real data](#results-on-real-data) says how far that carries: other people's signatures are told apart well, skilled forgeries only
partly, the anomaly detector gives few false alarms, and edited regions are close to guessing. Still
missing are Indian signatures and real photographs of actually tampered physical documents
(`tamper_localisation/README_REAL_DATA.md`).

## Status

**Both Phase 1 and Phase 2 are complete.**

- **Phase 1**: tamper localisation, signature verification, OCR/field validation, and fusion &
  scoring — all implemented, trained, tested, and wired through a working, authenticated REST API
  with SQLite persistence and an append-only audit log.
- **Phase 2**: an anomaly-detection worker (for forgery types outside the other models' training
  distribution) and a hash-chain ledger anchoring every verification — both
  implemented behind the same replaceable-detector interface as Phase 1, with no changes required
  to the orchestrator's existing detector-calling pattern beyond adding the new calls.
- **Frontend**: a real React + Vite + TypeScript + Tailwind single-page app (`web/`) with seven
  routes — including Analytics and batch verification — persistent sessions, and role-gated pages,
  served by the same backend in one Docker image. See [The Web Frontend](#the-web-frontend-web).
- **Closed the competitive gaps found by researching Onfido/Jumio/Veriff/AU10TIX**: a downloadable
  PDF verification report (`api/report.py`, declared as FR-U3 since the first design draft, never
  built until now), an Analytics dashboard, and batch document verification.

- **All three learned models are trained with real images**: tamper localisation (the assigned module) trains on
  real SIDTD/MIDV-2020 images as well as the synthetic generator, after a real false positive on
  a photographed document was found, traced and fixed live — see
  [Real-data fine-tuning](#real-data-fine-tuning-phase-2). Signature verification and anomaly
  detection are trained on real images as well; see [Results on real data](#results-on-real-data).

**What would help most next:** Indian signatures with skilled forgeries (such as BHSig260), and real edited
documents for the tamper detector.

What remains explicitly out of scope, by original design choice, not as incomplete work: a public
blockchain network (the ledger is intentionally local/permissioned — see
[The Ledger](#the-ledger-phase-2--blockchain-style-anchoring-ledger)).

## License

The papers under `papers/` and `txt/` are included for reference as part of the literature survey
and remain the copyright of their respective publishers (IEEE and others) — they are not covered
by any license on this repository's own content.
