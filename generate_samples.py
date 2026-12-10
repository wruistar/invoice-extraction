#!/usr/bin/env python3
"""Generate 10 SYNTHETIC invoices/receipts (PDF + PNG) with ground-truth field values.

All companies, people, addresses and numbers are fictional (example.com / 555 phone numbers).
Each document also gets a small "SAMPLE" footer so it cannot be mistaken for a real document.

Usage: python3 generate_samples.py
"""
import json
import random
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, letter
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
DOCS = HERE / "samples" / "documents"
GT = HERE / "samples" / "ground_truth"

CUR = {"USD": "$", "EUR": "€", "GBP": "£"}


def money(v, cur):
    return f"{CUR.get(cur, '')}{v:,.2f}"


def totals(items, tax_rate, discount=0.0):
    subtotal = round(sum(round(q * p, 2) for _, q, p in items), 2)
    taxable = round(subtotal - discount, 2)
    tax = round(taxable * tax_rate, 2)
    total = round(taxable + tax, 2)
    return subtotal, tax, total


DOCS_SPEC = [
    # 1 classic invoice, USD
    dict(id="doc01", kind="invoice", style="classic", vendor="Northwind Office Supplies LLC", vendor_addr="48 Sample Ave, Portland, OR 97201",
         customer="Brightpath Logistics Inc.", number="INV-2026-0412", date="2026-11-03", due="2026-12-03", currency="USD", tax_rate=0.08,
         items=[("A4 printer paper (box)", 12, 24.50), ("Black toner cartridge", 3, 89.00), ("Desk organizer", 5, 15.75)]),
    # 2 invoice EUR, with discount
    dict(id="doc02", kind="invoice", style="modern", vendor="Lumen Studio GmbH", vendor_addr="Beispielweg 7, 10115 Berlin",
         customer="Aurora Café GmbH", number="RE-2026-1187", date="2026-10-21", due="2026-11-04", currency="EUR", tax_rate=0.19, discount=50.0,
         items=[("Brand identity workshop", 1, 1200.00), ("Menu design", 1, 650.00), ("Social media templates (set)", 2, 180.00)]),
    # 3 receipt, retail
    dict(id="doc03", kind="receipt", style="thermal", vendor="Corner Market", vendor_addr="9 Demo Road, Austin, TX",
         customer="", number="R-558213", date="2026-11-15", due="", currency="USD", tax_rate=0.0825,
         items=[("Coffee beans 1kg", 1, 18.99), ("Oat milk", 2, 3.49), ("Granola bar", 3, 1.75), ("Paper bags", 1, 0.25)]),
    # 4 invoice GBP
    dict(id="doc04", kind="invoice", style="classic", vendor="Harbour & Co. Consulting Ltd", vendor_addr="22 Fiction Street, Manchester M1 2AB",
         customer="Seaside Dental Practice", number="HC-00931", date="2026-09-30", due="2026-10-30", currency="GBP", tax_rate=0.20,
         items=[("Consulting - September (hours)", 18, 95.00), ("Travel expenses", 1, 142.60)]),
    # 5 receipt restaurant
    dict(id="doc05", kind="receipt", style="thermal", vendor="The Blue Kettle Café", vendor_addr="5 Placeholder Lane, Seattle, WA",
         customer="", number="T-10442", date="2026-12-01", due="", currency="USD", tax_rate=0.101,
         items=[("Cappuccino", 2, 4.50), ("Avocado toast", 1, 11.00), ("Blueberry muffin", 2, 3.25)]),
    # 6 invoice USD, services, many lines
    dict(id="doc06", kind="invoice", style="modern", vendor="Pixel Forge Web Agency", vendor_addr="300 Mock Blvd, Denver, CO 80202",
         customer="Greenfield Landscaping LLC", number="PF-2026-077", date="2026-11-20", due="2026-12-20", currency="USD", tax_rate=0.0,
         items=[("Website redesign - discovery", 1, 800.00), ("UI design (pages)", 6, 150.00), ("Front-end development (hours)", 32, 85.00),
                ("Hosting setup", 1, 120.00), ("Content migration", 1, 260.00)]),
    # 7 receipt hardware store
    dict(id="doc07", kind="receipt", style="thermal", vendor="FixIt Hardware", vendor_addr="77 Imaginary Way, Columbus, OH",
         customer="", number="FH-77219", date="2026-10-08", due="", currency="USD", tax_rate=0.075,
         items=[("Wood screws 100pk", 2, 6.49), ("Cordless drill", 1, 79.99), ("Safety glasses", 1, 9.25)]),
    # 8 invoice EUR, scanned-looking (noise + slight rotation)
    dict(id="doc08", kind="invoice", style="classic", vendor="Atlas Translation Services", vendor_addr="Calle Ejemplo 3, 28013 Madrid",
         customer="Nova Legal Partners", number="ATS-2026-0455", date="2026-11-11", due="2026-12-11", currency="EUR", tax_rate=0.21,
         items=[("Translation EN>ES (words)", 4200, 0.09), ("Proofreading", 1, 85.00)], degrade="scan"),
    # 9 invoice USD, photo-like (lower contrast, slight rotation, blur)
    dict(id="doc09", kind="invoice", style="modern", vendor="Summit Fitness Equipment", vendor_addr="1500 Test Park Dr, Phoenix, AZ",
         customer="Riverside Community Gym", number="SFE-3320", date="2026-12-02", due="2027-01-01", currency="USD", tax_rate=0.086,
         items=[("Treadmill T-200", 2, 1450.00), ("Adjustable dumbbell set", 4, 320.00), ("Delivery & installation", 1, 180.00)], degrade="photo"),
    # 10 receipt EUR, café
    dict(id="doc10", kind="receipt", style="thermal", vendor="Boulangerie Exemple", vendor_addr="1 Rue Fictive, 75011 Paris",
         customer="", number="BE-30911", date="2026-11-27", due="", currency="EUR", tax_rate=0.055,
         items=[("Baguette", 2, 1.30), ("Croissant", 3, 1.40), ("Café crème", 2, 2.60)], degrade="scan"),
]


