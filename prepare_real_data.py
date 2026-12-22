#!/usr/bin/env python3
"""
Download 30 real receipt images + ground truth (vendor, date, total).

Source: ICDAR 2019 SROIE scanned receipts, via the Voxel51 Hugging Face
mirror (license CC-BY-4.0, attribution to ICDAR 2019 SROIE required).
Pinned to a fixed commit so the same 30 receipts are picked every run.

Only the 30 picked images are downloaded (plus one ground-truth JSON,
cached locally and gitignored) -- not the full ~420 MB dataset.

Outputs:
  data/real/<receipt_id>.jpg   30 receipt images
  data/expected_real.csv       receipt_id, vendor, date (ISO), total

Usage:
  python prepare_real_data.py            # 30 receipts (default)
  python prepare_real_data.py --limit 10
"""

import argparse
import csv
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

COMMIT = "3ddf1beda2f4d1cd56efa11503c0ab87edb2de80"
BASE = f"https://huggingface.co/datasets/Voxel51/scanned_receipts/resolve/{COMMIT}"
SAMPLES_URL = f"{BASE}/samples.json"

ROOT = Path(__file__).resolve().parent
REAL_DIR = ROOT / "data" / "real"
EXPECTED_CSV = ROOT / "data" / "expected_real.csv"
CACHE = ROOT / "data" / ".cache" / "sroie_samples.json"

DATE_FORMATS = [
    "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y",
    "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%Y-%m-%d",
    "%d.%m.%y", "%d.%m.%Y", "%Y%m%d", "%d/%m/%Y %H:%M",
]


def parse_date(raw):
    """SROIE dates are raw receipt strings, mostly day-first. Return ISO or None."""
    text = re.sub(r"\s+", " ", str(raw).strip().upper())
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_total(raw):
    """Totals look like '9.00', '$119.70', 'RM 45.00', '1,234.50'. Return float or None."""
    text = str(raw).strip().upper().replace("RM", "").replace("$", "")
    text = text.replace(",", "").replace(" ", "")
    try:
        return float(text)
    except ValueError:
        return None


def download(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "invoice-extractor/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        dest.write_bytes(resp.read())


def load_samples():
    if not CACHE.exists():
        print(f"Downloading ground truth (about 23 MB, cached after first run)...")
        download(SAMPLES_URL, CACHE)
    data = json.loads(CACHE.read_text(encoding="utf-8"))
    # FiftyOne samples.json: {"samples": [ {...}, ... ]} or a bare list.
    samples = data["samples"] if isinstance(data, dict) else data
    return samples


def pick(samples, limit):
    usable = []
    for s in samples:
        vendor = str(s.get("company") or "").strip()
        date_iso = parse_date(s.get("date") or "")
        total = parse_total(s.get("total") or "")
        filepath = str(s.get("filepath") or "").strip()
        if vendor and date_iso and total is not None and filepath.endswith(".jpg"):
            usable.append((filepath, vendor, date_iso, total))
    usable.sort(key=lambda row: row[0])
    # Drop duplicate receipts (same vendor+date+total, e.g. "(1)" file copies),
    # then take an evenly spaced stride so the 30 cover many vendors/years
    # instead of one shop's run of receipts. Deterministic: same 30 every run.
    seen, deduped = set(), []
    for row in usable:
        key = (row[1].upper(), row[2], row[3])
        if key not in seen:
            seen.add(key)
            deduped.append(row)
    if len(deduped) <= limit:
        return deduped, len(usable)
    stride = len(deduped) / limit
    picked = [deduped[int(i * stride)] for i in range(limit)]
    return picked, len(usable)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=30, help="receipts to pick (default 30)")
    args = parser.parse_args()

    samples = load_samples()
    picked, usable_count = pick(samples, args.limit)
    print(f"Ground truth rows: {len(samples)}; usable vendor+date+total: {usable_count}")
    print(f"Picking {len(picked)} evenly spaced, de-duplicated receipts (deterministic).")

    REAL_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for filepath, vendor, date_iso, total in picked:
        receipt_id = re.sub(r"[^A-Za-z0-9_-]", "", Path(filepath).stem)
        dest = REAL_DIR / f"{receipt_id}.jpg"
        if not dest.exists():
            download(f"{BASE}/{filepath}", dest)
        size_kb = dest.stat().st_size // 1024
        rows.append({"receipt_id": receipt_id, "vendor": vendor,
                     "date": date_iso, "total": f"{total:.2f}"})
        print(f"  {receipt_id}.jpg  {size_kb} KB  {vendor} | {date_iso} | {total:.2f}")

    EXPECTED_CSV.parent.mkdir(parents=True, exist_ok=True)
    with EXPECTED_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["receipt_id", "vendor", "date", "total"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nWrote {len(rows)} images to data/real/ and {EXPECTED_CSV.relative_to(ROOT)}")
    print("Open a few images and compare with expected_real.csv before extracting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
