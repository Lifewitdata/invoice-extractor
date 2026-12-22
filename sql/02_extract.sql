-- =====================================================================
-- 02_extract.sql -- read and extract
-- Flow: image on stage -> AI_PARSE_DOCUMENT (text) -> AI_EXTRACT (fields)
-- Syntax verified against Snowflake docs, Dec 2026:
--   AI_PARSE_DOCUMENT(TO_FILE('@stage', 'path'), {'mode': 'OCR'}, TRUE)
--     third argument TRUE = return_error_details; result is an object,
--     text under :value:content, failure reason under :error.
--   AI_EXTRACT(text => ..., responseFormat => {'key': 'question?'})
--     answers come back as strings under :response:<key>.
-- Blocked on trial accounts. Check output after running:
--   SELECT * FROM INVOICE_DB.PUBLIC.invoices LIMIT 10;
-- =====================================================================

USE WAREHOUSE INVOICE_WH;
USE DATABASE INVOICE_DB;
USE SCHEMA PUBLIC;

-- Query tag so cost per run can be found in 03_checks_real.sql.
ALTER SESSION SET QUERY_TAG = 'invoice_extractor_extract';

-- Step 1: parse every staged image to text, once. Incremental:
-- receipts already in extracted are skipped, so reruns do not re-pay.
CREATE OR REPLACE TEMPORARY TABLE parsed_receipts AS
SELECT
    REPLACE(d.RELATIVE_PATH, '.jpg', '') AS receipt_id,
    AI_PARSE_DOCUMENT(
        TO_FILE('@invoice_stage', d.RELATIVE_PATH),
        {'mode': 'OCR'},
        TRUE
    ) AS parse_result
FROM DIRECTORY(@invoice_stage) d
WHERE d.RELATIVE_PATH ILIKE '%.jpg'
  AND REPLACE(d.RELATIVE_PATH, '.jpg', '')
      NOT IN (SELECT receipt_id FROM extracted);

-- Parse failures are reported, not hidden.
SELECT receipt_id, parse_result:error::VARCHAR AS parse_error
FROM parsed_receipts
WHERE parse_result:error IS NOT NULL;

-- Step 2: extract the three fields from the parsed text.
-- The total question is deliberately specific: final payable, not
-- subtotal / tax / cash tendered / change. This is the first knob to
-- turn in the improvement round if total accuracy is weak.
INSERT INTO extracted (receipt_id, vendor, invoice_date, total, raw_text)
SELECT
    p.receipt_id,
    p.x:response:vendor::VARCHAR,
    p.x:response:invoice_date::VARCHAR,
    p.x:response:total::VARCHAR,
    p.parse_result:value:content::VARCHAR
FROM (
    SELECT
        receipt_id,
        parse_result,
        AI_EXTRACT(
            text => parse_result:value:content::VARCHAR,
            responseFormat => {
                'vendor': 'What is the shop or company name printed at the top of this receipt?',
                'invoice_date': 'What is the receipt transaction date? Answer as YYYY-MM-DD. Receipt dates are usually day-first.',
                'total': 'What is the final total amount payable including tax? Do not answer the subtotal, tax amount, cash tendered, change or rounding. Answer only the number.'
            }
        ) AS x
    FROM parsed_receipts
    WHERE parse_result:error IS NULL
) p;

-- Typed view: dates and totals become real DATE / NUMBER values.
CREATE OR REPLACE VIEW invoices AS
SELECT
    receipt_id,
    TRIM(vendor) AS vendor,
    TRY_TO_DATE(invoice_date) AS invoice_date,
    TRY_TO_NUMBER(REPLACE(REPLACE(REPLACE(total, 'RM', ''), '$', ''), ',', ''))
        AS total,
    extracted_at
FROM extracted;

-- Missing values: fields the AI could not read go to manual review.
SELECT receipt_id, vendor, invoice_date, total
FROM invoices
WHERE vendor IS NULL OR invoice_date IS NULL OR total IS NULL;

-- Possible duplicates: same vendor + date + total on two receipts.
SELECT vendor, invoice_date, total, COUNT(*) AS copies,
       LISTAGG(receipt_id, ', ') AS receipt_ids
FROM invoices
WHERE vendor IS NOT NULL AND invoice_date IS NOT NULL AND total IS NOT NULL
GROUP BY vendor, invoice_date, total
HAVING COUNT(*) > 1;

SELECT * FROM INVOICE_DB.PUBLIC.invoices LIMIT 10;
