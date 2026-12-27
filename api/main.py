"""ForgeGuard REST API -- FR-P1 (Detailed Design Document Section 8).

    uvicorn api.main:app --reload

Checkpoints are part of the app image and always load from ROOT. The SQLite
DB, heatmaps and uploaded documents are *data*, not app code: they live under
FORGEGUARD_DATA_DIR (defaults to ROOT for local dev) so a hosting platform
can point it at a persistent volume -- e.g. Render's disk mounted at /data --
without surviving only as long as the container does.

The frontend is the React app in web/ (Vite + React Router). Its production
build (web/dist/, produced by the Dockerfile) is served from "/" with
html=True so client-side routes (e.g. /dashboard on a hard refresh) fall
back to index.html -- mounted *after* every API route below so it never
shadows them. For local development, run the backend here and `npm run dev`
in web/ separately (its Vite dev server proxies API calls back to this app).
"""
import os
import sqlite3
import time
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image

from . import auth, db
from .orchestrator import Orchestrator
from .report import build_report_pdf
from .validation import load_image, require_doc_type
from .visualize import overlay_heatmap

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("FORGEGUARD_DATA_DIR", str(ROOT)))
STORAGE = DATA_DIR / "storage" / "heatmaps"
STORAGE.mkdir(parents=True, exist_ok=True)
UPLOADS = DATA_DIR / "storage" / "documents"  # the original files, as uploaded
UPLOADS.mkdir(parents=True, exist_ok=True)
# Per client address. Behind a proxy that does not forward the address, everyone shares these.
REGISTER_LIMIT = int(os.environ.get("FORGEGUARD_REGISTER_LIMIT", "20"))  # new accounts an hour
MAX_BATCH_FILES = 20
RETENTION_DAYS = float(os.environ.get("FORGEGUARD_RETENTION_DAYS", "30"))
DB_PATH = str(DATA_DIR / "forgeguard.db")
STATIC_DIR = ROOT / "web" / "dist"  # the built React app (web/) -- see Dockerfile

app = FastAPI(title="ForgeGuard")

orchestrator: Orchestrator | None = None


def delete_old_files() -> None:
    """NFR-3: documents and their heatmaps go after RETENTION_DAYS; hashes, scores and ledger stay.

    # ponytail: runs at startup and on each upload, so an idle server deletes late; add a timer
    # if the period has to be exact.
    """
    oldest = time.time() - RETENTION_DAYS * 86400
    for path in (*UPLOADS.iterdir(), *STORAGE.glob("*.png")):
        if path.stat().st_mtime < oldest:
            path.unlink(missing_ok=True)


@app.on_event("startup")
def startup():
    global orchestrator
    delete_old_files()
    db.connect(DB_PATH).close()  # ensure schema exists
    tamper_ckpt = ROOT / "tamper_checkpoint.pt"
    signature_ckpt = ROOT / "signature_checkpoint.pt"
    anomaly_ckpt = ROOT / "anomaly_checkpoint.pt"
    orchestrator = Orchestrator(
        tamper_checkpoint=str(tamper_ckpt) if tamper_ckpt.exists() else None,
        signature_checkpoint=str(signature_ckpt) if signature_ckpt.exists() else None,
        anomaly_checkpoint=str(anomaly_ckpt) if anomaly_ckpt.exists() else None,
    )


def get_db():
    """Use as Depends(get_db, scope="function"): the commit then happens before the response is
    sent. With FastAPI's default scope it happens after, so a client could use the token from
    /auth/login before it was stored and get a 401."""
    conn = db.connect(DB_PATH)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def current_user(
    conn: sqlite3.Connection = Depends(get_db, scope="function"),
    authorization: str | None = Header(default=None),
) -> dict:
    return auth.get_current_user(conn, authorization)


