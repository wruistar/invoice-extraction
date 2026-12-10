#!/usr/bin/env python3
"""Create one deliberately hard, degraded copy of a synthetic invoice (NOT part of the 10-document accuracy set).

Used to check that low-confidence flagging and arithmetic checks trigger on poor-quality input.
"""
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageDraw
from pathlib import Path

HERE = Path(__file__).resolve().parent
src = HERE / "samples" / "documents" / "doc04_invoice.png"
im = Image.open(src).convert("RGB")
w, h = im.size
im = im.rotate(6, resample=Image.BICUBIC, expand=True, fillcolor=(90, 85, 80))
im = im.resize((int(im.size[0] * 0.45), int(im.size[1] * 0.45)), Image.BILINEAR)
im = im.filter(ImageFilter.GaussianBlur(1.3))
im = ImageEnhance.Contrast(im).enhance(0.55)
im = ImageEnhance.Brightness(im).enhance(0.8)
rng = np.random.default_rng(11)
arr = np.asarray(im).astype("int16")
arr = np.clip(arr + rng.normal(0, 22, arr.shape[:2])[..., None], 0, 255).astype("uint8")
im = Image.fromarray(arr)
# shadow across the totals area
overlay = Image.new("L", im.size, 0)
d = ImageDraw.Draw(overlay)
d.polygon([(im.size[0] * 0.45, 0), (im.size[0], 0), (im.size[0], im.size[1] * 0.55), (im.size[0] * 0.7, im.size[1] * 0.45)], fill=110)
shadow = Image.new("RGB", im.size, (20, 20, 20))
im = Image.composite(shadow, im, overlay)
out = HERE / "samples" / "stress" / "stress01_doc04_degraded.jpg"
im.save(out, quality=35)
print("wrote", out)
