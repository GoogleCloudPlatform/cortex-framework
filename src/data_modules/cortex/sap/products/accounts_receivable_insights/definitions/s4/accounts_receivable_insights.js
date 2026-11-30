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

// Line-item details table of the SAP Accounts Receivable Insights data product (S/4HANA).
// One row per customer FI line item of the leading ledger and target currency, enriched
// with BSEG line-item attributes, BKPF/ACDOCA reversal status, VBRK sold-to party,
// KNA1/ADRC customer master data, T001 company codes, T009/T009B fiscal periods, and
// TCURR/TCURF currency conversion.

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "table";
const alpha = require("includes/alpha.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const PRODUCT_NAME = "accounts_receivable_insights";
const DEFAULT_AGING_BUCKETS = [30, 60, 90];
const DEFAULT_DOUBTFUL_DAYS_THRESHOLD = 90;
const DEFAULT_COLLECTION_DOCUMENT_TYPES = ["DZ", "ZP"];
const DEFAULT_LEADING_LEDGER = "0L";
const DEFAULT_TARGET_CURRENCIES = ["USD"];
const DEFAULT_EXCHANGE_RATE_TYPE = "M";

function isUnsetFilterValue(value) {
  return value === undefined || value === null || typeof value === "function";
}

function resolveReferenceDate(value, productName) {
  if (isUnsetFilterValue(value)) {
    return "CURRENT_DATE()";
  }
  if (typeof value === "object" && typeof value.toISOString === "function" && !isNaN(value.getTime())) {
    return `DATE '${value.toISOString().slice(0, 10)}'`;
  }
  const text = String(value).trim();
  if (text === "" || /^CURRENT_DATE(\(\))?$/i.test(text)) {
    return "CURRENT_DATE()";
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    return `DATE '${text}'`;
  }
  throw new Error(
    `${productName}: filters.reference_date must be CURRENT_DATE() or a ` +
      `YYYY-MM-DD date, got '${text}'.`
  );
}

function resolveAgingBuckets(value, defaults, productName) {
  if (isUnsetFilterValue(value)) {
    return defaults.slice();
  }
  const buckets = Array.isArray(value) ? value.map((v) => Number(v)) : [];
  const valid =
    buckets.length === 3 &&
    buckets.every((v) => Number.isInteger(v) && v > 0) &&
    buckets[0] < buckets[1] &&
    buckets[1] < buckets[2];
  if (!valid) {
    throw new Error(
      `${productName}: filters.aging_buckets must list exactly three ` +
        `ascending positive day thresholds (default ${JSON.stringify(defaults)}), ` +
        `got ${JSON.stringify(value)}.`
    );
  }
  return buckets;
}

function agingBucketLabels(buckets) {
  return [
    `1-${buckets[0]} Days`,
    `${buckets[0] + 1}-${buckets[1]} Days`,
    `${buckets[1] + 1}-${buckets[2]} Days`,
    `${buckets[2] + 1}+ Days`,
  ];
}

function resolveCodeList(value, defaults, name, productName) {
  if (isUnsetFilterValue(value)) {
    return defaults.slice();
  }
  const codes = (Array.isArray(value) ? value : [value]).map((v) => String(v).trim());
  if (codes.length === 0 || codes.some((c) => !/^[A-Za-z0-9]{1,5}$/.test(c))) {
    throw new Error(
      `${productName}: filters.${name} must be a non-empty list of SAP codes, ` +
        `got ${JSON.stringify(value)}.`
    );
  }
  return codes;
}

function resolveCode(value, defaultValue, name, productName) {
  if (isUnsetFilterValue(value) || String(value).trim() === "") {
    return defaultValue;
  }
  const code = String(value).trim();
  if (!/^[A-Za-z0-9]{1,4}$/.test(code)) {
    throw new Error(`${productName}: filters.${name} is not a valid SAP code: '${code}'.`);
  }
  return code;
}

function resolveSettings(filters) {
  const f = filters || {};
  const agingBuckets = resolveAgingBuckets(f.aging_buckets, DEFAULT_AGING_BUCKETS, PRODUCT_NAME);
  const rawDoubtful = isUnsetFilterValue(f.doubtful_days_threshold)
    ? undefined
    : f.doubtful_days_threshold;
  const doubtfulDaysThreshold = sql_helper.resolveFiniteNumber(
    rawDoubtful,
    DEFAULT_DOUBTFUL_DAYS_THRESHOLD
  );
  if (!Number.isInteger(doubtfulDaysThreshold) || doubtfulDaysThreshold < 0) {
    throw new Error(
      `${PRODUCT_NAME}: filters.doubtful_days_threshold must be a non-negative ` +
        `integer, got ${JSON.stringify(rawDoubtful)}.`
    );
  }
  return {
    referenceDate: resolveReferenceDate(f.reference_date, PRODUCT_NAME),
    leadingLedger: resolveCode(
      f.leading_ledger,
      DEFAULT_LEADING_LEDGER,
      "leading_ledger",
      PRODUCT_NAME
    ),
    agingBuckets,
    agingBucketLabels: agingBucketLabels(agingBuckets),
    doubtfulDaysThreshold,
    collectionDocumentTypes: resolveCodeList(
      f.collection_document_types,
      DEFAULT_COLLECTION_DOCUMENT_TYPES,
      "collection_document_types",
      PRODUCT_NAME
    ),
    targetCurrencies: resolveCodeList(
      f.target_currencies,
      DEFAULT_TARGET_CURRENCIES,
      "target_currencies",
      PRODUCT_NAME
    ),
    exchangeRateType: resolveCode(
      f.exchange_rate_type,
      DEFAULT_EXCHANGE_RATE_TYPE,
      "exchange_rate_type",
      PRODUCT_NAME
    ),
  };
}

function fiscalPeriodOf(dayAlias, dateExpr, postedPeriodExpr, postedAlias) {
  if (postedPeriodExpr) {
    return {
      period: `IF(${dateExpr} IS NULL, NULL,
        COALESCE(
          ${postedPeriodExpr},
          ${dayAlias}.fiscal_year_period,
          FORMAT_DATE('%Y0%m', ${dateExpr})))`,
      start: `IF(${dateExpr} IS NULL, NULL,
        COALESCE(
          ${postedAlias}.period_start_date,
          ${dayAlias}.period_start_date,
          DATE_TRUNC(${dateExpr}, MONTH)))`,
      end: `IF(${dateExpr} IS NULL, NULL,
        COALESCE(
          ${postedAlias}.period_end_date,
          ${dayAlias}.period_end_date,
          LAST_DAY(${dateExpr}, MONTH)))`,
    };
  }
  return {
    period: `IF(${dateExpr} IS NULL, NULL,
        COALESCE(${dayAlias}.fiscal_year_period, FORMAT_DATE('%Y0%m', ${dateExpr})))`,
    start: `IF(${dateExpr} IS NULL, NULL,
        COALESCE(${dayAlias}.period_start_date, DATE_TRUNC(${dateExpr}, MONTH)))`,
    end: `IF(${dateExpr} IS NULL, NULL,
        COALESCE(${dayAlias}.period_end_date, LAST_DAY(${dateExpr}, MONTH)))`,
  };
}

function dueAtOnceSql(alias) {
  return `${alias}.resolved_debit_credit_indicator_shkzg = 'H'
            AND ${alias}.resolved_invoice_reference_rebzg IS NULL`;
}

function netDueDaysSql(alias) {
  return `CAST(
        CASE
          WHEN ${dueAtOnceSql(alias)} THEN 0
          WHEN COALESCE(${alias}.resolved_net_payment_terms_period_zbd3t, 0) != 0
            THEN ${alias}.resolved_net_payment_terms_period_zbd3t
          WHEN COALESCE(${alias}.resolved_cash_discount_days_2_zbd2t, 0) != 0
            THEN ${alias}.resolved_cash_discount_days_2_zbd2t
          ELSE COALESCE(${alias}.resolved_cash_discount_days_1_zbd1t, 0)
        END AS INT64
      )`;
}

function dueDateSql(alias) {
  const ownNetDueDate = `COALESCE(
        ${alias}.net_due_date_netdt,
        SAFE.DATE_ADD(${alias}.due_date_baseline, INTERVAL ${alias}.net_due_days DAY)
      )`;
  return {
    ownNetDueDate,
    cashDiscountDate1: `CASE
        WHEN ${dueAtOnceSql(alias)}
          THEN ${ownNetDueDate}
        WHEN COALESCE(${alias}.resolved_cash_discount_days_1_zbd1t, 0) != 0
          OR COALESCE(${alias}.resolved_cash_discount_days_2_zbd2t, 0) != 0
          THEN SAFE.DATE_ADD(
            ${alias}.due_date_baseline,
            INTERVAL CAST(COALESCE(${alias}.resolved_cash_discount_days_1_zbd1t, 0) AS INT64) DAY)
        ELSE ${ownNetDueDate}
      END`,
    cashDiscountDate2: `CASE
        WHEN ${dueAtOnceSql(alias)}
          THEN ${ownNetDueDate}
        WHEN COALESCE(${alias}.resolved_cash_discount_days_2_zbd2t, 0) != 0
          THEN SAFE.DATE_ADD(
            ${alias}.due_date_baseline,
            INTERVAL CAST(${alias}.resolved_cash_discount_days_2_zbd2t AS INT64) DAY)
        ELSE ${ownNetDueDate}
      END`,
  };
}

const settings = resolveSettings(tableConfig.filters);

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "company_code_bukrs",
    "fiscal_year_gjahr",
    "accounting_document_belnr",
    "line_item_buzei",
    "target_currency"
  ]
);

const s4LineItemExpr = `IF(
        COALESCE(LTRIM(TRIM(ar.line_item_buzei), '0'), '') = '',
        ar.line_item_docln,
        ar.line_item_buzei
      )`;

