-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 4A: Master Data ISO Standard Domain Compliance (Currency, Country, UoM)
-- Target Models: materials, customers, vendors, sales_document_items, purchasing_document_items
-- SAP Reference: T-Code OY01 (Countries T005.INTCA), OY03 (Currencies TCURC.ISOCD), CUNI (UoM T006.ISOCODE)
--
-- Validates that domain values in the target model exist in SAP Foundation reference tables
-- (TCURC, T005, or T006) AND map to a populated ISO standard code (ISO 4217, ISO 3166-1, or ISO UoM).
--
-- Required Parameters:
--   reference_table: SAP Foundation reference table (e.g. tcurc, t005, or t006)
--   client_col: Target table client column (e.g. client_mandt)
--   entity_key_col: Target table primary key column (e.g. material_number_matnr or customer_number_kunnr)
--   domain_col: Target table domain column to validate (e.g. base_unit_of_measure_meins, country_key_land1, or currency_key_waers)
--   ref_client_col: Reference table client column (e.g. mandt)
--   ref_key_col: Reference table internal SAP code column (e.g. msehi, land1, or waers)
--   ref_iso_col: Reference table ISO standard code column (e.g. isocode, intca, or isocd)

SELECT
  t.`${client_col}` AS client_id,
  t.`${entity_key_col}` AS entity_key,
  t.`${domain_col}` AS sap_domain_code,
  r.`${ref_iso_col}` AS mapped_iso_code
FROM ${self()} AS t
LEFT JOIN ${ref("${reference_table}")} AS r
  ON t.`${client_col}` = r.`${ref_client_col}`
  AND t.`${domain_col}` = r.`${ref_key_col}`
WHERE
  t.`${domain_col}` IS NOT NULL
  AND TRIM(CAST(t.`${domain_col}` AS STRING)) != ''
  AND (
    r.`${ref_key_col}` IS NULL
    OR r.`${ref_iso_col}` IS NULL
    OR TRIM(CAST(r.`${ref_iso_col}` AS STRING)) = ''
  )
