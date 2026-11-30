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

-- Asserts that cash_discount_utilization_percentage is within [0, 100] and
-- total_cash_discount_lost_amount_target_currency is non-negative.
SELECT
  client_mandt,
  company_code_bukrs,
  vendor_lifnr,
  target_currency,
  fiscal_year_period,
  total_cash_discount_available_amount_target_currency,
  total_cash_discount_taken_amount_target_currency,
  total_cash_discount_lost_amount_target_currency,
  cash_discount_utilization_percentage
FROM
  ${self()}
WHERE
  total_cash_discount_lost_amount_target_currency < CAST(-0.01 AS NUMERIC)
  OR cash_discount_utilization_percentage < CAST(0 AS NUMERIC)
  OR cash_discount_utilization_percentage > CAST(100 AS NUMERIC)