const linesSql = (ctx) => `
    -- ACDOCA lines of the leading ledger, collapsed from the ledger line item (DOCLN,
    -- document splitting) to the FI line item (BUZEI) of the entry view. Lines without an
    -- FI line item (BUZEI '000', e.g. ledger-specific, valuation or migration postings) keep
    -- their ledger line item DOCLN as line_item_buzei, so they are not merged.
    SELECT
      ar.client_rclnt AS client_mandt,
      ar.company_code_rbukrs AS company_code_bukrs,
      ar.fiscal_year_gjahr AS fiscal_year_gjahr,
      ar.document_number_belnr AS accounting_document_belnr,
      ${s4LineItemExpr} AS line_item_buzei,
      MAX(ar.ledger_rldnr) AS ledger_rldnr,
      MAX(ar.customer_kunnr) AS customer_payer_kunnr,
      MAX(ar.account_type_koart) AS account_type_koart,
      MAX(ar.account_number_racct) AS general_ledger_account_hkont,
      MAX(ar.document_type_blart) AS document_type_blart,
      MAX(ar.document_status_bstat) AS document_status_bstat,
      MAX(ar.posting_key_bschl) AS posting_key_bschl,
      CASE
        WHEN SUM(ar.amount_in_company_code_currency_hsl) < 0 THEN 'H'
        WHEN SUM(ar.amount_in_company_code_currency_hsl) > 0 THEN 'S'
        ELSE MAX(TRIM(ar.debit_credit_indicator_drcrk))
      END AS debit_credit_indicator_shkzg,
      MAX(ar.special_gl_indicator_umskz) AS special_gl_indicator_umskz,
      CAST(NULL AS STRING) AS payment_transaction_xzahl,
      MAX(ar.dunning_block_mansp) AS dunning_block_mansp,
      MAX(ar.dunning_level_manst) AS dunning_level_manst,
      MAX(ar.invoice_reference_rebzg) AS invoice_reference_rebzg,
      MAX(ar.fiscal_year_rebzj) AS invoice_reference_fiscal_year_rebzj,
      MAX(ar.line_item_rebzz) AS invoice_reference_line_item_rebzz,
      MAX(ar.follow_on_document_type_rebzt) AS follow_on_document_type_rebzt,
      IF(
        MAX(ar.clearing_date_augdt) <= DATE '1900-01-01'
          OR COALESCE(LTRIM(TRIM(MAX(ar.clearing_document_augbl)), '0'), '') = '',
        CAST(NULL AS STRING),
        NULLIF(TRIM(MAX(ar.clearing_document_augbl)), '')
      ) AS clearing_document_augbl,
      CAST(NULL AS STRING) AS billing_document_vbeln,
      MAX(ar.reference_procedure_awtyp) AS reference_procedure_awtyp,
      MAX(ar.reference_document_awref) AS reference_document_awref,
      MAX(ar.sales_organization_vkorg) AS sales_organization_vkorg,
      MAX(ar.distribution_channel_vtweg) AS distribution_channel_vtweg,
      MAX(ar.division_spart) AS division_spart,
      MAX(ar.document_date_bldat) AS document_date_bldat,
      MAX(ar.posting_date_budat) AS posting_date_budat,
      IF(
        MAX(ar.clearing_date_augdt) <= DATE '1900-01-01'
          OR COALESCE(LTRIM(TRIM(MAX(ar.clearing_document_augbl)), '0'), '') = '',
        CAST(NULL AS DATE),
        MAX(ar.clearing_date_augdt)
      ) AS clearing_date_augdt,
      IF(
        MAX(ar.baseline_payment_date_zfbdt) <= DATE '1900-01-01',
        CAST(NULL AS DATE),
        MAX(ar.baseline_payment_date_zfbdt)
      ) AS baseline_date_zfbdt,
      MAX(SAFE_CAST(CAST(ar.posting_period_poper AS STRING) AS INT64)) AS posting_period_monat,
      IF(
        MAX(ar.net_due_date_netdt) <= DATE '1900-01-01',
        CAST(NULL AS DATE),
        MAX(ar.net_due_date_netdt)
      ) AS net_due_date_netdt,
      MAX(ar.terms_of_payment_zterm) AS payment_terms_zterm,
      MAX(ar.days_1_zbd1t) AS cash_discount_days_1_zbd1t,
      MAX(ar.days_2_zbd2t) AS cash_discount_days_2_zbd2t,
      MAX(ar.days_net_zbd3t) AS net_payment_terms_period_zbd3t,
      LOGICAL_OR(
        COALESCE(TRIM(ar.is_reversed_xreversed), '') = 'X'
        OR COALESCE(TRIM(ar.is_reversing_another_item_xreversing), '') = 'X'
      ) AS is_reversal_related,
      MAX(ar.company_code_currency_rhcur) AS local_currency_hwaer,
      COALESCE(
        NULLIF(TRIM(MAX(ar.transaction_currency_rwcur)), ''),
        NULLIF(TRIM(MAX(ar.balance_transaction_currency_rtcur)), '')
      ) AS currency_waers,
      SUM(ar.amount_in_company_code_currency_hsl) AS signed_amount_in_local_currency_dmbtr,
      -- Document currency amount paired with the currency it is kept in: WSL with RWCUR,
      -- else TSL with RTCUR.
      CASE
        WHEN NULLIF(TRIM(MAX(ar.transaction_currency_rwcur)), '') IS NOT NULL
          THEN SUM(ar.amount_in_transaction_currency_wsl)
        WHEN NULLIF(TRIM(MAX(ar.balance_transaction_currency_rtcur)), '') IS NOT NULL
          THEN SUM(ar.amount_in_balance_transaction_currency_tsl)
        ELSE SUM(ar.amount_in_transaction_currency_wsl)
      END AS signed_amount_in_document_currency_wrbtr,
      MAX(ar.source_last_updated_at) AS source_last_updated_at
    FROM
      ${ctx.ref(moduleConfig.sources.sapAccountsReceivableS4.datasetId, "accounts_receivable")} AS ar
    ${sql_helper.buildDynamicWhere([
      `TRIM(ar.ledger_rldnr) = '${sql_helper.escapeSqlStringLiteral(settings.leadingLedger)}'`,
      "COALESCE(TRIM(ar.account_type_koart), '') = 'D'",
      "COALESCE(TRIM(ar.document_status_bstat), '') = ''"
    ])}
    GROUP BY
      ar.client_rclnt,
      ar.company_code_rbukrs,
      ar.fiscal_year_gjahr,
      ar.document_number_belnr,
      ${s4LineItemExpr}
  `;

const sources = moduleConfig.sources;
const refDate = settings.referenceDate;
const [b1, b2, b3] = settings.agingBuckets;
const labels = settings.agingBucketLabels.map((l) => `'${sql_helper.escapeSqlStringLiteral(l)}'`);
const collectionTypes = sql_helper.formatFilterArray(settings.collectionDocumentTypes);
const targetCurrencies = sql_helper.formatFilterArray(settings.targetCurrencies);
const rateType = sql_helper.escapeSqlStringLiteral(settings.exchangeRateType);
const openFlag = "lines.is_open_as_of_reference_date";
const notIva = "lines.resolved_special_gl_indicator_umskz != 'E'";
const amount = "lines.signed_amount_in_target_currency";
const targetMeasure = (condExpr, valExpr = amount) =>
  `IF(lines.is_exchange_rate_missing, CAST(NULL AS NUMERIC), IF(${condExpr}, ${valExpr}, CAST(0 AS NUMERIC)))`;
