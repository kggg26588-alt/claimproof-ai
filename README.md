# CLAIMPROOF AI — MVP 0.1

A first working prototype for freight invoice document review.

## What this version does
- Accepts PDF, DOCX and TXT documents.
- Extracts selectable text from PDFs, DOCX and TXT.
- Compares an invoice against a rate confirmation / quote.
- Flags possible differences in totals, currency, invoice/reference numbers and dates.
- Produces a review report with evidence snippets.

## Important limitations
- This is an early MVP, not a production-ready financial audit system.
- Scanned PDFs and images are not OCR-processed in this version.
- Findings are rule-based indicators, not proof of fraud or a final accounting decision.
- Always have a human verify the source documents and findings.
- No customer data should be uploaded until privacy, security, retention, and legal requirements are reviewed.

## Run locally
1. Install Python 3.11 or newer.
2. Create a virtual environment.
3. Install dependencies: `pip install -r requirements.txt`
4. Start: `uvicorn app.main:app --host 0.0.0.0 --port 8000`
5. Open `http://127.0.0.1:8000`

## Deployment
Deploy only after testing with synthetic/sample documents. Configure HTTPS, persistent storage,
authentication, rate limits, backups, file size limits, malware scanning, and a documented
data-retention policy before handling real company documents.
