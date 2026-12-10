#!/usr/bin/env python3
"""Automated unit tests for the Invoice & Receipt Extraction pipeline."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import extract as ex  # noqa: E402


class ExtractTests(unittest.TestCase):
    def test_to_number_us_and_european_formats(self):
        self.assertEqual(ex.to_number("1,234.56"), 1234.56)
        self.assertEqual(ex.to_number("€2.570,40"), 2570.40)
        self.assertEqual(ex.to_number("£370.52"), 370.52)
        self.assertEqual(ex.to_number("410,40"), 410.40)
        self.assertIsNone(ex.to_number(None))
        self.assertIsNone(ex.to_number("N/A"))

    def test_deterministic_arithmetic_and_line_item_checks(self):
        rec = {
            "vendor_name": {"value": "Acme Co", "confidence": 0.99},
            "document_number": {"value": "INV-1", "confidence": 0.99},
            "document_date": {"value": "2026-10-01", "confidence": 0.99},
            "due_date": {"value": "10/31/2026", "confidence": 0.95},  # bad date format
            "currency": {"value": "US$", "confidence": 0.95},         # bad ISO code
            "subtotal": {"value": 100.0, "confidence": 0.99},
            "tax": {"value": 10.0, "confidence": 0.99},
            "total": {"value": 125.0, "confidence": 0.99},            # arithmetic mismatch
            "line_items": [{"description": "Service", "amount": 80.0}],  # sum mismatch
        }
        notes = ex.validate(rec)
        self.assertTrue(any("arithmetic mismatch" in n for n in notes))
        self.assertTrue(any("due_date" in n for n in notes))
        self.assertTrue(any("currency" in n for n in notes))
        self.assertTrue(any("line items sum" in n for n in notes))
        # Failing checks must cap confidence at <= 0.5 so they get flagged
        self.assertLessEqual(rec["subtotal"]["confidence"], 0.5)
        self.assertLessEqual(rec["total"]["confidence"], 0.5)
        self.assertLessEqual(rec["due_date"]["confidence"], 0.5)
        self.assertLessEqual(rec["currency"]["confidence"], 0.5)

    def test_mime_detection_and_pdf_folder_collection(self):
        self.assertEqual(ex.mime_for_image(Path("scan.jpg")), "image/jpeg")
        self.assertEqual(ex.mime_for_image(Path("scan.JPEG")), "image/jpeg")
        self.assertEqual(ex.mime_for_image(Path("invoice.png")), "image/png")

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "inv01.pdf").write_bytes(b"%PDF-1.4")
            (d / "inv02.pdf").write_bytes(b"%PDF-1.4")
            (d / "inv02.png").write_bytes(b"\x89PNG")
            (d / "receipt03.jpg").write_bytes(b"\xff\xd8")
            (d / "readme.txt").write_text("ignore", encoding="utf-8")
            found = ex.collect_input_files([d])
            names = [p.name for p in found]
            # Includes PDF-only files, deduplicates inv02 (prefers raster png), ignores .txt
            self.assertEqual(names, ["inv01.pdf", "inv02.png", "receipt03.jpg"])

    def test_load_dotenv(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text('TEST_INV_KEY="hello_world"\n# comment\n', encoding="utf-8")
            os.environ.pop("TEST_INV_KEY", None)
            ex.load_dotenv(env_file)
            self.assertEqual(os.environ.get("TEST_INV_KEY"), "hello_world")
            os.environ.pop("TEST_INV_KEY", None)

    def test_offline_mock_end_to_end_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            llm = ex.MockTextLayer()
            sample = ROOT / "samples" / "documents" / "doc01_invoice.png"
            rec = ex.process(sample, llm, 0.8, Path(td))
            self.assertEqual(rec["vendor_name"]["value"], "Northwind Office Supplies LLC")
            self.assertEqual(rec["total"]["value"], 690.93)
            self.assertEqual(rec["currency"]["value"], "USD")
            ex.write_review_html([rec], out, 0.8)
            self.assertTrue((out / "review_report.html").exists())
            html_text = (out / "review_report.html").read_text(encoding="utf-8")
            self.assertIn("Northwind Office Supplies LLC", html_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
