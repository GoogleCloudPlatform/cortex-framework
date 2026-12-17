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

/**
 * Accounts receivable helpers for cortex_v6_compatibility.sap.products.finance.
 *
 * The receivable key figures are shared by the ECC and S/4 AccountingDocuments
 * definitions. They are evaluated over the already projected AccountingDocuments
 * columns, so the net due date (NetDueDateCalc) is computed once per row and the
 * local currency amount (AmountInLocalCurrency_DMBTR) is signed and TCURX-shifted
 * exactly once.
 *
 * SAP reference (S/4 CDS P_OpenAccountsReceivables1/3,
 * P_OverdueAccountsReceivables1a/3):
 *   - customer items (KOART 'D') of normal documents (BSTAT '') posted on or before
 *     the key date,
 *   - open: not cleared, or cleared after the key date,
 *   - overdue: net due date before the key date; an item due on the key date is not
 *     overdue.
 * Cleared key figures count sales-related customer items (XUMSW 'X'): invoices and
 * credit memos net against each other, while payments, reclassifications to special
 * G/L and other clearing postings (XUMSW blank) are excluded.
 */

/**
 * Returns the SQL select-list fragment with the receivable key figures.
 *
 * @param {string} alias Alias of the projected AccountingDocuments rows.
 * @param {string} keyDate SQL expression of the key date.
 * @return {string} Comma-separated select-list items (no trailing comma).
 */
function receivableKeyFigures(alias, keyDate = "CURRENT_DATE()") {
  const a = alias;
  const amount = `${a}.AmountInLocalCurrency_DMBTR`;
  const zero = "CAST(0 AS NUMERIC)";
  const netDueDate = `${a}.NetDueDateCalc`;
  const customerItem = `${a}.AccountType_KOART = 'D'
      AND COALESCE(TRIM(${a}.DocumentStatus_BSTAT), '') = ''
      AND ${a}.PostingDateInTheDocument_BUDAT <= ${keyDate}`;
  const openItem = `${customerItem}
      AND (${a}.ClearingDate_AUGDT IS NULL OR ${a}.ClearingDate_AUGDT > ${keyDate})`;
  const clearedSalesItem = `${customerItem}
      AND ${a}.Indicator_SalesRelatedItem_XUMSW = 'X'
      AND ${a}.ClearingDate_AUGDT <= ${keyDate}`;
  return `
  -- Receivable key figures, see includes/cortex_v6_compatibility_receivables.js.
  IF(
    ${openItem}
      AND COALESCE(${netDueDate} >= ${keyDate}, TRUE),
    ${amount}, ${zero}
  ) AS OpenAndNotDue,
  IF(
    ${clearedSalesItem}
      AND ${a}.ClearingDate_AUGDT > ${netDueDate},
    ${amount}, ${zero}
  ) AS ClearedAfterDueDate,
  IF(
    ${clearedSalesItem}
      AND ${a}.ClearingDate_AUGDT <= ${netDueDate},
    ${amount}, ${zero}
  ) AS ClearedOnOrBeforeDueDate,
  IF(
    ${openItem}
      AND ${netDueDate} < ${keyDate},
    ${amount}, ${zero}
  ) AS OpenAndOverdue,
  -- Open items due more than 90 days before the key date.
  IF(
    ${openItem}
      AND DATE_DIFF(${keyDate}, ${netDueDate}, DAY) > 90,
    ${amount}, ${zero}
  ) AS DoubtfulReceivables,
  -- Open customer items with special G/L indicator (T074T, account type 'D'):
  -- 'D' = Doubtful Receivables, 'E' = Individual Value Adjustment. They stay part of
  -- AccountsReceivable; these columns break them out.
  IF(
    ${openItem}
      AND ${a}.SpecialGlIndicator_UMSKZ = 'D',
    ${amount}, ${zero}
  ) AS SpecialGLDoubtfulReceivables,
  IF(
    ${openItem}
      AND ${a}.SpecialGlIndicator_UMSKZ = 'E',
    ${amount}, ${zero}
  ) AS SpecialGLIndividualValueAdjustment,
  -- Positive for late items, negative when the item is not yet due.
  DATE_DIFF(${keyDate}, ${netDueDate}, DAY) AS DaysInArrear,
  IF(
    ${openItem},
    ${amount}, ${zero}
  ) AS AccountsReceivable,
  IF(
    ${customerItem}
      AND ${a}.Indicator_SalesRelatedItem_XUMSW = 'X',
    ${amount}, ${zero}
  ) AS Sales`;
}

/**
 * Returns the single target currency of AccountingDocumentsReceivable.
 *
 * `moduleSettings.receivablesTargetCurrency` wins; otherwise the first entry of
 * `moduleSettings.targetCurrencies` (shared with BalanceSheet / ProfitAndLoss) is
 * used, so the table keeps one row per line item even when several target
 * currencies are configured. Defaults to USD.
 *
 * @param {object|undefined} moduleSettings Module settings of the product.
 * @return {string} Validated SAP currency key.
 */
