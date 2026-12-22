<div align="center">

# 🧾 Invoice Extractor

### Stop typing invoice details by hand — read vendor, date and total from receipt images, then prove accuracy field by field

![Snowflake](https://img.shields.io/badge/Snowflake-AI_PARSE_DOCUMENT_%2B_AI_EXTRACT-29B5E8?style=for-the-badge&logo=snowflake&logoColor=white)
![Python](https://img.shields.io/badge/Python-Gemini_vision-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Data](https://img.shields.io/badge/Data-30_real_SROIE_receipts-2E7D32?style=for-the-badge)

**30 real receipt images → extract vendor, date, total → per-field accuracy against ground truth → review table for every failure. Two engines, same data and checks: Python vision LLM (works today) and Snowflake Cortex AI (ready for an AI-enabled account).**

</div>

---

## 🧩 The problem

Typing invoice details by hand is slow and causes errors: wrong total,
swapped day/month, vendor name spelled three ways. This project reads
receipt images automatically, extracts the three fields finance teams
actually key in — **vendor, date, total** — and measures how often each
field is right, so failed records go to a human review table instead of
silently entering the books.

Snowflake trial accounts block Cortex AI functions (`AI_CLASSIFY`
returned "not available for trial accounts" on the author's account,
22 Dec 2026), so the project has two extraction paths over the same data:

- **Python AI path (runs today):** `extract_invoices.py` sends each image
  to Gemini vision (`gemini-3.5-flash-lite`), validates strict JSON,
  scores accuracy and writes a review table. Groq vision is an
  alternative provider. With no API key it writes clearly labelled
  empty rows — it never fakes a result.
- **Snowflake Cortex path (ready, pending AI-enabled account):** images
  on a stage → `AI_PARSE_DOCUMENT` reads the text → `AI_EXTRACT` pulls
  the three fields with specific questions → typed `invoices` view →
  SQL accuracy checks and AI credit cost.

## 🏗️ Architecture

```mermaid
flowchart LR
    A[📦 SROIE real receipts<br/>ICDAR 2019, CC-BY-4.0] --> B[🐍 prepare_real_data.py]
    B --> C[🖼️ data/real/*.jpg<br/>30 receipt images]
    B --> D[🏷️ data/expected_real.csv<br/>vendor · date · total]
    C --> E[🐍 extract_invoices.py<br/>Gemini vision]
    E --> F[📄 data/extracted.csv]
    F --> G[📊 accuracy report<br/>+ review table]
    D --> G
    C --> H[☁️ Snowflake stage<br/>invoice_stage]
    H --> I[📖 AI_PARSE_DOCUMENT<br/>image to text]
    I --> J[🎯 AI_EXTRACT<br/>vendor · date · total]
    J --> K[(invoices view)]
    K --> L[✅ 03_checks_real.sql<br/>accuracy · causes · cost]
    D --> L
```

## 📁 Project structure

```text
invoice-extractor/
├── prepare_real_data.py      # download and pick 30 real receipts
├── extract_invoices.py       # Python vision extraction + scoring
├── data/
│   ├── real/*.jpg            # input: 30 receipt images
│   └── expected_real.csv     # correct vendor, date, total (answer key)
├── sql/
│   ├── 01_setup.sql          # storage and loading
│   ├── 02_extract.sql        # AI_PARSE_DOCUMENT + AI_EXTRACT
│   └── 03_checks_real.sql    # per-field accuracy, causes, cost
└── README.md
```

## 🗂️ Data

Real scanned receipts from **ICDAR 2019 SROIE** (Scanned Receipts OCR and
Information Extraction), fetched through the Voxel51 Hugging Face mirror
pinned to a fixed commit, licence **CC-BY-4.0** with attribution to
ICDAR 2019 SROIE. `prepare_real_data.py` downloads only the ground-truth
JSON (cached, gitignored) plus the 30 picked images — not the full
dataset. Selection is deterministic: de-duplicated by vendor+date+total,
evenly spaced across the sorted list, so the sample covers many vendors
and years (2016–2019) instead of one shop's run of receipts.

Ground truth dates are raw receipt strings, mostly day-first
(`25/12/2018`, `22 MAR 2018`); the prepare script normalises them to ISO
dates and totals to plain numbers in `expected_real.csv`.

## ▶️ Run order

### 1. Prepare the data

```powershell
python prepare_real_data.py
```

Open a few images in `data/real/` and compare them with
`data/expected_real.csv`, so you know what "correct" looks like.

### 2. Python extraction (real numbers today)

```powershell
$env:GEMINI_API_KEY = "paste-your-key-here"
python extract_invoices.py --limit 5
python extract_invoices.py
```

Never put the key in code or chat; environment variable or local `.env`
only. Output: `data/extracted.csv`, `data/accuracy_report.csv/.txt`,
`data/review_table.csv`. The mode counter printed at the end governs any
accuracy claim. Reruns skip receipts already extracted; `--force`
re-extracts everything.

### 3. Snowflake setup

Run the CREATE lines in `sql/01_setup.sql` in a worksheet, then upload
from SnowSQL started in the project folder:

```sql
PUT file://data/real/*.jpg @INVOICE_DB.PUBLIC.invoice_stage AUTO_COMPRESS=FALSE;
PUT file://data/expected_real.csv @INVOICE_DB.PUBLIC.expected_stage;
```

Then run the `ALTER STAGE` and `COPY INTO` lines in `01_setup.sql`.

### 4. Snowflake extraction

Run `sql/02_extract.sql`, then check:

```sql
SELECT * FROM INVOICE_DB.PUBLIC.invoices LIMIT 10;
```

### 5. Measure

Run `sql/03_checks_real.sql`. Sort each failure into one cause: unclear
image, wrong field picked, date format or spelling difference. The
review table gives a heuristic first guess; open the image to confirm.

### 6. Improve once

Fix the most common cause, then rerun and record accuracy before and
after. Done once on the Python path: vendor was the only failing field,
so the vendor prompt was tightened to the exact full printed name
(see Results). On the Snowflake path the same fix is already in
`02_extract.sql`; after a first live run, to re-extract:

```sql
TRUNCATE TABLE INVOICE_DB.PUBLIC.extracted;
```

Rerun steps 4 and 5 and record accuracy before and after. This uses AI
credits again, so one improvement round, not many.

## 📊 Results

Live Python run by the author on 22 Dec 2026: Gemini vision
(`gemini-3.5-flash-lite`), mode counter `gemini: 30` in both rounds,
scored against `data/expected_real.csv` on the 30 real SROIE receipts.
Date is exact ISO match, total is exact within 0.01, vendor is
normalised exact match.

| Round | Vendor | Date | Total | All three fields |
|---|---|---|---|---|
| Baseline prompt | 76.7% (23/30) | 100% (30/30) | 100% (30/30) | 76.7% (23/30) |
| After vendor-prompt fix | **80.0% (24/30)** | **100% (30/30)** | **100% (30/30)** | **80.0% (24/30)** |
| Snowflake Cortex | not run | not run | not run | not run — trial account blocks AI functions |

**Improvement round.** Every baseline failure was the vendor field:
date and total were already perfect. The vendor prompt was tightened to
demand the exact full legal/shop name as printed at the top of the
receipt, copied complete word for word, including `SDN BHD` / `S/B`
suffixes and branch or location words, with no shortening, no dropped
words and no expanded abbreviations. The same wording was applied to
the `AI_EXTRACT` vendor question in `sql/02_extract.sql`. Rerunning all
30 receipts with `--force` lifted vendor accuracy from 76.7% to 80.0%
(one more receipt fully correct) while date and total stayed at 100%.

**Remaining failures.** All 6 remaining failures are still vendor
spelling/completeness differences, not date or total errors. Some are
the model adding branch or legal-entity lines that are printed on the
receipt but absent from the expected vendor string, so part of the gap
is ambiguous ground truth rather than a misread. Those records belong
in the review table for a human to confirm, by design.

**Snowflake path.** `AI_PARSE_DOCUMENT` / `AI_EXTRACT` SQL is ready
but not run: the author's trial account blocks Cortex AI functions, so
no Snowflake accuracy or credit cost is claimed. The numbers above are
Python Gemini vision only, governed by the `gemini: 30` mode counter.

## ⚠️ Limits

- **30 receipts is a small sample.** One receipt is 3.3 percentage
  points, so accuracy has wide uncertainty. Treat it as a smoke test
  with real data, not a production benchmark.
- **Malaysian retail receipts, 2016–2019**, English text, totals in
  ringgit context. Vendor names carry `SDN BHD` suffixes and date
  formats differ from Indian GST invoices; accuracy will differ there.
- **Vendor matching is normalised exact match** (case/punctuation
  removed). A vendor read correctly but with a branch suffix dropped —
  or a printed branch/legal line added that the expected string omits —
  counts as a spelling-difference failure for human review, by design.
  This is the entire remaining error after the improvement round.
- **Snowflake SQL is ready but not run.** `AI_PARSE_DOCUMENT` and
  `AI_EXTRACT` syntax was verified against Snowflake documentation
  (Dec 2026); live accuracy and credit cost need an AI-enabled account.
- Ground truth itself comes from the dataset annotation; a rare label
  error would look like a model failure in the review table.
