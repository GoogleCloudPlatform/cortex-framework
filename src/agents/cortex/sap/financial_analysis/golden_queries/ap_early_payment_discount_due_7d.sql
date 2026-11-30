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

-- Lists open, unblocked credit-side vendor invoices in @target_currency whose Term-1 cash discount
-- deadline (cash_discount_date_1) falls within the next 7 days, along with potential discount at risk.
WITH discount_candidates AS (
  SELECT
    company_code_bukrs,
    company_text_butxt,
    vendor_lifnr,
    vendor_name_1,
    accounting_document_belnr AS invoice_accounting_document,
    reference_document_xblnr AS vendor_invoice_reference,
    purchasing_document_ebeln,
    document_date_bldat,
    cash_discount_date_1 AS discount_cutoff_date,
    DATE_DIFF(cash_discount_date_1, COALESCE(reference_date, CURRENT_DATE()), DAY) AS days_until_discount_cutoff,
    net_due_date,
    ROUND(cash_discount_percentage_1_zbd1p, 2) AS cash_discount_pct,
    target_currency,
    ROUND(open_payable_amount_target_currency, 2) AS open_invoice_amount,
    ROUND(
      COALESCE(
        NULLIF(cash_discount_eligible_amount_target_currency, 0),
        open_payable_amount_target_currency
      ) * cash_discount_percentage_1_zbd1p / 100.0,
      2
    ) AS cash_discount_at_risk
  FROM `{accounts_payable_insights.project_id}.{accounts_payable_insights.dataset_id}.accounts_payable_insights`
  WHERE target_currency = @target_currency
    AND COALESCE(is_open_as_of_reference_date, FALSE)
    AND clearing_date_augdt IS NULL
    AND debit_credit_indicator_shkzg = 'H'
    AND sales_related_xumsw = 'X'
    AND NOT COALESCE(is_blocked_invoice, FALSE)
    AND COALESCE(cash_discount_percentage_1_zbd1p, 0) > 0
    AND COALESCE(open_payable_amount_target_currency, 0) > 0
    AND cash_discount_date_1 BETWEEN COALESCE(reference_date, CURRENT_DATE())
      AND DATE_ADD(COALESCE(reference_date, CURRENT_DATE()), INTERVAL 7 DAY)
)
SELECT
  company_code_bukrs,
  company_text_butxt,
  vendor_lifnr,
  vendor_name_1,
  invoice_accounting_document,
  vendor_invoice_reference,
  purchasing_document_ebeln,
  document_date_bldat,
  discount_cutoff_date,
  days_until_discount_cutoff,
  net_due_date,
  cash_discount_pct,
  target_currency,
  open_invoice_amount,
  cash_discount_at_risk,
  ROUND(SUM(cash_discount_at_risk) OVER (), 2) AS total_portfolio_discount_at_risk_7d
FROM discount_candidates
WHERE cash_discount_at_risk > 0
ORDER BY cash_discount_at_risk DESC, discount_cutoff_date ASC
