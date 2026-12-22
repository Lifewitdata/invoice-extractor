-- =====================================================================
-- 01_setup.sql -- storage and loading
-- Run the CREATE lines in a Snowsight worksheet, then upload files from
-- SnowSQL started in the project folder (PUT cannot run in Snowsight):
--
--   PUT file://data/real/*.jpg @INVOICE_DB.PUBLIC.invoice_stage AUTO_COMPRESS=FALSE;
--   PUT file://data/expected_real.csv @INVOICE_DB.PUBLIC.expected_stage;
--
-- Then run the ALTER STAGE / COPY INTO lines at the bottom.
-- NOTE: AI_PARSE_DOCUMENT / AI_EXTRACT are blocked on trial accounts
-- ("not available for trial accounts"). Setup and loading still work;
-- extraction needs an AI-enabled account. Python path: extract_invoices.py
-- =====================================================================

CREATE WAREHOUSE IF NOT EXISTS INVOICE_WH
    WAREHOUSE_SIZE = 'XSMALL' AUTO_SUSPEND = 60 AUTO_RESUME = TRUE;
USE WAREHOUSE INVOICE_WH;

CREATE DATABASE IF NOT EXISTS INVOICE_DB;
USE DATABASE INVOICE_DB;
USE SCHEMA PUBLIC;

-- Stage for receipt images. DIRECTORY lets SQL list files like rows;
-- SNOWFLAKE_SSE encryption is required for AI document functions.
CREATE STAGE IF NOT EXISTS invoice_stage
    DIRECTORY = (ENABLE = TRUE)
    ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE');

CREATE STAGE IF NOT EXISTS expected_stage
    DIRECTORY = (ENABLE = TRUE)
    ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE');

CREATE FILE FORMAT IF NOT EXISTS csv_format
    TYPE = CSV FIELD_OPTIONALLY_ENCLOSED_BY = '"' SKIP_HEADER = 1;

-- Ground truth: the answer key. Never shown to the AI.
CREATE TABLE IF NOT EXISTS expected_invoices (
    receipt_id VARCHAR,
    vendor     VARCHAR,
    invoice_date DATE,
    total      NUMBER(12, 2)
);

-- Extraction output (filled by 02_extract.sql).
CREATE TABLE IF NOT EXISTS extracted (
    receipt_id   VARCHAR,
    vendor       VARCHAR,
    invoice_date VARCHAR,   -- raw string from AI, typed in the invoices view
    total        VARCHAR,
    raw_text     VARCHAR,   -- AI_PARSE_DOCUMENT output, for debugging
    extracted_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);

-- ---------------------------------------------------------------------
-- After the PUT commands above, run these load lines:
-- ---------------------------------------------------------------------
ALTER STAGE invoice_stage REFRESH;
ALTER STAGE expected_stage REFRESH;

COPY INTO expected_invoices
FROM @expected_stage/expected_real.csv
FILE_FORMAT = (FORMAT_NAME = csv_format)
ON_ERROR = 'ABORT_STATEMENT';

-- Load checks: expect 30 expected rows and 30 staged images.
SELECT COUNT(*) AS expected_rows FROM expected_invoices;
SELECT RELATIVE_PATH, SIZE FROM DIRECTORY(@invoice_stage) ORDER BY RELATIVE_PATH;
