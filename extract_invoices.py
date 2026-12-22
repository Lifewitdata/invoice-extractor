#!/usr/bin/env python3
"""
Extract vendor, date and total from receipt images with a vision LLM,
then score accuracy against data/expected_real.csv.

Providers:
  gemini  (default)  GEMINI_API_KEY, model gemini-3.5-flash-lite
                     (override with GEMINI_MODEL)
  groq               GROQ_API_KEY, vision model from GROQ_VISION_MODEL
                     (default meta-llama/llama-4-scout-17b-16e-instruct;
                      check Groq docs, vision models change)
  fallback           no key: writes clearly labelled empty rows.
                     It cannot read images and never fakes a result.

Keys come from environment variables or a local .env file (gitignored).
Never put a key in code or chat.

Outputs:
  data/extracted.csv        receipt_id, vendor, date, total, model, mode
  data/accuracy_report.csv  per-field accuracy
  data/accuracy_report.txt  accuracy + every failure
  data/review_table.csv     failed records with a likely cause

Incremental: receipts already extracted by an LLM are skipped unless
--force. Fallback/no-key rows are always retried once a key exists.

Usage (PowerShell):
  $env:GEMINI_API_KEY = "paste-your-key-here"
  python extract_invoices.py --limit 5
  python extract_invoices.py
"""

import argparse
import base64
import csv
import difflib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REAL_DIR = ROOT / "data" / "real"
EXPECTED_CSV = ROOT / "data" / "expected_real.csv"
EXTRACTED_CSV = ROOT / "data" / "extracted.csv"
REPORT_CSV = ROOT / "data" / "accuracy_report.csv"
REPORT_TXT = ROOT / "data" / "accuracy_report.txt"
REVIEW_CSV = ROOT / "data" / "review_table.csv"

PROMPT = """Read this receipt image and extract exactly three fields.
Return ONLY a JSON object, no markdown, in this shape:
{"vendor": "...", "date": "YYYY-MM-DD", "total": 0.00}

Rules:
- vendor: the exact full legal/shop name as printed at the top of the
  receipt. Copy it complete, word for word. Include suffixes such as
  SDN BHD or S/B, and branch or location words in brackets such as (KL)
  or (TAMAN DAYA) when printed. Do not shorten the name, do not drop
  words, and do not expand abbreviations. Copy the punctuation as
  printed; letter case does not matter, completeness does.
- date: the receipt transaction date, converted to YYYY-MM-DD.
  Receipt dates are usually day-first (DD/MM/YYYY).
- total: the final total amount payable including tax, as a number.
  Do NOT use subtotal, tax amount, cash tendered, change, or rounding.
- If a field is truly unreadable, use null for that field. Do not guess."""

DATE_FORMATS = [
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y",
    "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%m/%d/%Y", "%d.%m.%Y",
]


def load_dotenv():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def parse_date(raw):
    if raw is None:
        return None
    text = re.sub(r"\s+", " ", str(raw).strip().upper())
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_total(raw):
    if raw is None:
        return None
    text = str(raw).strip().upper().replace("RM", "").replace("$", "")
    text = text.replace(",", "").replace(" ", "")
    try:
        return float(text)
    except ValueError:
        return None


def normalise_vendor(raw):
    text = str(raw or "").upper()
    text = re.sub(r"[^A-Z0-9 ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_llm_json(text):
    """Strict: find the JSON object, require the three keys."""
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        raise ValueError(f"no JSON object in model reply: {text[:200]!r}")
    data = json.loads(match.group(0))
    for key in ("vendor", "date", "total"):
        if key not in data:
            raise ValueError(f"model reply missing key {key!r}: {data!r}")
    return data


def http_post_json(url, payload, headers, timeout=120):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def extract_gemini(image_path, api_key, model):
    image_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent?key={api_key}")
    payload = {"contents": [{"parts": [
        {"text": PROMPT},
        {"inline_data": {"mime_type": "image/jpeg", "data": image_b64}},
    ]}]}
    result = http_post_json(url, payload, {})
    text = result["candidates"][0]["content"]["parts"][0]["text"]
    return parse_llm_json(text)


def extract_groq(image_path, api_key, model):
    image_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": PROMPT},
            {"type": "image_url",
             "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
        ]}],
        "temperature": 0,
    }
    result = http_post_json(
        "https://api.groq.com/openai/v1/chat/completions", payload,
        {"Authorization": f"Bearer {api_key}"})
    text = result["choices"][0]["message"]["content"]
    return parse_llm_json(text)


