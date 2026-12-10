#!/usr/bin/env python3
"""Build crisp, overlap-free before/after comparison cards: source document next to extracted table.

Usage: python3 make_comparison.py output/vision/results.json [--out docs/before_after]
"""
import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
FIELDS = ["vendor_name", "document_number", "document_date", "due_date", "currency", "subtotal", "tax", "total"]
NUMERIC = {"subtotal", "tax", "total"}

FONT_CANDIDATES_R = [
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
]
FONT_CANDIDATES_B = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def load_font(candidates: list[str], size: int):
    for p in candidates:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def fit_text(draw: ImageDraw.ImageDraw, text: str, fnt, max_px: int) -> str:
    """Truncate text cleanly with ellipsis so it never overflows into the next column."""
    if draw.textlength(text, font=fnt) <= max_px:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid] + ell, font=fnt) <= max_px:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ell


def norm(v):
    return None if v is None else str(v).strip().lower().replace("é", "e")


def same(f, a, b):
    if f in NUMERIC:
        if a in (None, "") and b in (None, ""):
            return True
        try:
            return abs(float(a) - float(b)) < 0.005
        except (TypeError, ValueError):
            return False
    return norm(a) == norm(b)


def fmt(v):
    if v is None:
        return "— (not present)"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


def source_image(path: Path, tmp: Path) -> Image.Image:
    if path.suffix.lower() == ".pdf":
        out = tmp / path.stem
        subprocess.run(["pdftoppm", "-r", "130", "-png", "-singlefile", str(path), str(out)], check=True)
        path = out.with_suffix(".png")
    return Image.open(path).convert("RGB")


def draw_pill(d: ImageDraw.ImageDraw, x: int, y: int, text: str, fnt, bg: str, fg: str):
    tw = int(d.textlength(text, font=fnt))
    pad_x, pad_y = 10, 4
    d.rounded_rectangle([x, y - pad_y, x + tw + pad_x * 2, y + 22 + pad_y], radius=12, fill=bg)
    d.text((x + pad_x, y), text, font=fnt, fill=fg)


