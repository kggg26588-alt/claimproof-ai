# CLAIMPROOF AI — MVP 0.3

All application files belong in the repository root.

## Run locally
1. `pip install -r requirements.txt`
2. `uvicorn main:app --host 0.0.0.0 --port 8000`
3. Open `http://127.0.0.1:8000`.

## What changed in 0.3
- Compares clearly labelled totals (for example, Invoice Total / Grand Total) instead of blindly comparing the last number in each document.
- If a total cannot be identified confidently, it says so and does not guess.
- Normalizes common currency symbols and codes.
- Checks reference identifiers and selected surcharge terms in both directions.
- Handles encrypted/unreadable files with clearer error messages and keeps raw uploaded files in memory only; review metadata and findings are stored in SQLite.
- Adds automated parser/comparison tests in `test_claimproof.py`.

## Supported inputs and limits
PDF with selectable text, DOCX, and TXT; maximum 12 MB per file. Scanned/image-only PDFs are not OCR processed. This is a deterministic rules-based prototype, not an AI model and not production-ready financial audit software.

## Safety and privacy
Findings are preliminary indicators, not proof of fraud and not payment instructions. A qualified person must compare every result with the original documents and supporting approvals. Do not upload real customer/company documents or deploy for real business use until authentication, authorization, secure deployment, encryption, retention/deletion controls, backups, monitoring, and privacy/legal review are implemented.
