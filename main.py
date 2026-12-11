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
app = FastAPI(title="CLAIMPROOF AI", version="0.3.0")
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

def clean_name(name: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name or "document").name)[:120] or "document"

async def extract_upload(upload: UploadFile):
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in ALLOWED:
        raise ValueError("Please upload PDF, DOCX, or TXT files only.")
    raw = await upload.read(MAX_FILE_BYTES + 1)
    if not raw:
        raise ValueError("The uploaded file is empty.")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Each file must be 12 MB or smaller.")
    try:
        if ext == ".txt":
            text = raw.decode("utf-8-sig", errors="replace")
        elif ext == ".pdf":
            reader = PdfReader(io.BytesIO(raw), strict=False)
            if reader.is_encrypted:
                raise ValueError("Password-protected PDFs are not supported.")
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        else:
            doc = Document(io.BytesIO(raw))
            bits = [p.text for p in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    bits.append(" | ".join(cell.text for cell in row.cells))
            text = "\n".join(bits)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("The file could not be read. Check that it is a valid, uncorrupted document.") from exc
    return clean_name(upload.filename), text

# Amounts are only compared when a nearby label strongly suggests a document total.
CURRENCY_SYMBOLS = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "₺": "TRY"}
AMOUNT_RE = re.compile(r"(?i)(?:(US\$|USD|EUR|GBP|CAD|AUD|TRY|[$€£₺])\s*([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)|([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)\s*(USD|EUR|GBP|CAD|AUD|TRY))")
TOTAL_LABELS = re.compile(r"(?i)\b(grand\s+total|invoice\s+total|total\s+due|amount\s+due|balance\s+due|total\s+payable|total\s+charges|total)\b")


def parse_amount_matches(text: str):
    found = []
    for match in AMOUNT_RE.finditer(text):
        cur = (match.group(1) or match.group(4) or "").upper()
        cur = CURRENCY_SYMBOLS.get(cur, cur)
        raw = match.group(2) or match.group(3) or ""
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        found.append({"currency": cur or None, "value": value, "evidence": match.group(0), "start": match.start(), "end": match.end()})
    return found


def detect_document_total(text: str):
    """Return a confidently labelled total, or None rather than guessing."""
    candidates = []
    lines = text.splitlines()
    offset = 0
    for line in lines:
        line_matches = [m for m in parse_amount_matches(line)]
        labels = list(TOTAL_LABELS.finditer(line))
        if labels and line_matches:
            # Prefer the amount nearest the total label; ties remain ambiguous.
            for amount in line_matches:
                distance = min(abs(amount["start"] - label.end()) for label in labels)
                candidates.append((distance, {**amount, "line": line.strip()}))
        offset += len(line) + 1
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    best_distance = candidates[0][0]
    best = [item[1] for item in candidates if item[0] == best_distance]
    # Repeated total labels/values can be okay only if they agree exactly.
    unique = {(x["currency"], round(x["value"], 2)) for x in best}
    if len(unique) != 1:
        return None
    return best[0]


def reference(text: str):
    patterns = [
        r"(?i)\b(?:invoice\s*(?:no\.?|number|#)|inv\s*#)\s*[:\-]?\s*([A-Z0-9\-/]+)",
        r"(?i)\b(?:load\s*(?:no\.?|number|#)?|shipment\s*(?:no\.?|number|#)?|pro\s*(?:number|#))\s*[:\-]?\s*([A-Z0-9\-/]+)"
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1).strip(".,;:")
    return None


