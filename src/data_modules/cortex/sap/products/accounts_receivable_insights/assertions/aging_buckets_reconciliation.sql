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

-- Asserts that the four overdue aging buckets sum to overdue_receivables_amount and that
-- open_not_yet_due_amount + overdue_receivables_amount sum to total_receivables_amount.
SELECT
  client_mandt,
  company_code_bukrs,
  customer_payer_kunnr,
  sold_to_party_kunag,
  target_currency,
  total_receivables_amount,
  open_not_yet_due_amount,
  overdue_receivables_amount
FROM
  ${self()}
WHERE
  ABS(
    COALESCE(overdue_receivables_amount, 0) - (
      COALESCE(aging_bucket_1_amount, 0)
      + COALESCE(aging_bucket_2_amount, 0)
      + COALESCE(aging_bucket_3_amount, 0)
      + COALESCE(aging_bucket_4_amount, 0)
    )
  ) > CAST(0.01 AS NUMERIC)
  OR ABS(
    COALESCE(total_receivables_amount, 0) - (
      COALESCE(open_not_yet_due_amount, 0)
      + COALESCE(overdue_receivables_amount, 0)
    )
  ) > CAST(0.01 AS NUMERIC)
