# CLAIMPROOF AI — MVP 0.2 (flat GitHub layout)

All seven files belong in the repository root.

## Run
`pip install -r requirements.txt`
`uvicorn main:app --host 0.0.0.0 --port 8000`
Open `http://127.0.0.1:8000`.

## Current scope
Uploads PDF, DOCX and TXT; extracts selectable text; performs basic rule-based checks for detected amounts, currencies, reference IDs and selected surcharge terms; creates a preliminary report.

## Limitations and safety
This is an early prototype, not production-ready financial audit software. Scanned PDFs/photos are not OCR-processed. Findings are indicators, not proof of fraud or a final accounting decision. Human review is required. Do not upload real company/customer documents until authentication, access control, secure hosting, encryption, retention, backups and privacy/legal review are implemented.