def readable_document(
    document_id: str,
    conn: sqlite3.Connection = Depends(get_db, scope="function"),
    user: dict = Depends(current_user),
) -> dict:
    """Every /documents/{document_id}/* route goes through here: only the uploader or an admin
    may read a document's results. Anyone else gets the same 404 as for an unknown id, so the
    answer doesn't confirm that the document exists."""
    document = db.get_document(conn, document_id)
    if document is None or (document["uploaded_by"] != user["id"] and user["role"] != "admin"):
        raise HTTPException(404, "not found")
    return document


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/register")
def register(request: Request, email: str = Form(...), password: str = Form(...), conn: sqlite3.Connection = Depends(get_db, scope="function")):
    key = f"register {request.client.host}"
    if auth.too_many(key, REGISTER_LIMIT, 3600):
        raise HTTPException(429, "too many new accounts from this address, try again later")
    email = auth.normalise_email(email)
    if not auth.is_email(email):
        raise HTTPException(400, "not an email address")
    if len(password) < auth.MIN_PASSWORD:
        raise HTTPException(400, f"password must be at least {auth.MIN_PASSWORD} characters")
    if db.get_user_by_email(conn, email):
        raise HTTPException(409, "email already registered")
    try:
        user_id = db.add_user(conn, email, auth.hash_password(password), role="verifier")
    except sqlite3.IntegrityError:  # registered by another request since the check above
        raise HTTPException(409, "email already registered")
    conn.commit()
    auth.count(key)
    return {"id": user_id, "email": email, "role": "verifier"}


@app.post("/auth/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), conn: sqlite3.Connection = Depends(get_db, scope="function")):
    key = f"login {request.client.host} {auth.normalise_email(email)}"  # not the email alone: that locks out its owner
    if auth.too_many(key, 5, 900):
        raise HTTPException(429, "too many failed logins, try again in 15 minutes")
    user = db.get_user_by_email(conn, email)
    if user is None or not auth.verify_password(password, user["password_hash"]):
        auth.count(key)
        raise HTTPException(401, "invalid credentials")
    if auth.needs_rehash(user["password_hash"]):
        db.set_password_hash(conn, user["id"], auth.hash_password(password))
    token = auth.new_token()
    db.add_session(conn, user["id"], token)
    conn.commit()  # not left to get_db: its teardown needs the event loop, which an upload may be blocking
    return {"token": token, "role": user["role"], "email": user["email"]}


@app.post("/signatures")
async def register_signature(
    signer_id: str = Form(...),
    image: UploadFile = None,
    conn: sqlite3.Connection = Depends(get_db, scope="function"),
    user: dict = Depends(current_user),
):
    signer_id = signer_id.strip()
    if not signer_id:
        raise HTTPException(400, "signer_id is empty")
    if image is None:
        raise HTTPException(400, "image file required")
    crop = await load_image(image)
    embedding = orchestrator.signature.embed(crop)
    row_id = db.add_signature(conn, user["id"], signer_id, embedding)
    return {"id": row_id, "signer_id": signer_id}


async def _verify_one(conn: sqlite3.Connection, user: dict, file: UploadFile, doc_type: str, signer_id: str | None) -> dict:
    """Shared by /documents and /documents/batch -- same pipeline call, same file handling."""
    signer_id = signer_id.strip() if signer_id else None
    page = await load_image(file)
    await file.seek(0)
    data = await file.read()
    # From here to the commit nothing may await: the database is locked for writing, and another
    # upload that started in between would block the event loop until it gave up with a 500.
    delete_old_files()
    result = orchestrator.verify(conn, page, doc_type, signer_id, uploaded_by=user["id"])
    (UPLOADS / result["document_id"]).write_bytes(data)

    heatmap = result.pop("_heatmap")
    heatmap_url = None
    if heatmap is not None:
        overlay = overlay_heatmap(page, heatmap, result.get("tamper_regions") or [])
        out_path = STORAGE / f"{result['document_id']}.png"
        overlay.save(out_path)
        heatmap_url = f"/documents/{result['document_id']}/heatmap"

    result["heatmap_url"] = heatmap_url
    conn.commit()
    return result


@app.post("/documents")
async def upload_document(
    file: UploadFile,
    doc_type: str = Form(...),
    signer_id: str | None = Form(None),
    conn: sqlite3.Connection = Depends(get_db, scope="function"),
    user: dict = Depends(current_user),
):
    require_doc_type(doc_type)
    return JSONResponse(await _verify_one(conn, user, file, doc_type, signer_id))


@app.post("/documents/batch")
async def upload_batch(
    files: list[UploadFile],
    doc_type: str = Form(...),
    signer_id: str | None = Form(None),
    conn: sqlite3.Connection = Depends(get_db, scope="function"),
    user: dict = Depends(current_user),
):
    """Batch verification -- the same single-document pipeline run once per file, in one
    request. Competing products (Onfido, Jumio, AU10TIX) all offer bulk/batch processing;
    this is the minimal real version of that, not a separate queueing system."""
    require_doc_type(doc_type)
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(413, f"at most {MAX_BATCH_FILES} files in one batch")
    results = []
    for f in files:
        try:
            r = await _verify_one(conn, user, f, doc_type, signer_id)
            results.append({"filename": f.filename, **r})
        except HTTPException as e:
            results.append({"filename": f.filename, "error": e.detail})
        except Exception as e:
            conn.rollback()  # never a verification without its ledger block
            results.append({"filename": f.filename, "error": str(e)})
    return JSONResponse(results)


@app.get("/documents/{document_id}/report.pdf")
def get_report(document_id: str, conn: sqlite3.Connection = Depends(get_db, scope="function"), document: dict = Depends(readable_document)):
    """FR-U3: a downloadable verification report -- every competing product in this space
    ships one; this was declared in the design docs from the start but never built until now."""
    verification = db.get_verification(conn, document_id)
    if verification is None:
        raise HTTPException(404, "not found")
    heatmap_path = STORAGE / f"{document_id}.png"
    pdf_bytes = build_report_pdf(document, verification, str(heatmap_path) if heatmap_path.exists() else None)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="forgeguard-report-{document_id[:8]}.pdf"'},
    )


