#!/usr/bin/env python3
"""Invoice & receipt extraction pipeline (vision LLM -> audited Excel/CSV + HTML review report).

Pipeline per document:
  1. Load PNG/JPG directly or render page 1 of a PDF to PNG via pdftoppm.
  2. Call any OpenAI-compatible vision model for structured JSON (value + confidence 0-1 per field).
  3. Run deterministic audit checks (subtotal + tax - discount = total, line-item sum = subtotal,
     ISO date format YYYY-MM-DD, ISO 4217 currency code) and cap confidence on failing fields.
  4. Flag fields below --threshold for human review.
  5. Export results.xlsx (highlighted cells), results.csv, line_items.csv, results.json,
     and an interactive review_report.html dashboard.

Backends (--llm):
  openai : any OpenAI-compatible vision endpoint (reads LLM_BASE_URL, LLM_MODEL, LLM_API_KEY from env/.env)
  mock   : offline smoke-test parser over the PDF text layer (no network, no API key)
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIELDS = ["vendor_name", "document_number", "document_date", "due_date", "currency", "subtotal", "tax", "total"]
NUMERIC = {"subtotal", "tax", "total"}
SUPPORTED_EXTS = {".png", ".jpg", ".jpeg", ".pdf"}

PROMPT = """You extract structured data from invoices and receipts.
Look at the document image and return ONLY a JSON object with this shape:
{
  "document_type": {"value": "invoice|receipt|other", "confidence": 0-1},
  "vendor_name": {"value": string|null, "confidence": 0-1},
  "document_number": {"value": string|null, "confidence": 0-1},
  "document_date": {"value": "YYYY-MM-DD"|null, "confidence": 0-1},
  "due_date": {"value": "YYYY-MM-DD"|null, "confidence": 0-1},
  "currency": {"value": "USD|EUR|GBP|..."|null, "confidence": 0-1},
  "subtotal": {"value": number|null, "confidence": 0-1},
  "tax": {"value": number|null, "confidence": 0-1},
  "total": {"value": number|null, "confidence": 0-1},
  "discount": {"value": number|null, "confidence": 0-1},
  "line_items": [{"description": string, "quantity": number|null, "unit_price": number|null, "amount": number|null}]
}
Rules:
- Copy values exactly as printed; do not calculate missing values. If a field is not printed (e.g. no due date on a receipt), use null with confidence 1.0 meaning "confidently absent".
- Numbers: plain numbers with a dot decimal separator, no currency symbols or thousands separators.
- Currency: ISO 4217 code inferred from the symbol or text ($ -> USD unless another dollar currency is printed, € -> EUR, £ -> GBP).
- confidence is your own estimate (0-1) that the value is read correctly. Lower it when the image is blurry, rotated, low-contrast or ambiguous.
- discount: only if a discount is printed (as a positive number), otherwise null.
- Ignore "SAMPLE" watermarks/footers."""


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# ----------------------------------------------------------------------------- LLM backends
class LLMError(Exception):
    pass


class OpenAICompatible:
    name = "vision-llm (openai-compatible)"

    def __init__(self):
        self.base = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
        self.model = os.environ.get("LLM_MODEL", "").strip()
        self.key = os.environ.get("LLM_API_KEY", "").strip()
        if not self.base or not self.model:
            raise SystemExit("Set LLM_BASE_URL and LLM_MODEL in .env or environment for --llm openai")
        self.name = f"openai-compatible:{self.model}"

    def vision_json(self, image_b64: str, mime: str) -> tuple[dict, dict]:
        body = json.dumps({
            "model": self.model,
            "temperature": 0,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
                ],
            }],
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        t0 = time.time()
        try:
            req = urllib.request.Request(self.base + "/chat/completions", data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as r:
                resp = json.loads(r.read().decode("utf-8"))
        except Exception as e:
            raise LLMError(f"API call failed ({type(e).__name__})") from None
        usage = resp.get("usage") or {}
        meta = {
            "input_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            "latency_ms": int((time.time() - t0) * 1000),
        }
        return parse_json(resp["choices"][0]["message"]["content"]), meta


class MockTextLayer:
    """Offline MOCK: parses the PDF text layer with regexes. Pipeline smoke-test only."""
    name = "mock-text-layer"

    def extract_text(self, path: Path) -> str:
        pdf = path if path.suffix.lower() == ".pdf" else path.with_suffix(".pdf")
        if not pdf.exists():
            return ""
        return subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout

    def vision_json_for_file(self, path: Path) -> tuple[dict, dict]:
        t = self.extract_text(path)
        lines = [ln for ln in t.splitlines() if ln.strip()]
        out: dict = {}

        def f(value, conf):
            return {"value": value, "confidence": conf}

        vendor = None
        for ln in lines:
            s = ln.strip()
            if s.upper() in ("INVOICE",) or s.startswith("SAMPLE"):
                continue
            vendor = re.split(r"\s{3,}", s)[0].strip()
            break
        out["vendor_name"] = f(vendor, 0.8)
        m = re.search(r"(?:Invoice number|Receipt #)\s*:?\s*([A-Z]{1,5}-?[\w-]*\d)", t)
        out["document_number"] = f(m.group(1) if m else None, 0.8 if m else 0.3)
        m = re.search(r"(?:Invoice date|Date)\s*:\s*(\d{4}-\d{2}-\d{2})", t)
        out["document_date"] = f(m.group(1) if m else None, 0.8 if m else 0.3)
        m = re.search(r"Due date\s*:\s*(\d{4}-\d{2}-\d{2})", t)
        out["due_date"] = f(m.group(1) if m else None, 0.8 if m else 1.0)
        cur = "EUR" if "€" in t else "GBP" if "£" in t else "USD" if "$" in t else None
        out["currency"] = f(cur, 0.9 if cur else 0.3)
        for key, pat in (
            ("subtotal", r"Subtotal\s+[-€£$]*\s*([\d,]+\.\d{2})"),
            ("tax", r"Tax[^\n]*?\s[-€£$]*\s*([\d,]+\.\d{2})\s*$"),
            ("total", r"(?<![A-Za-z])TOTAL(?:\s*\([A-Z]{3}\))?\s+[-€£$]*\s*([\d,]+\.\d{2})"),
        ):
            m = re.search(pat, t, flags=re.I | re.M)
            out[key] = f(float(m.group(1).replace(",", "")) if m else None, 0.8 if m else 0.3)
        out["document_type"] = f("receipt" if "Receipt #" in t else "invoice", 0.8)
        out["line_items"] = []
        return out, {"latency_ms": 0}


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            return json.loads(m.group(0))
        raise LLMError("Model output is not JSON") from None


# ----------------------------------------------------------------------------- helpers
def mime_for_image(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    return "image/png"


def collect_input_files(inputs: list[Path]) -> list[Path]:
    """Collect PNG/JPG/PDF files. When a folder has both .pdf and .png for the same stem, deduplicate."""
    files: list[Path] = []
    for p in inputs:
        if p.is_dir():
            by_stem: dict[str, Path] = {}
            # Prefer raster image if both PNG/JPG and PDF exist with identical stem; otherwise keep PDF.
            priority = {".png": 3, ".jpg": 2, ".jpeg": 2, ".pdf": 1}
            for f in sorted(p.iterdir()):
                ext = f.suffix.lower()
                if not f.is_file() or ext not in SUPPORTED_EXTS:
                    continue
                prev = by_stem.get(f.stem)
                if prev is None or priority[ext] > priority[prev.suffix.lower()]:
                    by_stem[f.stem] = f
            files.extend(by_stem[k] for k in sorted(by_stem))
        elif p.exists():
            files.append(p)
    return files


def to_image(path: Path, tmpdir: Path) -> Path:
    if path.suffix.lower() == ".pdf":
        out = tmpdir / (path.stem + "_p1")
        subprocess.run(
            ["pdftoppm", "-r", "150", "-png", "-singlefile", "-f", "1", "-l", "1", str(path), str(out)],
            check=True,
        )
        return out.with_suffix(".png")
    return path


def norm_field(obj) -> tuple[object, float]:
    if isinstance(obj, dict):
        v = obj.get("value")
        try:
            c = float(obj.get("confidence", 0))
        except (TypeError, ValueError):
            c = 0.0
    else:
        v, c = obj, 0.5 if obj is not None else 0.0
    return v, max(0.0, min(1.0, c))


def to_number(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    s = re.sub(r"[^\d,.\-]", "", str(v))
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if re.search(r",\d{2}$", s) else s.replace(",", "")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def valid_date(v) -> bool:
    try:
        datetime.strptime(str(v), "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


def validate(rec: dict) -> list[str]:
    """Deterministic audit checks. Appends notes and caps confidence on fields that fail."""
    notes = []
    sub, tax, tot = (to_number(rec[k]["value"]) for k in ("subtotal", "tax", "total"))
    discount = to_number(rec.get("discount", {}).get("value")) if isinstance(rec.get("discount"), dict) else None
    if sub is not None and tax is not None and tot is not None:
        expected = sub + tax - (discount or 0)
        if abs(expected - tot) > 0.02:
            notes.append(
                f"arithmetic mismatch: subtotal {sub} + tax {tax}"
                + (f" - discount {discount}" if discount else "")
                + f" != total {tot}"
            )
            for k in ("subtotal", "tax", "total"):
                rec[k]["confidence"] = min(rec[k]["confidence"], 0.5)
    for k in ("document_date", "due_date"):
        v = rec[k]["value"]
        if v not in (None, "") and not valid_date(v):
            notes.append(f"{k} is not YYYY-MM-DD: {v}")
            rec[k]["confidence"] = min(rec[k]["confidence"], 0.5)
    cur = rec["currency"]["value"]
    if cur and not re.fullmatch(r"[A-Z]{3}", str(cur)):
        notes.append(f"currency is not an ISO code: {cur}")
        rec["currency"]["confidence"] = min(rec["currency"]["confidence"], 0.5)
    items = rec.get("line_items") or []
    if items and sub is not None:
        s = 0.0
        ok = True
        for it in items:
            amt = to_number(it.get("amount"))
            if amt is None:
                ok = False
                break
            s += amt
        if ok and abs(s - sub) > 0.02:
            notes.append(f"line items sum {round(s, 2)} != subtotal {sub}")
            rec["subtotal"]["confidence"] = min(rec["subtotal"]["confidence"], 0.5)
    return notes


def process(path: Path, llm, threshold: float, tmpdir: Path) -> dict:
    img_path = to_image(path, tmpdir)
    t0 = time.time()
    error = ""
    try:
        if isinstance(llm, MockTextLayer):
            raw, meta = llm.vision_json_for_file(path)
        else:
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            raw, meta = llm.vision_json(b64, mime_for_image(img_path))
    except (LLMError, json.JSONDecodeError) as e:
        raw, meta, error = {}, {}, str(e)
    rec = {"document_id": path.stem.split("_")[0], "file": path.name, "extractor": llm.name}
    dt, dtc = norm_field(raw.get("document_type"))
    rec["document_type"] = {"value": dt, "confidence": dtc}
    for k in FIELDS:
        v, c = norm_field(raw.get(k))
        if k in NUMERIC:
            v = to_number(v)
        if isinstance(v, str):
            v = v.strip() or None
        rec[k] = {"value": v, "confidence": round(c, 2)}
    if "discount" in raw:
        v, c = norm_field(raw.get("discount"))
        rec["discount"] = {"value": to_number(v), "confidence": round(c, 2)}
    rec["line_items"] = raw.get("line_items") or []
    notes = validate(rec)
    if error:
        notes.append("extraction error: " + error)
        for k in FIELDS:
            rec[k]["confidence"] = 0.0
    flagged = [k for k in FIELDS if rec[k]["confidence"] < threshold]
    rec["flagged_fields"] = flagged
    rec["validation_notes"] = notes
    rec["elapsed_s"] = round(time.time() - t0, 2)
    rec["usage"] = meta
    return rec


def _find_preview_image(rec: dict, search_dirs: list[Path]) -> Path | None:
    for d in search_dirs:
        if not d.exists():
            continue
        direct = d / rec["file"]
        if direct.exists() and direct.suffix.lower() in (".png", ".jpg", ".jpeg"):
            return direct
        for ext in (".png", ".jpg", ".jpeg"):
            cands = list(d.glob(f"{rec['document_id']}*{ext}"))
            if cands:
                return cands[0]
    return None


def write_review_html(records: list[dict], outdir: Path, threshold: float, search_dirs: list[Path] | None = None) -> Path:
    """Generate a self-contained interactive HTML audit dashboard for human-in-the-loop review."""
    outdir.mkdir(parents=True, exist_ok=True)
    dirs = search_dirs or [HERE / "samples" / "documents", HERE / "samples" / "stress"]
    enriched = []
    for r in records:
        item = dict(r)
        img_path = _find_preview_image(r, dirs)
        if img_path and img_path.exists():
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            item["_preview_uri"] = f"data:{mime_for_image(img_path)};base64,{b64}"
        else:
            item["_preview_uri"] = ""
        enriched.append(item)

    payload_json = json.dumps(enriched, ensure_ascii=False).replace("</", "<\\/")
    report_path = outdir / "review_report.html"
    report_html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Invoice &amp; Receipt Extraction — Interactive Audit Dashboard</title>
<style>
  :root {{ --bg:#f4f6fb; --surface:#fff; --border:#e2e8f0; --text:#0f172a; --muted:#64748b; --brand:#2563eb; --ok:#059669; --warn:#d97706; --bad:#dc2626; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Inter","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }}
  .topbar {{ background:#0f172a; color:#fff; padding:15px 28px; display:flex; align-items:center; justify-content:space-between; }}
  .topbar h1 {{ margin:0; font-size:17px; }}
  .topbar p {{ margin:2px 0 0; font-size:12px; color:#94a3b8; }}
  .pill {{ font-size:12px; padding:5px 11px; border-radius:999px; background:#1e293b; color:#cbd5e1; border:1px solid #334155; }}
  .wrap {{ max-width:1440px; margin:0 auto; padding:20px 28px 36px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(4,1fr); gap:14px; margin-bottom:18px; }}
  .kpi {{ background:var(--surface); border:1px solid var(--border); border-radius:12px; padding:14px 18px; }}
  .kpi .k {{ font-size:12px; color:var(--muted); font-weight:600; }}
  .kpi .v {{ font-size:26px; font-weight:800; margin-top:4px; }}
  .kpi .s {{ font-size:11.5px; color:var(--muted); }}
  .toolbar {{ display:flex; align-items:center; justify-content:space-between; margin-bottom:14px; gap:12px; }}
  .filters {{ display:flex; gap:8px; }}
  .fbtn {{ border:1px solid #cbd5e1; background:#fff; padding:7px 14px; border-radius:8px; font-size:13px; font-weight:600; cursor:pointer; color:#334155; }}
  .fbtn.active {{ background:var(--brand); color:#fff; border-color:var(--brand); }}
  .layout {{ display:grid; grid-template-columns:1.15fr 1fr; gap:18px; align-items:start; }}
  .card {{ background:var(--surface); border:1px solid var(--border); border-radius:14px; overflow:hidden; box-shadow:0 2px 8px rgba(15,23,42,.04); }}
  table {{ border-collapse:collapse; width:100%; }}
  th, td {{ padding:11px 12px; text-align:left; font-size:13px; border-bottom:1px solid #f1f5f9; }}
  th {{ font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); background:#f8fafc; }}
  tbody tr {{ cursor:pointer; }}
  tbody tr:hover td {{ background:#f8fafc; }}
  tbody tr.selected td {{ background:#eff6ff; }}
  .flag-cell {{ background:#fef3c7 !important; color:#92400e; font-weight:700; }}
  .badge {{ display:inline-block; font-size:11px; font-weight:700; padding:3px 8px; border-radius:999px; }}
  .b-ok {{ background:#dcfce7; color:#166534; }}
  .b-warn {{ background:#fee2e2; color:#991b1b; }}
  .b-type {{ background:#e0e7ff; color:#3730a3; }}
  .inspector {{ padding:18px; }}
  .insp-head {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:12px; }}
  .insp-head h2 {{ margin:0; font-size:16px; }}
  .doc-img {{ width:100%; max-height:360px; object-fit:contain; border:1px solid var(--border); border-radius:10px; background:#f8fafc; margin-bottom:14px; }}
  .field-row {{ display:grid; grid-template-columns:135px 1fr 78px 72px; gap:8px; align-items:center; padding:7px 10px; border-radius:8px; font-size:13px; }}
  .field-row:nth-child(even) {{ background:#f8fafc; }}
  .field-row.flagged {{ background:#fef2f2; border:1px solid #fecaca; }}
  .bar-bg {{ height:7px; background:#e2e8f0; border-radius:999px; overflow:hidden; }}
  .bar {{ height:100%; border-radius:999px; }}
  .items-box {{ margin-top:14px; padding-top:12px; border-top:1px solid var(--border); }}
  .items-box h3 {{ margin:0 0 8px; font-size:13px; color:#334155; }}
  .li-row {{ display:flex; justify-content:space-between; font-size:12.5px; padding:4px 0; border-bottom:1px dashed #f1f5f9; }}
  .notes {{ margin-top:12px; padding:10px 12px; border-radius:8px; background:#fffbeb; border:1px solid #fde68a; color:#92400e; font-size:12.5px; }}
  @media (max-width:1100px) {{ .layout {{ grid-template-columns:1fr; }} }}
</style>
</head>
<body>
  <header class="topbar">
    <div>
      <h1>Invoice &amp; Receipt Extraction — Audit Review Dashboard</h1>
      <p>Vision LLM Extraction · Deterministic Arithmetic &amp; Schema Verification · Confidence Threshold &lt; {threshold:.2f} Highlighted</p>
    </div>
    <span class="pill">Exported alongside results.xlsx &amp; line_items.csv</span>
  </header>
  <main class="wrap">
    <section class="kpis" id="kpis"></section>
    <div class="toolbar">
      <div class="filters">
        <button class="fbtn active" data-f="all">All Documents</button>
        <button class="fbtn" data-f="flagged">Needs Human Review</button>
        <button class="fbtn" data-f="clean">Auto-Verified</button>
      </div>
      <span style="font-size:12.5px;color:var(--muted)">Click any row to inspect the source document, field confidences &amp; line items.</span>
    </div>
    <section class="layout">
      <div class="card">
        <table>
          <thead>
            <tr><th>Doc ID</th><th>Type</th><th>Vendor</th><th>Doc #</th><th>Date</th><th>Total</th><th>Audit Status</th></tr>
          </thead>
          <tbody id="tbody"></tbody>
        </table>
      </div>
      <div class="card inspector" id="inspector"></div>
    </section>
  </main>
<script>
const RECORDS = {payload_json};
const THRESHOLD = {threshold};
const FIELDS = ["vendor_name","document_number","document_date","due_date","currency","subtotal","tax","total"];
const esc = s => String(s ?? "—").replace(/[&<>"]/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}}[c]));
let filterMode = "all";
let selectedId = RECORDS.length ? RECORDS[0].document_id : null;

function renderKPIs() {{
  const total = RECORDS.length;
  const flaggedDocs = RECORDS.filter(r => (r.flagged_fields || []).length > 0 || (r.validation_notes || []).length > 0).length;
  const cleanDocs = total - flaggedDocs;
  const totalFlags = RECORDS.reduce((a, r) => a + (r.flagged_fields || []).length, 0);
  document.getElementById("kpis").innerHTML = `
    <div class="kpi"><div class="k">Documents Processed</div><div class="v">${{total}}</div><div class="s">Invoices &amp; receipts parsed</div></div>
    <div class="kpi"><div class="k">Auto-Verified Clean</div><div class="v" style="color:var(--ok)">${{cleanDocs}}</div><div class="s">All fields ≥ ${{THRESHOLD.toFixed(2)}} &amp; math OK</div></div>
    <div class="kpi"><div class="k">Flagged for Review</div><div class="v" style="color:var(--bad)">${{flaggedDocs}}</div><div class="s">Routed to reviewer before ERP export</div></div>
    <div class="kpi"><div class="k">Low-Confidence Cells</div><div class="v" style="color:var(--warn)">${{totalFlags}}</div><div class="s">Highlighted yellow/red in results.xlsx</div></div>`;
}}

function visibleRecords() {{
  if (filterMode === "flagged") return RECORDS.filter(r => (r.flagged_fields || []).length > 0);
  if (filterMode === "clean") return RECORDS.filter(r => (r.flagged_fields || []).length === 0);
  return RECORDS;
}}

function renderTable() {{
  const rows = visibleRecords();
  if (rows.length && !rows.some(r => r.document_id === selectedId)) selectedId = rows[0].document_id;
  document.getElementById("tbody").innerHTML = rows.map(r => {{
    const flags = new Set(r.flagged_fields || []);
    const hasFlags = flags.size > 0;
    const tot = r.total.value !== null ? `${{r.currency.value || ""}} ${{Number(r.total.value).toFixed(2)}}` : "—";
    return `<tr class="${{r.document_id === selectedId ? "selected" : ""}}" onclick="selectDoc('${{esc(r.document_id)}}')">
      <td><strong>${{esc(r.document_id)}}</strong></td>
      <td><span class="badge b-type">${{esc(r.document_type.value)}}</span></td>
      <td class="${{flags.has("vendor_name") ? "flag-cell" : ""}}">${{esc(r.vendor_name.value)}}</td>
      <td class="${{flags.has("document_number") ? "flag-cell" : ""}}">${{esc(r.document_number.value)}}</td>
      <td class="${{flags.has("document_date") ? "flag-cell" : ""}}">${{esc(r.document_date.value)}}</td>
      <td class="${{flags.has("total") ? "flag-cell" : ""}}"><strong>${{esc(tot)}}</strong></td>
      <td>${{hasFlags ? `<span class="badge b-warn">⚠ ${{flags.size}} flagged</span>` : `<span class="badge b-ok">✓ Verified</span>`}}</td>
    </tr>`;
  }}).join("");
  renderInspector();
}}

function renderInspector() {{
  const r = RECORDS.find(x => x.document_id === selectedId);
  const el = document.getElementById("inspector");
  if (!r) {{ el.innerHTML = "<p>No document selected.</p>"; return; }}
  const flags = new Set(r.flagged_fields || []);
  const rowsHtml = FIELDS.map(f => {{
    const val = r[f].value;
    const conf = Number(r[f].confidence || 0);
    const fl = flags.has(f);
    const barColor = fl ? "#dc2626" : (conf >= 0.9 ? "#059669" : "#d97706");
    return `<div class="field-row ${{fl ? "flagged" : ""}}">
      <span style="color:#475569;font-weight:600">${{f}}</span>
      <span><strong>${{val === null ? "— (not present)" : esc(val)}}</strong></span>
      <div class="bar-bg"><div class="bar" style="width:${{Math.round(conf*100)}}%;background:${{barColor}}"></div></div>
      <span style="text-align:right;font-weight:700;color:${{barColor}}">${{conf.toFixed(2)}} ${{fl ? "⚠" : "✓"}}</span>
    </div>`;
  }}).join("");
  const items = r.line_items || [];
  const itemsHtml = items.length ? items.map(it => `
    <div class="li-row"><span>${{esc(it.description)}} <small style="color:#64748b">(qty ${{esc(it.quantity)}})</small></span><strong>${{it.amount !== null && it.amount !== undefined ? Number(it.amount).toFixed(2) : "—"}}</strong></div>`).join("") : "<div style='font-size:12px;color:#64748b'>No line items extracted.</div>";
  el.innerHTML = `
    <div class="insp-head">
      <h2>${{esc(r.document_id)}} · ${{esc(r.file)}}</h2>
      <span class="badge ${{flags.size ? "b-warn" : "b-ok"}}">${{flags.size ? flags.size + " fields need review" : "All checks passed"}}</span>
    </div>
    ${{r._preview_uri ? `<img class="doc-img" src="${{r._preview_uri}}" alt="${{esc(r.file)}}">` : ""}}
    <div>${{rowsHtml}}</div>
    ${{(r.validation_notes || []).length ? `<div class="notes"><strong>Deterministic Audit Checks:</strong> ${{esc(r.validation_notes.join("; "))}}</div>` : ""}}
    <div class="items-box"><h3>Line Items (${{items.length}})</h3>${{itemsHtml}}</div>`;
}}

function selectDoc(id) {{ selectedId = id; renderTable(); }}
document.querySelectorAll(".fbtn").forEach(b => b.addEventListener("click", () => {{
  filterMode = b.dataset.f;
  document.querySelectorAll(".fbtn").forEach(x => x.classList.toggle("active", x.dataset.f === filterMode));
  renderTable();
}}));
renderKPIs();
renderTable();
</script>
</body>
</html>
"""
    report_path.write_text(report_html, encoding="utf-8")
    return report_path