def read_csv(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_csv(path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def score(expected, extracted):
    """Per-field accuracy + failure list with a likely cause per failure."""
    by_id = {row["receipt_id"]: row for row in extracted}
    fields = ["vendor", "date", "total"]
    correct = {f: 0 for f in fields}
    scored = 0
    failures = []
    for exp in expected:
        got = by_id.get(exp["receipt_id"])
        if not got or got.get("mode") in ("fallback_no_key",):
            continue
        scored += 1
        checks = {
            "vendor": normalise_vendor(got.get("vendor")) == normalise_vendor(exp["vendor"]),
            "date": parse_date(got.get("date")) == exp["date"],
            "total": (parse_total(got.get("total")) is not None
                      and abs(parse_total(got.get("total")) - float(exp["total"])) <= 0.01),
        }
        for field, ok in checks.items():
            correct[field] += int(ok)
            if not ok:
                failures.append({
                    "receipt_id": exp["receipt_id"], "field": field,
                    "expected": exp[field], "extracted": got.get(field) or "",
                    "cause": classify_cause(field, exp[field], got.get(field)),
                })
    return scored, correct, failures


def classify_cause(field, expected, got):
    """Heuristic first guess; a human confirms by opening the image."""
    if got is None or str(got).strip() in ("", "null", "None"):
        return "unclear_image"
    if field == "vendor":
        ratio = difflib.SequenceMatcher(
            None, normalise_vendor(expected), normalise_vendor(got)).ratio()
        return "spelling_difference" if ratio >= 0.75 else "wrong_field_picked"
    if field == "date":
        parsed = parse_date(got)
        if parsed and parsed[:4] == str(expected)[:4]:
            return "date_format"
        return "wrong_field_picked"
    if field == "total":
        return "wrong_field_picked"  # subtotal / cash / change picked instead
    return "wrong_field_picked"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["auto", "gemini", "groq", "fallback"],
                        default="auto")
    parser.add_argument("--limit", type=int, default=None, help="extract at most N new receipts")
    parser.add_argument("--force", action="store_true", help="re-extract everything")
    parser.add_argument("--sleep", type=float, default=1.0, help="seconds between calls")
    args = parser.parse_args()

    load_dotenv()
    expected = read_csv(EXPECTED_CSV)
    if not expected:
        print("No data/expected_real.csv. Run: python prepare_real_data.py")
        return 1
    images = {p.stem: p for p in sorted(REAL_DIR.glob("*.jpg"))}
    print(f"Loaded {len(expected)} expected rows, {len(images)} images.")

    provider = args.provider
    if provider == "auto":
        provider = "gemini" if os.environ.get("GEMINI_API_KEY") else (
            "groq" if os.environ.get("GROQ_API_KEY") else "fallback")
    if provider == "gemini":
        model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        api_key = os.environ.get("GEMINI_API_KEY", "")
    elif provider == "groq":
        model = os.environ.get("GROQ_VISION_MODEL",
                               "meta-llama/llama-4-scout-17b-16e-instruct")
        api_key = os.environ.get("GROQ_API_KEY", "")
    else:
        model, api_key = "none", ""
    if provider in ("gemini", "groq") and not api_key:
        print(f"No API key for {provider}. Set the environment variable first.")
        return 1
    print(f"Provider: {provider} (model: {model})")

    existing = {row["receipt_id"]: row for row in read_csv(EXTRACTED_CSV)}
    done = {rid for rid, row in existing.items()
            if row.get("mode") in ("gemini", "groq")} if not args.force else set()
    todo = [row for row in expected if row["receipt_id"] not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"Already extracted: {len(done)}; to extract now: {len(todo)}")

    results = dict(existing)
    for i, exp in enumerate(todo, 1):
        rid = exp["receipt_id"]
        image = images.get(rid)
        if image is None:
            print(f"  [{i}/{len(todo)}] {rid}: image missing, skipped")
            continue
        if provider == "fallback":
            results[rid] = {"receipt_id": rid, "vendor": "", "date": "",
                            "total": "", "model": "none", "mode": "fallback_no_key"}
            continue
        last_error = None
        for attempt in range(3):
            try:
                if provider == "gemini":
                    data = extract_gemini(image, api_key, model)
                else:
                    data = extract_groq(image, api_key, model)
                break
            except Exception as exc:  # HTTP error, bad JSON, timeout: retry then label
                last_error = exc
                data = None
                time.sleep(2 * (attempt + 1))
        if data is None:
            print(f"  [{i}/{len(todo)}] {rid}: FAILED after retries ({last_error})")
            results[rid] = {"receipt_id": rid, "vendor": "", "date": "",
                            "total": "", "model": model, "mode": "fallback_after_llm_error"}
        else:
            total = parse_total(data.get("total"))
            results[rid] = {
                "receipt_id": rid,
                "vendor": str(data.get("vendor") or ""),
                "date": parse_date(data.get("date")) or str(data.get("date") or ""),
                "total": f"{total:.2f}" if total is not None else "",
                "model": model, "mode": provider,
            }
            print(f"  [{i}/{len(todo)}] {rid}: {results[rid]['vendor']} | "
                  f"{results[rid]['date']} | {results[rid]['total']}")
        if args.sleep:
            time.sleep(args.sleep)

    ordered = [results[row["receipt_id"]] for row in expected
               if row["receipt_id"] in results]
    write_csv(EXTRACTED_CSV, ordered,
              ["receipt_id", "vendor", "date", "total", "model", "mode"])

    modes = {}
    for row in ordered:
        modes[row["mode"]] = modes.get(row["mode"], 0) + 1
    print("\nMode counter (all rows in extracted.csv):")
    for mode, count in sorted(modes.items()):
        print(f"  {mode}: {count}")

    scored, correct, failures = score(expected, ordered)
    if scored == 0:
        print("\nNo LLM-extracted rows yet, so no accuracy to report. "
              "Set GEMINI_API_KEY and run again.")
        return 0

    lines = [f"Accuracy on {scored} receipts (mode counter above governs the claim):"]
    report_rows = []
    for field in ("vendor", "date", "total"):
        pct = 100.0 * correct[field] / scored
        lines.append(f"  {field}: {pct:.1f}% ({correct[field]}/{scored})")
        report_rows.append({"field": field, "correct": correct[field],
                            "scored": scored, "accuracy_pct": f"{pct:.1f}"})
    all_correct = scored - len({f["receipt_id"] for f in failures})
    lines.append(f"  all three fields correct: {100.0 * all_correct / scored:.1f}% "
                 f"({all_correct}/{scored})")
    print("\n" + "\n".join(lines))

    write_csv(REPORT_CSV, report_rows, ["field", "correct", "scored", "accuracy_pct"])
    write_csv(REVIEW_CSV, failures,
              ["receipt_id", "field", "expected", "extracted", "cause"])
    with REPORT_TXT.open("w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n\nFailures (open the image to confirm the cause):\n")
        for f in failures:
            fh.write(f"  {f['receipt_id']} {f['field']}: expected {f['expected']!r} "
                     f"got {f['extracted']!r} [{f['cause']}]\n")
    print(f"\nWrote data/extracted.csv, data/accuracy_report.csv/.txt, "
          f"data/review_table.csv ({len(failures)} field failures)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