@app.get("/analytics/summary")
def analytics(conn: sqlite3.Connection = Depends(get_db, scope="function"), user: dict = Depends(current_user)):
    # not bare "/analytics": that's also the SPA's own page route, so a hard refresh or direct
    # navigation there would hit this handler first (no auth header on a plain navigation) and
    # show raw JSON instead of the page -- caught live, same bug class as the earlier /admin fix.
    return db.analytics_for_user(conn, user["id"])


@app.get("/verifications")
def list_verifications(conn: sqlite3.Connection = Depends(get_db, scope="function"), user: dict = Depends(current_user)):
    return db.list_verifications_for_user(conn, user["id"])


@app.get("/documents/{document_id}/verification")
def get_verification(document_id: str, conn: sqlite3.Connection = Depends(get_db, scope="function"), document: dict = Depends(readable_document)):
    row = db.get_verification(conn, document_id)
    if row is None:
        raise HTTPException(404, "not found")
    heatmap_path = STORAGE / f"{document_id}.png"
    row["heatmap_url"] = f"/documents/{document_id}/heatmap" if heatmap_path.exists() else None
    return row


@app.get("/documents/{document_id}/heatmap")
def get_heatmap(document_id: str, document: dict = Depends(readable_document)):
    path = STORAGE / f"{document_id}.png"
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(str(path))


@app.get("/documents/{document_id}/file")
def get_file(document_id: str, document: dict = Depends(readable_document)):
    path = UPLOADS / document["id"]
    if not path.exists():  # deleted after RETENTION_DAYS, or uploaded before the files were kept
        raise HTTPException(404, "not found")
    # a download of unknown type: a user's file must never be rendered as a page of this site
    return FileResponse(str(path), media_type="application/octet-stream", filename=f"document-{document_id[:8]}",
                        headers={"X-Content-Type-Options": "nosniff"})


@app.get("/admin/audit-log")
def audit_log(conn: sqlite3.Connection = Depends(get_db, scope="function"), user: dict = Depends(current_user)):
    auth.require_admin(user)
    return db.list_audit_log(conn)


@app.get("/documents/{document_id}/anchor")
def get_anchor(document_id: str, conn: sqlite3.Connection = Depends(get_db, scope="function"), document: dict = Depends(readable_document)):
    """Phase 2: the ledger block that anchors this document and its result (Gap 9 / O9)."""
    block = db.get_block_for_document(conn, document_id)
    if block is None:
        raise HTTPException(404, "not found")
    return block


@app.get("/admin/ledger/verify")
def verify_ledger(conn: sqlite3.Connection = Depends(get_db, scope="function"), user: dict = Depends(current_user)):
    """Phase 2: check the chain is unbroken and every stored verification still matches its block."""
    auth.require_admin(user)
    return db.verify_chain(conn)


# Registered last so neither ever shadows an API route above:
# - /assets/* are the hashed JS/CSS bundles Vite's build produces.
# - every other path (/, /dashboard, /verify on a hard refresh, ...) gets the SPA shell;
#   StaticFiles(html=True) alone only does this for "/" itself, not for client-side routes
#   that don't correspond to a real file (confirmed live: GET /dashboard 404'd without this).
# Without a frontend build (local dev against `npm run dev`, tests, CI) there is nothing to
# mount; /assets/* then ends in the 404 below.
if (STATIC_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    if not (STATIC_DIR / "index.html").is_file():  # no frontend build
        raise HTTPException(404, "not found")
    return FileResponse(str(STATIC_DIR / "index.html"))