def panel(rec: dict, gt: dict | None, width: int, height: int, threshold: float) -> Image.Image:
    img = Image.new("RGB", (width, height), "#ffffff")
    d = ImageDraw.Draw(img)
    ftitle = load_font(FONT_CANDIDATES_B, 28)
    fsub = load_font(FONT_CANDIDATES_R, 17)
    fth = load_font(FONT_CANDIDATES_B, 17)
    fcell = load_font(FONT_CANDIDATES_R, 18)
    fcell_b = load_font(FONT_CANDIDATES_B, 17)
    fbadge = load_font(FONT_CANDIDATES_B, 15)
    fitem = load_font(FONT_CANDIDATES_R, 16)

    # Top title banner inside panel
    d.text((32, 26), f"AFTER — Extracted & Audited ({rec['document_id']})", font=ftitle, fill="#0f172a")
    extractor_label = rec.get("extractor", "vision-llm")
    d.text((32, 64), f"Engine: {extractor_label}   ·   Auto-flag threshold: confidence < {threshold:.2f}", font=fsub, fill="#475569")

    # Generous non-overlapping columns inside 1240px panel
    # Field: 32..220 | Extracted: 235..520 | Ground truth: 540..825 | Conf: 845..925 | Status: 945..1210
    cols = [32, 235, 540, 845, 945]
    max_w = [190, 285, 285, 80, 255]
    headers = ["Field", "Extracted Value", "Ground Truth", "Conf.", "Audit Status"]

    y = 112
    d.rounded_rectangle([22, y - 10, width - 22, y + 32], radius=8, fill="#e2e8f0")
    for x, h in zip(cols, headers):
        d.text((x, y), h, font=fth, fill="#0f172a")
    y += 46

    for idx, f in enumerate(FIELDS):
        val = rec[f]["value"]
        conf = float(rec[f]["confidence"])
        flagged = f in rec["flagged_fields"]
        ok = None if gt is None else same(f, val, gt.get(f))

        if flagged:
            d.rounded_rectangle([22, y - 8, width - 22, y + 32], radius=6, fill="#fee2e2")
        elif idx % 2 == 1:
            d.rectangle([22, y - 8, width - 22, y + 32], fill="#f8fafc")

        d.text((cols[0], y), fit_text(d, f, fcell_b, max_w[0]), font=fcell_b, fill="#334155")
        d.text((cols[1], y), fit_text(d, fmt(val), fcell, max_w[1]), font=fcell, fill="#0f172a")
        gt_str = "—" if gt is None else fmt(gt.get(f))
        d.text((cols[2], y), fit_text(d, gt_str, fcell, max_w[2]), font=fcell, fill="#475569")
        conf_color = "#b91c1c" if flagged else "#0f172a"
        d.text((cols[3], y), f"{conf:.2f}", font=fcell_b, fill=conf_color)

        if flagged and ok is False:
            draw_pill(d, cols[4], y - 1, "FLAGGED · MISMATCH", fbadge, "#fecaca", "#991b1b")
        elif flagged:
            draw_pill(d, cols[4], y - 1, "FLAGGED · REVIEW", fbadge, "#fde68a", "#92400e")
        elif ok is False:
            draw_pill(d, cols[4], y - 1, "MISMATCH", fbadge, "#fecaca", "#991b1b")
        else:
            draw_pill(d, cols[4], y - 1, "VERIFIED · MATCH", fbadge, "#dcfce7", "#166534")
        y += 44

    # Line items section
    y += 14
    d.line([28, y - 6, width - 28, y - 6], fill="#e2e8f0", width=2)
    items = rec.get("line_items") or []
    d.text((32, y + 4), f"Extracted Line Items ({len(items)})", font=fth, fill="#0f172a")
    y += 36
    if not items:
        d.text((40, y), "No line items extracted (mock text-layer mode).", font=fitem, fill="#64748b")
        y += 28
    else:
        for it in items[:7]:
            desc = fit_text(d, str(it.get("description") or ""), fitem, 720)
            qty = fmt(it.get("quantity"))
            amt = fmt(it.get("amount"))
            d.text((40, y), f"•  {desc}", font=fitem, fill="#1e293b")
            d.text((800, y), f"qty {qty}", font=fitem, fill="#64748b")
            d.text((960, y), f"amount {amt}", font=fcell_b, fill="#0f172a")
            y += 30

    if rec.get("validation_notes"):
        y += 10
        note = fit_text(d, "Audit note: " + "; ".join(rec["validation_notes"]), fsub, width - 80)
        d.rounded_rectangle([28, y - 6, width - 28, y + 30], radius=8, fill="#fffbeb", outline="#fcd34d")
        d.text((40, y), note, font=fsub, fill="#92400e")

    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results")
    ap.add_argument("--out", default=None)
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--docs-dir", default=str(HERE / "samples" / "documents"))
    a = ap.parse_args()
    results = json.loads(Path(a.results).read_text(encoding="utf-8"))
    out = Path(a.out) if a.out else HERE / "docs" / "before_after"
    out.mkdir(parents=True, exist_ok=True)
    thumbs = []
    fhead = load_font(FONT_CANDIDATES_B, 24)
    with tempfile.TemporaryDirectory() as td:
        for rec in results:
            src = HERE / rec["file"] if (HERE / rec["file"]).exists() else None
            if src is None:
                cands = list(Path(a.docs_dir).glob(rec["document_id"] + "*")) + list(
                    (HERE / "samples" / "stress").glob(rec["document_id"] + "*")
                )
                # Prefer raster PNG/JPG over PDF for faster rendering
                cands.sort(key=lambda p: 0 if p.suffix.lower() in (".png", ".jpg", ".jpeg") else 1)
                src = cands[0] if cands else None
            before = source_image(src, Path(td))
            gt_id = rec["document_id"]
            m = re.search(r"(doc\d+)", src.name) if src else None
            if m:
                gt_id = m.group(1)
            gt_path = HERE / "samples" / "ground_truth" / f"{gt_id}.json"
            gt = json.loads(gt_path.read_text(encoding="utf-8")) if gt_path.exists() else None

            H = 980
            bw = int(before.width * H / before.height)
            before = before.resize((bw, H), Image.Resampling.LANCZOS)
            panel_w = 1240
            after = panel(rec, gt, panel_w, H, a.threshold)

            combo = Image.new("RGB", (bw + panel_w + 68, H + 72), "#eef2f6")
            d = ImageDraw.Draw(combo)
            d.text((24, 18), f"BEFORE — Source Document: {src.name}", font=fhead, fill="#0f172a")
            combo.paste(before, (24, 56))
            combo.paste(after, (bw + 44, 56))
            p = out / f"{rec['document_id']}_before_after.png"
            combo.save(p)
            thumbs.append(combo)
            print("wrote", p)

    if thumbs:
        tw = 960
        scaled = [t.resize((tw, int(t.height * tw / t.width)), Image.Resampling.LANCZOS) for t in thumbs]
        cols = 2
        rows = (len(scaled) + cols - 1) // cols
        ch = max(s.height for s in scaled)
        grid = Image.new("RGB", (cols * tw + (cols + 1) * 24, rows * ch + (rows + 1) * 24), "#ffffff")
        for i, s in enumerate(scaled):
            r, c = divmod(i, cols)
            grid.paste(s, (24 + c * (tw + 24), 24 + r * (ch + 24)))
        grid.save(out / "overview_before_after.png")
        print("wrote", out / "overview_before_after.png")


if __name__ == "__main__":
    main()
