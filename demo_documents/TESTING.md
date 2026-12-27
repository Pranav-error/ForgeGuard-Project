# Testing ForgeGuard

Five demo documents and a reference signature in this folder exercise the whole pipeline. Open the app
(locally at `http://127.0.0.1:8000`, or the hosted instance) and work through them in order.

**Hosted instance:** https://forgeguard-2wmt.onrender.com — free tier, so the **first
request after a few minutes idle takes ~30-60s to wake up**; it's fine after that. Data
resets on redeploy (no persistent disk on the free tier).

## 1. Sign in

From the landing page, click **Get started**. Create an account (any email/password) on the
"Create account" tab, then switch to "Sign in" and log in — you'll land on the Dashboard with
Verify and History links (and Admin, if you're an admin — see step 5).

## 2. Register a reference signature

Go to **Verify** from the top nav.

- **Signer ID:** `demo_signer`
- **Signature crop image:** `reference_signature.png`

Click **Register signature**.

If you registered it before the signature model changed, register it again: old references are ignored.

## 3. Upload each document

Use `demo_signer` as the Signer ID for the three identity cards and leave it blank for the invoices, which have
no signature. Results with the committed checkpoints:

| File | Document type | Score, label | Signature / tamper / OCR / anomaly | Why |
|---|---|---|---|---|
| `genuine_identity.png` | Identity card | 94, **Genuine** | 96 / 86 / 100 / 98 | Signed by the registered signer, nothing edited. |
| `impostor_signature.png` | Identity card | 87, **Suspicious** | 73 / 86 / 100 / 98 | Signed by someone else. The reason says `failed check: signature`, and that rules out "Genuine" whatever the average is. |
| `tampered_identity.png` | Identity card | 62, **Suspicious** | 49 / 33 / 100 / 88 | A patch was pasted on: the heatmap marks it. |
| `invoice_correct.png` | Invoice | 76, **Suspicious** | - / 47 / 100 / 96 | Net ($200.00) + Tax ($20.00) = Total ($220.00), so OCR is 100. Without a signature the label can't be "Genuine", and the tamper detector raises a false alarm here. |
| `invoice_mismatched.png` | Invoice | 65, **Suspicious** | - / 54 / 50 / 96 | The total is $500.00: `failed check: ocr`. |

For each upload, check:
- The four sub-score cards (signature/tamper/ocr/anomaly) and their colors
- The **reason** text naming the lowest-confidence check
- The **heatmap overlay** (tamper + impostor + genuine docs all produce one; invoices don't
  need to be examined visually in the same way, but the tamper model still runs on them)
- Expand **Raw response** to see the full JSON, including `ledger_block` (every upload anchors
  a new block — the index increments each time)

## 4. Try the missing-evidence path

Upload any document **without** a Signer ID. `sub_scores.signature` comes back `null`, the
reason text says `missing evidence: signature`, and the label is capped below "Genuine" even if
everything else looks good — the fusion stage never reaches "Genuine" on partial evidence.

## 5. Admin page (optional)

There's a real **Admin** page in the nav (only visible/accessible to the `admin` role), showing
the audit log and a "Run integrity check" button for the ledger. You need an admin account to
see it — self-registration always creates `verifier`, so create one from a shell:

```bash
# locally
python3 -m api.create_admin you@example.com yourpassword

# on the hosted Render instance, via the dashboard's Shell tab (needs your Render SSH key
# added first for `render ssh` / direct ssh to work — the Shell tab in the browser doesn't)
```

Then sign in with that account and open **Admin** from the nav. The integrity check re-derives
every ledger block's hash, compares every stored result with its block and reports whether the chain is
unbroken — try editing a block's `document_hash`, or a `final_score` in `verifications`, directly in `forgeguard.db` with a raw `UPDATE` statement and re-running it to
see it catch the tamper at the exact block (this is exactly
how it was verified while building the ledger — see the README).

## Regenerating these documents

`demo_documents/` is generated, not hand-made — see the script embedded in the project history,
or recreate similarly with `signature_verification.dataset.render_style_sample` (for
signatures) and plain `PIL.ImageDraw` **with a real TrueType font** (e.g.
`/System/Library/Fonts/Supplemental/Arial.ttf` on macOS — PIL's default bitmap font is too
low-resolution for Tesseract to read reliably; this was learned the hard way building this
exact kit: "Total" OCR'd as "Totat" at the default font, silently breaking the invoice
demo's arithmetic-gate test until the font was fixed).
