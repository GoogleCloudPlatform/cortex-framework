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

-- Asserts filter-invariant overdue delivery guarantees:
-- an overdue item cannot be rejected, a return item, missing/future requested delivery date,
-- missing/fully-delivered order quantity, or blank/not-relevant item delivery status.
SELECT
  client_mandt,
  sales_document_number_vbeln,
  sales_document_item_number_posnr,
  requested_delivery_date_vdatu,
  rejection_reason_abgru,
  is_rejected,
  returns_item_shkzg,
  overall_item_delivery_status_lfgsa,
  cumulative_order_quantity_kwmeng,
  delivered_quantity_lfimg,
  is_delivery_overdue
FROM
  ${self()}
WHERE
  is_delivery_overdue IS TRUE
  AND (
    is_rejected IS TRUE
    OR COALESCE(TRIM(rejection_reason_abgru), '') != ''
    OR COALESCE(TRIM(returns_item_shkzg), '') != ''
    OR requested_delivery_date_vdatu IS NULL
    OR requested_delivery_date_vdatu >= CURRENT_DATE()
    OR cumulative_order_quantity_kwmeng IS NULL
    OR COALESCE(delivered_quantity_lfimg, CAST(0 AS NUMERIC)) >= cumulative_order_quantity_kwmeng
    OR COALESCE(TRIM(overall_item_delivery_status_lfgsa), '') = ''
  )