def draw_invoice(c, spec, subtotal, tax, total, pagesize):
    W, H = pagesize
    cur = spec["currency"]
    modern = spec["style"] == "modern"
    accent = colors.HexColor("#1f4e79") if not modern else colors.HexColor("#0f766e")
    c.setFillColor(accent)
    if modern:
        c.rect(0, H - 40 * mm, W, 40 * mm, fill=1, stroke=0)
        c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(20 * mm, H - 25 * mm, spec["vendor"])
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, H - 32 * mm, spec["vendor_addr"])
    c.setFillColor(accent if not modern else colors.white)
    c.setFont("Helvetica-Bold", 28)
    c.drawRightString(W - 20 * mm, H - 27 * mm, "INVOICE")

    c.setFillColor(colors.black)
    y = H - 55 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, y, "Bill to:")
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, y - 5 * mm, spec["customer"])
    labels = [("Invoice number:", spec["number"]), ("Invoice date:", spec["date"]), ("Due date:", spec["due"])]
    for i, (k, v) in enumerate(labels):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(W - 90 * mm, y - i * 5 * mm, k)
        c.setFont("Helvetica", 10)
        c.drawString(W - 55 * mm, y - i * 5 * mm, v)

    y -= 28 * mm
    c.setFillColor(accent)
    c.rect(20 * mm, y - 2 * mm, W - 40 * mm, 8 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(22 * mm, y, "Description")
    c.drawRightString(W - 80 * mm, y, "Qty")
    c.drawRightString(W - 50 * mm, y, "Unit price")
    c.drawRightString(W - 22 * mm, y, "Amount")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 10)
    for i, (desc, q, p) in enumerate(spec["items"]):
        y -= 8 * mm
        if i % 2 == 1:
            c.setFillColor(colors.HexColor("#f2f2f2"))
            c.rect(20 * mm, y - 2 * mm, W - 40 * mm, 8 * mm, fill=1, stroke=0)
            c.setFillColor(colors.black)
        c.drawString(22 * mm, y, desc)
        c.drawRightString(W - 80 * mm, y, f"{q:g}")
        c.drawRightString(W - 50 * mm, y, money(p, cur))
        c.drawRightString(W - 22 * mm, y, money(round(q * p, 2), cur))

    y -= 14 * mm
    rows = [("Subtotal", money(subtotal, cur))]
    if spec.get("discount"):
        rows.append(("Discount", "-" + money(spec["discount"], cur)))
    rows.append((f"Tax ({spec['tax_rate'] * 100:g}%)", money(tax, cur)))
    for k, v in rows:
        c.setFont("Helvetica", 10)
        c.drawRightString(W - 50 * mm, y, k)
        c.drawRightString(W - 22 * mm, y, v)
        y -= 6 * mm
    c.setFont("Helvetica-Bold", 12)
    c.setFillColor(accent)
    c.drawRightString(W - 50 * mm, y, f"Total ({cur})")
    c.drawRightString(W - 22 * mm, y, money(total, cur))
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Oblique", 9)
    c.drawString(20 * mm, 25 * mm, "Payment terms: 30 days. Thank you for your business.")


