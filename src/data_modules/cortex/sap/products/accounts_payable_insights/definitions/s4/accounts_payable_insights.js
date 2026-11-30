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

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const filters = tableConfig.filters || {};
const referenceDateExpr = filters.reference_date
  ? `DATE('${sql_helper.escapeSqlStringLiteral(filters.reference_date)}')`
  : "CURRENT_DATE()";
const upcomingDueDays = sql_helper.resolveFiniteNumber(filters.upcoming_due_days, 14);
const doubtfulDaysThreshold = sql_helper.resolveFiniteNumber(filters.doubtful_days_threshold, 90);
const leadingLedger = sql_helper.escapeSqlStringLiteral(filters.leading_ledger || "0L");
const exchangeRateType = sql_helper.escapeSqlStringLiteral(filters.exchange_rate_type || "M");
const targetCurrenciesList = sql_helper.formatFilterArray(
  Array.isArray(filters.target_currencies) && filters.target_currencies.length > 0
    ? filters.target_currencies
    : ["USD", "EUR"]
);
const parkedStatusesList = sql_helper.formatFilterArray(
  Array.isArray(filters.parked_invoice_statuses) && filters.parked_invoice_statuses.length > 0
    ? filters.parked_invoice_statuses
    : ["A", "B"]
);
const normalizeUpperFilterList = (values, defaults) => {
  const cleaned = Array.isArray(values)
    ? values.map((v) => String(v ?? "").trim().toUpperCase()).filter(Boolean)
    : [];
  return sql_helper.formatFilterArray(cleaned.length > 0 ? cleaned : defaults);
};
const normalizeTrimmedFilterList = (values, defaults) => {
  const cleaned = Array.isArray(values)
    ? values.map((v) => String(v ?? "").trim()).filter(Boolean)
    : [];
  return sql_helper.formatFilterArray(cleaned.length > 0 ? cleaned : defaults);
};
const purchaseExcludedDocTypesList = normalizeUpperFilterList(
  filters.purchase_excluded_document_types,
  ["ZP", "KZ", "ZV"]
);
const salesRelatedPostingKeysList = normalizeTrimmedFilterList(
  filters.sales_related_posting_keys,
  ["21", "22", "31", "32"]
);
const invoiceDocTypesList = normalizeUpperFilterList(
  filters.invoice_document_types,
  ["RE", "KR", "KG", "RN", "KN"]
);

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "company_code_bukrs",
    "accounting_document_belnr",
    "fiscal_year_gjahr",
    "line_item_buzei",
    "record_source_type",
    "target_currency"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  target_currencies AS (
    SELECT DISTINCT target_currency
    FROM UNNEST([${targetCurrenciesList}]) AS target_currency
  ),

  dedup_vendors AS (
    SELECT
      client_mandt,
      account_number_of_vendor_or_creditor_lifnr,
      name1_name1,
      country_key_land1,
      vendor_account_group_ktokk
    FROM (
      SELECT
        vendors.client_mandt,
        vendors.account_number_of_vendor_or_creditor_lifnr,
        vendors.name1_name1,
        vendors.country_key_land1,
        vendors.vendor_account_group_ktokk,
        ROW_NUMBER() OVER (
          PARTITION BY vendors.client_mandt, vendors.account_number_of_vendor_or_creditor_lifnr
          ORDER BY vendors.valid_to_date_date_to DESC
        ) AS row_num
      FROM ${ctx.ref(moduleConfig.sources.sapVendors.datasetId, "vendors")} AS vendors
      WHERE COALESCE(TRIM(vendors.version_id_for_international_addresses_nation), '') = ''
    )
    WHERE row_num = 1
  ),

  dedup_exchange_rates AS (
    SELECT
      client_mandt,
      exchange_rate_type_kurst,
      from_currency_fcurr,
      to_currency_tcurr,
      conv_date,
      exchange_rate_ukurs
    FROM (
      SELECT
        fx.client_mandt,
        COALESCE(NULLIF(TRIM(fx.exchange_rate_type_kurst), ''), 'M') AS exchange_rate_type_kurst,
        NULLIF(TRIM(fx.from_currency_fcurr), '') AS from_currency_fcurr,
        NULLIF(TRIM(fx.to_currency_tcurr), '') AS to_currency_tcurr,
        fx.conv_date,
        fx.exchange_rate_ukurs,
        ROW_NUMBER() OVER (
          PARTITION BY
            fx.client_mandt,
            COALESCE(NULLIF(TRIM(fx.exchange_rate_type_kurst), ''), 'M'),
            NULLIF(TRIM(fx.from_currency_fcurr), ''),
            NULLIF(TRIM(fx.to_currency_tcurr), ''),
            fx.conv_date
          ORDER BY
            IF(NULLIF(TRIM(fx.exchange_rate_type_kurst), '') IS NOT NULL, 0, 1) ASC,
            fx.source_last_updated_at DESC
        ) AS row_num
      FROM ${ctx.ref(moduleConfig.sources.sapCurrencyConversion.datasetId, "exchange_rates")} AS fx
      WHERE NULLIF(TRIM(fx.from_currency_fcurr), '') IS NOT NULL
        AND NULLIF(TRIM(fx.to_currency_tcurr), '') IS NOT NULL
        AND COALESCE(NULLIF(TRIM(fx.exchange_rate_type_kurst), ''), 'M') = '${exchangeRateType}'
    )
    WHERE row_num = 1
  ),

  po_history_by_matdoc AS (
    SELECT
      po_history.client_mandt,
      po_history.material_document_belnr,
      po_history.material_document_year_gjahr,
      MIN(NULLIF(TRIM(po_history.purchasing_document_ebeln), '')) AS purchasing_document_ebeln
    FROM ${ctx.ref(moduleConfig.sources.sapPurchasingDocuments.datasetId, "purchasing_documents_history")} AS po_history
    WHERE po_history.transaction_event_type_vgabe = '1'
      AND COALESCE(LTRIM(TRIM(po_history.purchasing_document_ebeln), '0'), '') != ''
    GROUP BY
      po_history.client_mandt,
      po_history.material_document_belnr,
      po_history.material_document_year_gjahr
  ),

  mm_po_by_invoice AS (
    SELECT
      vi_items.client_mandt,
      vi_items.invoice_document_number_belnr,
      vi_items.fiscal_year_gjahr,
      MIN(NULLIF(TRIM(vi_items.purchasing_document_number_ebeln), '')) AS purchasing_document_ebeln
    FROM ${ctx.ref(moduleConfig.sources.sapVendorInvoices.datasetId, "vendor_invoice_items")} AS vi_items
    WHERE COALESCE(LTRIM(TRIM(vi_items.purchasing_document_number_ebeln), '0'), '') != ''
    GROUP BY
      vi_items.client_mandt,
      vi_items.invoice_document_number_belnr,
      vi_items.fiscal_year_gjahr
  ),

  s4_ap_aggregated AS (
    SELECT
      ap.client_rclnt AS client_mandt,
      ap.company_code_rbukrs AS company_code_bukrs,
      ap.document_number_belnr AS accounting_document_belnr,
      ap.fiscal_year_gjahr,
      IF(
        COALESCE(LTRIM(TRIM(ap.line_item_buzei), '0'), '') = '',
        ap.line_item_docln,
        ap.line_item_buzei
      ) AS line_item_buzei,
      LOGICAL_OR(COALESCE(LTRIM(TRIM(ap.line_item_buzei), '0'), '') != '') AS is_entry_view_line,
      MAX(NULLIF(TRIM(ap.vendor_lifnr), '')) AS vendor_lifnr,
      MAX(NULLIF(TRIM(ap.document_type_blart), '')) AS document_type_blart,
      MAX(ap.document_status_bstat) AS document_status_bstat,
      MAX(NULLIF(TRIM(ap.posting_key_bschl), '')) AS posting_key_bschl,
      MAX(NULLIF(TRIM(ap.debit_credit_indicator_drcrk), '')) AS debit_credit_indicator_drcrk,
      MAX(NULLIF(TRIM(ap.reference_procedure_awtyp), '')) AS reference_procedure_awtyp,
      MAX(NULLIF(TRIM(ap.reference_document_awref), '')) AS reference_document_awref,
      MAX(NULLIF(TRIM(ap.reference_org_unit_aworg), '')) AS reference_org_unit_aworg,
      MAX(NULLIF(TRIM(ap.special_gl_indicator_umskz), '')) AS special_gl_indicator_umskz,
      MAX(NULLIF(TRIM(ap.account_number_racct), '')) AS general_ledger_account_hkont,
      MAX(NULLIF(TRIM(ap.terms_of_payment_zterm), '')) AS payment_terms_zterm,
      MAX(NULLIF(TRIM(ap.payment_block_zlspr), '')) AS payment_block_key_zlspr,
      MAX(NULLIF(TRIM(ap.payment_method_zlsch), '')) AS payment_method_zlsch,
      MAX(
        IF(
          COALESCE(LTRIM(TRIM(ap.invoice_reference_rebzg), '0'), '') = '',
          CAST(NULL AS STRING),
          TRIM(ap.invoice_reference_rebzg)
        )
      ) AS invoice_reference_rebzg,
      IF(
        MAX(ap.clearing_date_augdt) <= DATE '1900-01-01'
          OR COALESCE(LTRIM(TRIM(MAX(NULLIF(TRIM(ap.clearing_document_augbl), ''))), '0'), '') = '',
        CAST(NULL AS STRING),
        MAX(NULLIF(TRIM(ap.clearing_document_augbl), ''))
      ) AS clearing_document_augbl,
      IF(
        MAX(ap.clearing_date_augdt) <= DATE '1900-01-01'
          OR COALESCE(LTRIM(TRIM(MAX(NULLIF(TRIM(ap.clearing_document_augbl), ''))), '0'), '') = '',
        CAST(NULL AS DATE),
        MAX(ap.clearing_date_augdt)
      ) AS clearing_date_augdt,
      MAX(
        IF(
          COALESCE(LTRIM(TRIM(ap.purchasing_document_ebeln), '0'), '') = '',
          CAST(NULL AS STRING),
          TRIM(ap.purchasing_document_ebeln)
        )
      ) AS purchasing_document_ebeln,
      MAX(ap.posting_date_budat) AS posting_date_budat,
      MAX(ap.document_date_bldat) AS document_date_bldat,
      IF(
        MAX(ap.baseline_payment_date_zfbdt) <= DATE '1900-01-01',
        CAST(NULL AS DATE),
        MAX(ap.baseline_payment_date_zfbdt)
      ) AS baseline_date_zfbdt,
      IF(
        MAX(ap.net_due_date_netdt) <= DATE '1900-01-01',
        CAST(NULL AS DATE),
        MAX(ap.net_due_date_netdt)
      ) AS net_due_date_netdt,
      MAX(ap.days_1_zbd1t) AS cash_discount_days_1_zbd1t,
      MAX(ap.days_2_zbd2t) AS cash_discount_days_2_zbd2t,
      MAX(ap.days_net_zbd3t) AS net_payment_terms_period_zbd3t,
      MAX(ap.cash_discount_percent_1_zbd1p) AS cash_discount_percentage_1_zbd1p,
      MAX(ap.cash_discount_percent_2_zbd2p) AS cash_discount_percentage_2_zbd2p,
      MAX(NULLIF(TRIM(ap.period_year_fiscyearper), '')) AS period_year_fiscyearper,
      MAX(NULLIF(TRIM(ap.company_code_currency_rhcur), '')) AS local_currency_hwaer,
      COALESCE(
        MAX(NULLIF(TRIM(ap.transaction_currency_rwcur), '')),
        MAX(NULLIF(TRIM(ap.balance_transaction_currency_rtcur), ''))
      ) AS currency_waers,
      SUM(-1 * COALESCE(ap.amount_in_company_code_currency_hsl, 0)) AS signed_amount_in_local_currency_dmbtr,
      CASE
        WHEN MAX(NULLIF(TRIM(ap.transaction_currency_rwcur), '')) IS NOT NULL
          THEN SUM(-1 * COALESCE(ap.amount_in_transaction_currency_wsl, 0))
        WHEN MAX(NULLIF(TRIM(ap.balance_transaction_currency_rtcur), '')) IS NOT NULL
          THEN SUM(-1 * COALESCE(ap.amount_in_balance_transaction_currency_tsl, 0))
        ELSE SUM(-1 * COALESCE(ap.amount_in_transaction_currency_wsl, 0))
      END AS signed_amount_in_document_currency_wrbtr,
      SUM(COALESCE(ap.amount_in_company_code_currency_hsl, 0)) AS raw_hsl_sum,
      CASE
        WHEN MAX(NULLIF(TRIM(ap.transaction_currency_rwcur), '')) IS NOT NULL
          THEN SUM(COALESCE(ap.amount_in_transaction_currency_wsl, 0))
        WHEN MAX(NULLIF(TRIM(ap.balance_transaction_currency_rtcur), '')) IS NOT NULL
          THEN SUM(COALESCE(ap.amount_in_balance_transaction_currency_tsl, 0))
        ELSE SUM(COALESCE(ap.amount_in_transaction_currency_wsl, 0))
      END AS raw_wsl_sum,
      MAX(ap.source_last_updated_at) AS source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapAccountsPayable.datasetId, "accounts_payable")} AS ap
    WHERE COALESCE(TRIM(ap.ledger_rldnr), '${leadingLedger}') = '${leadingLedger}'
      AND COALESCE(TRIM(ap.document_status_bstat), '') = ''
      AND COALESCE(TRIM(ap.is_reversed_xreversed), '') = ''
      AND COALESCE(TRIM(ap.is_reversing_another_item_xreversing), '') = ''
      AND (
        COALESCE(LTRIM(TRIM(ap.line_item_buzei), '0'), '') != ''
        OR NULLIF(TRIM(ap.line_item_docln), '') IS NOT NULL
      )
    GROUP BY
      ap.client_rclnt,
      ap.company_code_rbukrs,
      ap.document_number_belnr,
      ap.fiscal_year_gjahr,
      IF(
        COALESCE(LTRIM(TRIM(ap.line_item_buzei), '0'), '') = '',
        ap.line_item_docln,
        ap.line_item_buzei
      )
  ),

  resolved_fi_subledger_base AS (
    SELECT
      ap.client_mandt,
      ap.company_code_bukrs,
      ap.accounting_document_belnr,
      ap.fiscal_year_gjahr,
      ap.line_item_buzei,
      ap.is_entry_view_line,
      ap.vendor_lifnr,
      COALESCE(ap.document_type_blart, NULLIF(TRIM(bkpf_hdr.document_type_blart), '')) AS document_type_blart,
      ap.document_status_bstat,
      COALESCE(ap.posting_key_bschl, NULLIF(TRIM(bseg_item.posting_key_bschl), '')) AS posting_key_bschl,
      COALESCE(
        NULLIF(TRIM(bseg_item.debit_credit_indicator_shkzg), ''),
        CASE
          WHEN ap.raw_hsl_sum < 0 THEN 'H'
          WHEN ap.raw_hsl_sum > 0 THEN 'S'
          WHEN ap.raw_wsl_sum < 0 THEN 'H'
          WHEN ap.raw_wsl_sum > 0 THEN 'S'
          ELSE ap.debit_credit_indicator_drcrk
        END
      ) AS debit_credit_indicator_shkzg,
      COALESCE(ap.special_gl_indicator_umskz, NULLIF(TRIM(bseg_item.special_g_l_ind_umskz), '')) AS special_gl_indicator_umskz,
      COALESCE(
        ap.invoice_reference_rebzg,
        IF(
          COALESCE(LTRIM(TRIM(bseg_item.invoice_reference_rebzg), '0'), '') = '',
          CAST(NULL AS STRING),
          TRIM(bseg_item.invoice_reference_rebzg)
        )
      ) AS invoice_reference_rebzg,
      ap.general_ledger_account_hkont,
      COALESCE(ap.payment_terms_zterm, NULLIF(TRIM(bseg_item.payment_terms_zterm), '')) AS payment_terms_zterm,
      COALESCE(ap.payment_block_key_zlspr, NULLIF(TRIM(bseg_item.payment_block_zlspr), '')) AS payment_block_key_zlspr,
      COALESCE(ap.payment_method_zlsch, NULLIF(TRIM(bseg_item.payment_method_zlsch), '')) AS payment_method_zlsch,
      ap.clearing_document_augbl,
      ap.clearing_date_augdt,
      COALESCE(
        ap.purchasing_document_ebeln,
        IF(
          COALESCE(LTRIM(TRIM(bseg_item.purchasing_document_ebeln), '0'), '') = '',
          CAST(NULL AS STRING),
          TRIM(bseg_item.purchasing_document_ebeln)
        ),
        mm_po_by_invoice.purchasing_document_ebeln,
        po_history_by_matdoc.purchasing_document_ebeln
      ) AS purchasing_document_ebeln,
      bkpf_hdr.reference_document_number_xblnr AS reference_document_xblnr,
      COALESCE(NULLIF(TRIM(bkpf_hdr.reference_procedure_awtyp), ''), ap.reference_procedure_awtyp) AS reference_procedure_awtyp,
      COALESCE(
        NULLIF(TRIM(bkpf_hdr.object_key_awkey), ''),
        CASE
          WHEN ap.reference_document_awref IS NOT NULL THEN CONCAT(
            ap.reference_document_awref,
            COALESCE(
              ap.reference_org_unit_aworg,
              CASE
                WHEN COALESCE(
                  NULLIF(TRIM(bkpf_hdr.reference_procedure_awtyp), ''),
                  ap.reference_procedure_awtyp
                ) IN ('RMRP', 'MKPF') THEN COALESCE(TRIM(ap.fiscal_year_gjahr), '')
                ELSE ''
              END
            )
          )
          ELSE CAST(NULL AS STRING)
        END
      ) AS reference_key_awkey,
      ap.posting_date_budat,
      ap.document_date_bldat,
      COALESCE(
        ap.baseline_date_zfbdt,
        IF(
          bseg_item.baseline_payment_dte_zfbdt <= DATE '1900-01-01',
          CAST(NULL AS DATE),
          bseg_item.baseline_payment_dte_zfbdt
        )
      ) AS baseline_date_zfbdt,
      ap.net_due_date_netdt,
      COALESCE(NULLIF(ap.cash_discount_days_1_zbd1t, 0), bseg_item.days_1_zbd1t, ap.cash_discount_days_1_zbd1t) AS cash_discount_days_1_zbd1t,
      COALESCE(NULLIF(ap.cash_discount_days_2_zbd2t, 0), bseg_item.days_2_zbd2t, ap.cash_discount_days_2_zbd2t) AS cash_discount_days_2_zbd2t,
      COALESCE(NULLIF(ap.net_payment_terms_period_zbd3t, 0), bseg_item.days_net_zbd3t, ap.net_payment_terms_period_zbd3t) AS net_payment_terms_period_zbd3t,
      COALESCE(NULLIF(ap.cash_discount_percentage_1_zbd1p, 0), bseg_item.disc_percent_1_zbd1p, ap.cash_discount_percentage_1_zbd1p) AS cash_discount_percentage_1_zbd1p,
      COALESCE(NULLIF(ap.cash_discount_percentage_2_zbd2p, 0), bseg_item.disc_percent_2_zbd2p, ap.cash_discount_percentage_2_zbd2p) AS cash_discount_percentage_2_zbd2p,
      ap.period_year_fiscyearper,
      NULLIF(TRIM(bkpf_hdr.posting_period_monat), '') AS bkpf_posting_period_monat,
      COALESCE(ap.local_currency_hwaer, NULLIF(TRIM(bkpf_hdr.local_currency_hwaer), '')) AS local_currency_hwaer,
      COALESCE(ap.currency_waers, NULLIF(TRIM(bkpf_hdr.currency_key_waers), '')) AS currency_waers,
      ap.signed_amount_in_local_currency_dmbtr,
      ap.signed_amount_in_document_currency_wrbtr,
      ABS(NULLIF(bseg_item.cd_base_skfbt, 0)) AS explicit_skfbt,
      ABS(COALESCE(bseg_item.cd_amount_wskto, 0)) AS own_cash_discount_taken_amount_document_currency_wskto,
      bseg_item.w_o_cash_dscnt_xskrl AS bseg_w_o_cash_dscnt_xskrl,
      bseg_item.sales_related_xumsw AS bseg_sales_related_xumsw,
      bseg_item.payment_transaction_xzahl AS bseg_payment_transaction_xzahl,
      bseg_item.indicator_transfer_posting_from_down_payment_xuman AS bseg_xuman,
      ap.source_last_updated_at
    FROM s4_ap_aggregated AS ap
    LEFT JOIN ${ctx.ref(moduleConfig.sources.sapAccountingDocuments.datasetId, "accounting_documents_header")} AS bkpf_hdr
      ON ap.client_mandt = bkpf_hdr.client_mandt
      AND ap.company_code_bukrs = bkpf_hdr.company_code_bukrs
      AND ap.accounting_document_belnr = bkpf_hdr.document_number_belnr
      AND ap.fiscal_year_gjahr = bkpf_hdr.fiscal_year_gjahr
    LEFT JOIN ${ctx.ref(moduleConfig.sources.sapAccountingDocuments.datasetId, "accounting_documents_item")} AS bseg_item
      ON ap.client_mandt = bseg_item.client_mandt
      AND ap.company_code_bukrs = bseg_item.company_code_bukrs
      AND ap.accounting_document_belnr = bseg_item.document_number_belnr
      AND ap.fiscal_year_gjahr = bseg_item.fiscal_year_gjahr
      AND ap.line_item_buzei = bseg_item.line_item_buzei
      AND ap.is_entry_view_line
    LEFT JOIN po_history_by_matdoc
      ON ap.client_mandt = po_history_by_matdoc.client_mandt
      AND COALESCE(NULLIF(TRIM(bkpf_hdr.reference_procedure_awtyp), ''), ap.reference_procedure_awtyp) = 'MKPF'
      AND COALESCE(
        NULLIF(TRIM(SUBSTR(bkpf_hdr.object_key_awkey, 1, 10)), ''),
        ap.reference_document_awref
      ) = po_history_by_matdoc.material_document_belnr
      AND COALESCE(
        NULLIF(TRIM(SUBSTR(bkpf_hdr.object_key_awkey, 11, 4)), ''),
        NULLIF(SUBSTR(ap.reference_org_unit_aworg, 1, 4), ''),
        ap.fiscal_year_gjahr
      ) = po_history_by_matdoc.material_document_year_gjahr
    LEFT JOIN mm_po_by_invoice
      ON ap.client_mandt = mm_po_by_invoice.client_mandt
      AND COALESCE(NULLIF(TRIM(bkpf_hdr.reference_procedure_awtyp), ''), ap.reference_procedure_awtyp) = 'RMRP'
      AND COALESCE(
        NULLIF(TRIM(SUBSTR(bkpf_hdr.object_key_awkey, 1, 10)), ''),
        ap.reference_document_awref
      ) = mm_po_by_invoice.invoice_document_number_belnr
      AND COALESCE(
        NULLIF(TRIM(SUBSTR(bkpf_hdr.object_key_awkey, 11, 4)), ''),
        NULLIF(SUBSTR(ap.reference_org_unit_aworg, 1, 4), ''),
        ap.fiscal_year_gjahr
      ) = mm_po_by_invoice.fiscal_year_gjahr
    WHERE COALESCE(TRIM(bkpf_hdr.document_status_bstat), '') = ''
      AND COALESCE(TRIM(bkpf_hdr.reversal_flag_xstov), '') = ''
      AND COALESCE(TRIM(bkpf_hdr.reversed_with_stblg), '') = ''
  ),

  raw_fi_subledger_lines_base AS (
    SELECT
      rfs.client_mandt,
      rfs.company_code_bukrs,
      rfs.accounting_document_belnr,
      rfs.fiscal_year_gjahr,
      rfs.line_item_buzei,
      'FI_SUBLEDGER' AS record_source_type,
      rfs.vendor_lifnr,
      rfs.document_type_blart,
      rfs.document_status_bstat,
      rfs.posting_key_bschl,
      rfs.debit_credit_indicator_shkzg,
      rfs.special_gl_indicator_umskz,
      CASE
        WHEN COALESCE(TRIM(rfs.bseg_sales_related_xumsw), '') = 'X' THEN 'X'
        WHEN COALESCE(TRIM(rfs.bseg_sales_related_xumsw), '') = ''
          AND COALESCE(rfs.special_gl_indicator_umskz, '') = ''
          AND COALESCE(TRIM(rfs.bseg_payment_transaction_xzahl), '') != 'X'
          AND COALESCE(TRIM(rfs.bseg_xuman), '') != 'X'
          AND UPPER(COALESCE(TRIM(rfs.document_type_blart), '')) NOT IN (${purchaseExcludedDocTypesList})
          AND (
            TRIM(rfs.posting_key_bschl) IN (${salesRelatedPostingKeysList})
            OR (
              rfs.is_entry_view_line
              AND rfs.bseg_sales_related_xumsw IS NULL
              AND rfs.posting_key_bschl IS NULL
              AND (
                rfs.reference_procedure_awtyp = 'RMRP'
                OR UPPER(COALESCE(TRIM(rfs.document_type_blart), '')) IN (${invoiceDocTypesList})
              )
            )
          )
          THEN 'X'
        ELSE rfs.bseg_sales_related_xumsw
      END AS sales_related_xumsw,
      rfs.general_ledger_account_hkont,
      rfs.payment_terms_zterm,
      rfs.payment_block_key_zlspr,
      rfs.payment_method_zlsch,
      rfs.clearing_document_augbl,
      rfs.clearing_date_augdt,
      rfs.purchasing_document_ebeln,
      rfs.reference_document_xblnr,
      rfs.reference_key_awkey,
      CAST(NULL AS STRING) AS invoice_document_number_belnr,
      CAST(NULL AS STRING) AS invoice_receipt_status_rbstat,
      rfs.posting_date_budat,
      rfs.document_date_bldat,
      rfs.baseline_date_zfbdt,
      COALESCE(
        rfs.net_due_date_netdt,
        DATE_ADD(
          COALESCE(rfs.baseline_date_zfbdt, rfs.document_date_bldat, rfs.posting_date_budat),
          INTERVAL CAST(
            CASE
              WHEN rfs.debit_credit_indicator_shkzg = 'S'
                AND rfs.invoice_reference_rebzg IS NULL
                THEN 0
              WHEN COALESCE(rfs.net_payment_terms_period_zbd3t, 0) > 0 THEN rfs.net_payment_terms_period_zbd3t
              WHEN COALESCE(rfs.cash_discount_days_2_zbd2t, 0) > 0 THEN rfs.cash_discount_days_2_zbd2t
              WHEN COALESCE(rfs.cash_discount_days_1_zbd1t, 0) > 0 THEN rfs.cash_discount_days_1_zbd1t
              ELSE 0
            END AS INT64
          ) DAY
        )
      ) AS net_due_date,
      CASE
        WHEN COALESCE(rfs.cash_discount_days_1_zbd1t, 0) > 0
          OR COALESCE(rfs.cash_discount_percentage_1_zbd1p, 0) > 0
          THEN DATE_ADD(
            COALESCE(rfs.baseline_date_zfbdt, rfs.document_date_bldat, rfs.posting_date_budat),
            INTERVAL CAST(COALESCE(rfs.cash_discount_days_1_zbd1t, 0) AS INT64) DAY
          )
        ELSE CAST(NULL AS DATE)
      END AS cash_discount_date_1,
      CASE
        WHEN COALESCE(rfs.cash_discount_days_2_zbd2t, 0) > 0
          THEN DATE_ADD(
            COALESCE(rfs.baseline_date_zfbdt, rfs.document_date_bldat, rfs.posting_date_budat),
            INTERVAL CAST(rfs.cash_discount_days_2_zbd2t AS INT64) DAY
          )
        ELSE CAST(NULL AS DATE)
      END AS cash_discount_date_2,
      rfs.cash_discount_days_1_zbd1t,
      rfs.cash_discount_days_2_zbd2t,
      rfs.net_payment_terms_period_zbd3t,
      rfs.cash_discount_percentage_1_zbd1p,
      rfs.cash_discount_percentage_2_zbd2p,
      CASE
        WHEN REGEXP_CONTAINS(rfs.period_year_fiscyearper, r'^[0-9]{7}$')
          AND COALESCE(SAFE_CAST(SUBSTR(rfs.period_year_fiscyearper, 1, 4) AS INT64), 0) > 0
          AND COALESCE(SAFE_CAST(SUBSTR(rfs.period_year_fiscyearper, 5, 3) AS INT64), 0) > 0
          THEN rfs.period_year_fiscyearper
        WHEN COALESCE(SAFE_CAST(TRIM(rfs.fiscal_year_gjahr) AS INT64), 0) > 0
          AND COALESCE(SAFE_CAST(rfs.bkpf_posting_period_monat AS INT64), 0) > 0
          THEN CONCAT(TRIM(rfs.fiscal_year_gjahr), LPAD(rfs.bkpf_posting_period_monat, 3, '0'))
        ELSE CAST(NULL AS STRING)
      END AS fiscal_year_period,
      rfs.local_currency_hwaer,
      rfs.currency_waers,
      rfs.signed_amount_in_local_currency_dmbtr,
      rfs.signed_amount_in_document_currency_wrbtr,
      rfs.explicit_skfbt,
      rfs.bseg_w_o_cash_dscnt_xskrl,
      rfs.own_cash_discount_taken_amount_document_currency_wskto,
      rfs.source_last_updated_at
    FROM resolved_fi_subledger_base AS rfs
  ),

  raw_fi_subledger_lines AS (
    SELECT
      rfsb.* EXCEPT (
        explicit_skfbt,
        bseg_w_o_cash_dscnt_xskrl,
        own_cash_discount_taken_amount_document_currency_wskto,
        source_last_updated_at
      ),
      COALESCE(
        rfsb.explicit_skfbt,
        CASE
          WHEN rfsb.debit_credit_indicator_shkzg = 'H'
            AND rfsb.sales_related_xumsw = 'X'
            AND COALESCE(TRIM(rfsb.bseg_w_o_cash_dscnt_xskrl), '') != 'X'
            AND (
              COALESCE(rfsb.cash_discount_percentage_1_zbd1p, 0) > 0
              OR COALESCE(rfsb.cash_discount_percentage_2_zbd2p, 0) > 0
            )
            THEN ABS(COALESCE(rfsb.signed_amount_in_document_currency_wrbtr, 0))
          ELSE CAST(0 AS NUMERIC)
        END
      ) AS cash_discount_eligible_amount_document_currency_skfbt,
      rfsb.own_cash_discount_taken_amount_document_currency_wskto,
      rfsb.source_last_updated_at
    FROM raw_fi_subledger_lines_base AS rfsb
  ),

  clearing_discount_by_augbl AS (
    SELECT
      fsl.client_mandt,
      fsl.company_code_bukrs,
      fsl.vendor_lifnr,
      fsl.clearing_document_augbl,
      fsl.clearing_date_augdt,
      fsl.currency_waers,
      SUM(
        CASE
          WHEN fsl.debit_credit_indicator_shkzg = 'S'
            AND COALESCE(TRIM(fsl.sales_related_xumsw), '') = ''
            THEN fsl.own_cash_discount_taken_amount_document_currency_wskto
          ELSE 0
        END
      ) AS payment_side_wskto,
      SUM(
        CASE
          WHEN fsl.debit_credit_indicator_shkzg = 'H'
            AND fsl.sales_related_xumsw = 'X'
            AND COALESCE(fsl.own_cash_discount_taken_amount_document_currency_wskto, 0) > 0
            THEN fsl.own_cash_discount_taken_amount_document_currency_wskto
          ELSE 0
        END
      ) AS total_invoice_own_wskto,
      SUM(
        CASE
          WHEN fsl.debit_credit_indicator_shkzg = 'H'
            AND fsl.sales_related_xumsw = 'X'
            AND fsl.cash_discount_eligible_amount_document_currency_skfbt > 0
            AND COALESCE(fsl.own_cash_discount_taken_amount_document_currency_wskto, 0) = 0
            THEN
              fsl.cash_discount_eligible_amount_document_currency_skfbt * (
                CASE
                  WHEN fsl.clearing_date_augdt <= COALESCE(fsl.cash_discount_date_1, fsl.baseline_date_zfbdt, fsl.document_date_bldat, fsl.posting_date_budat)
                    AND COALESCE(fsl.cash_discount_percentage_1_zbd1p, 0) > 0
                    THEN fsl.cash_discount_percentage_1_zbd1p
                  WHEN fsl.clearing_date_augdt <= fsl.cash_discount_date_2
                    AND COALESCE(fsl.cash_discount_percentage_2_zbd2p, 0) > 0
                    THEN fsl.cash_discount_percentage_2_zbd2p
                  ELSE 0
                END
              ) / 100
          ELSE 0
        END
      ) AS total_invoice_date_eligible_discount,
      SUM(
        CASE
          WHEN fsl.debit_credit_indicator_shkzg = 'H'
            AND fsl.sales_related_xumsw = 'X'
            AND fsl.cash_discount_eligible_amount_document_currency_skfbt > 0
            AND (
              COALESCE(fsl.cash_discount_percentage_1_zbd1p, 0) > 0
              OR COALESCE(fsl.cash_discount_percentage_2_zbd2p, 0) > 0
            )
            AND COALESCE(fsl.own_cash_discount_taken_amount_document_currency_wskto, 0) = 0
            THEN fsl.cash_discount_eligible_amount_document_currency_skfbt
          ELSE 0
        END
      ) AS total_invoice_eligible_skfbt
    FROM raw_fi_subledger_lines AS fsl
    WHERE COALESCE(TRIM(fsl.clearing_document_augbl), '') != ''
      AND fsl.clearing_date_augdt IS NOT NULL
    GROUP BY
      fsl.client_mandt,
      fsl.company_code_bukrs,
      fsl.vendor_lifnr,
      fsl.clearing_document_augbl,
      fsl.clearing_date_augdt,
      fsl.currency_waers
  ),

  fi_subledger_lines AS (
    SELECT
      fsl.* EXCEPT (own_cash_discount_taken_amount_document_currency_wskto, source_last_updated_at),
      CASE
        WHEN fsl.debit_credit_indicator_shkzg = 'H'
          AND fsl.sales_related_xumsw = 'X'
          AND fsl.clearing_date_augdt IS NOT NULL
          AND fsl.clearing_date_augdt <= ${referenceDateExpr}
          THEN
            CASE
              WHEN COALESCE(fsl.own_cash_discount_taken_amount_document_currency_wskto, 0) > 0
                THEN fsl.own_cash_discount_taken_amount_document_currency_wskto
              WHEN fsl.cash_discount_eligible_amount_document_currency_skfbt > 0
                AND (
                  COALESCE(fsl.cash_discount_percentage_1_zbd1p, 0) > 0
                  OR COALESCE(fsl.cash_discount_percentage_2_zbd2p, 0) > 0
                )
                AND GREATEST(COALESCE(cda.payment_side_wskto, 0) - COALESCE(cda.total_invoice_own_wskto, 0), 0) > 0
                THEN
                  CASE
                    WHEN COALESCE(cda.total_invoice_date_eligible_discount, 0) > 0
                      THEN COALESCE(
                        ROUND(
                          GREATEST(COALESCE(cda.payment_side_wskto, 0) - COALESCE(cda.total_invoice_own_wskto, 0), 0)
                          * SAFE_DIVIDE(
                            fsl.cash_discount_eligible_amount_document_currency_skfbt * (
                              CASE
                                WHEN fsl.clearing_date_augdt <= COALESCE(fsl.cash_discount_date_1, fsl.baseline_date_zfbdt, fsl.document_date_bldat, fsl.posting_date_budat)
                                  AND COALESCE(fsl.cash_discount_percentage_1_zbd1p, 0) > 0
                                  THEN fsl.cash_discount_percentage_1_zbd1p
                                WHEN fsl.clearing_date_augdt <= fsl.cash_discount_date_2
                                  AND COALESCE(fsl.cash_discount_percentage_2_zbd2p, 0) > 0
                                  THEN fsl.cash_discount_percentage_2_zbd2p
                                ELSE 0
                              END
                            ) / 100,
                            NULLIF(cda.total_invoice_date_eligible_discount, 0)
                          ),
                          2
                        ),
                        0
                      )
                    ELSE COALESCE(
                      ROUND(
                        GREATEST(COALESCE(cda.payment_side_wskto, 0) - COALESCE(cda.total_invoice_own_wskto, 0), 0)
                        * SAFE_DIVIDE(
                          fsl.cash_discount_eligible_amount_document_currency_skfbt,
                          NULLIF(cda.total_invoice_eligible_skfbt, 0)
                        ),
                        2
                      ),
                      0
                    )
                  END
              ELSE CAST(0 AS NUMERIC)
            END
        ELSE CAST(0 AS NUMERIC)
      END AS cash_discount_taken_amount_document_currency_wskto,
      fsl.source_last_updated_at
    FROM raw_fi_subledger_lines AS fsl
    LEFT JOIN clearing_discount_by_augbl AS cda
      ON fsl.client_mandt = cda.client_mandt
      AND fsl.company_code_bukrs = cda.company_code_bukrs
      AND fsl.vendor_lifnr = cda.vendor_lifnr
      AND fsl.clearing_document_augbl = cda.clearing_document_augbl
      AND fsl.clearing_date_augdt = cda.clearing_date_augdt
      AND fsl.currency_waers = cda.currency_waers
  ),

  parked_mm_invoices AS (
    SELECT
      vih.client_mandt,
      vih.company_code_bukrs,
      vih.invoice_document_number_belnr AS accounting_document_belnr,
      vih.fiscal_year_gjahr,
      '001' AS line_item_buzei,
      'MM_PARKED_INVOICE' AS record_source_type,
      vih.invoicing_party_lifnr AS vendor_lifnr,
      vih.document_type_blart,
      vih.invoice_status_rbstat AS document_status_bstat,
      CAST(NULL AS STRING) AS posting_key_bschl,
      CASE WHEN COALESCE(vih.invoice_indicator_xrech, 'X') = 'X' THEN 'H' ELSE 'S' END AS debit_credit_indicator_shkzg,
      CAST(NULL AS STRING) AS special_gl_indicator_umskz,
      'X' AS sales_related_xumsw,
      vih.general_ledger_account_hkont,
      vih.terms_payment_key_zterm AS payment_terms_zterm,
      vih.payment_block_key_zlspr,
      vih.payment_method_zlsch,
      CAST(NULL AS STRING) AS clearing_document_augbl,
      CAST(NULL AS DATE) AS clearing_date_augdt,
      NULLIF(TRIM(mm_po_by_invoice.purchasing_document_ebeln), '') AS purchasing_document_ebeln,
      vih.reference_xblnr AS reference_document_xblnr,
      CONCAT(vih.invoice_document_number_belnr, vih.fiscal_year_gjahr) AS reference_key_awkey,
      vih.invoice_document_number_belnr,
      vih.invoice_status_rbstat AS invoice_receipt_status_rbstat,
      vih.posting_date_budat,
      vih.document_date_bldat,
      IF(
        vih.baseline_payment_date_zfbdt <= DATE '1900-01-01',
        CAST(NULL AS DATE),
        vih.baseline_payment_date_zfbdt
      ) AS baseline_date_zfbdt,
      DATE_ADD(
        COALESCE(
          IF(
            vih.baseline_payment_date_zfbdt <= DATE '1900-01-01',
            CAST(NULL AS DATE),
            vih.baseline_payment_date_zfbdt
          ),
          vih.document_date_bldat,
          vih.posting_date_budat
        ),
        INTERVAL CAST(
          CASE
            WHEN COALESCE(vih.discount_days_net_zbd3t, 0) > 0 THEN vih.discount_days_net_zbd3t
            WHEN COALESCE(vih.discount_days2_zbd2t, 0) > 0 THEN vih.discount_days2_zbd2t
            WHEN COALESCE(vih.discount_days1_zbd1t, 0) > 0 THEN vih.discount_days1_zbd1t
            ELSE 0
          END AS INT64
        ) DAY
      ) AS net_due_date,
      CASE
        WHEN COALESCE(vih.discount_days1_zbd1t, 0) > 0
          OR COALESCE(vih.cash_discount_percentage1_zbd1p, 0) > 0
          THEN DATE_ADD(
            COALESCE(
              IF(
                vih.baseline_payment_date_zfbdt <= DATE '1900-01-01',
                CAST(NULL AS DATE),
                vih.baseline_payment_date_zfbdt
              ),
              vih.document_date_bldat,
              vih.posting_date_budat
            ),
            INTERVAL CAST(COALESCE(vih.discount_days1_zbd1t, 0) AS INT64) DAY
          )
        ELSE CAST(NULL AS DATE)
      END AS cash_discount_date_1,
      CASE
        WHEN COALESCE(vih.discount_days2_zbd2t, 0) > 0
          THEN DATE_ADD(
            COALESCE(
              IF(
                vih.baseline_payment_date_zfbdt <= DATE '1900-01-01',
                CAST(NULL AS DATE),
                vih.baseline_payment_date_zfbdt
              ),
              vih.document_date_bldat,
              vih.posting_date_budat
            ),
            INTERVAL CAST(vih.discount_days2_zbd2t AS INT64) DAY
          )
        ELSE CAST(NULL AS DATE)
      END AS cash_discount_date_2,
      vih.discount_days1_zbd1t AS cash_discount_days_1_zbd1t,
      vih.discount_days2_zbd2t AS cash_discount_days_2_zbd2t,
      vih.discount_days_net_zbd3t AS net_payment_terms_period_zbd3t,
      vih.cash_discount_percentage1_zbd1p AS cash_discount_percentage_1_zbd1p,
      vih.cash_discount_percentage2_zbd2p AS cash_discount_percentage_2_zbd2p,
      CAST(NULL AS STRING) AS fiscal_year_period,
      NULLIF(TRIM(companies.currency_code_waers), '') AS local_currency_hwaer,
      COALESCE(
        NULLIF(TRIM(vih.currency_key_waers), ''),
        NULLIF(TRIM(companies.currency_code_waers), '')
      ) AS currency_waers,
      CASE
        WHEN NULLIF(TRIM(vih.currency_key_waers), '') = NULLIF(TRIM(companies.currency_code_waers), '') THEN
          CASE
            WHEN COALESCE(vih.invoice_indicator_xrech, 'X') = 'X' THEN COALESCE(vih.gross_invoice_amount_rmwwr, 0)
            ELSE -1 * COALESCE(vih.gross_invoice_amount_rmwwr, 0)
          END
        ELSE CAST(NULL AS NUMERIC)
      END AS signed_amount_in_local_currency_dmbtr,
      CASE
        WHEN COALESCE(vih.invoice_indicator_xrech, 'X') = 'X' THEN COALESCE(vih.gross_invoice_amount_rmwwr, 0)
        ELSE -1 * COALESCE(vih.gross_invoice_amount_rmwwr, 0)
      END AS signed_amount_in_document_currency_wrbtr,
      GREATEST(
        COALESCE(vih.gross_invoice_amount_rmwwr, 0) - COALESCE(vih.value_added_tax_wmwst1, 0),
        0
      ) AS cash_discount_eligible_amount_document_currency_skfbt,
      CAST(0 AS NUMERIC) AS cash_discount_taken_amount_document_currency_wskto,
      vih.source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapVendorInvoices.datasetId, "vendor_invoice_headers")} AS vih
    LEFT JOIN ${ctx.ref(moduleConfig.sources.sapGlobalSettings.datasetId, "company_codes")} AS companies
      ON vih.client_mandt = companies.client_mandt
      AND vih.company_code_bukrs = companies.company_code_bukrs
    LEFT JOIN mm_po_by_invoice
      ON vih.client_mandt = mm_po_by_invoice.client_mandt
      AND vih.invoice_document_number_belnr = mm_po_by_invoice.invoice_document_number_belnr
      AND vih.fiscal_year_gjahr = mm_po_by_invoice.fiscal_year_gjahr
    WHERE vih.invoice_status_rbstat IN (${parkedStatusesList})
      AND COALESCE(TRIM(vih.reversed_by_document_stblg), '') = ''
      AND (vih.posting_date_budat IS NULL OR vih.posting_date_budat <= ${referenceDateExpr})
  ),

  unioned_lines AS (
    SELECT * FROM fi_subledger_lines
    UNION ALL
    SELECT * FROM parked_mm_invoices
  ),

  distinct_calendar_dates AS (
    SELECT DISTINCT
      ul.client_mandt,
      companies.fiscal_year_variant_periv,
      dt AS calendar_date
    FROM unioned_lines AS ul
    INNER JOIN ${ctx.ref(moduleConfig.sources.sapGlobalSettings.datasetId, "company_codes")} AS companies
      ON ul.client_mandt = companies.client_mandt
      AND ul.company_code_bukrs = companies.company_code_bukrs,
    UNNEST([ul.posting_date_budat, ul.clearing_date_augdt]) AS dt
    WHERE dt IS NOT NULL
      AND companies.fiscal_year_variant_periv IS NOT NULL
  ),

  fiscal_calendar_map AS (
    SELECT
      client_mandt,
      fiscal_year_variant_periv,
      calendar_date,
      resolved_fiscal_year_period
    FROM (
      SELECT
        dcd.client_mandt,
        dcd.fiscal_year_variant_periv,
        dcd.calendar_date,
        COALESCE(
          CASE
            WHEN fyv.calendar_year_xkale = 'X'
              THEN FORMAT_DATE('%Y0%m', dcd.calendar_date)
            WHEN COALESCE(SAFE_CAST(TRIM(CAST(fyvp.posting_period_poper AS STRING)) AS INT64), 0) > 0
              THEN CONCAT(
                CAST(
                  COALESCE(
                    NULLIF(SAFE_CAST(TRIM(CAST(fyvp.year_bdatj AS STRING)) AS INT64), 0),
                    EXTRACT(YEAR FROM dcd.calendar_date)
                  ) + COALESCE(SAFE_CAST(TRIM(CAST(fyvp.year_shift_reljr AS STRING)) AS INT64), 0)
                  AS STRING
                ),
                LPAD(TRIM(CAST(fyvp.posting_period_poper AS STRING)), 3, '0')
              )
          END,
          FORMAT_DATE('%Y0%m', dcd.calendar_date)
        ) AS resolved_fiscal_year_period,
        ROW_NUMBER() OVER (
          PARTITION BY dcd.client_mandt, dcd.fiscal_year_variant_periv, dcd.calendar_date
          ORDER BY
            SAFE_CAST(TRIM(CAST(fyvp.year_bdatj AS STRING)) AS INT64) ASC,
            SAFE_CAST(TRIM(CAST(fyvp.calendar_month_bumon AS STRING)) AS INT64) ASC,
            SAFE_CAST(TRIM(CAST(fyvp.calendar_day_butag AS STRING)) AS INT64) ASC
        ) AS row_num
      FROM distinct_calendar_dates AS dcd
      LEFT JOIN ${ctx.ref(moduleConfig.sources.sapFiscalYearVariants.datasetId, "fiscal_year_variants")} AS fyv
        ON dcd.client_mandt = fyv.client_mandt
        AND dcd.fiscal_year_variant_periv = fyv.fiscal_year_variant_periv
      LEFT JOIN ${ctx.ref(moduleConfig.sources.sapFiscalYearVariants.datasetId, "fiscal_year_variant_periods")} AS fyvp
        ON dcd.client_mandt = fyvp.client_mandt
        AND dcd.fiscal_year_variant_periv = fyvp.fiscal_year_variant_periv
        AND (
          (
            fyv.year_dependent_xjabh = 'X'
            AND SAFE_CAST(TRIM(CAST(fyvp.year_bdatj AS STRING)) AS INT64) IN (
              EXTRACT(YEAR FROM dcd.calendar_date),
              EXTRACT(YEAR FROM dcd.calendar_date) + 1
            )
            AND CONCAT(
              LPAD(TRIM(CAST(fyvp.year_bdatj AS STRING)), 4, '0'),
              LPAD(TRIM(CAST(fyvp.calendar_month_bumon AS STRING)), 2, '0'),
              LPAD(TRIM(CAST(fyvp.calendar_day_butag AS STRING)), 2, '0')
            ) >= FORMAT_DATE('%Y%m%d', dcd.calendar_date)
          )
          OR (
            COALESCE(TRIM(fyv.year_dependent_xjabh), '') != 'X'
            AND COALESCE(SAFE_CAST(TRIM(CAST(fyvp.year_bdatj AS STRING)) AS INT64), 0) = 0
            AND CONCAT(
              LPAD(TRIM(CAST(fyvp.calendar_month_bumon AS STRING)), 2, '0'),
              LPAD(TRIM(CAST(fyvp.calendar_day_butag AS STRING)), 2, '0')
            ) >= FORMAT_DATE('%m%d', dcd.calendar_date)
          )
        )
    )
    WHERE row_num = 1
  ),

  enriched_lines_base AS (
    SELECT
      ul.* EXCEPT (fiscal_year_period, local_currency_hwaer, currency_waers),
      COALESCE(
        NULLIF(TRIM(ul.local_currency_hwaer), ''),
        NULLIF(TRIM(companies.currency_code_waers), '')
      ) AS local_currency_hwaer,
      NULLIF(TRIM(ul.currency_waers), '') AS currency_waers,
      companies.company_text_butxt,
      companies.country_land1 AS company_country_land1,
      companies.fiscal_year_variant_periv,
      dedup_vendors.name1_name1 AS vendor_name_1,
      dedup_vendors.country_key_land1 AS vendor_country_land1,
      dedup_vendors.vendor_account_group_ktokk,
      COALESCE(
        ul.fiscal_year_period,
        posting_fcm.resolved_fiscal_year_period,
        FORMAT_DATE('%Y0%m', ul.posting_date_budat)
      ) AS raw_posting_fiscal_year_period,
      CASE
        WHEN ul.record_source_type = 'FI_SUBLEDGER'
          AND ul.clearing_date_augdt IS NOT NULL
          AND ul.clearing_date_augdt <= ${referenceDateExpr}
          THEN COALESCE(
            clearing_fcm.resolved_fiscal_year_period,
            FORMAT_DATE('%Y0%m', ul.clearing_date_augdt)
          )
        ELSE CAST(NULL AS STRING)
      END AS raw_clearing_fiscal_year_period,
      ${referenceDateExpr} AS reference_date,
      target_currencies.target_currency,
      CASE
        WHEN COALESCE(
          NULLIF(TRIM(ul.local_currency_hwaer), ''),
          NULLIF(TRIM(companies.currency_code_waers), '')
        ) = target_currencies.target_currency
          THEN CAST(1 AS NUMERIC)
        ELSE fx_local.exchange_rate_ukurs
      END AS local_to_target_exchange_rate_ukurs,
      CASE
        WHEN NULLIF(TRIM(ul.currency_waers), '') = target_currencies.target_currency
          THEN CAST(1 AS NUMERIC)
        ELSE fx_doc.exchange_rate_ukurs
      END AS document_to_target_exchange_rate_ukurs,
      CASE
        WHEN ul.record_source_type = 'FI_SUBLEDGER' THEN
          CASE
            WHEN COALESCE(
              NULLIF(TRIM(ul.local_currency_hwaer), ''),
              NULLIF(TRIM(companies.currency_code_waers), '')
            ) = target_currencies.target_currency
              THEN ul.signed_amount_in_local_currency_dmbtr
            ELSE ROUND(ul.signed_amount_in_local_currency_dmbtr * fx_local.exchange_rate_ukurs, 2)
          END
        ELSE
          CASE
            WHEN NULLIF(TRIM(ul.currency_waers), '') = target_currencies.target_currency
              THEN ul.signed_amount_in_document_currency_wrbtr
            ELSE ROUND(ul.signed_amount_in_document_currency_wrbtr * fx_doc.exchange_rate_ukurs, 2)
          END
      END AS signed_amount_target_currency,
      CASE
        WHEN NULLIF(TRIM(ul.currency_waers), '') = target_currencies.target_currency
          THEN ul.cash_discount_eligible_amount_document_currency_skfbt
        ELSE ROUND(ul.cash_discount_eligible_amount_document_currency_skfbt * fx_doc.exchange_rate_ukurs, 2)
      END AS cash_discount_eligible_amount_target_currency,
      CASE
        WHEN ul.record_source_type = 'FI_SUBLEDGER'
          AND ul.debit_credit_indicator_shkzg = 'H'
          AND ul.sales_related_xumsw = 'X'
          AND ul.clearing_date_augdt IS NOT NULL
          AND ul.clearing_date_augdt <= ${referenceDateExpr}
          AND (
            (
              ul.cash_discount_eligible_amount_document_currency_skfbt > 0
              AND (
                COALESCE(ul.cash_discount_percentage_1_zbd1p, 0) > 0
                OR COALESCE(ul.cash_discount_percentage_2_zbd2p, 0) > 0
              )
            )
            OR COALESCE(ul.cash_discount_taken_amount_document_currency_wskto, 0) > 0
          )
          THEN
            CASE
              WHEN NULLIF(TRIM(ul.currency_waers), '') = target_currencies.target_currency
                THEN ul.cash_discount_taken_amount_document_currency_wskto
              ELSE ROUND(ul.cash_discount_taken_amount_document_currency_wskto * fx_doc.exchange_rate_ukurs, 2)
            END
        ELSE CAST(0 AS NUMERIC)
      END AS cash_discount_taken_amount_target_currency,
      CASE
        WHEN ul.record_source_type = 'FI_SUBLEDGER'
          AND ul.debit_credit_indicator_shkzg = 'H'
          AND ul.sales_related_xumsw = 'X'
          AND ul.clearing_date_augdt IS NOT NULL
          AND ul.clearing_date_augdt <= ${referenceDateExpr}
          AND ul.cash_discount_eligible_amount_document_currency_skfbt > 0
          AND (
            COALESCE(ul.cash_discount_percentage_1_zbd1p, 0) > 0
            OR COALESCE(ul.cash_discount_percentage_2_zbd2p, 0) > 0
          )
          THEN COALESCE(
            ROUND(
              ROUND(
                ul.cash_discount_eligible_amount_document_currency_skfbt
                * GREATEST(
                  COALESCE(ul.cash_discount_percentage_1_zbd1p, 0),
                  COALESCE(ul.cash_discount_percentage_2_zbd2p, 0)
                )
                / 100,
                2
              ) * (
                CASE
                  WHEN NULLIF(TRIM(ul.currency_waers), '') = target_currencies.target_currency
                    THEN CAST(1 AS NUMERIC)
                  ELSE fx_doc.exchange_rate_ukurs
                END
              ),
              2
            ),
            CAST(0 AS NUMERIC)
          )
        ELSE CAST(0 AS NUMERIC)
      END AS formulaic_cash_discount_available_amount_target_currency,
      (
        ul.record_source_type = 'FI_SUBLEDGER'
        AND ul.posting_date_budat <= ${referenceDateExpr}
        AND (ul.clearing_date_augdt IS NULL OR ul.clearing_date_augdt > ${referenceDateExpr})
      ) AS is_open_as_of_reference_date,
      (
        ul.record_source_type = 'FI_SUBLEDGER'
        AND ul.clearing_date_augdt IS NOT NULL
        AND ul.clearing_date_augdt <= ${referenceDateExpr}
      ) AS is_cleared_as_of_reference_date,
      (ul.record_source_type = 'MM_PARKED_INVOICE') AS is_parked_invoice
    FROM unioned_lines AS ul
    CROSS JOIN target_currencies
    LEFT JOIN ${ctx.ref(moduleConfig.sources.sapGlobalSettings.datasetId, "company_codes")} AS companies
      ON ul.client_mandt = companies.client_mandt
      AND ul.company_code_bukrs = companies.company_code_bukrs
    LEFT JOIN dedup_vendors
      ON ul.client_mandt = dedup_vendors.client_mandt
      AND ul.vendor_lifnr = dedup_vendors.account_number_of_vendor_or_creditor_lifnr
    LEFT JOIN fiscal_calendar_map AS posting_fcm
      ON ul.client_mandt = posting_fcm.client_mandt
      AND companies.fiscal_year_variant_periv = posting_fcm.fiscal_year_variant_periv
      AND ul.posting_date_budat = posting_fcm.calendar_date
    LEFT JOIN fiscal_calendar_map AS clearing_fcm
      ON ul.client_mandt = clearing_fcm.client_mandt
      AND companies.fiscal_year_variant_periv = clearing_fcm.fiscal_year_variant_periv
      AND ul.clearing_date_augdt = clearing_fcm.calendar_date
    LEFT JOIN dedup_exchange_rates AS fx_local
      ON ul.client_mandt = fx_local.client_mandt
      AND fx_local.exchange_rate_type_kurst = '${exchangeRateType}'
      AND COALESCE(
        NULLIF(TRIM(ul.local_currency_hwaer), ''),
        NULLIF(TRIM(companies.currency_code_waers), '')
      ) = fx_local.from_currency_fcurr
      AND target_currencies.target_currency = fx_local.to_currency_tcurr
      AND ul.posting_date_budat = fx_local.conv_date
    LEFT JOIN dedup_exchange_rates AS fx_doc
      ON ul.client_mandt = fx_doc.client_mandt
      AND fx_doc.exchange_rate_type_kurst = '${exchangeRateType}'
      AND NULLIF(TRIM(ul.currency_waers), '') = fx_doc.from_currency_fcurr
      AND target_currencies.target_currency = fx_doc.to_currency_tcurr
      AND ul.posting_date_budat = fx_doc.conv_date
  ),

  enriched_lines_periods AS (
    -- A clearing on or after the posting date never falls into an earlier period than the
    -- posting: items posted in a special period (013-016) and cleared on or after the posting
    -- date take their posting period as the clearing period.
    SELECT
      elb.* EXCEPT (raw_posting_fiscal_year_period, raw_clearing_fiscal_year_period),
      elb.raw_posting_fiscal_year_period AS fiscal_year_period,
      CASE
        WHEN elb.raw_clearing_fiscal_year_period IS NOT NULL
          AND elb.raw_clearing_fiscal_year_period < elb.raw_posting_fiscal_year_period
          AND elb.clearing_date_augdt >= elb.posting_date_budat
          THEN elb.raw_posting_fiscal_year_period
        ELSE elb.raw_clearing_fiscal_year_period
      END AS clearing_fiscal_year_period
    FROM enriched_lines_base AS elb
  ),

  enriched_lines AS (
    SELECT
      elp.*,
      SUBSTR(elp.fiscal_year_period, 1, 4) AS posting_fiscal_year,
      SUBSTR(elp.fiscal_year_period, 5, 3) AS posting_fiscal_period,
      CASE
        WHEN elp.clearing_fiscal_year_period IS NOT NULL
          THEN SUBSTR(elp.clearing_fiscal_year_period, 1, 4)
        ELSE CAST(NULL AS STRING)
      END AS clearing_fiscal_year,
      CASE
        WHEN elp.clearing_fiscal_year_period IS NOT NULL
          THEN SUBSTR(elp.clearing_fiscal_year_period, 5, 3)
        ELSE CAST(NULL AS STRING)
      END AS clearing_fiscal_period
    FROM enriched_lines_periods AS elp
  )

