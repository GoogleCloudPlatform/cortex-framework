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
-- is_delivery_overdue must never be NULL, and an overdue item cannot be rejected,
-- a return item, missing or future requested delivery date, zero, null, or negative
-- order quantity, or outside open SAP delivery statuses ('A', 'B').
SELECT
  sales_order,
  sales_order_item,
  requested_delivery_date,
  sales_document_rjcn_reason,
  is_rejected,
  is_returns_item,
  total_delivery_status,
  order_quantity,
  is_delivery_overdue
FROM
  ${self()}
WHERE
  is_delivery_overdue IS NULL
  OR (
    is_delivery_overdue IS TRUE
    AND (
      is_rejected IS TRUE
      OR COALESCE(TRIM(sales_document_rjcn_reason), '') != ''
      OR COALESCE(is_returns_item, FALSE) IS TRUE
      OR requested_delivery_date IS NULL
      OR requested_delivery_date >= CURRENT_DATE()
      OR order_quantity IS NULL
      OR order_quantity <= CAST(0 AS NUMERIC)
      OR UPPER(COALESCE(TRIM(total_delivery_status), '')) NOT IN ('A', 'B')
    )
  )
