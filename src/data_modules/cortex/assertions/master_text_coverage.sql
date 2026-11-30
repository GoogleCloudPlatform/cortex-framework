-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 4B: Master Data Text Coverage Ratio (>99% Threshold)
-- Target Models: materials (or foundation mara / master tables with language-keyed text tables)
-- SAP Reference: T-Code MM60 (Materials List / MAKT)
--
-- Enforces that the percentage of active master records with a non-null, non-empty
-- description in the primary reporting language (e.g. 'E') in the upstream text
-- table (e.g. MAKT) meets or exceeds min_coverage_ratio (e.g. 0.99 for 99% coverage).
-- Entity keys are normalized with LTRIM(..., '0') so zero-padded and unpadded material
-- numbers join cleanly.
--
-- Required Parameters:
--   text_table: Language-keyed text table (e.g. makt)
--   client_col: Master table client column (e.g. client_mandt or mandt)
--   entity_key_col: Master entity primary key column (e.g. material_number_matnr or matnr)
--   deletion_flag_col: Master table deletion indicator column (e.g. flag_material_for_deletion_at_client_level_lvorm or lvorm)
--   text_client_col: Text table client column (e.g. mandt)
--   text_key_col: Text table entity key column (e.g. matnr)
--   language_col: Text table language code column (e.g. spras)
--   description_col: Text table description column (e.g. maktx)
--   reporting_language: Target SAP language key (e.g. E)
--   min_coverage_ratio: Minimum required coverage ratio in [0.0, 1.0] (e.g. 0.99)

WITH active_entities AS (
  SELECT
    t.`${client_col}` AS client_id,
    COALESCE(NULLIF(LTRIM(CAST(t.`${entity_key_col}` AS STRING), '0'), ''), '0') AS entity_key,
    MAX(
      CASE
        WHEN txt.`${description_col}` IS NOT NULL
          AND TRIM(CAST(txt.`${description_col}` AS STRING)) != ''
        THEN 1
        ELSE 0
      END
    ) AS has_reporting_text
  FROM ${self()} AS t
  LEFT JOIN ${ref("${text_table}")} AS txt
    ON t.`${client_col}` = txt.`${text_client_col}`
    AND COALESCE(NULLIF(LTRIM(CAST(t.`${entity_key_col}` AS STRING), '0'), ''), '0')
      = COALESCE(NULLIF(LTRIM(CAST(txt.`${text_key_col}` AS STRING), '0'), ''), '0')
    AND txt.`${language_col}` = '${reporting_language}'
  WHERE TRIM(COALESCE(CAST(t.`${deletion_flag_col}` AS STRING), '')) = ''
  GROUP BY
    client_id,
    entity_key
),
coverage_summary AS (
  SELECT
    client_id,
    COUNT(*) AS total_active_records,
    SUM(has_reporting_text) AS populated_text_records,
    COUNT(*) - SUM(has_reporting_text) AS missing_text_records,
    SAFE_DIVIDE(SUM(has_reporting_text), COUNT(*)) AS actual_coverage_ratio
  FROM active_entities
  GROUP BY client_id
)
SELECT
  client_id,
  total_active_records,
  populated_text_records,
  missing_text_records,
  ROUND(actual_coverage_ratio, 6) AS actual_coverage_ratio,
  CAST(${min_coverage_ratio} AS FLOAT64) AS required_coverage_ratio
FROM coverage_summary
WHERE
  total_active_records > 0
  AND actual_coverage_ratio < CAST(${min_coverage_ratio} AS FLOAT64)