SELECT
  el.client_mandt,
  el.company_code_bukrs,
  el.accounting_document_belnr,
  el.fiscal_year_gjahr,
  el.line_item_buzei,
  el.record_source_type,
  el.target_currency,
  el.company_text_butxt,
  el.company_country_land1,
  el.fiscal_year_variant_periv,
  el.vendor_lifnr,
  el.vendor_name_1,
  el.vendor_country_land1,
  el.vendor_account_group_ktokk,
  el.document_type_blart,
  el.document_status_bstat,
  el.posting_key_bschl,
  el.debit_credit_indicator_shkzg,
  el.special_gl_indicator_umskz,
  el.sales_related_xumsw,
  el.general_ledger_account_hkont,
  el.payment_terms_zterm,
  el.payment_block_key_zlspr,
  el.payment_method_zlsch,
  el.clearing_document_augbl,
  el.clearing_date_augdt,
  el.purchasing_document_ebeln,
  el.reference_document_xblnr,
  el.reference_key_awkey,
  el.invoice_document_number_belnr,
  el.invoice_receipt_status_rbstat,
  el.posting_date_budat,
  el.document_date_bldat,
  el.baseline_date_zfbdt,
  el.net_due_date,
  el.cash_discount_date_1,
  el.cash_discount_date_2,
  el.cash_discount_days_1_zbd1t,
  el.cash_discount_days_2_zbd2t,
  el.net_payment_terms_period_zbd3t,
  el.cash_discount_percentage_1_zbd1p,
  el.cash_discount_percentage_2_zbd2p,
  el.fiscal_year_period,
  el.posting_fiscal_year,
  el.posting_fiscal_period,
  el.clearing_fiscal_year_period,
  el.clearing_fiscal_year,
  el.clearing_fiscal_period,
  el.reference_date,
  el.local_currency_hwaer,
  el.currency_waers,
  el.local_to_target_exchange_rate_ukurs,
  el.document_to_target_exchange_rate_ukurs,
  el.signed_amount_in_local_currency_dmbtr,
  el.signed_amount_in_document_currency_wrbtr,
  el.signed_amount_target_currency,
  el.cash_discount_eligible_amount_document_currency_skfbt,
  el.cash_discount_eligible_amount_target_currency,
  el.cash_discount_taken_amount_document_currency_wskto,
  el.cash_discount_taken_amount_target_currency,
  el.is_open_as_of_reference_date,
  el.is_cleared_as_of_reference_date,
  (
    el.is_open_as_of_reference_date
    AND el.net_due_date IS NOT NULL
    AND el.reference_date > el.net_due_date
  ) AS is_overdue_as_of_reference_date,
  el.is_parked_invoice,
  (
    el.record_source_type = 'FI_SUBLEDGER'
    AND el.is_open_as_of_reference_date
    AND COALESCE(TRIM(el.payment_block_key_zlspr), '') != ''
  ) AS is_blocked_invoice,
  (
    CASE
      WHEN el.is_open_as_of_reference_date AND el.net_due_date IS NOT NULL
        THEN GREATEST(DATE_DIFF(el.reference_date, el.net_due_date, DAY), 0)
      ELSE 0
    END > ${doubtfulDaysThreshold}
  ) AS is_doubtful_payable,
  CASE
    WHEN el.is_open_as_of_reference_date AND el.net_due_date IS NOT NULL
      THEN GREATEST(DATE_DIFF(el.reference_date, el.net_due_date, DAY), 0)
    ELSE 0
  END AS days_past_due,
  CASE
    WHEN el.is_cleared_as_of_reference_date AND el.clearing_date_augdt >= el.posting_date_budat
      THEN DATE_DIFF(el.clearing_date_augdt, el.posting_date_budat, DAY)
    ELSE CAST(NULL AS INT64)
  END AS days_to_pay,
  CASE
    WHEN el.is_open_as_of_reference_date THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS open_payable_amount_target_currency,
  CASE
    WHEN el.is_open_as_of_reference_date
      AND el.net_due_date IS NOT NULL
      AND el.reference_date > el.net_due_date
      THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS overdue_payable_amount_target_currency,
  CASE
    WHEN el.is_open_as_of_reference_date
      AND (el.net_due_date IS NULL OR el.reference_date <= el.net_due_date)
      THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS future_payable_amount_target_currency,
  CASE
    WHEN el.is_open_as_of_reference_date
      AND el.net_due_date IS NOT NULL
      AND el.net_due_date BETWEEN el.reference_date AND DATE_ADD(el.reference_date, INTERVAL ${upcomingDueDays} DAY)
      THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS upcoming_due_payable_amount_target_currency,
  CASE
    WHEN el.is_open_as_of_reference_date
      AND el.net_due_date IS NOT NULL
      AND DATE_DIFF(el.reference_date, el.net_due_date, DAY) > ${doubtfulDaysThreshold}
      THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS doubtful_payable_amount_target_currency,
  CASE
    WHEN el.record_source_type = 'FI_SUBLEDGER'
      AND el.is_open_as_of_reference_date
      AND COALESCE(TRIM(el.payment_block_key_zlspr), '') != ''
      THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS blocked_invoice_amount_target_currency,
  CASE
    WHEN el.is_parked_invoice THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS parked_invoice_amount_target_currency,
  CASE
    WHEN el.record_source_type = 'FI_SUBLEDGER'
      AND el.sales_related_xumsw = 'X'
      AND UPPER(COALESCE(TRIM(el.document_type_blart), '')) NOT IN (${purchaseExcludedDocTypesList})
      THEN el.signed_amount_target_currency
    ELSE CAST(0 AS NUMERIC)
  END AS net_vendor_credit_purchases_amount_target_currency,
  CASE
    WHEN el.record_source_type = 'FI_SUBLEDGER'
      AND el.debit_credit_indicator_shkzg = 'H'
      AND el.sales_related_xumsw = 'X'
      AND el.is_cleared_as_of_reference_date
      AND (
        (
          el.cash_discount_eligible_amount_target_currency > 0
          AND (
            COALESCE(el.cash_discount_percentage_1_zbd1p, 0) > 0
            OR COALESCE(el.cash_discount_percentage_2_zbd2p, 0) > 0
          )
        )
        OR el.cash_discount_taken_amount_target_currency > 0
      )
      THEN GREATEST(
        el.formulaic_cash_discount_available_amount_target_currency,
        COALESCE(el.cash_discount_taken_amount_target_currency, 0)
      )
    ELSE CAST(0 AS NUMERIC)
  END AS cash_discount_available_amount_target_currency,
  CASE
    WHEN el.record_source_type = 'FI_SUBLEDGER'
      AND el.debit_credit_indicator_shkzg = 'H'
      AND el.sales_related_xumsw = 'X'
      AND el.is_cleared_as_of_reference_date
      AND (
        (
          el.cash_discount_eligible_amount_target_currency > 0
          AND (
            COALESCE(el.cash_discount_percentage_1_zbd1p, 0) > 0
            OR COALESCE(el.cash_discount_percentage_2_zbd2p, 0) > 0
          )
        )
        OR el.cash_discount_taken_amount_target_currency > 0
      )
      THEN GREATEST(
        el.formulaic_cash_discount_available_amount_target_currency
        - COALESCE(el.cash_discount_taken_amount_target_currency, 0),
        0
      )
    ELSE CAST(0 AS NUMERIC)
  END AS cash_discount_lost_amount_target_currency,
  CASE
    WHEN el.record_source_type = 'FI_SUBLEDGER'
      AND el.debit_credit_indicator_shkzg = 'H'
      AND el.sales_related_xumsw = 'X'
      AND el.is_cleared_as_of_reference_date
      AND (el.cash_discount_eligible_amount_target_currency > 0 OR el.cash_discount_taken_amount_target_currency > 0)
      AND (
        (
          COALESCE(el.cash_discount_percentage_1_zbd1p, 0) > 0
          AND el.cash_discount_date_1 IS NOT NULL
          AND el.clearing_date_augdt <= el.cash_discount_date_1
        )
        OR (
          COALESCE(el.cash_discount_percentage_2_zbd2p, 0) > 0
          AND el.cash_discount_date_2 IS NOT NULL
          AND el.clearing_date_augdt <= el.cash_discount_date_2
        )
        OR (
          COALESCE(el.cash_discount_percentage_1_zbd1p, 0) <= 0
          AND COALESCE(el.cash_discount_percentage_2_zbd2p, 0) <= 0
          AND el.cash_discount_taken_amount_target_currency > 0
        )
      )
      THEN TRUE
    ELSE FALSE
  END AS is_settled_within_cash_discount_terms,
  el.source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM enriched_lines AS el
`
);
