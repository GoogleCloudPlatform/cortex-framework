/**
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

// Key-date customer aging snapshot of the SAP Accounts Receivable Insights data product:
// one row per company code, payer, sold-to party and target currency as of the
// reference date (KPIs 1, 2, 4, 6, 7 and 8), joined 1:1 with the billing, collections
// and DSO metrics of the current and previous fiscal period (KPIs 3 and 5).

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "company_code_bukrs",
    "customer_payer_kunnr",
    "sold_to_party_kunag",
    "target_currency"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  customer_snapshot AS (
    SELECT
      items.client_mandt,
      items.company_code_bukrs,
      ANY_VALUE(items.company_name_butxt) AS company_name_butxt,
      ANY_VALUE(items.company_country_land1) AS company_country_land1,
      items.customer_payer_kunnr,
      ANY_VALUE(items.customer_payer_name_name1) AS customer_payer_name_name1,
      ANY_VALUE(items.customer_payer_country_land1) AS customer_payer_country_land1,
      items.sold_to_party_kunag,
      ANY_VALUE(items.sold_to_party_name_name1) AS sold_to_party_name_name1,
      ANY_VALUE(items.sold_to_party_country_land1) AS sold_to_party_country_land1,
      items.target_currency,
      ANY_VALUE(items.reference_date) AS reference_date,
      ANY_VALUE(items.reference_fiscal_year_period) AS current_fiscal_year_period,
      ANY_VALUE(items.previous_fiscal_year_period) AS previous_fiscal_year_period,
      COUNTIF(
        items.is_open_as_of_reference_date
        AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        AND items.debit_credit_indicator_shkzg = 'S'
      ) AS open_invoice_count,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.open_receivables_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS total_receivables_amount,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.open_not_yet_due_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS open_not_yet_due_amount,
      COUNTIF(items.is_overdue_as_of_reference_date AND items.debit_credit_indicator_shkzg = 'S')
        AS overdue_invoice_count,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.overdue_receivables_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS overdue_receivables_amount,
      ANY_VALUE(items.doubtful_days_threshold) AS doubtful_days_threshold,
      COUNTIF(items.is_doubtful_receivable AND items.debit_credit_indicator_shkzg = 'S')
        AS doubtful_invoice_count,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.doubtful_receivables_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS doubtful_receivables_amount,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.reclassified_doubtful_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS reclassified_doubtful_amount,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.posting_date_budat <= items.reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') = 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.bad_debt_provision_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS bad_debt_provision_amount,
      MAX(
        IF(
          items.is_open_as_of_reference_date
            AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
            AND items.debit_credit_indicator_shkzg = 'S',
          items.days_in_arrear,
          NULL
        )
      ) AS max_days_in_arrear,
      ANY_VALUE(items.aging_bucket_1_label) AS aging_bucket_1_label,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.aging_bucket_1_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS aging_bucket_1_amount,
      ANY_VALUE(items.aging_bucket_2_label) AS aging_bucket_2_label,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.aging_bucket_2_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS aging_bucket_2_amount,
      ANY_VALUE(items.aging_bucket_3_label) AS aging_bucket_3_label,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.aging_bucket_3_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS aging_bucket_3_amount,
      ANY_VALUE(items.aging_bucket_4_label) AS aging_bucket_4_label,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_open_as_of_reference_date
          AND COALESCE(TRIM(items.special_gl_indicator_umskz), '') != 'E'
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.aging_bucket_4_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS aging_bucket_4_amount,
      COUNTIF(
        items.is_settled_sales_invoice AND items.settlement_date <= items.net_due_date
      ) AS cleared_on_or_before_due_date_invoice_count,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_settled_sales_invoice
          AND items.settlement_date <= items.net_due_date
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(
          SUM(items.cleared_on_or_before_due_date_amount_target_currency),
          CAST(0 AS NUMERIC)
        )
      ) AS cleared_on_or_before_due_date_amount,
      COUNTIF(
        items.is_settled_sales_invoice AND items.settlement_date > items.net_due_date
      ) AS cleared_after_due_date_invoice_count,
      IF(
        LOGICAL_OR(
          items.is_exchange_rate_missing
          AND items.is_settled_sales_invoice
          AND items.settlement_date > items.net_due_date
        ),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(items.cleared_after_due_date_amount_target_currency), CAST(0 AS NUMERIC))
      ) AS cleared_after_due_date_amount
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_receivable_insights")} AS items
    WHERE items.posting_date_budat <= items.reference_date
    GROUP BY
      items.client_mandt,
      items.company_code_bukrs,
      items.customer_payer_kunnr,
      items.sold_to_party_kunag,
      items.target_currency
  ),
  billing_periods AS (
    SELECT *
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "billing_and_collections_by_fiscal_period")}
  ),
  dso_periods AS (
    SELECT *
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "days_sales_outstanding_by_fiscal_period")}
  )
SELECT
  snapshot.client_mandt AS client_mandt,
  snapshot.company_code_bukrs AS company_code_bukrs,
  snapshot.company_name_butxt AS company_name_butxt,
  snapshot.company_country_land1 AS company_country_land1,
  snapshot.customer_payer_kunnr AS customer_payer_kunnr,
  snapshot.customer_payer_name_name1 AS customer_payer_name_name1,
  snapshot.customer_payer_country_land1 AS customer_payer_country_land1,
  snapshot.sold_to_party_kunag AS sold_to_party_kunag,
  snapshot.sold_to_party_name_name1 AS sold_to_party_name_name1,
  snapshot.sold_to_party_country_land1 AS sold_to_party_country_land1,
  snapshot.target_currency AS target_currency,
  snapshot.reference_date AS reference_date,
  snapshot.current_fiscal_year_period AS current_fiscal_year_period,
  snapshot.previous_fiscal_year_period AS previous_fiscal_year_period,
  snapshot.open_invoice_count AS open_invoice_count,
  snapshot.total_receivables_amount AS total_receivables_amount,
  snapshot.open_not_yet_due_amount AS open_not_yet_due_amount,
  snapshot.overdue_invoice_count AS overdue_invoice_count,
  snapshot.overdue_receivables_amount AS overdue_receivables_amount,
  snapshot.doubtful_days_threshold AS doubtful_days_threshold,
  snapshot.doubtful_invoice_count AS doubtful_invoice_count,
  snapshot.doubtful_receivables_amount AS doubtful_receivables_amount,
  snapshot.reclassified_doubtful_amount AS reclassified_doubtful_amount,
  snapshot.bad_debt_provision_amount AS bad_debt_provision_amount,
  snapshot.max_days_in_arrear AS max_days_in_arrear,
  snapshot.aging_bucket_1_label AS aging_bucket_1_label,
  snapshot.aging_bucket_1_amount AS aging_bucket_1_amount,
  snapshot.aging_bucket_2_label AS aging_bucket_2_label,
  snapshot.aging_bucket_2_amount AS aging_bucket_2_amount,
  snapshot.aging_bucket_3_label AS aging_bucket_3_label,
  snapshot.aging_bucket_3_amount AS aging_bucket_3_amount,
  snapshot.aging_bucket_4_label AS aging_bucket_4_label,
  snapshot.aging_bucket_4_amount AS aging_bucket_4_amount,
  snapshot.cleared_on_or_before_due_date_invoice_count AS cleared_on_or_before_due_date_invoice_count,
  snapshot.cleared_on_or_before_due_date_amount AS cleared_on_or_before_due_date_amount,
  snapshot.cleared_after_due_date_invoice_count AS cleared_after_due_date_invoice_count,
  snapshot.cleared_after_due_date_amount AS cleared_after_due_date_amount,
  COALESCE(
    current_billing.sales_billing_amount_target_currency,
    IF(current_billing.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS current_period_sales_billing_amount,
  COALESCE(
    current_billing.cash_collection_amount_target_currency,
    IF(current_billing.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS current_period_cash_collection_amount,
  COALESCE(current_dso.cleared_invoice_count, 0) AS current_period_cleared_invoice_count,
  COALESCE(current_dso.total_collection_days, 0) AS current_period_total_collection_days,
  COALESCE(
    current_dso.cleared_invoice_amount_target_currency,
    IF(current_dso.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS current_period_cleared_invoice_amount,
  COALESCE(
    current_dso.amount_weighted_collection_days_target_currency,
    IF(current_dso.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS current_period_amount_weighted_collection_days,
  current_dso.avg_collection_dso_days AS current_period_avg_collection_dso_days,
  current_dso.weighted_avg_collection_dso_days AS current_period_weighted_collection_dso_days,
  current_dso.balance_to_sales_dso_days AS current_period_balance_to_sales_dso_days,
  COALESCE(
    previous_billing.sales_billing_amount_target_currency,
    IF(previous_billing.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS previous_period_sales_billing_amount,
  COALESCE(
    previous_billing.cash_collection_amount_target_currency,
    IF(previous_billing.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS previous_period_cash_collection_amount,
  COALESCE(previous_dso.cleared_invoice_count, 0) AS previous_period_cleared_invoice_count,
  COALESCE(previous_dso.total_collection_days, 0) AS previous_period_total_collection_days,
  COALESCE(
    previous_dso.cleared_invoice_amount_target_currency,
    IF(previous_dso.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS previous_period_cleared_invoice_amount,
  COALESCE(
    previous_dso.amount_weighted_collection_days_target_currency,
    IF(previous_dso.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
  ) AS previous_period_amount_weighted_collection_days,
  previous_dso.avg_collection_dso_days AS previous_period_avg_collection_dso_days,
  previous_dso.weighted_avg_collection_dso_days AS previous_period_weighted_collection_dso_days,
  previous_dso.balance_to_sales_dso_days AS previous_period_balance_to_sales_dso_days,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM customer_snapshot AS snapshot
LEFT JOIN billing_periods AS current_billing
  ON snapshot.client_mandt = current_billing.client_mandt
    AND snapshot.company_code_bukrs = current_billing.company_code_bukrs
    AND snapshot.customer_payer_kunnr = current_billing.customer_payer_kunnr
    AND snapshot.sold_to_party_kunag = current_billing.sold_to_party_kunag
    AND snapshot.target_currency = current_billing.target_currency
    AND snapshot.current_fiscal_year_period = current_billing.fiscal_year_period
LEFT JOIN billing_periods AS previous_billing
  ON snapshot.client_mandt = previous_billing.client_mandt
    AND snapshot.company_code_bukrs = previous_billing.company_code_bukrs
    AND snapshot.customer_payer_kunnr = previous_billing.customer_payer_kunnr
    AND snapshot.sold_to_party_kunag = previous_billing.sold_to_party_kunag
    AND snapshot.target_currency = previous_billing.target_currency
    AND snapshot.previous_fiscal_year_period = previous_billing.fiscal_year_period
LEFT JOIN dso_periods AS current_dso
  ON snapshot.client_mandt = current_dso.client_mandt
    AND snapshot.company_code_bukrs = current_dso.company_code_bukrs
    AND snapshot.customer_payer_kunnr = current_dso.customer_payer_kunnr
    AND snapshot.sold_to_party_kunag = current_dso.sold_to_party_kunag
    AND snapshot.target_currency = current_dso.target_currency
    AND snapshot.current_fiscal_year_period = current_dso.fiscal_year_period
LEFT JOIN dso_periods AS previous_dso
  ON snapshot.client_mandt = previous_dso.client_mandt
    AND snapshot.company_code_bukrs = previous_dso.company_code_bukrs
    AND snapshot.customer_payer_kunnr = previous_dso.customer_payer_kunnr
    AND snapshot.sold_to_party_kunag = previous_dso.sold_to_party_kunag
    AND snapshot.target_currency = previous_dso.target_currency
    AND snapshot.previous_fiscal_year_period = previous_dso.fiscal_year_period
`
);