function resolveTargetCurrency(moduleSettings) {
  const settings = moduleSettings || {};
  let configured = settings.receivablesTargetCurrency;
  if (configured === undefined || configured === null || String(configured).trim() === "") {
    const list = Array.isArray(settings.targetCurrencies) ? settings.targetCurrencies : [];
    configured = list.find((c) => c !== undefined && c !== null && String(c).trim() !== "");
  }
  const value = String(configured === undefined ? "USD" : configured).trim().toUpperCase();
  if (!/^[A-Z0-9]{1,5}$/.test(value)) {
    throw new Error(
      `Invalid receivables target currency '${value}': expected an SAP currency key (1-5 letters or digits).`
    );
  }
  return value;
}

/**
 * Returns the validated exchange rate type (TCURR-KURST, CHAR 4), default 'M'.
 *
 * @param {object|undefined} moduleSettings Module settings of the product.
 * @return {string} Validated exchange rate type.
 */
function resolveRateType(moduleSettings) {
  const settings = moduleSettings || {};
  const configured = settings.rateType;
  const value = configured === undefined || configured === null ? "M" : String(configured).trim();
  if (!/^[A-Za-z0-9]{1,4}$/.test(value)) {
    throw new Error(
      `Invalid rateType '${value}': expected an SAP exchange rate type (1-4 letters or digits).`
    );
  }
  return value;
}

/**
 * Returns a SELECT statement with exchange rate validity ranges from `fromCurrency`
 * (any) to `targetCurrency` for one rate type, without calendar-day expansion.
 *
 * Mirrors cortex.sap.products.currency_conversion exchange_rates: TCURR rates are
 * valid from their effective date (inverted GDATU) until the day before the next
 * effective date, indirect quotations (negative UKURS) are inverted, and the TCURF
 * translation ratios (valid by their own effective dates) are applied as
 * UKURS * TFACT / FFACT. Triangulation and alternative rate types are not supported.
 *
 * Output columns: Client_MANDT, FromCurrency_FCURR, ValidFrom, ValidTo,
 * ExchangeRate_UKURS (BIGNUMERIC).
 *
 * @param {object} ctx Dataform context.
 * @param {string} datasetId SAP foundation dataset id.
 * @param {string} targetCurrency Validated target currency.
 * @param {string} rateType Validated exchange rate type.
 * @return {string} SQL.
 */
function getExchangeRateRangesSql(ctx, datasetId, targetCurrency, rateType) {
  const effectiveDate = (column) =>
    `SAFE.PARSE_DATE("%Y%m%d", CAST(99999999 - SAFE_CAST(NULLIF(TRIM(CAST(${column} AS STRING)), '') AS INT64) AS STRING))`;
  return `
SELECT
  tcurr.mandt AS Client_MANDT,
  tcurr.fcurr AS FromCurrency_FCURR,
  GREATEST(tcurr.valid_from, tcurf.valid_from) AS ValidFrom,
  LEAST(tcurr.valid_to, tcurf.valid_to) AS ValidTo,
  tcurr.ukurs * SAFE_DIVIDE(CAST(tcurf.tfact AS BIGNUMERIC), CAST(tcurf.ffact AS BIGNUMERIC)) AS ExchangeRate_UKURS
FROM (
  SELECT
    mandt,
    fcurr,
    ukurs,
    valid_from,
    COALESCE(
      DATE_SUB(
        LEAD(valid_from) OVER (PARTITION BY mandt, fcurr ORDER BY valid_from),
        INTERVAL 1 DAY),
      DATE '9999-12-31') AS valid_to
  FROM (
    SELECT
      mandt,
      fcurr,
      -- BIGNUMERIC keeps small rates (e.g. IDR -> USD with ratio 1000:1) exact.
      IF(ukurs < 0, SAFE_DIVIDE(CAST(1 AS BIGNUMERIC), ABS(CAST(ukurs AS BIGNUMERIC))), CAST(ukurs AS BIGNUMERIC)) AS ukurs,
      ${effectiveDate("gdatu")} AS valid_from
    FROM ${ctx.ref(datasetId, "tcurr")}
    WHERE kurst = '${rateType}' AND tcurr = '${targetCurrency}'
  )
  WHERE valid_from IS NOT NULL
) AS tcurr
INNER JOIN (
  SELECT
    mandt,
    fcurr,
    ffact,
    tfact,
    valid_from,
    COALESCE(
      DATE_SUB(
        LEAD(valid_from) OVER (PARTITION BY mandt, fcurr ORDER BY valid_from),
        INTERVAL 1 DAY),
      DATE '9999-12-31') AS valid_to
  FROM (
    SELECT
      mandt,
      fcurr,
      COALESCE(NULLIF(ffact, 0), 1) AS ffact,
      COALESCE(NULLIF(tfact, 0), 1) AS tfact,
      ${effectiveDate("gdatu")} AS valid_from
    FROM ${ctx.ref(datasetId, "tcurf")}
    WHERE kurst = '${rateType}' AND tcurr = '${targetCurrency}'
  )
  WHERE valid_from IS NOT NULL
) AS tcurf
  ON tcurr.mandt = tcurf.mandt
    AND tcurr.fcurr = tcurf.fcurr
    AND tcurr.valid_from <= tcurf.valid_to
    AND tcurr.valid_to >= tcurf.valid_from
`;
}

module.exports = {
  receivableKeyFigures,
  resolveTargetCurrency,
  resolveRateType,
  getExchangeRateRangesSql,
};
