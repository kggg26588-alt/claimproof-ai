
from __future__ import annotations
import io, re, sqlite3, uuid, json
from datetime import datetime, timezone
from pathlib import Path

from docx import Document
from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.templating import Jinja2Templates
from pypdf import PdfReader

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "claimproof.sqlite3"
MAX_FILE_BYTES = 12 * 1024 * 1024
ALLOWED = {".pdf", ".docx", ".txt"}

app = FastAPI(title="CLAIMPROOF AI", version="0.2.0")
templates = Jinja2Templates(directory=str(BASE_DIR))

@app.get("/style.css")
def stylesheet():
    return FileResponse(BASE_DIR / "style.css", media_type="text/css")

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS reviews (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
            invoice_name TEXT NOT NULL, agreement_name TEXT NOT NULL,
            status TEXT NOT NULL, findings_json TEXT NOT NULL)""")
init_db()

def clean_name(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name or "document").name)[:120]

async def extract_upload(upload: UploadFile):
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in ALLOWED:
        raise ValueError("Upload PDF, DOCX, or TXT files only.")
    raw = await upload.read(MAX_FILE_BYTES + 1)
    if not raw:
        raise ValueError("The uploaded file is empty.")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Each file must be 12 MB or smaller.")
    if ext == ".txt":
        text = raw.decode("utf-8", errors="replace")
    elif ext == ".pdf":
        reader = PdfReader(io.BytesIO(raw))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    else:
        doc = Document(io.BytesIO(raw))
        bits = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                bits.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(bits)
    return clean_name(upload.filename), text

def amounts(text):
    pat = re.compile(r"(?i)(?:(USD|US\$|EUR|GBP|CAD|AUD|TRY|[$€£₺])\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*(USD|EUR|GBP|CAD|AUD|TRY))")
    result = []
    for m in pat.finditer(text):
        currency = (m.group(1) or m.group(4) or "").upper()
        raw = m.group(2) or m.group(3) or ""
        try: value = float(raw.replace(",", ""))
        except ValueError: continue
        result.append((currency, value, m.group(0)))
    return result

def reference(text):
    patterns = [
        r"(?i)\b(?:invoice\s*(?:no\.?|number|#)|inv\s*#)\s*[:\-]?\s*([A-Z0-9\-/]+)",
        r"(?i)\b(?:reference|ref|load|shipment|pro\s*(?:number|#))\s*[:\-]?\s*([A-Z0-9\-/]+)"
    ]
    for p in patterns:
        m = re.search(p, text)
        if m: return m.group(1).strip(".,;:")
    return None

def compare(inv_text, agr_text):
    findings = []
    im, am = amounts(inv_text), amounts(agr_text)
    if im and am:
        ic, iv, ie = im[-1]
        ac, av, ae = am[-1]
        if ic and ac and ic != ac:
            findings.append(dict(level="high", title="Currency differs",
                detail=f"Last detected invoice amount uses {ic}; agreement amount uses {ac}.",
                invoice_evidence=ie, agreement_evidence=ae))
        if abs(iv-av) > 0.01:
            findings.append(dict(level="high" if abs(iv-av) >= 100 else "medium",
                title="Detected total amounts differ",
                detail=f"Difference between last detected amounts: {iv-av:,.2f} (invoice minus agreement). Verify these are comparable totals.",
                invoice_evidence=ie, agreement_evidence=ae))
    ir, ar = reference(inv_text), reference(agr_text)
    if ir and ar and ir.lower() != ar.lower():
        findings.append(dict(level="medium", title="Reference numbers differ",
            detail=f"Detected reference values do not match: {ir} vs {ar}.",
            invoice_evidence=f"Invoice reference: {ir}", agreement_evidence=f"Agreement reference: {ar}"))
    terms = ["detention", "layover", "tonu", "lumper", "fuel surcharge", "accessorial", "extra stop"]
    inv_lines = [x.strip() for x in inv_text.splitlines() if x.strip() and any(t in x.lower() for t in terms)]
    agr_lines = [x.strip() for x in agr_text.splitlines() if x.strip() and any(t in x.lower() for t in terms)]
    if inv_lines and not agr_lines:
        findings.append(dict(level="review", title="Additional charge needs review",
            detail="An additional-charge term appears in the invoice but was not detected in the agreement. Supporting approval should be checked.",
            invoice_evidence=" | ".join(inv_lines[:3]), agreement_evidence="No matching term detected."))
    if not findings:
        findings.append(dict(level="review", title="No obvious mismatch detected",
            detail="Basic checks found no clear discrepancy. This does not confirm the invoice is correct; manually review all line items and supporting documents.",
            invoice_evidence="Basic checks completed.", agreement_evidence="Basic checks completed."))
    return findings

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db() as conn:
        reviews = conn.execute("SELECT id, created_at, invoice_name, agreement_name, status FROM reviews ORDER BY created_at DESC LIMIT 8").fetchall()
    return templates.TemplateResponse("index.html", {"request": request, "reviews": reviews, "error": None})

@app.post("/review", response_class=HTMLResponse)
async def review(request: Request, invoice: UploadFile = File(...), agreement: UploadFile = File(...)):
    try:
        invoice_name, invoice_text = await extract_upload(invoice)
        agreement_name, agreement_text = await extract_upload(agreement)
        if len(invoice_text.strip()) < 20 or len(agreement_text.strip()) < 20:
            raise ValueError("Not enough selectable text was extracted. Scanned PDFs and photos are not supported in this prototype.")
        findings = compare(invoice_text, agreement_text)
        rid = str(uuid.uuid4())[:8].upper()
        now = datetime.now(timezone.utc).isoformat()
        with db() as conn:
            conn.execute("INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?)",
                (rid, now, invoice_name, agreement_name, "Needs human review", json.dumps(findings)))
        return templates.TemplateResponse("result.html", {"request": request, "review_id": rid,
            "invoice_name": invoice_name, "agreement_name": agreement_name, "findings": findings, "created_at": now})
    except Exception as exc:
        with db() as conn:
            reviews = conn.execute("SELECT id, created_at, invoice_name, agreement_name, status FROM reviews ORDER BY created_at DESC LIMIT 8").fetchall()
        return templates.TemplateResponse("index.html", {"request": request, "reviews": reviews, "error": str(exc)}, status_code=400)

@app.get("/health")
def health():
    return {"status": "ok", "product": "CLAIMPROOF AI", "version": "0.2.0"}