const dueDates = dueDateSql("lines");
const postingPeriod = fiscalPeriodOf(
  "posting_day",
  "lines.posting_date_budat",
  "lines.posted_fiscal_year_period",
  "posted_period"
);
const clearingPeriod = fiscalPeriodOf("clearing_day", "lines.clearing_date_augdt");
const settlementPeriod = fiscalPeriodOf("settlement_day", "lines.settlement_date");

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  ar_lines_source AS (
    ${linesSql(ctx)}
  ),
  company_codes AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      company_text_butxt,
      country_land1,
      city_name_ort01,
      currency_code_waers,
      fiscal_year_variant_periv
    FROM (
      SELECT
        *,
        ROW_NUMBER() OVER (
          PARTITION BY client_mandt, company_code_bukrs
          ORDER BY source_last_updated_at DESC
        ) AS _rn
      FROM ${ctx.ref(sources.sapGlobalSettings.datasetId, "company_codes")}
    )
    WHERE _rn = 1
  ),
  fiscal_periods AS (
    -- Regular fiscal periods of the company codes' fiscal year variants (T009/T009B).
    SELECT DISTINCT
      client_mandt,
      fiscal_year_variant_periv,
      fiscal_year_period,
      period_start_date,
      period_end_date
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "fiscal_periods_by_company_code")}
    WHERE NOT is_calendar_month_fallback
      AND fiscal_year_variant_periv IS NOT NULL
  ),
  fiscal_days AS (
    -- One fiscal period per variant and calendar day; overlapping or discontiguous
    -- T009B segments keep the latest-starting period.
    SELECT * EXCEPT (_rn)
    FROM (
      SELECT
        periods.client_mandt,
        periods.fiscal_year_variant_periv,
        periods.fiscal_year_period,
        periods.period_start_date,
        periods.period_end_date,
        calendar_date,
        ROW_NUMBER() OVER (
          PARTITION BY periods.client_mandt, periods.fiscal_year_variant_periv, calendar_date
          ORDER BY periods.period_start_date DESC, periods.fiscal_year_period DESC
        ) AS _rn
      FROM fiscal_periods AS periods
      CROSS JOIN UNNEST(GENERATE_DATE_ARRAY(periods.period_start_date, periods.period_end_date))
        AS calendar_date
    )
    WHERE _rn = 1
  ),
  company_reference_periods AS (
    SELECT
      company_codes.client_mandt,
      company_codes.company_code_bukrs,
      reference_day.fiscal_year_period AS reference_fiscal_year_period,
      reference_day.period_start_date AS reference_period_start_date,
      reference_day.period_end_date AS reference_period_end_date,
      previous_day.fiscal_year_period AS previous_fiscal_year_period,
      previous_day.period_start_date AS previous_period_start_date,
      previous_day.period_end_date AS previous_period_end_date
    FROM company_codes
    LEFT JOIN fiscal_days AS reference_day
      ON company_codes.client_mandt = reference_day.client_mandt
        AND company_codes.fiscal_year_variant_periv = reference_day.fiscal_year_variant_periv
        AND reference_day.calendar_date = ${refDate}
    LEFT JOIN fiscal_days AS previous_day
      ON company_codes.client_mandt = previous_day.client_mandt
        AND company_codes.fiscal_year_variant_periv = previous_day.fiscal_year_variant_periv
        AND previous_day.calendar_date = DATE_SUB(reference_day.period_start_date, INTERVAL 1 DAY)
  ),
  accounting_document_items AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      fiscal_year_gjahr,
      document_number_belnr,
      line_item_buzei,
      posting_key_bschl,
      debit_credit_indicator_shkzg,
      sales_related_xumsw,
      payment_transaction_xzahl,
      billing_document_vbeln,
      special_g_l_ind_umskz,
      baseline_payment_dte_zfbdt,
      payment_terms_zterm,
      days_1_zbd1t,
      days_2_zbd2t,
      days_net_zbd3t,
      invoice_reference_rebzg,
      fiscal_year_rebzj,
      item_rebzz,
      follow_on_doc_type_rebzt,
      dunning_block_mansp,
      dunning_level_manst
    FROM (
      SELECT
        *,
        ROW_NUMBER() OVER (
          PARTITION BY client_mandt, company_code_bukrs, fiscal_year_gjahr, document_number_belnr,
            line_item_buzei
          ORDER BY source_last_updated_at DESC
        ) AS _rn
      FROM ${ctx.ref(sources.sapAccountingDocuments.datasetId, "accounting_documents_item")}
      WHERE COALESCE(TRIM(account_type_koart), '') = 'D'
    )
    WHERE _rn = 1
  ),
  accounting_document_headers AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      fiscal_year_gjahr,
      document_number_belnr,
      NULLIF(TRIM(currency_key_waers), '') AS header_currency_waers,
      COALESCE(TRIM(reversed_with_stblg), '') != '' AS is_reversal_related
    FROM (
      SELECT
        *,
        ROW_NUMBER() OVER (
          PARTITION BY client_mandt, company_code_bukrs, fiscal_year_gjahr, document_number_belnr
          ORDER BY source_last_updated_at DESC
        ) AS _rn
      FROM ${ctx.ref(sources.sapAccountingDocuments.datasetId, "accounting_documents_header")}
    )
    WHERE _rn = 1
  ),
  billing_document_headers AS (
    SELECT
      client_mandt,
      billing_document_vbeln,
      sold_to_party_kunag,
      sales_organization_vkorg,
      distribution_channel_vtweg,
      division_spart,
      (
        COALESCE(TRIM(cancelled_fksto), '') = 'X'
        OR COALESCE(TRIM(cancelled_bill_doc_sfakn), '') != ''
      ) AS is_billing_cancellation_related
    FROM (
      SELECT
        *,
        ROW_NUMBER() OVER (
          PARTITION BY client_mandt, billing_document_vbeln
          ORDER BY source_last_updated_at DESC
        ) AS _rn
      FROM ${ctx.ref(sources.sapBillingDocuments.datasetId, "billing_document_headers")}
    )
    WHERE _rn = 1
  ),
  customers AS (
    SELECT
      client_mandt,
      customer_number_kunnr,
      customer_name,
      country_key_land1,
      city_ort01
    FROM (
      SELECT
        client_mandt,
        customer_number_kunnr,
        COALESCE(addr_name1, name1_name1) AS customer_name,
        country_key_land1,
        city_ort01,
        ROW_NUMBER() OVER (
          PARTITION BY client_mandt, customer_number_kunnr
          ORDER BY
            IF(valid_to_date_date_to = DATE '9999-12-31', 0, 1),
            valid_to_date_date_to DESC,
            valid_from_date_date_from DESC,
            address_adrnr DESC,
            source_last_updated_at DESC
        ) AS _rn
      FROM ${ctx.ref(sources.sapCustomers.datasetId, "customers")}
      WHERE COALESCE(TRIM(version_id_for_international_addresses_nation), '') = ''
    )
    WHERE _rn = 1
  ),
  target_currencies AS (
    SELECT target_currency
    FROM UNNEST([${targetCurrencies}]) AS target_currency
  ),
  exchange_rates AS (
    SELECT
      client_mandt,
      from_currency_fcurr,
      to_currency_tcurr,
      conv_date,
      SAFE_CAST(ROUND(MAX(exchange_rate_ukurs), 9) AS NUMERIC) AS exchange_rate_ukurs
    FROM ${ctx.ref(sources.sapCurrencyConversion.datasetId, "exchange_rates")}
    WHERE COALESCE(NULLIF(TRIM(exchange_rate_type_kurst), ''), 'M') = '${rateType}'
      AND to_currency_tcurr IN (${targetCurrencies})
    GROUP BY client_mandt, from_currency_fcurr, to_currency_tcurr, conv_date
  ),
  ar_lines_enriched AS (
    SELECT
      ar.*,
      ${alpha.normalizeAlpha10("ar.accounting_document_belnr")}
        AS normalized_accounting_document_belnr,
      company_codes.company_text_butxt,
      company_codes.country_land1 AS company_country_land1,
      company_codes.city_name_ort01 AS company_city_ort01,
      company_codes.fiscal_year_variant_periv,
      COALESCE(NULLIF(TRIM(ar.local_currency_hwaer), ''), company_codes.currency_code_waers)
        AS resolved_local_currency_hwaer,
      COALESCE(NULLIF(TRIM(ar.currency_waers), ''), adh.header_currency_waers)
        AS resolved_currency_waers,
      COALESCE(
        NULLIF(TRIM(ar.posting_key_bschl), ''),
        NULLIF(TRIM(adi.posting_key_bschl), '')
      ) AS resolved_posting_key_bschl,
      COALESCE(
        NULLIF(TRIM(adi.debit_credit_indicator_shkzg), ''),
        NULLIF(TRIM(ar.debit_credit_indicator_shkzg), '')
      ) AS resolved_debit_credit_indicator_shkzg,
      COALESCE(
        NULLIF(TRIM(ar.special_gl_indicator_umskz), ''),
        NULLIF(TRIM(adi.special_g_l_ind_umskz), ''),
        ''
      ) AS resolved_special_gl_indicator_umskz,
      COALESCE(
        NULLIF(TRIM(ar.dunning_block_mansp), ''),
        NULLIF(TRIM(adi.dunning_block_mansp), '')
      ) AS resolved_dunning_block_mansp,
      COALESCE(ar.dunning_level_manst, adi.dunning_level_manst) AS resolved_dunning_level_manst,
      COALESCE(
        IF(
          COALESCE(LTRIM(TRIM(ar.invoice_reference_rebzg), '0'), '') = '',
          CAST(NULL AS STRING),
          ${alpha.normalizeAlpha10("ar.invoice_reference_rebzg")}
        ),
        IF(
          COALESCE(LTRIM(TRIM(adi.invoice_reference_rebzg), '0'), '') = '',
          CAST(NULL AS STRING),
          ${alpha.normalizeAlpha10("adi.invoice_reference_rebzg")}
        )
      ) AS resolved_invoice_reference_rebzg,
      COALESCE(
        IF(
          SAFE_CAST(ar.invoice_reference_fiscal_year_rebzj AS INT64) > 0,
          ar.invoice_reference_fiscal_year_rebzj,
          NULL
        ),
        IF(SAFE_CAST(adi.fiscal_year_rebzj AS INT64) > 0, adi.fiscal_year_rebzj, NULL)
      ) AS resolved_invoice_reference_fiscal_year_rebzj,
      COALESCE(
        IF(
          SAFE_CAST(ar.invoice_reference_line_item_rebzz AS INT64) > 0,
          ar.invoice_reference_line_item_rebzz,
          NULL
        ),
        IF(SAFE_CAST(adi.item_rebzz AS INT64) > 0, adi.item_rebzz, NULL)
      ) AS resolved_invoice_reference_line_item_rebzz,
      COALESCE(
        NULLIF(TRIM(ar.follow_on_document_type_rebzt), ''),
        NULLIF(TRIM(adi.follow_on_doc_type_rebzt), ''),
        ''
      ) AS resolved_follow_on_document_type_rebzt,
      COALESCE(
        ar.baseline_date_zfbdt,
        IF(
          adi.baseline_payment_dte_zfbdt <= DATE '1900-01-01',
          CAST(NULL AS DATE),
          adi.baseline_payment_dte_zfbdt
        )
      ) AS resolved_baseline_date_zfbdt,
      COALESCE(
        NULLIF(TRIM(ar.payment_terms_zterm), ''),
        NULLIF(TRIM(adi.payment_terms_zterm), '')
      ) AS resolved_payment_terms_zterm,
      COALESCE(
        NULLIF(ar.cash_discount_days_1_zbd1t, 0),
        adi.days_1_zbd1t,
        ar.cash_discount_days_1_zbd1t
      ) AS resolved_cash_discount_days_1_zbd1t,
      COALESCE(
        NULLIF(ar.cash_discount_days_2_zbd2t, 0),
        adi.days_2_zbd2t,
        ar.cash_discount_days_2_zbd2t
      ) AS resolved_cash_discount_days_2_zbd2t,
      COALESCE(
        NULLIF(ar.net_payment_terms_period_zbd3t, 0),
        adi.days_net_zbd3t,
        ar.net_payment_terms_period_zbd3t
      ) AS resolved_net_payment_terms_period_zbd3t,
      COALESCE(TRIM(ar.document_type_blart), '') AS resolved_document_type_blart,
      COALESCE(ar.is_reversal_related, FALSE) OR COALESCE(adh.is_reversal_related, FALSE)
        AS resolved_is_reversal_related,
      COALESCE(
        IF(
          COALESCE(LTRIM(TRIM(ar.billing_document_vbeln), '0'), '') = '',
          CAST(NULL AS STRING),
          TRIM(ar.billing_document_vbeln)
        ),
        IF(
          COALESCE(LTRIM(TRIM(adi.billing_document_vbeln), '0'), '') = '',
          CAST(NULL AS STRING),
          TRIM(adi.billing_document_vbeln)
        ),
        IF(
          COALESCE(TRIM(ar.reference_procedure_awtyp), '') = 'VBRK'
            AND COALESCE(LTRIM(TRIM(SUBSTR(ar.reference_document_awref, 1, 10)), '0'), '') != '',
          TRIM(SUBSTR(ar.reference_document_awref, 1, 10)),
          CAST(NULL AS STRING)
        )
      ) AS resolved_billing_document_vbeln,
      CASE
        WHEN COALESCE(TRIM(adi.sales_related_xumsw), '') = 'X' THEN 'X'
        WHEN COALESCE(TRIM(adi.sales_related_xumsw), '') = ''
          AND (
            COALESCE(NULLIF(TRIM(ar.posting_key_bschl), ''), NULLIF(TRIM(adi.posting_key_bschl), ''))
              IN ('01', '02', '11', '12')
            OR COALESCE(
              IF(
                COALESCE(LTRIM(TRIM(ar.billing_document_vbeln), '0'), '') = '',
                CAST(NULL AS STRING),
                TRIM(ar.billing_document_vbeln)
              ),
              IF(
                COALESCE(LTRIM(TRIM(adi.billing_document_vbeln), '0'), '') = '',
                CAST(NULL AS STRING),
                TRIM(adi.billing_document_vbeln)
              ),
              IF(
                COALESCE(TRIM(ar.reference_procedure_awtyp), '') = 'VBRK'
                  AND COALESCE(LTRIM(TRIM(SUBSTR(ar.reference_document_awref, 1, 10)), '0'), '') != '',
                TRIM(SUBSTR(ar.reference_document_awref, 1, 10)),
                CAST(NULL AS STRING)
              )
            ) IS NOT NULL
          )
          THEN 'X'
        ELSE COALESCE(TRIM(adi.sales_related_xumsw), '')
      END AS resolved_sales_related_xumsw,
      CASE
        WHEN COALESCE(
          NULLIF(TRIM(adi.payment_transaction_xzahl), ''),
          NULLIF(TRIM(ar.payment_transaction_xzahl), ''),
          ''
        ) = 'X' THEN 'X'
        WHEN COALESCE(
          NULLIF(TRIM(adi.payment_transaction_xzahl), ''),
          NULLIF(TRIM(ar.payment_transaction_xzahl), ''),
          ''
        ) = ''
          AND COALESCE(NULLIF(TRIM(ar.posting_key_bschl), ''), NULLIF(TRIM(adi.posting_key_bschl), ''))
            IN ('05', '06', '08', '15', '16', '18')
          THEN 'X'
        ELSE COALESCE(
          NULLIF(TRIM(adi.payment_transaction_xzahl), ''),
          NULLIF(TRIM(ar.payment_transaction_xzahl), ''),
          ''
        )
      END AS resolved_payment_transaction_xzahl,
      COALESCE(
        ar.baseline_date_zfbdt,
        IF(
          adi.baseline_payment_dte_zfbdt <= DATE '1900-01-01',
          CAST(NULL AS DATE),
          adi.baseline_payment_dte_zfbdt
        ),
        ar.document_date_bldat,
        ar.posting_date_budat
      ) AS due_date_baseline
    FROM ar_lines_source AS ar
    LEFT JOIN company_codes
      ON ar.client_mandt = company_codes.client_mandt
        AND ar.company_code_bukrs = company_codes.company_code_bukrs
    LEFT JOIN accounting_document_items AS adi
      ON ar.client_mandt = adi.client_mandt
        AND ar.company_code_bukrs = adi.company_code_bukrs
        AND ar.fiscal_year_gjahr = adi.fiscal_year_gjahr
        AND ar.accounting_document_belnr = adi.document_number_belnr
        AND ar.line_item_buzei = adi.line_item_buzei
    LEFT JOIN accounting_document_headers AS adh
      ON ar.client_mandt = adh.client_mandt
        AND ar.company_code_bukrs = adh.company_code_bukrs
        AND ar.fiscal_year_gjahr = adh.fiscal_year_gjahr
        AND ar.accounting_document_belnr = adh.document_number_belnr
  ),
  ar_lines_due AS (
    SELECT
      lines.*,
      ${netDueDaysSql("lines")} AS net_due_days
    FROM ar_lines_enriched AS lines
  ),
  ar_lines_own_dated AS (
    SELECT
      lines.*,
      ${refDate} AS reference_date,
      ${dueDates.ownNetDueDate} AS own_net_due_date,
      ${dueDates.cashDiscountDate1} AS cash_discount_date_1,
      ${dueDates.cashDiscountDate2} AS cash_discount_date_2,
      COALESCE(
        lines.posting_date_budat <= ${refDate}
          AND (lines.clearing_date_augdt IS NULL OR lines.clearing_date_augdt > ${refDate}),
        FALSE
      ) AS is_open_as_of_reference_date,
      COALESCE(lines.clearing_date_augdt <= ${refDate}, FALSE) AS is_settled_as_of_reference_date,
      IF(
        lines.posting_period_monat BETWEEN 1 AND 16
          AND SAFE_CAST(lines.fiscal_year_gjahr AS INT64) > 0,
        CONCAT(
          CAST(SAFE_CAST(lines.fiscal_year_gjahr AS INT64) AS STRING),
          LPAD(CAST(lines.posting_period_monat AS STRING), 3, '0')
        ),
        NULL
      ) AS posted_fiscal_year_period
    FROM ar_lines_due AS lines
  ),
  ar_lines_billed AS (
    SELECT
      lines.*,
      NULLIF(TRIM(billing.sold_to_party_kunag), '') AS billing_sold_to_party_kunag,
      billing.sales_organization_vkorg AS billing_sales_organization_vkorg,
      billing.distribution_channel_vtweg AS billing_distribution_channel_vtweg,
      billing.division_spart AS billing_division_spart,
      billing.billing_document_vbeln IS NOT NULL AS has_billing_document_header,
      lines.resolved_is_reversal_related
        OR COALESCE(billing.is_billing_cancellation_related, FALSE)
        AS is_reversal_or_cancelled_billing
    FROM ar_lines_own_dated AS lines
    LEFT JOIN billing_document_headers AS billing
      ON lines.client_mandt = billing.client_mandt
        AND lines.resolved_billing_document_vbeln = billing.billing_document_vbeln
  ),
  invoice_reference_line_lookup AS (
    -- Entry-view FI line items only (3-character BUZEI): S/4HANA journal entry lines without an
    -- FI line item carry their 6-character DOCLN, which must not match an invoice line REBZZ.
    SELECT
      client_mandt,
      company_code_bukrs,
      SAFE_CAST(fiscal_year_gjahr AS INT64) AS fiscal_year,
      normalized_accounting_document_belnr,
      SAFE_CAST(line_item_buzei AS INT64) AS line_item,
      MIN(billing_sold_to_party_kunag) AS referenced_sold_to_party_kunag,
      MIN(own_net_due_date) AS referenced_net_due_date
    FROM ar_lines_billed
    WHERE LENGTH(TRIM(line_item_buzei)) <= 3
    GROUP BY
      client_mandt,
      company_code_bukrs,
      SAFE_CAST(fiscal_year_gjahr AS INT64),
      normalized_accounting_document_belnr,
      SAFE_CAST(line_item_buzei AS INT64)
  ),
  invoice_reference_doc_lookup AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      SAFE_CAST(fiscal_year_gjahr AS INT64) AS fiscal_year,
      normalized_accounting_document_belnr,
      IF(
        COUNT(DISTINCT billing_sold_to_party_kunag) = 1,
        MIN(billing_sold_to_party_kunag),
        CAST(NULL AS STRING)
      ) AS referenced_sold_to_party_kunag,
      MIN(own_net_due_date) AS referenced_net_due_date
    FROM ar_lines_billed
    WHERE resolved_debit_credit_indicator_shkzg = 'S'
    GROUP BY
      client_mandt,
      company_code_bukrs,
      SAFE_CAST(fiscal_year_gjahr AS INT64),
      normalized_accounting_document_belnr
  ),
  clearing_sold_to AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      clearing_document_augbl,
      clearing_date_augdt,
      MIN(billing_sold_to_party_kunag) AS clearing_sold_to_party_kunag
    FROM ar_lines_billed
    WHERE billing_sold_to_party_kunag IS NOT NULL
      AND COALESCE(TRIM(clearing_document_augbl), '') != ''
      AND clearing_date_augdt IS NOT NULL
    GROUP BY
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      clearing_document_augbl,
      clearing_date_augdt
    HAVING COUNT(DISTINCT billing_sold_to_party_kunag) = 1
  ),
  ar_lines_attributed AS (
    SELECT
      lines.*,
      CASE
        WHEN lines.resolved_invoice_reference_rebzg IS NOT NULL
          AND lines.resolved_follow_on_document_type_rebzt NOT IN ('V', 'P', 'R')
          THEN COALESCE(
            ref_line.referenced_net_due_date,
            ref_doc.referenced_net_due_date,
            lines.own_net_due_date
          )
        ELSE lines.own_net_due_date
      END AS net_due_date,
      COALESCE(
        lines.billing_sold_to_party_kunag,
        ref_line.referenced_sold_to_party_kunag,
        ref_doc.referenced_sold_to_party_kunag,
        cleared.clearing_sold_to_party_kunag,
        lines.customer_payer_kunnr
      ) AS resolved_sold_to_party_kunag,
      CASE
        WHEN lines.billing_sold_to_party_kunag IS NOT NULL THEN 'BILLING_DOCUMENT'
        WHEN COALESCE(
          ref_line.referenced_sold_to_party_kunag,
          ref_doc.referenced_sold_to_party_kunag
        ) IS NOT NULL THEN 'INVOICE_REFERENCE'
        WHEN cleared.clearing_sold_to_party_kunag IS NOT NULL THEN 'CLEARING_DOCUMENT'
        ELSE 'PAYER'
      END AS sold_to_party_source
    FROM ar_lines_billed AS lines
    LEFT JOIN invoice_reference_line_lookup AS ref_line
      ON lines.resolved_invoice_reference_rebzg IS NOT NULL
        AND lines.client_mandt = ref_line.client_mandt
        AND lines.company_code_bukrs = ref_line.company_code_bukrs
        AND COALESCE(
          SAFE_CAST(lines.resolved_invoice_reference_fiscal_year_rebzj AS INT64),
          SAFE_CAST(lines.fiscal_year_gjahr AS INT64)
        ) = ref_line.fiscal_year
        AND lines.resolved_invoice_reference_rebzg = ref_line.normalized_accounting_document_belnr
        AND SAFE_CAST(lines.resolved_invoice_reference_line_item_rebzz AS INT64) = ref_line.line_item
    LEFT JOIN invoice_reference_doc_lookup AS ref_doc
      ON lines.resolved_invoice_reference_rebzg IS NOT NULL
        AND COALESCE(SAFE_CAST(lines.resolved_invoice_reference_line_item_rebzz AS INT64), 0) = 0
        AND lines.client_mandt = ref_doc.client_mandt
        AND lines.company_code_bukrs = ref_doc.company_code_bukrs
        AND COALESCE(
          SAFE_CAST(lines.resolved_invoice_reference_fiscal_year_rebzj AS INT64),
          SAFE_CAST(lines.fiscal_year_gjahr AS INT64)
        ) = ref_doc.fiscal_year
        AND lines.resolved_invoice_reference_rebzg = ref_doc.normalized_accounting_document_belnr
    LEFT JOIN clearing_sold_to AS cleared
      ON lines.billing_sold_to_party_kunag IS NULL
        AND lines.client_mandt = cleared.client_mandt
        AND lines.company_code_bukrs = cleared.company_code_bukrs
        AND lines.customer_payer_kunnr = cleared.customer_payer_kunnr
        AND lines.clearing_document_augbl = cleared.clearing_document_augbl
        AND lines.clearing_date_augdt = cleared.clearing_date_augdt
  ),
  residual_clearings AS (
    SELECT DISTINCT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      normalized_accounting_document_belnr AS clearing_document_belnr,
      posting_date_budat AS clearing_date_augdt,
      resolved_invoice_reference_rebzg AS referenced_invoice_belnr,
      COALESCE(
        SAFE_CAST(resolved_invoice_reference_fiscal_year_rebzj AS INT64),
        SAFE_CAST(fiscal_year_gjahr AS INT64)
      ) AS referenced_fiscal_year
    FROM ar_lines_attributed
    WHERE resolved_debit_credit_indicator_shkzg = 'S'
      AND resolved_follow_on_document_type_rebzt IN ('V', 'R')
  ),
  ar_lines_converted AS (
    SELECT
      lines.*,
      target_currencies.target_currency,
      IF(
        lines.resolved_local_currency_hwaer = target_currencies.target_currency,
        CAST(1 AS NUMERIC),
        local_rate.exchange_rate_ukurs
      ) AS local_to_target_exchange_rate_ukurs,
      IF(
        lines.resolved_currency_waers = target_currencies.target_currency,
        CAST(1 AS NUMERIC),
        document_rate.exchange_rate_ukurs
      ) AS doc_to_target_exchange_rate_ukurs,
      CASE
        WHEN lines.resolved_local_currency_hwaer = target_currencies.target_currency
          THEN lines.signed_amount_in_local_currency_dmbtr
        WHEN local_rate.exchange_rate_ukurs IS NOT NULL
          THEN ROUND(lines.signed_amount_in_local_currency_dmbtr * local_rate.exchange_rate_ukurs, 2)
        WHEN lines.resolved_currency_waers = target_currencies.target_currency
          THEN lines.signed_amount_in_document_currency_wrbtr
        WHEN document_rate.exchange_rate_ukurs IS NOT NULL
          THEN ROUND(lines.signed_amount_in_document_currency_wrbtr * document_rate.exchange_rate_ukurs, 2)
        ELSE CAST(NULL AS NUMERIC)
      END AS signed_amount_in_target_currency,
      (
        COALESCE(lines.resolved_local_currency_hwaer != target_currencies.target_currency, TRUE)
        AND local_rate.exchange_rate_ukurs IS NULL
        AND COALESCE(lines.resolved_currency_waers != target_currencies.target_currency, TRUE)
        AND document_rate.exchange_rate_ukurs IS NULL
      ) AS is_exchange_rate_missing,
      IF(
        lines.is_open_as_of_reference_date,
        DATE_DIFF(${refDate}, lines.net_due_date, DAY),
        NULL
      ) AS days_in_arrear_diff
    FROM ar_lines_attributed AS lines
    CROSS JOIN target_currencies
    LEFT JOIN exchange_rates AS local_rate
      ON lines.client_mandt = local_rate.client_mandt
        AND lines.resolved_local_currency_hwaer = local_rate.from_currency_fcurr
        AND target_currencies.target_currency = local_rate.to_currency_tcurr
        AND lines.posting_date_budat = local_rate.conv_date
    LEFT JOIN exchange_rates AS document_rate
      ON lines.client_mandt = document_rate.client_mandt
        AND lines.resolved_currency_waers = document_rate.from_currency_fcurr
        AND target_currencies.target_currency = document_rate.to_currency_tcurr
        AND lines.posting_date_budat = document_rate.conv_date
  ),
  ar_lines_classified AS (
    SELECT
      lines.*,
      COALESCE(
        ${openFlag} AND ${notIva} AND lines.net_due_date < ${refDate},
        FALSE
      ) AS is_overdue_as_of_reference_date,
      COALESCE(
        ${openFlag} AND ${notIva}
          AND lines.resolved_debit_credit_indicator_shkzg = 'S'
          AND lines.days_in_arrear_diff > ${settings.doubtfulDaysThreshold},
        FALSE
      ) AS is_doubtful_receivable,
      COALESCE(
        lines.resolved_special_gl_indicator_umskz = ''
          AND NOT lines.is_reversal_or_cancelled_billing
          AND lines.resolved_sales_related_xumsw = 'X'
          AND lines.resolved_debit_credit_indicator_shkzg = 'S'
          AND lines.resolved_document_type_blart NOT IN (${collectionTypes})
          AND lines.resolved_follow_on_document_type_rebzt NOT IN ('V', 'R'),
        FALSE
      ) AS is_sales_billing_item,
      COALESCE(
        lines.resolved_special_gl_indicator_umskz = ''
          AND NOT lines.is_reversal_or_cancelled_billing
          AND lines.resolved_sales_related_xumsw = 'X'
          AND lines.resolved_debit_credit_indicator_shkzg = 'H'
          AND lines.resolved_document_type_blart NOT IN (${collectionTypes})
          AND lines.resolved_follow_on_document_type_rebzt NOT IN ('V', 'R'),
        FALSE
      ) AS is_sales_credit_memo_item,
      COALESCE(
        lines.resolved_special_gl_indicator_umskz = ''
          AND NOT lines.is_reversal_or_cancelled_billing
          AND lines.resolved_sales_related_xumsw = ''
          AND lines.resolved_debit_credit_indicator_shkzg = 'H'
          AND lines.resolved_follow_on_document_type_rebzt NOT IN ('V', 'R')
          AND (
            lines.resolved_payment_transaction_xzahl = 'X'
            OR lines.resolved_document_type_blart IN (${collectionTypes})
          ),
        FALSE
      ) AS is_cash_collection_item,
      EXISTS (
        SELECT 1
        FROM residual_clearings AS rc
        WHERE rc.client_mandt = lines.client_mandt
          AND rc.company_code_bukrs = lines.company_code_bukrs
          AND rc.customer_payer_kunnr = lines.customer_payer_kunnr
          AND rc.clearing_document_belnr = ${alpha.normalizeAlpha10("lines.clearing_document_augbl")}
          AND (
            (
              rc.referenced_invoice_belnr IS NOT NULL
              AND rc.referenced_invoice_belnr = lines.normalized_accounting_document_belnr
              AND rc.referenced_fiscal_year = SAFE_CAST(lines.fiscal_year_gjahr AS INT64)
            )
            OR (
              rc.referenced_invoice_belnr IS NULL
              AND rc.clearing_date_augdt = lines.clearing_date_augdt
            )
          )
      ) AS has_residual_spin_off
    FROM ar_lines_converted AS lines
  ),
  residual_items AS (
    -- Residual items (REBZT V) created by residual clearing (F-28 / F-32), per document.
    SELECT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      normalized_accounting_document_belnr AS residual_belnr,
      posting_date_budat AS residual_posting_date,
      resolved_invoice_reference_rebzg AS referenced_invoice_belnr,
      COALESCE(
        SAFE_CAST(resolved_invoice_reference_fiscal_year_rebzj AS INT64),
        SAFE_CAST(fiscal_year_gjahr AS INT64)
      ) AS referenced_fiscal_year,
      LOGICAL_AND(is_settled_as_of_reference_date) AS is_residual_settled,
      MAX(clearing_date_augdt) AS residual_clearing_date,
      MAX(${alpha.normalizeAlpha10("clearing_document_augbl")}) AS residual_clearing_belnr
    FROM ar_lines_attributed
    WHERE resolved_debit_credit_indicator_shkzg = 'S'
      AND resolved_follow_on_document_type_rebzt IN ('V', 'R')
    GROUP BY
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      normalized_accounting_document_belnr,
      posting_date_budat,
      resolved_invoice_reference_rebzg,
      referenced_fiscal_year
  ),
  residual_chains AS (
    -- Follows the residual chain up to three levels (invoice -> residual -> residual of the
    -- residual -> ...). The chain is settled when its last residual item is cleared.
    SELECT
      invoices.client_mandt,
      invoices.company_code_bukrs,
      invoices.fiscal_year_gjahr,
      invoices.accounting_document_belnr,
      invoices.line_item_buzei,
      LOGICAL_AND(
        COALESCE(r3.is_residual_settled, r2.is_residual_settled, r1.is_residual_settled, FALSE)
      ) AS is_chain_settled,
      MAX(
        COALESCE(r3.residual_clearing_date, r2.residual_clearing_date, r1.residual_clearing_date)
      ) AS chain_settlement_date
    FROM (
      SELECT DISTINCT
        client_mandt,
        company_code_bukrs,
        customer_payer_kunnr,
        fiscal_year_gjahr,
        accounting_document_belnr,
        line_item_buzei,
        normalized_accounting_document_belnr,
        ${alpha.normalizeAlpha10("clearing_document_augbl")} AS clearing_belnr,
        clearing_date_augdt
      FROM ar_lines_classified
      WHERE has_residual_spin_off
    ) AS invoices
    LEFT JOIN residual_items AS r1
      ON invoices.client_mandt = r1.client_mandt
        AND invoices.company_code_bukrs = r1.company_code_bukrs
        AND invoices.customer_payer_kunnr = r1.customer_payer_kunnr
        AND invoices.clearing_belnr = r1.residual_belnr
        AND (
          (
            r1.referenced_invoice_belnr = invoices.normalized_accounting_document_belnr
            AND r1.referenced_fiscal_year = SAFE_CAST(invoices.fiscal_year_gjahr AS INT64)
          )
          OR (
            r1.referenced_invoice_belnr IS NULL
            AND r1.residual_posting_date = invoices.clearing_date_augdt
          )
        )
    LEFT JOIN residual_items AS r2
      ON r1.client_mandt = r2.client_mandt
        AND r1.company_code_bukrs = r2.company_code_bukrs
        AND r1.customer_payer_kunnr = r2.customer_payer_kunnr
        AND r1.residual_clearing_belnr = r2.residual_belnr
        AND r1.residual_clearing_date = r2.residual_posting_date
        AND (
          r2.referenced_invoice_belnr IS NULL
          OR r2.referenced_invoice_belnr IN (
            r1.residual_belnr,
            invoices.normalized_accounting_document_belnr
          )
        )
    LEFT JOIN residual_items AS r3
      ON r2.client_mandt = r3.client_mandt
        AND r2.company_code_bukrs = r3.company_code_bukrs
        AND r2.customer_payer_kunnr = r3.customer_payer_kunnr
        AND r2.residual_clearing_belnr = r3.residual_belnr
        AND r2.residual_clearing_date = r3.residual_posting_date
        AND (
          r3.referenced_invoice_belnr IS NULL
          OR r3.referenced_invoice_belnr IN (
            r2.residual_belnr,
            invoices.normalized_accounting_document_belnr
          )
        )
    GROUP BY
      invoices.client_mandt,
      invoices.company_code_bukrs,
      invoices.fiscal_year_gjahr,
      invoices.accounting_document_belnr,
      invoices.line_item_buzei
  ),
  ar_lines_final_settlement AS (
    SELECT
      lines.*,
      CASE
        WHEN NOT lines.is_settled_as_of_reference_date THEN CAST(NULL AS DATE)
        WHEN NOT lines.has_residual_spin_off THEN lines.clearing_date_augdt
        WHEN COALESCE(chains.is_chain_settled, FALSE) THEN chains.chain_settlement_date
        ELSE CAST(NULL AS DATE)
      END AS settlement_date
    FROM ar_lines_classified AS lines
    LEFT JOIN residual_chains AS chains
      ON lines.has_residual_spin_off
        AND lines.client_mandt = chains.client_mandt
        AND lines.company_code_bukrs = chains.company_code_bukrs
        AND lines.fiscal_year_gjahr = chains.fiscal_year_gjahr
        AND lines.accounting_document_belnr = chains.accounting_document_belnr
        AND lines.line_item_buzei = chains.line_item_buzei
  ),
  ar_lines_settled AS (
    SELECT
      lines.*,
      lines.settlement_date IS NOT NULL
        AND lines.is_sales_billing_item
        AND NOT lines.is_reversal_or_cancelled_billing AS is_settled_sales_invoice,
      lines.settlement_date IS NOT NULL
        AND lines.is_sales_billing_item
        AND NOT lines.is_reversal_or_cancelled_billing
        AND COALESCE(lines.settlement_date >= lines.posting_date_budat, FALSE)
        AS is_dso_eligible_cleared_invoice
    FROM ar_lines_final_settlement AS lines
  ),
  ar_insights_unclamped AS (
    SELECT
      lines.client_mandt,
      lines.company_code_bukrs,
      lines.company_text_butxt AS company_name_butxt,
      lines.company_country_land1,
      lines.company_city_ort01,
      lines.fiscal_year_gjahr,
      lines.accounting_document_belnr,
      lines.line_item_buzei,
      lines.ledger_rldnr,
      '${rateType}' AS exchange_rate_type_kurst,
      lines.target_currency,
      lines.customer_payer_kunnr,
      payer_customer.customer_name AS customer_payer_name_name1,
      payer_customer.country_key_land1 AS customer_payer_country_land1,
      payer_customer.city_ort01 AS customer_payer_city_ort01,
      lines.resolved_sold_to_party_kunag AS sold_to_party_kunag,
      COALESCE(
        sold_to_customer.customer_name,
        IF(
          lines.resolved_sold_to_party_kunag = lines.customer_payer_kunnr,
          payer_customer.customer_name,
          NULL
        )
      ) AS sold_to_party_name_name1,
      COALESCE(
        sold_to_customer.country_key_land1,
        IF(
          lines.resolved_sold_to_party_kunag = lines.customer_payer_kunnr,
          payer_customer.country_key_land1,
          NULL
        )
      ) AS sold_to_party_country_land1,
      COALESCE(
        sold_to_customer.city_ort01,
        IF(
          lines.resolved_sold_to_party_kunag = lines.customer_payer_kunnr,
          payer_customer.city_ort01,
          NULL
        )
      ) AS sold_to_party_city_ort01,
      lines.sold_to_party_source,
      lines.has_billing_document_header AS is_sd_billed_receivable,
      lines.account_type_koart,
      lines.general_ledger_account_hkont,
      lines.document_type_blart,
      lines.document_status_bstat,
      lines.resolved_posting_key_bschl AS posting_key_bschl,
      lines.resolved_debit_credit_indicator_shkzg AS debit_credit_indicator_shkzg,
      lines.resolved_sales_related_xumsw AS sales_related_xumsw,
      lines.resolved_payment_transaction_xzahl AS payment_transaction_xzahl,
      lines.resolved_special_gl_indicator_umskz AS special_gl_indicator_umskz,
      lines.resolved_dunning_block_mansp AS dunning_block_mansp,
      lines.resolved_dunning_level_manst AS dunning_level_manst,
      lines.resolved_invoice_reference_rebzg AS invoice_reference_rebzg,
      lines.clearing_document_augbl,
      lines.resolved_billing_document_vbeln AS billing_document_vbeln,
      COALESCE(NULLIF(TRIM(lines.sales_organization_vkorg), ''), lines.billing_sales_organization_vkorg)
        AS sales_organization_vkorg,
      COALESCE(
        NULLIF(TRIM(lines.distribution_channel_vtweg), ''),
        lines.billing_distribution_channel_vtweg
      ) AS distribution_channel_vtweg,
      COALESCE(NULLIF(TRIM(lines.division_spart), ''), lines.billing_division_spart)
        AS division_spart,
      lines.reference_date,
      lines.document_date_bldat,
      lines.posting_date_budat,
      lines.clearing_date_augdt,
      lines.settlement_date,
      lines.resolved_baseline_date_zfbdt AS baseline_date_zfbdt,
      lines.net_due_date,
      lines.cash_discount_date_1,
      lines.cash_discount_date_2,
      lines.fiscal_year_variant_periv,
      ${postingPeriod.period} AS posting_fiscal_year_period,
      ${postingPeriod.start} AS posting_period_start_date,
      ${postingPeriod.end} AS posting_period_end_date,
      ${clearingPeriod.period} AS clearing_fiscal_year_period,
      ${clearingPeriod.start} AS clearing_period_start_date,
      ${clearingPeriod.end} AS clearing_period_end_date,
      ${settlementPeriod.period} AS settlement_fiscal_year_period,
      ${settlementPeriod.start} AS settlement_period_start_date,
      ${settlementPeriod.end} AS settlement_period_end_date,
      COALESCE(
        reference_periods.reference_fiscal_year_period,
        FORMAT_DATE('%Y0%m', ${refDate})
      ) AS reference_fiscal_year_period,
      COALESCE(reference_periods.reference_period_start_date, DATE_TRUNC(${refDate}, MONTH))
        AS reference_period_start_date,
      COALESCE(reference_periods.reference_period_end_date, LAST_DAY(${refDate}, MONTH))
        AS reference_period_end_date,
      COALESCE(
        reference_periods.previous_fiscal_year_period,
        FORMAT_DATE('%Y0%m', DATE_SUB(DATE_TRUNC(${refDate}, MONTH), INTERVAL 1 DAY))
      ) AS previous_fiscal_year_period,
      COALESCE(
        reference_periods.previous_period_start_date,
        DATE_TRUNC(DATE_SUB(DATE_TRUNC(${refDate}, MONTH), INTERVAL 1 DAY), MONTH)
      ) AS previous_period_start_date,
      COALESCE(
        reference_periods.previous_period_end_date,
        DATE_SUB(DATE_TRUNC(${refDate}, MONTH), INTERVAL 1 DAY)
      ) AS previous_period_end_date,
      lines.resolved_payment_terms_zterm AS payment_terms_zterm,
      lines.resolved_cash_discount_days_1_zbd1t AS cash_discount_days_1_zbd1t,
      lines.resolved_cash_discount_days_2_zbd2t AS cash_discount_days_2_zbd2t,
      lines.resolved_net_payment_terms_period_zbd3t AS net_payment_terms_period_zbd3t,
      lines.days_in_arrear_diff AS days_in_arrear,
      IF(
        lines.is_dso_eligible_cleared_invoice,
        DATE_DIFF(lines.settlement_date, lines.posting_date_budat, DAY),
        NULL
      ) AS collection_days,
      CASE
        WHEN NOT lines.is_open_as_of_reference_date
          OR lines.resolved_special_gl_indicator_umskz = 'E' THEN NULL
        WHEN lines.days_in_arrear_diff IS NULL OR lines.days_in_arrear_diff <= 0 THEN 'Not Due'
        WHEN lines.days_in_arrear_diff <= ${b1} THEN ${labels[0]}
        WHEN lines.days_in_arrear_diff <= ${b2} THEN ${labels[1]}
        WHEN lines.days_in_arrear_diff <= ${b3} THEN ${labels[2]}
        ELSE ${labels[3]}
      END AS aging_bucket,
      ${labels[0]} AS aging_bucket_1_label,
      ${labels[1]} AS aging_bucket_2_label,
      ${labels[2]} AS aging_bucket_3_label,
      ${labels[3]} AS aging_bucket_4_label,
      ${settings.doubtfulDaysThreshold} AS doubtful_days_threshold,
      lines.is_open_as_of_reference_date,
      lines.is_settled_as_of_reference_date,
      lines.is_overdue_as_of_reference_date,
      lines.is_doubtful_receivable,
      lines.is_sales_billing_item,
      lines.is_sales_credit_memo_item,
      lines.is_cash_collection_item,
      lines.is_settled_sales_invoice,
      lines.is_dso_eligible_cleared_invoice,
      lines.is_reversal_or_cancelled_billing AS is_reversal_related,
      lines.is_exchange_rate_missing,
      lines.resolved_local_currency_hwaer AS local_currency_hwaer,
      lines.resolved_currency_waers AS currency_waers,
      lines.local_to_target_exchange_rate_ukurs,
      lines.doc_to_target_exchange_rate_ukurs,
      lines.signed_amount_in_local_currency_dmbtr,
      lines.signed_amount_in_document_currency_wrbtr,
      ${amount} AS signed_amount_in_target_currency,
      ${targetMeasure(`${openFlag} AND ${notIva}`)} AS open_receivables_amount_target_currency,
      ${targetMeasure(
        `${openFlag} AND ${notIva} AND NOT lines.is_overdue_as_of_reference_date`
      )} AS open_not_yet_due_amount_target_currency,
      ${targetMeasure("lines.is_overdue_as_of_reference_date")}
        AS overdue_receivables_amount_target_currency,
      ${targetMeasure(
        `lines.is_overdue_as_of_reference_date AND lines.days_in_arrear_diff <= ${b1}`
      )} AS aging_bucket_1_amount_target_currency,
      ${targetMeasure(
        `lines.is_overdue_as_of_reference_date AND lines.days_in_arrear_diff > ${b1} AND lines.days_in_arrear_diff <= ${b2}`
      )} AS aging_bucket_2_amount_target_currency,
      ${targetMeasure(
        `lines.is_overdue_as_of_reference_date AND lines.days_in_arrear_diff > ${b2} AND lines.days_in_arrear_diff <= ${b3}`
      )} AS aging_bucket_3_amount_target_currency,
      ${targetMeasure(
        `lines.is_overdue_as_of_reference_date AND lines.days_in_arrear_diff > ${b3}`
      )} AS aging_bucket_4_amount_target_currency,
      ${targetMeasure("lines.is_doubtful_receivable")} AS doubtful_receivables_amount_target_currency,
      ${targetMeasure(`${openFlag} AND lines.resolved_special_gl_indicator_umskz = 'D'`)}
        AS reclassified_doubtful_amount_target_currency,
      ${targetMeasure(
        `lines.posting_date_budat <= ${refDate} AND lines.resolved_special_gl_indicator_umskz = 'E'`
      )} AS bad_debt_provision_amount_target_currency,
      ${targetMeasure(
        "lines.is_settled_sales_invoice AND lines.settlement_date <= lines.net_due_date"
      )} AS cleared_on_or_before_due_date_amount_target_currency,
      ${targetMeasure(
        "lines.is_settled_sales_invoice AND lines.settlement_date > lines.net_due_date"
      )} AS cleared_after_due_date_amount_target_currency,
      ${targetMeasure("lines.is_sales_billing_item")} AS gross_sales_invoice_amount_target_currency,
      ${targetMeasure("lines.is_sales_credit_memo_item", `ABS(${amount})`)}
        AS sales_credit_memo_amount_target_currency,
      IF(
        lines.is_exchange_rate_missing,
        CAST(NULL AS NUMERIC),
        IF(lines.is_sales_billing_item, ${amount}, CAST(0 AS NUMERIC))
          - IF(lines.is_sales_credit_memo_item, ABS(${amount}), CAST(0 AS NUMERIC))
      ) AS sales_billing_amount_target_currency,
      ${targetMeasure("lines.is_cash_collection_item", `-${amount}`)}
        AS cash_collection_amount_target_currency,
      lines.source_last_updated_at,
      CURRENT_TIMESTAMP() AS bq_loaded_at
    FROM ar_lines_settled AS lines
    LEFT JOIN customers AS payer_customer
      ON lines.client_mandt = payer_customer.client_mandt
        AND lines.customer_payer_kunnr = payer_customer.customer_number_kunnr
    LEFT JOIN customers AS sold_to_customer
      ON lines.client_mandt = sold_to_customer.client_mandt
        AND lines.resolved_sold_to_party_kunag = sold_to_customer.customer_number_kunnr
    LEFT JOIN fiscal_days AS posting_day
      ON lines.client_mandt = posting_day.client_mandt
        AND lines.fiscal_year_variant_periv = posting_day.fiscal_year_variant_periv
        AND lines.posting_date_budat = posting_day.calendar_date
    LEFT JOIN fiscal_days AS clearing_day
      ON lines.client_mandt = clearing_day.client_mandt
        AND lines.fiscal_year_variant_periv = clearing_day.fiscal_year_variant_periv
        AND lines.clearing_date_augdt = clearing_day.calendar_date
    LEFT JOIN fiscal_days AS settlement_day
      ON lines.client_mandt = settlement_day.client_mandt
        AND lines.fiscal_year_variant_periv = settlement_day.fiscal_year_variant_periv
        AND lines.settlement_date = settlement_day.calendar_date
    LEFT JOIN fiscal_periods AS posted_period
      ON lines.client_mandt = posted_period.client_mandt
        AND lines.fiscal_year_variant_periv = posted_period.fiscal_year_variant_periv
        AND lines.posted_fiscal_year_period = posted_period.fiscal_year_period
    LEFT JOIN company_reference_periods AS reference_periods
      ON lines.client_mandt = reference_periods.client_mandt
        AND lines.company_code_bukrs = reference_periods.company_code_bukrs
  ),
  ar_insights_final AS (
    -- A clearing or settlement on or after the posting date never falls into an earlier
    -- period than the posting: an item posted in a special period (013-016) and cleared on
    -- the same date takes its posting period as clearing (and settlement) period.
    SELECT
      * REPLACE (
        IF(
          clearing_fiscal_year_period < posting_fiscal_year_period
            AND clearing_date_augdt >= posting_date_budat,
          posting_fiscal_year_period,
          clearing_fiscal_year_period
        ) AS clearing_fiscal_year_period,
        IF(
          clearing_fiscal_year_period < posting_fiscal_year_period
            AND clearing_date_augdt >= posting_date_budat,
          posting_period_start_date,
          clearing_period_start_date
        ) AS clearing_period_start_date,
        IF(
          clearing_fiscal_year_period < posting_fiscal_year_period
            AND clearing_date_augdt >= posting_date_budat,
          posting_period_end_date,
          clearing_period_end_date
        ) AS clearing_period_end_date,
        IF(
          settlement_fiscal_year_period < posting_fiscal_year_period
            AND settlement_date >= posting_date_budat,
          posting_fiscal_year_period,
          settlement_fiscal_year_period
        ) AS settlement_fiscal_year_period,
        IF(
          settlement_fiscal_year_period < posting_fiscal_year_period
            AND settlement_date >= posting_date_budat,
          posting_period_start_date,
          settlement_period_start_date
        ) AS settlement_period_start_date,
        IF(
          settlement_fiscal_year_period < posting_fiscal_year_period
            AND settlement_date >= posting_date_budat,
          posting_period_end_date,
          settlement_period_end_date
        ) AS settlement_period_end_date
      )
    FROM ar_insights_unclamped
  )