def write_outputs(records: list[dict], outdir: Path, threshold: float, search_dirs: list[Path] | None = None):
    import pandas as pd
    from openpyxl.styles import Font, PatternFill

    outdir.mkdir(parents=True, exist_ok=True)
    rows = []
    for r in records:
        row = {
            "document_id": r["document_id"],
            "file": r["file"],
            "extractor": r["extractor"],
            "document_type": r["document_type"]["value"],
        }
        for k in FIELDS:
            row[k] = r[k]["value"]
            row[k + "_conf"] = r[k]["confidence"]
        row["flagged_fields"] = ", ".join(r["flagged_fields"])
        row["validation_notes"] = "; ".join(r["validation_notes"])
        rows.append(row)
    df = pd.DataFrame(rows)
    df.to_csv(outdir / "results.csv", index=False)

    li_rows = []
    for r in records:
        for it in r["line_items"]:
            li_rows.append({
                "document_id": r["document_id"],
                "description": it.get("description"),
                "quantity": it.get("quantity"),
                "unit_price": it.get("unit_price"),
                "amount": it.get("amount"),
            })
    pd.DataFrame(li_rows, columns=["document_id", "description", "quantity", "unit_price", "amount"]).to_csv(
        outdir / "line_items.csv", index=False
    )

    xlsx = outdir / "results.xlsx"
    with pd.ExcelWriter(xlsx, engine="openpyxl") as xw:
        df.to_excel(xw, sheet_name="documents", index=False)
        pd.DataFrame(li_rows, columns=["document_id", "description", "quantity", "unit_price", "amount"]).to_excel(
            xw, sheet_name="line_items", index=False
        )
        ws = xw.sheets["documents"]
        yellow = PatternFill("solid", fgColor="FFF2CC")
        red = PatternFill("solid", fgColor="F8CBAD")
        headers = [c.value for c in ws[1]]
        for c in ws[1]:
            c.font = Font(bold=True)
        for row in ws.iter_rows(min_row=2):
            vals = {headers[i]: row[i].value for i in range(len(headers))}
            flagged = {f.strip() for f in str(vals.get("flagged_fields") or "").split(",") if f.strip()}
            for i, h in enumerate(headers):
                base = h[:-5] if h.endswith("_conf") else h
                if base in flagged:
                    row[i].fill = red if h.endswith("_conf") else yellow
        for col in ws.columns:
            width = max(len(str(c.value)) if c.value is not None else 0 for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 45)
    (outdir / "results.json").write_text(json.dumps(records, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    write_review_html(records, outdir, threshold, search_dirs=search_dirs)


def main():
    load_dotenv(HERE / ".env")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="*", help="files or folders (png/jpg/pdf). Default: samples/documents")
    ap.add_argument("--llm", choices=["openai", "mock"], default="mock")
    ap.add_argument("--threshold", type=float, default=0.8, help="flag fields with confidence below this value")
    ap.add_argument("--out", default=str(HERE / "output"))
    a = ap.parse_args()

    inputs = [Path(p) for p in a.inputs] or [HERE / "samples" / "documents"]
    files = collect_input_files(inputs)
    if not files:
        raise SystemExit("No supported PNG/JPG/PDF documents found in the provided input paths.")

    llm = OpenAICompatible() if a.llm == "openai" else MockTextLayer()

    records = []
    with tempfile.TemporaryDirectory() as td:
        for f in files:
            rec = process(f, llm, a.threshold, Path(td))
            records.append(rec)
            print(
                f"{rec['document_id']}: vendor={rec['vendor_name']['value']!r} total={rec['total']['value']} "
                f"flagged={rec['flagged_fields']} notes={rec['validation_notes']}",
                flush=True,
            )
    search_dirs = [p if p.is_dir() else p.parent for p in inputs] + [HERE / "samples" / "documents", HERE / "samples" / "stress"]
    write_outputs(records, Path(a.out), a.threshold, search_dirs=search_dirs)
    print(f"wrote {Path(a.out) / 'results.xlsx'}, results.csv, line_items.csv, results.json, review_report.html")


if __name__ == "__main__":
    main()
