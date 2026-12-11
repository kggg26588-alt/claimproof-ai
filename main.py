from __future__ import annotations

import io
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from docx import Document
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pypdf import PdfReader

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "claimproof.sqlite3"
MAX_FILE_BYTES = 12 * 1024 * 1024
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}

DATA_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

app = FastAPI(title="CLAIMPROOF AI", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reviews (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                invoice_name TEXT NOT NULL,
                agreement_name TEXT NOT NULL,
                status TEXT NOT NULL,
                findings_json TEXT NOT NULL
            )
        """)


init_db()


def safe_filename(name: str) -> str:
    name = Path(name or "document").name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120] or "document"


async def read_upload(upload: UploadFile) -> tuple[bytes, str]:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Please upload PDF, DOCX, or TXT files only.")
    content = await upload.read(MAX_FILE_BYTES + 1)
    if not content:
        raise ValueError("The uploaded file is empty.")
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Each file must be 12 MB or smaller.")
    return content, ext


def extract_text(content: bytes, ext: str) -> str:
    if ext == ".txt":
        return content.decode("utf-8", errors="replace")
    if ext == ".pdf":
        reader = PdfReader(io.BytesIO(content))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    if ext == ".docx":
        doc = Document(io.BytesIO(content))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts)
    return ""


def money_values(text: str):
    # Capture common written currency amounts, retaining original evidence.
    pattern = re.compile(
        r"(?i)(?:(USD|US\$|EUR|GBP|CAD|AUD|TRY|[$€£₺])\s*([\d,]+(?:\.\d{1,2})?)|"
        r"([\d,]+(?:\.\d{1,2})?)\s*(USD|EUR|GBP|CAD|AUD|TRY))"
    )
    found = []
    for m in pattern.finditer(text):
        currency = (m.group(1) or m.group(4) or "").upper()
        raw = m.group(2) or m.group(3) or ""
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        found.append({"currency": currency, "value": value, "evidence": m.group(0)})
    return found


def find_reference(text: str):
    patterns = [
        r"(?i)\b(?:invoice\s*(?:no\.?|number|#)|inv\s*#)\s*[:\-]?\s*([A-Z0-9\-\/]+)",
        r"(?i)\b(?:reference|ref|load|shipment|pro\s*(?:number|#))\s*[:\-]?\s*([A-Z0-9\-\/]+)",
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            return m.group(1).strip(".,;:")
    return None


def snippets(text: str, terms: list[str], limit=3):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    out = []
    for line in lines:
        if any(term.lower() in line.lower() for term in terms):
            out.append(line[:240])
            if len(out) >= limit:
                break
    return out


def compare_documents(invoice_text: str, agreement_text: str):
    findings = []
    inv_money = money_values(invoice_text)
    agr_money = money_values(agreement_text)

    if inv_money and agr_money:
        inv = inv_money[-1]
        agr = agr_money[-1]
        if inv["currency"] and agr["currency"] and inv["currency"] != agr["currency"]:
            findings.append({
                "level": "high", "title": "Currency differs",
                "detail": f"Last detected invoice amount uses {inv['currency']}; agreement amount uses {agr['currency']}.",
                "invoice_evidence": inv["evidence"], "agreement_evidence": agr["evidence"]
            })
        if abs(inv["value"] - agr["value"]) > 0.01:
            delta = inv["value"] - agr["value"]
            findings.append({
                "level": "high" if abs(delta) >= 100 else "medium",
                "title": "Detected total amounts differ",
                "detail": f"Difference between the last detected amounts: {delta:,.2f} (invoice minus agreement). Verify that these are the comparable totals.",
                "invoice_evidence": inv["evidence"], "agreement_evidence": agr["evidence"]
            })

    inv_ref = find_reference(invoice_text)
    agr_ref = find_reference(agreement_text)
    if inv_ref and agr_ref and inv_ref.lower() != agr_ref.lower():
        findings.append({
            "level": "medium", "title": "Reference numbers differ",
            "detail": f"Detected reference values do not match: {inv_ref} vs {agr_ref}.",
            "invoice_evidence": f"Invoice reference: {inv_ref}",
            "agreement_evidence": f"Agreement reference: {agr_ref}"
        })

    surcharge_terms = ["detention", "layover", "tonu", "lumper", "fuel surcharge", "accessorial", "extra stop"]
    inv_surcharges = snippets(invoice_text, surcharge_terms)
    agr_surcharges = snippets(agreement_text, surcharge_terms)
    if inv_surcharges and not agr_surcharges:
        findings.append({
            "level": "review", "title": "Additional charge needs review",
            "detail": "The invoice mentions an additional-charge term that was not found in the agreement text. This may be valid, but supporting approval should be checked.",
            "invoice_evidence": " | ".join(inv_surcharges),
            "agreement_evidence": "No matching additional-charge term detected."
        })

    if not findings:
        findings.append({
            "level": "review", "title": "No obvious mismatch detected",
            "detail": "The basic rules did not find a clear discrepancy. This is not confirmation that the invoice is correct; review line items and supporting documents manually.",
            "invoice_evidence": "Basic checks completed.",
            "agreement_evidence": "Basic checks completed."
        })

    return findings


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db() as conn:
        reviews = conn.execute(
            "SELECT id, created_at, invoice_name, agreement_name, status FROM reviews ORDER BY created_at DESC LIMIT 8"
        ).fetchall()
    return templates.TemplateResponse("index.html", {"request": request, "reviews": reviews, "error": None})


@app.post("/review", response_class=HTMLResponse)
async def review(
    request: Request,
    invoice: UploadFile = File(...),
    agreement: UploadFile = File(...),
):
    try:
        invoice_bytes, invoice_ext = await read_upload(invoice)
        agreement_bytes, agreement_ext = await read_upload(agreement)
        invoice_text = extract_text(invoice_bytes, invoice_ext)
        agreement_text = extract_text(agreement_bytes, agreement_ext)

        if len(invoice_text.strip()) < 20 or len(agreement_text.strip()) < 20:
            raise ValueError(
                "We could not extract enough selectable text. This prototype does not yet read scanned PDFs or photos."
            )

        findings = compare_documents(invoice_text, agreement_text)
        review_id = str(uuid.uuid4())[:8].upper()
        now = datetime.now(timezone.utc).isoformat()
        import json
        with db() as conn:
            conn.execute(
                "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?)",
                (review_id, now, safe_filename(invoice.filename), safe_filename(agreement.filename),
                 "Needs human review", json.dumps(findings))
            )
        return templates.TemplateResponse("result.html", {
            "request": request, "review_id": review_id,
            "invoice_name": safe_filename(invoice.filename),
            "agreement_name": safe_filename(agreement.filename),
            "findings": findings, "created_at": now
        })
    except Exception as exc:
        with db() as conn:
            reviews = conn.execute(
                "SELECT id, created_at, invoice_name, agreement_name, status FROM reviews ORDER BY created_at DESC LIMIT 8"
            ).fetchall()
        return templates.TemplateResponse("index.html", {
            "request": request, "reviews": reviews, "error": str(exc)
        }, status_code=400)


@app.get("/health")
def health():
    return {"status": "ok", "product": "CLAIMPROOF AI", "version": "0.1.0"}
