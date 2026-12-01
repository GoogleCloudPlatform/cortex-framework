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

-- Asserts that overdue aging buckets sum to total_overdue_payable_amount_target_currency
-- and open_not_yet_due + total_overdue sum to total_open_payable_amount_target_currency.
SELECT
  client_mandt,
  company_code_bukrs,
  vendor_lifnr,
  target_currency,
  total_open_payable_amount_target_currency,
  open_not_yet_due_amount_target_currency,
  total_overdue_payable_amount_target_currency
FROM
  ${self()}
WHERE
  ABS(
    COALESCE(total_overdue_payable_amount_target_currency, 0) - (
      COALESCE(aging_bucket_1_amount_target_currency, 0)
      + COALESCE(aging_bucket_2_amount_target_currency, 0)
      + COALESCE(aging_bucket_3_amount_target_currency, 0)
      + COALESCE(aging_bucket_4_amount_target_currency, 0)
    )
  ) > CAST(0.01 AS NUMERIC)
  OR ABS(
    COALESCE(total_open_payable_amount_target_currency, 0) - (
      COALESCE(open_not_yet_due_amount_target_currency, 0)
      + COALESCE(total_overdue_payable_amount_target_currency, 0)
    )
  ) > CAST(0.01 AS NUMERIC)