SELECT
  ar_insights_final.client_mandt AS client_mandt,
  ar_insights_final.company_code_bukrs AS company_code_bukrs,
  ar_insights_final.company_name_butxt AS company_name_butxt,
  ar_insights_final.company_country_land1 AS company_country_land1,
  ar_insights_final.company_city_ort01 AS company_city_ort01,
  ar_insights_final.fiscal_year_gjahr AS fiscal_year_gjahr,
  ar_insights_final.accounting_document_belnr AS accounting_document_belnr,
  ar_insights_final.line_item_buzei AS line_item_buzei,
  ar_insights_final.ledger_rldnr AS ledger_rldnr,
  ar_insights_final.exchange_rate_type_kurst AS exchange_rate_type_kurst,
  ar_insights_final.target_currency AS target_currency,
  ar_insights_final.customer_payer_kunnr AS customer_payer_kunnr,
  ar_insights_final.customer_payer_name_name1 AS customer_payer_name_name1,
  ar_insights_final.customer_payer_country_land1 AS customer_payer_country_land1,
  ar_insights_final.customer_payer_city_ort01 AS customer_payer_city_ort01,
  ar_insights_final.sold_to_party_kunag AS sold_to_party_kunag,
  ar_insights_final.sold_to_party_name_name1 AS sold_to_party_name_name1,
  ar_insights_final.sold_to_party_country_land1 AS sold_to_party_country_land1,
  ar_insights_final.sold_to_party_city_ort01 AS sold_to_party_city_ort01,
  ar_insights_final.sold_to_party_source AS sold_to_party_source,
  ar_insights_final.is_sd_billed_receivable AS is_sd_billed_receivable,
  ar_insights_final.account_type_koart AS account_type_koart,
  ar_insights_final.general_ledger_account_hkont AS general_ledger_account_hkont,
  ar_insights_final.document_type_blart AS document_type_blart,
  ar_insights_final.document_status_bstat AS document_status_bstat,
  ar_insights_final.posting_key_bschl AS posting_key_bschl,
  ar_insights_final.debit_credit_indicator_shkzg AS debit_credit_indicator_shkzg,
  ar_insights_final.sales_related_xumsw AS sales_related_xumsw,
  ar_insights_final.payment_transaction_xzahl AS payment_transaction_xzahl,
  ar_insights_final.special_gl_indicator_umskz AS special_gl_indicator_umskz,
  ar_insights_final.dunning_block_mansp AS dunning_block_mansp,
  ar_insights_final.dunning_level_manst AS dunning_level_manst,
  ar_insights_final.invoice_reference_rebzg AS invoice_reference_rebzg,
  ar_insights_final.clearing_document_augbl AS clearing_document_augbl,
  ar_insights_final.billing_document_vbeln AS billing_document_vbeln,
  ar_insights_final.sales_organization_vkorg AS sales_organization_vkorg,
  ar_insights_final.distribution_channel_vtweg AS distribution_channel_vtweg,
  ar_insights_final.division_spart AS division_spart,
  ar_insights_final.reference_date AS reference_date,
  ar_insights_final.document_date_bldat AS document_date_bldat,
  ar_insights_final.posting_date_budat AS posting_date_budat,
  ar_insights_final.clearing_date_augdt AS clearing_date_augdt,
  ar_insights_final.settlement_date AS settlement_date,
  ar_insights_final.baseline_date_zfbdt AS baseline_date_zfbdt,
  ar_insights_final.net_due_date AS net_due_date,
  ar_insights_final.cash_discount_date_1 AS cash_discount_date_1,
  ar_insights_final.cash_discount_date_2 AS cash_discount_date_2,
  ar_insights_final.fiscal_year_variant_periv AS fiscal_year_variant_periv,
  ar_insights_final.posting_fiscal_year_period AS posting_fiscal_year_period,
  ar_insights_final.posting_period_start_date AS posting_period_start_date,
  ar_insights_final.posting_period_end_date AS posting_period_end_date,
  ar_insights_final.clearing_fiscal_year_period AS clearing_fiscal_year_period,
  ar_insights_final.clearing_period_start_date AS clearing_period_start_date,
  ar_insights_final.clearing_period_end_date AS clearing_period_end_date,
  ar_insights_final.settlement_fiscal_year_period AS settlement_fiscal_year_period,
  ar_insights_final.settlement_period_start_date AS settlement_period_start_date,
  ar_insights_final.settlement_period_end_date AS settlement_period_end_date,
  ar_insights_final.reference_fiscal_year_period AS reference_fiscal_year_period,
  ar_insights_final.reference_period_start_date AS reference_period_start_date,
  ar_insights_final.reference_period_end_date AS reference_period_end_date,
  ar_insights_final.previous_fiscal_year_period AS previous_fiscal_year_period,
  ar_insights_final.previous_period_start_date AS previous_period_start_date,
  ar_insights_final.previous_period_end_date AS previous_period_end_date,
  ar_insights_final.payment_terms_zterm AS payment_terms_zterm,
  ar_insights_final.cash_discount_days_1_zbd1t AS cash_discount_days_1_zbd1t,
  ar_insights_final.cash_discount_days_2_zbd2t AS cash_discount_days_2_zbd2t,
  ar_insights_final.net_payment_terms_period_zbd3t AS net_payment_terms_period_zbd3t,
  ar_insights_final.days_in_arrear AS days_in_arrear,
  ar_insights_final.collection_days AS collection_days,
  ar_insights_final.aging_bucket AS aging_bucket,
  ar_insights_final.aging_bucket_1_label AS aging_bucket_1_label,
  ar_insights_final.aging_bucket_2_label AS aging_bucket_2_label,
  ar_insights_final.aging_bucket_3_label AS aging_bucket_3_label,
  ar_insights_final.aging_bucket_4_label AS aging_bucket_4_label,
  ar_insights_final.doubtful_days_threshold AS doubtful_days_threshold,
  ar_insights_final.is_open_as_of_reference_date AS is_open_as_of_reference_date,
  ar_insights_final.is_settled_as_of_reference_date AS is_settled_as_of_reference_date,
  ar_insights_final.is_overdue_as_of_reference_date AS is_overdue_as_of_reference_date,
  ar_insights_final.is_doubtful_receivable AS is_doubtful_receivable,
  ar_insights_final.is_sales_billing_item AS is_sales_billing_item,
  ar_insights_final.is_sales_credit_memo_item AS is_sales_credit_memo_item,
  ar_insights_final.is_cash_collection_item AS is_cash_collection_item,
  ar_insights_final.is_settled_sales_invoice AS is_settled_sales_invoice,
  ar_insights_final.is_dso_eligible_cleared_invoice AS is_dso_eligible_cleared_invoice,
  ar_insights_final.is_reversal_related AS is_reversal_related,
  ar_insights_final.is_exchange_rate_missing AS is_exchange_rate_missing,
  ar_insights_final.local_currency_hwaer AS local_currency_hwaer,
  ar_insights_final.currency_waers AS currency_waers,
  ar_insights_final.local_to_target_exchange_rate_ukurs AS local_to_target_exchange_rate_ukurs,
  ar_insights_final.doc_to_target_exchange_rate_ukurs AS doc_to_target_exchange_rate_ukurs,
  ar_insights_final.signed_amount_in_local_currency_dmbtr AS signed_amount_in_local_currency_dmbtr,
  ar_insights_final.signed_amount_in_document_currency_wrbtr AS signed_amount_in_document_currency_wrbtr,
  ar_insights_final.signed_amount_in_target_currency AS signed_amount_in_target_currency,
  ar_insights_final.open_receivables_amount_target_currency AS open_receivables_amount_target_currency,
  ar_insights_final.open_not_yet_due_amount_target_currency AS open_not_yet_due_amount_target_currency,
  ar_insights_final.overdue_receivables_amount_target_currency AS overdue_receivables_amount_target_currency,
  ar_insights_final.aging_bucket_1_amount_target_currency AS aging_bucket_1_amount_target_currency,
  ar_insights_final.aging_bucket_2_amount_target_currency AS aging_bucket_2_amount_target_currency,
  ar_insights_final.aging_bucket_3_amount_target_currency AS aging_bucket_3_amount_target_currency,
  ar_insights_final.aging_bucket_4_amount_target_currency AS aging_bucket_4_amount_target_currency,
  ar_insights_final.doubtful_receivables_amount_target_currency AS doubtful_receivables_amount_target_currency,
  ar_insights_final.reclassified_doubtful_amount_target_currency AS reclassified_doubtful_amount_target_currency,
  ar_insights_final.bad_debt_provision_amount_target_currency AS bad_debt_provision_amount_target_currency,
  ar_insights_final.cleared_on_or_before_due_date_amount_target_currency AS cleared_on_or_before_due_date_amount_target_currency,
  ar_insights_final.cleared_after_due_date_amount_target_currency AS cleared_after_due_date_amount_target_currency,
  ar_insights_final.gross_sales_invoice_amount_target_currency AS gross_sales_invoice_amount_target_currency,
  ar_insights_final.sales_credit_memo_amount_target_currency AS sales_credit_memo_amount_target_currency,
  ar_insights_final.sales_billing_amount_target_currency AS sales_billing_amount_target_currency,
  ar_insights_final.cash_collection_amount_target_currency AS cash_collection_amount_target_currency,
  ar_insights_final.source_last_updated_at AS source_last_updated_at,
  ar_insights_final.bq_loaded_at AS bq_loaded_at
FROM ar_insights_final
`
);
