-- =====================================================================
-- 03_checks_real.sql -- measure accuracy
-- Per-field accuracy against expected_invoices, a review table of every
-- failure with a likely cause, and cost/run time for the extract run.
-- Cause labels are a first guess: open the image to confirm.
--   unclear_image        field came back empty
--   spelling_difference  vendor almost matches (OCR-style near miss)
--   date_format          same year, wrong day/month reading
--   wrong_field_picked   a different number/date/name was extracted
--                        (subtotal, cash, change, phone number, ...)
--
-- Improvement round: fix the most common cause (usually make one
-- question in 02_extract.sql more specific), then:
--   TRUNCATE TABLE INVOICE_DB.PUBLIC.extracted;
-- rerun 02_extract.sql and this file, record accuracy before/after.
-- That uses AI credits again, so do one improvement round, not many.
-- =====================================================================

USE WAREHOUSE INVOICE_WH;
USE DATABASE INVOICE_DB;
USE SCHEMA PUBLIC;

-- Normalised vendor comparison: upper case, punctuation removed,
-- spaces collapsed. Same rule as extract_invoices.py.
CREATE OR REPLACE TEMPORARY VIEW scored AS
SELECT
    e.receipt_id,
    e.vendor AS expected_vendor,
    i.vendor AS extracted_vendor,
    e.invoice_date AS expected_date,
    i.invoice_date AS extracted_date,
    e.total AS expected_total,
    i.total AS extracted_total,
    REGEXP_REPLACE(UPPER(COALESCE(i.vendor, '')), '[^A-Z0-9 ]', ' ') AS norm_got,
    REGEXP_REPLACE(UPPER(e.vendor), '[^A-Z0-9 ]', ' ') AS norm_expected
FROM expected_invoices e
LEFT JOIN invoices i ON i.receipt_id = e.receipt_id;

CREATE OR REPLACE TEMPORARY VIEW checks AS
SELECT
    *,
    TRIM(REGEXP_REPLACE(norm_got, ' +', ' ')) =
        TRIM(REGEXP_REPLACE(norm_expected, ' +', ' ')) AS vendor_ok,
    extracted_date = expected_date AS date_ok,
    extracted_total IS NOT NULL
        AND ABS(extracted_total - expected_total) <= 0.01 AS total_ok
FROM scored;

-- Per-field accuracy.
SELECT
    COUNT(*) AS receipts_scored,
    ROUND(100.0 * AVG(IFF(vendor_ok, 1, 0)), 1) AS vendor_accuracy_pct,
    ROUND(100.0 * AVG(IFF(date_ok, 1, 0)), 1) AS date_accuracy_pct,
    ROUND(100.0 * AVG(IFF(total_ok, 1, 0)), 1) AS total_accuracy_pct,
    ROUND(100.0 * AVG(IFF(vendor_ok AND date_ok AND total_ok, 1, 0)), 1)
        AS all_fields_accuracy_pct
FROM checks;

-- Review table: every failed field, sorted into one likely cause.
SELECT receipt_id, 'vendor' AS field, expected_vendor AS expected,
       extracted_vendor AS extracted,
       CASE WHEN extracted_vendor IS NULL OR TRIM(extracted_vendor) = ''
                 THEN 'unclear_image'
            WHEN EDITDISTANCE(TRIM(REGEXP_REPLACE(norm_got, ' +', ' ')),
                              TRIM(REGEXP_REPLACE(norm_expected, ' +', ' '))) <= 3
                 THEN 'spelling_difference'
            ELSE 'wrong_field_picked' END AS cause
FROM checks WHERE NOT vendor_ok
UNION ALL
SELECT receipt_id, 'date', expected_date::VARCHAR, extracted_date::VARCHAR,
       CASE WHEN extracted_date IS NULL THEN 'unclear_image'
            WHEN YEAR(extracted_date) = YEAR(expected_date) THEN 'date_format'
            ELSE 'wrong_field_picked' END
FROM checks WHERE NOT date_ok
UNION ALL
SELECT receipt_id, 'total', expected_total::VARCHAR, extracted_total::VARCHAR,
       CASE WHEN extracted_total IS NULL THEN 'unclear_image'
            ELSE 'wrong_field_picked' END
FROM checks WHERE NOT total_ok
ORDER BY receipt_id, field;

-- Failure causes summary: fix the biggest bucket first.
SELECT cause, COUNT(*) AS failures
FROM (
    SELECT CASE WHEN extracted_vendor IS NULL OR TRIM(extracted_vendor) = ''
                     THEN 'unclear_image'
                WHEN EDITDISTANCE(TRIM(REGEXP_REPLACE(norm_got, ' +', ' ')),
                                  TRIM(REGEXP_REPLACE(norm_expected, ' +', ' '))) <= 3
                     THEN 'spelling_difference'
                ELSE 'wrong_field_picked' END AS cause
    FROM checks WHERE NOT vendor_ok
    UNION ALL
    SELECT CASE WHEN extracted_date IS NULL THEN 'unclear_image'
                WHEN YEAR(extracted_date) = YEAR(expected_date) THEN 'date_format'
                ELSE 'wrong_field_picked' END
    FROM checks WHERE NOT date_ok
    UNION ALL
    SELECT CASE WHEN extracted_total IS NULL THEN 'unclear_image'
                ELSE 'wrong_field_picked' END
    FROM checks WHERE NOT total_ok
)
GROUP BY cause
ORDER BY failures DESC;

-- Cost and run time of the extract run (query tag set in 02_extract.sql).
-- AI credits are billed per page/field; warehouse credits separately.
SELECT
    query_id,
    start_time,
    total_elapsed_time / 1000.0 AS run_seconds,
    credits_used_cloud_services
FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
WHERE query_tag = 'invoice_extractor_extract'
ORDER BY start_time DESC
LIMIT 10;

-- AI credits only (warehouse credits are separate). Rows are hourly
-- windows, so sum CREDITS by query/function for the run total.
SELECT
    query_id,
    function_name,
    model_name,
    SUM(credits) AS ai_credits
FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AI_FUNCTIONS_USAGE_HISTORY
WHERE query_tag = 'invoice_extractor_extract'
GROUP BY query_id, function_name, model_name
ORDER BY ai_credits DESC;