def draw_receipt(c, spec, subtotal, tax, total, pagesize):
    W, H = pagesize
    cur = spec["currency"]
    x0 = W / 2 - 38 * mm
    width = 76 * mm
    top = H - 20 * mm
    c.setFillColor(colors.HexColor("#fffef8"))
    c.rect(x0, 40 * mm, width, top - 40 * mm, fill=1, stroke=0)
    c.setFillColor(colors.black)
    y = top - 10 * mm
    c.setFont("Courier-Bold", 14)
    c.drawCentredString(W / 2, y, spec["vendor"].upper())
    c.setFont("Courier", 9)
    y -= 5 * mm
    c.drawCentredString(W / 2, y, spec["vendor_addr"])
    y -= 6 * mm
    c.drawString(x0 + 4 * mm, y, f"Receipt #: {spec['number']}")
    y -= 4.5 * mm
    c.drawString(x0 + 4 * mm, y, f"Date: {spec['date']}")
    y -= 4 * mm
    c.drawString(x0 + 4 * mm, y, "-" * 40)
    for desc, q, p in spec["items"]:
        y -= 5 * mm
        c.drawString(x0 + 4 * mm, y, f"{q:g} x {desc}"[:28])
        c.drawRightString(x0 + width - 4 * mm, y, money(round(q * p, 2), cur))
    y -= 4 * mm
    c.drawString(x0 + 4 * mm, y, "-" * 40)
    y -= 5 * mm
    c.drawString(x0 + 4 * mm, y, "Subtotal")
    c.drawRightString(x0 + width - 4 * mm, y, money(subtotal, cur))
    y -= 5 * mm
    c.drawString(x0 + 4 * mm, y, f"Tax {spec['tax_rate'] * 100:g}%")
    c.drawRightString(x0 + width - 4 * mm, y, money(tax, cur))
    y -= 6 * mm
    c.setFont("Courier-Bold", 11)
    c.drawString(x0 + 4 * mm, y, "TOTAL")
    c.drawRightString(x0 + width - 4 * mm, y, money(total, cur))
    y -= 10 * mm
    c.setFont("Courier", 9)
    c.drawCentredString(W / 2, y, "THANK YOU!")


def footer(c, pagesize):
    W, H = pagesize
    c.setFillColor(colors.HexColor("#b0b0b0"))
    c.setFont("Helvetica", 8)
    c.drawCentredString(W / 2, 10 * mm, "SAMPLE — synthetic document generated for a portfolio demo. Not a real invoice.")


def degrade(png_path: Path, mode: str, seed: int):
    from PIL import Image, ImageEnhance, ImageFilter
    import numpy as np
    rng = np.random.default_rng(seed)
    im = Image.open(png_path).convert("RGB")
    if mode == "scan":
        im = im.rotate(rng.uniform(-1.8, 1.8), resample=Image.BICUBIC, expand=False, fillcolor=(235, 235, 230))
        arr = np.asarray(im).astype("int16")
        noise = rng.normal(0, 9, arr.shape[:2])[..., None]
        arr = np.clip(arr + noise, 0, 255).astype("uint8")
        im = Image.fromarray(arr)
        im = ImageEnhance.Contrast(im).enhance(0.9)
    elif mode == "photo":
        im = im.rotate(rng.uniform(2.0, 3.5) * rng.choice([-1, 1]), resample=Image.BICUBIC, expand=False, fillcolor=(120, 110, 100))
        im = ImageEnhance.Brightness(im).enhance(0.82)
        im = ImageEnhance.Contrast(im).enhance(0.85)
        im = im.filter(ImageFilter.GaussianBlur(0.6))
        # vignette-like shadow gradient
        w, h = im.size
        grad = np.tile(np.linspace(0.75, 1.0, w), (h, 1))[..., None]
        arr = (np.asarray(im).astype("float32") * grad).clip(0, 255).astype("uint8")
        im = Image.fromarray(arr)
    im.save(png_path, quality=88)


def main():
    import subprocess
    DOCS.mkdir(parents=True, exist_ok=True)
    GT.mkdir(parents=True, exist_ok=True)
    random.seed(7)
    for i, spec in enumerate(DOCS_SPEC):
        subtotal, tax, total = totals(spec["items"], spec["tax_rate"], spec.get("discount", 0.0))
        pagesize = letter if spec["currency"] == "USD" else A4
        pdf = DOCS / f"{spec['id']}_{spec['kind']}.pdf"
        c = canvas.Canvas(str(pdf), pagesize=pagesize)
        if spec["kind"] == "invoice":
            draw_invoice(c, spec, subtotal, tax, total, pagesize)
        else:
            draw_receipt(c, spec, subtotal, tax, total, pagesize)
        footer(c, pagesize)
        c.showPage()
        c.save()
        png = DOCS / f"{spec['id']}_{spec['kind']}.png"
        subprocess.run(["pdftoppm", "-r", "150", "-png", "-singlefile", str(pdf), str(png.with_suffix(""))], check=True)
        if spec.get("degrade"):
            degrade(png, spec["degrade"], seed=i)
        gt = {
            "document_id": spec["id"],
            "document_type": spec["kind"],
            "vendor_name": spec["vendor"],
            "document_number": spec["number"],
            "document_date": spec["date"],
            "due_date": spec["due"] or None,
            "currency": spec["currency"],
            "subtotal": subtotal,
            "tax": tax,
            "total": total,
            "line_items": [{"description": d, "quantity": q, "unit_price": p, "amount": round(q * p, 2)} for d, q, p in spec["items"]],
            "degradation": spec.get("degrade", "none"),
            "file": str(png.relative_to(HERE)),
        }
        (GT / f"{spec['id']}.json").write_text(json.dumps(gt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("generated", png.name, spec.get("degrade", ""))


if __name__ == "__main__":
    main()
