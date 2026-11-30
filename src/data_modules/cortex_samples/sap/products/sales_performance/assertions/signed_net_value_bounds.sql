-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- Asserts that signed_net_value_in_document_currency is populated whenever
-- net_value_in_document_currency_netwr is non-null (catching un-backfilled post-EXTEND rows),
-- never exceeds ABS(net_value_in_document_currency_netwr), and equals 0 for statistical items.
SELECT
  client_mandt,
  sales_document_number_vbeln,
  sales_document_item_number_posnr,
  document_category_vbtyp,
  statistical_values_kowrr,
  net_value_in_document_currency_netwr,
  signed_net_value_in_document_currency
FROM
  ${self()}
WHERE
  (
    net_value_in_document_currency_netwr IS NOT NULL
    AND (
      signed_net_value_in_document_currency IS NULL
      OR ABS(signed_net_value_in_document_currency) > ABS(net_value_in_document_currency_netwr)
    )
  )
  OR (
    COALESCE(TRIM(statistical_values_kowrr), '') != ''
    AND (
      signed_net_value_in_document_currency IS NULL
      OR signed_net_value_in_document_currency != CAST(0 AS NUMERIC)
    )
  )
