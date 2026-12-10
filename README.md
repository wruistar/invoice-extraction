# Invoice & Receipt Extraction Pipeline (Audited Vision AI → Excel & HTML Review)

**Convert mixed PDF invoices, scanned bills, and thermal receipts into structured Excel/CSV spreadsheets—backed by deterministic financial audit checks that flag unreadable or inconsistent fields before they ever reach QuickBooks, Xero, or your ERP.**

https://github.com/user-attachments/assets/1bd23095-4d2b-4f3a-bea8-8b15801b267d

![Pipeline](docs/pipeline.png)

| Deliverable | Details |
|---|---|
| **Supported Inputs** | PNG, JPG/JPEG, and PDF (page 1 rendered at 150 DPI via `pdftoppm`, auto-deduplicated folder scanning) |
| **Structured Outputs** | Styled `results.xlsx` (highlighted low-confidence cells + `line_items` sheet), `results.csv`, `line_items.csv`, `results.json`, and an interactive **`review_report.html`** audit dashboard |
| **Deterministic Checks** | `subtotal + tax − discount = total`, `Σ(line_items) = subtotal`, ISO `YYYY-MM-DD` dates, ISO 4217 currencies, US & European number normalization (`€2.570,40` → `2570.40`) |
| **LLM Support** | Any OpenAI-compatible Vision LLM (`gpt-4o`, `gpt-4o-mini`, Gemini Vision, etc.) + offline mock smoke-test mode |

---

## Why Deterministic Auditing Matters More Than "100% AI Accuracy"

Vision LLMs are impressive on clean digital invoices—but real bookkeeping workflows include crooked phone photos, faded thermal receipts, and shadowed scans. Blindly exporting LLM outputs into accounting software creates silent reconciliation nightmares.

This pipeline combines **Vision AI extraction** with a **deterministic financial safety net**:
1. The vision model outputs both a **value** and a **self-assessed confidence (`0.0–1.0`)** for every header field plus itemized line items.
2. Deterministic rules verify arithmetic (`subtotal + tax − discount == total`), line-item totals (`sum(line_items) == subtotal`), valid calendar dates, and ISO currency codes. **Any failed check automatically caps field confidence to `≤ 0.50`**, forcing a review flag even if the model claimed high confidence.
3. Everything below `--threshold` (default `0.80`) is highlighted yellow/red in **`results.xlsx`** and surfaced in **`review_report.html`**, so finance staff only inspect exceptions instead of re-typing every receipt.

---

## Quick Start

```bash
pip install -r requirements.txt      # pillow, pandas, openpyxl, reportlab
# Ensure poppler is installed for PDF support (macOS: brew install poppler | Ubuntu: apt install poppler-utils)

# Option 1: Run with any OpenAI-compatible Vision LLM (.env is loaded automatically)
cp .env.example .env                 # set LLM_BASE_URL, LLM_MODEL, LLM_API_KEY
python3 extract.py samples/documents --llm openai --out output/run1

# Option 2: Offline pipeline smoke test (no API key or network required)
python3 extract.py samples/documents --llm mock --out output/mock

# Score against ground truth & generate side-by-side before/after comparison cards
python3 evaluate.py output/vision/results.json --label "vision model (OpenAI-compatible API)"
python3 make_comparison.py output/vision/results.json
```

Open `output/vision/review_report.html` directly in any browser to inspect extracted fields alongside the original source documents.

---

## Interactive Audit Dashboard & Before/After Evidence

### Interactive HTML Review Dashboard (`output/vision/review_report.html`)
Filter instantly to **"Needs Human Review"** to isolate degraded scans while auto-verified invoices pass cleanly.

![Interactive Audit Dashboard — Flagged Scan](docs/review-dashboard-flagged.png)

### Clean Invoice Extraction (EUR, Discount + Tax + Line Items)
![Before/After Clean Invoice](docs/before_after/doc02_before_after.png)

