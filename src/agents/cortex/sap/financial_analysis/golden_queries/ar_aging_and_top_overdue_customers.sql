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

-- Summarizes the portfolio-wide Accounts Receivable aging profile across 1-30, 31-60, 61-90,
-- and >90 day buckets in @target_currency alongside the top 5 customers by overdue exposure.
WITH portfolio_aging AS (
  SELECT
    target_currency,
    ANY_VALUE(aging_bucket_1_label) AS bucket_1_label,
    ANY_VALUE(aging_bucket_2_label) AS bucket_2_label,
    ANY_VALUE(aging_bucket_3_label) AS bucket_3_label,
    ANY_VALUE(aging_bucket_4_label) AS bucket_4_label,
    ROUND(SUM(COALESCE(total_receivables_amount, 0)), 2) AS portfolio_total_receivables,
    ROUND(SUM(COALESCE(open_not_yet_due_amount, 0)), 2) AS portfolio_current_not_yet_due,
    ROUND(SUM(COALESCE(overdue_receivables_amount, 0)), 2) AS portfolio_total_overdue,
    ROUND(SUM(COALESCE(aging_bucket_1_amount, 0)), 2) AS portfolio_bucket_1_amount,
    ROUND(SUM(COALESCE(aging_bucket_2_amount, 0)), 2) AS portfolio_bucket_2_amount,
    ROUND(SUM(COALESCE(aging_bucket_3_amount, 0)), 2) AS portfolio_bucket_3_amount,
    ROUND(SUM(COALESCE(aging_bucket_4_amount, 0)), 2) AS portfolio_bucket_4_amount,
    ROUND(SUM(COALESCE(doubtful_receivables_amount, 0)), 2) AS portfolio_doubtful_receivables
  FROM `{accounts_receivable_insights.project_id}.{accounts_receivable_insights.dataset_id}.accounts_receivable_aging_by_customer`
  WHERE target_currency = @target_currency
  GROUP BY 1
),
customer_overdue AS (
  SELECT
    customer_payer_kunnr,
    ANY_VALUE(customer_payer_name_name1) AS customer_name,
    ANY_VALUE(customer_payer_country_land1) AS customer_country,
    target_currency,
    SUM(COALESCE(overdue_invoice_count, 0)) AS overdue_invoice_count,
    MAX(COALESCE(max_days_in_arrear, 0)) AS max_days_in_arrear,
    ROUND(SUM(COALESCE(total_receivables_amount, 0)), 2) AS customer_total_receivables,
    ROUND(SUM(COALESCE(open_not_yet_due_amount, 0)), 2) AS customer_not_yet_due,
    ROUND(SUM(COALESCE(overdue_receivables_amount, 0)), 2) AS customer_overdue_receivables,
    ROUND(SUM(COALESCE(aging_bucket_1_amount, 0)), 2) AS customer_bucket_1_amount,
    ROUND(SUM(COALESCE(aging_bucket_2_amount, 0)), 2) AS customer_bucket_2_amount,
    ROUND(SUM(COALESCE(aging_bucket_3_amount, 0)), 2) AS customer_bucket_3_amount,
    ROUND(SUM(COALESCE(aging_bucket_4_amount, 0)), 2) AS customer_bucket_4_amount,
    ROUND(SUM(COALESCE(doubtful_receivables_amount, 0)), 2) AS customer_doubtful_receivables
  FROM `{accounts_receivable_insights.project_id}.{accounts_receivable_insights.dataset_id}.accounts_receivable_aging_by_customer`
  WHERE target_currency = @target_currency
  GROUP BY 1, 4
)
SELECT
  c.customer_payer_kunnr,
  c.customer_name,
  c.customer_country,
  c.target_currency,
  c.overdue_invoice_count,
  c.max_days_in_arrear,
  c.customer_overdue_receivables,
  c.customer_total_receivables,
  c.customer_not_yet_due,
  p.bucket_1_label,
  c.customer_bucket_1_amount,
  p.bucket_2_label,
  c.customer_bucket_2_amount,
  p.bucket_3_label,
  c.customer_bucket_3_amount,
  p.bucket_4_label,
  c.customer_bucket_4_amount,
  c.customer_doubtful_receivables,
  p.portfolio_total_receivables,
  p.portfolio_current_not_yet_due,
  p.portfolio_total_overdue,
  p.portfolio_bucket_1_amount,
  p.portfolio_bucket_2_amount,
  p.portfolio_bucket_3_amount,
  p.portfolio_bucket_4_amount,
  p.portfolio_doubtful_receivables
FROM customer_overdue AS c
INNER JOIN portfolio_aging AS p
  ON c.target_currency = p.target_currency
ORDER BY c.customer_overdue_receivables DESC, c.customer_total_receivables DESC
LIMIT 5