def compare(inv_text: str, agr_text: str):
    findings = []
    inv_total = detect_document_total(inv_text)
    agr_total = detect_document_total(agr_text)
    if inv_total and agr_total:
        ie, ae = inv_total["evidence"], agr_total["evidence"]
        ic, ac = inv_total["currency"], agr_total["currency"]
        if ic and ac and ic != ac:
            findings.append({"level": "high", "title": "Currency differs", "detail": f"The labelled invoice total uses {ic}, while the labelled agreement total uses {ac}.", "invoice_evidence": inv_total["line"], "agreement_evidence": agr_total["line"]})
        elif abs(inv_total["value"] - agr_total["value"]) > 0.01:
            diff = inv_total["value"] - agr_total["value"]
            findings.append({"level": "high" if abs(diff) >= 100 else "medium", "title": "Document totals differ", "detail": f"The labelled totals differ by {diff:,.2f}. Confirm that both totals cover the same services, taxes, and adjustments.", "invoice_evidence": inv_total["line"], "agreement_evidence": agr_total["line"]})
        else:
            findings.append({"level": "review", "title": "Labelled totals match", "detail": "The detected labelled totals match. This does not verify individual line items, approvals, taxes, or service completion.", "invoice_evidence": inv_total["line"], "agreement_evidence": agr_total["line"]})
    else:
        findings.append({"level": "review", "title": "Total could not be identified confidently", "detail": "A clearly labelled total was not found in both documents. No amount comparison was made; check the totals manually.", "invoice_evidence": inv_total["line"] if inv_total else "No confident labelled total detected.", "agreement_evidence": agr_total["line"] if agr_total else "No confident labelled total detected."})

    ir, ar = reference(inv_text), reference(agr_text)
    if ir and ar and ir.casefold() != ar.casefold():
        findings.append({"level": "medium", "title": "Reference numbers differ", "detail": f"Detected reference values do not match: {ir} vs {ar}.", "invoice_evidence": f"Invoice reference: {ir}", "agreement_evidence": f"Agreement reference: {ar}"})
    elif not ir or not ar:
        findings.append({"level": "review", "title": "Reference number needs manual check", "detail": "A reference number was not confidently detected in both documents.", "invoice_evidence": f"Detected: {ir}" if ir else "No reference detected.", "agreement_evidence": f"Detected: {ar}" if ar else "No reference detected."})

    terms = ["detention", "layover", "tonu", "lumper", "fuel surcharge", "accessorial", "extra stop"]
    inv_lines = [x.strip() for x in inv_text.splitlines() if x.strip() and any(t in x.lower() for t in terms)]
    agr_lines = [x.strip() for x in agr_text.splitlines() if x.strip() and any(t in x.lower() for t in terms)]
    if inv_lines and not agr_lines:
        findings.append({"level": "review", "title": "Additional charge needs review", "detail": "A surcharge-related term appears in the invoice but was not detected in the agreement. Check supporting approval and the full agreement.", "invoice_evidence": " | ".join(inv_lines[:3]), "agreement_evidence": "No matching surcharge term detected."})
    elif agr_lines and not inv_lines:
        findings.append({"level": "review", "title": "Agreed surcharge not found on invoice", "detail": "A surcharge-related term appears in the agreement but was not detected in the invoice. Confirm whether it should have been billed.", "invoice_evidence": "No matching surcharge term detected.", "agreement_evidence": " | ".join(agr_lines[:3])})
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
            raise ValueError("Not enough selectable text was extracted. Scanned PDFs and photos are not supported in this version.")
        findings = compare(invoice_text, agreement_text)
        rid = str(uuid.uuid4())[:8].upper()
        now = datetime.now(timezone.utc).isoformat()
        with db() as conn:
            conn.execute("INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?)", (rid, now, invoice_name, agreement_name, "Needs human review", json.dumps(findings)))
        return templates.TemplateResponse("result.html", {"request": request, "review_id": rid, "invoice_name": invoice_name, "agreement_name": agreement_name, "findings": findings, "created_at": now})
    except ValueError as exc:
        error = str(exc)
    except Exception:
        error = "The review could not be completed because of an unexpected processing error. Try valid PDF, DOCX, or TXT files."
    with db() as conn:
        reviews = conn.execute("SELECT id, created_at, invoice_name, agreement_name, status FROM reviews ORDER BY created_at DESC LIMIT 8").fetchall()
    return templates.TemplateResponse("index.html", {"request": request, "reviews": reviews, "error": error}, status_code=400)

@app.get("/health")
def health():
    return {"status": "ok", "product": "CLAIMPROOF AI", "version": "0.3.0"}
