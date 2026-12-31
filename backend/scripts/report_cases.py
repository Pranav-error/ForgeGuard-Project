"""The 16 test cases of the Phase-1 report's Table 6.1, and the time per page.

    python3 -m scripts.report_cases

Starts the real server on 127.0.0.1 with a throwaway data directory; needs only demo_documents/.
"""
import io
import os
import sqlite3
import statistics
import tempfile
import threading
import time
import uuid
from pathlib import Path

import requests
import uvicorn
from PIL import Image

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
DEMO = (
    _BACKEND_ROOT / "demo_documents"
    if (_BACKEND_ROOT / "demo_documents").is_dir()
    else _BACKEND_ROOT.parent / "demo_documents"
)
MB10 = 10 * 1024 * 1024


def run(main, db, auth, base: str) -> bool:
    def read(name):
        return (DEMO / f"{name}.png").read_bytes()

    def login(email, password="p1234567"):
        r = requests.post(f"{base}/auth/login", data={"email": email, "password": password})
        return {"Authorization": f"Bearer {r.json()['token']}"} if r.ok else r.status_code

    def upload(data, doc_type="identity", signer=None):
        form = {"doc_type": doc_type, **({"signer_id": signer} if signer else {})}
        return requests.post(f"{base}/documents", headers=user, data=form, files={"file": ("page.png", data)})

    def get(path, head=None):
        return requests.get(base + path, headers=head)

    failed = []

    def case(name, actual, passed):
        print(f"{'Pass' if passed else 'FAIL'}  {name}: {actual}")
        if not passed:
            failed.append(name)

    with db.session(main.DB_PATH) as conn:
        for email, role in (("user@example.com", "verifier"), ("admin@example.com", "admin")):
            db.add_user(conn, email, auth.hash_password("p1234567"), role)
    user, admin = login("user@example.com"), login("admin@example.com")
    genuine = read("genuine_identity")

    def status(name, r, expected):
        case(name, f"{r.status_code} {r.text[:70] if r.status_code >= 400 else ''}", r.status_code == expected)

    case("A4 wrong password", *(lambda s: (s, s == 401))(login("user@example.com", "wrong")))
    status("A6 no token", get("/verifications"), 401)
    status("A8 admin route as verifier", get("/admin/audit-log", user), 403)
    status("S3 signature is not an image", requests.post(f"{base}/signatures", headers=user, data={"signer_id": "x"},
                                                         files={"image": ("fake.txt", b"text")}), 400)
    status("D1 invalid doc_type", upload(genuine, "bogus"), 400)
    status("D4 empty file", upload(b""), 400)
    status("D6 just under 10 MB", upload(genuine + bytes(10480595 - len(genuine))), 200)
    status("D7 10 MB + 1 byte", upload(bytes(MB10 + 1)), 413)
    status("D8 truncated PNG", upload(genuine[:500]), 400)

    requests.post(f"{base}/signatures", headers=user, data={"signer_id": "demo"}, files={"image": read("reference_signature")})
    names = ("genuine_identity", "impostor_signature", "tampered_identity")
    results = [upload(read(n), signer="demo").json() for n in names]
    subs = [r["sub_scores"]["signature"] for r in results]
    case("D9 signature order", f"{subs}, {[(r['score'], r['label']) for r in results]}", subs[0] > subs[1] > subs[2] >= 0)

    def batch(doc_type):
        files = [("files", (n, d)) for n, d in (("a.png", genuine), ("b.png", read("tampered_identity")), ("fake.txt", b"text"))]
        return requests.post(f"{base}/documents/batch", headers=user, data={"doc_type": doc_type}, files=files)

    parts = batch("identity").json()
    case("B1 mixed batch", [p.get("label") or p["error"] for p in parts], ["error" in p for p in parts] == [False, False, True])
    status("B2 batch with invalid doc_type", batch("bogus"), 400)
    status("R2 report of an unknown document", get(f"/documents/{uuid.uuid4()}/report.pdf", user), 404)
    history = get("/verifications", user).json()
    total = get("/analytics/summary", user).json()["total"]
    case("H2 analytics total", f"{total} == {len(history)}", total == len(history))
    ledger = get("/admin/ledger/verify", admin).json()
    case("L1 ledger check", ledger, ledger == {"valid": True, "length": len(history), "broken_at": None})
    anchor = get(f"/documents/{history[0]['document_id']}/anchor", user)
    case("L3 anchor block", anchor.status_code, anchor.ok and bool(anchor.json()["block_hash"]))

    conn = sqlite3.connect(main.DB_PATH)
    conn.execute("UPDATE verifications SET final_score = 1 WHERE id = (SELECT verification_id FROM ledger_blocks WHERE block_index = 2)")
    conn.commit()
    conn.close()
    ledger = get("/admin/ledger/verify", admin).json()
    case("extra: score edited in the database", ledger, (ledger["valid"], ledger["broken_at"]) == (False, 2))

    scan = io.BytesIO()
    Image.open(io.BytesIO(genuine)).convert("RGB").resize((2480, 3508)).save(scan, "PNG")
    for label, page in (("demo page, 500x650", genuine), ("A4 at 300 dpi, 2480x3508", scan.getvalue())):
        times = []
        for _ in range(20):
            start = time.time()
            upload(page, signer="demo")
            times.append(time.time() - start)
        print(f"time  {label}: median {statistics.median(times):.2f} s, longest {max(times):.2f} s (20 uploads)")
    return not failed


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["FORGEGUARD_DATA_DIR"] = tmp  # read by api.main at import time
        from api import auth, db, main

        server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=0, log_level="critical"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started and thread.is_alive():
            time.sleep(0.05)
        ok = run(main, db, auth, "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1])
        server.should_exit = True
        thread.join()
    raise SystemExit(not ok)