### Stress Test — Heavily Degraded Scan (Safety Net in Action)
On an intentionally blurred, rotated, low-contrast scan (`samples/stress/stress01_doc04_degraded.jpg`), the vision model misread 6 fields—**and the confidence gate automatically caught and highlighted 7 of 8 fields for human review** before export:

![Before/After Degraded Stress Scan](docs/before_after_stress/stress01_before_after.png)

- **Demo Walkthrough Video (1080p, interactive audit dashboard)**: [`media/demo-invoice-extraction.mp4`](media/demo-invoice-extraction.mp4)
- **All 10 Documents Overview Grid**: [`docs/before_after/overview_before_after.png`](docs/before_after/overview_before_after.png)
- **Clean Invoice Dashboard View**: [`docs/review-dashboard-clean.png`](docs/review-dashboard-clean.png)

---

## Benchmark & Evaluation Methodology

To evaluate extraction quality honestly without over-promising, this repo ships with a reproducible 10-document **synthetic benchmark** (`generate_samples.py`) spanning classic/modern invoices and thermal receipts across **USD, EUR, and GBP** (including rotated/noisy scan variants `doc08`–`doc10`), plus a separate degraded **stress sample** (`stress01`).

| Test Set | Scope | Measured Result | Key Takeaway |
|---|---|---|---|
| **Synthetic Baseline Suite** (`doc01`–`doc10`, OpenAI-compatible Vision LLM) | 10 documents × 8 header fields + 31 line items | **80/80 header fields**, **10/10 full-doc matches**, **31/31 line items** | Establishes baseline extraction & formatting correctness across USD/EUR/GBP layouts. ([Full report](output/vision/accuracy_report.md)) |
| **Degraded Scan Stress Test** (`stress01`, excluded from baseline) | Heavily blurred, rotated, shadowed invoice photo | **7/8 fields auto-flagged** (`conf 0.40–0.70`) | Proves low-quality scans are surfaced to reviewers instead of silently corrupting spreadsheets. |
| **Offline Mock Baseline** (`--llm mock`) | PDF text-layer regex smoke test | 80/80 headers, 0/31 line items | Fast zero-cost CI/pipeline check (does not process image-only scans). |

> **Important accuracy note**: The 80/80 synthetic baseline reflects clean and mildly noisy generated templates—not messy real-world scans, handwritten receipts, or unseen ERP layouts. For client projects, the first milestone is always running `evaluate.py` on **20–50 of the client's own historical documents** to establish real-world accuracy and calibrate review thresholds before production rollout.

---

## Automated Unit Tests

```bash
python3 tests/test_extract.py
```

Tests verify US/European number parsing, deterministic arithmetic & line-item sum validation, ISO date/currency enforcement, automatic confidence capping, PDF/JPG MIME detection, folder deduplication, `.env` loading, and end-to-end HTML audit report generation.

## Known Scope Boundaries & Production Extensions

- **Current Scope**: Processes page 1 of each PDF; single currency per document; printed text (not handwriting); typical vision API latency is 15–55 seconds per document depending on model and image size.
- **Common Client Extensions**: Multi-page PDF table stitching, parallel async batch processing for high-volume folders, direct export to **QuickBooks Online / Xero / Google Drive / Airtable**, and n8n/Zapier watch-folder triggers.

---

## Related Portfolio Projects

Part of **[AI Automation & Agent Engineering — Portfolio Demos](https://github.com/wruistar/ai-automation-agent-portfolio)**:
- **A. [Inquiry Triage & Approval Agent (n8n)](https://github.com/wruistar/inquiry-triage-n8n)** — Multi-channel lead/support triage with mandatory Slack human approval gate
- **B. [Support & Booking Agent](https://github.com/wruistar/support-booking-agent)** — FAQ-grounded Web Chat & Telegram receptionist with Basic-Auth Staff Ops dashboard
- **C. Invoice & Receipt Extraction Pipeline** *(this repo)*
