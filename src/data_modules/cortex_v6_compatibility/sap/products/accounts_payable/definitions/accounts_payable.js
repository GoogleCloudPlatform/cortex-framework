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
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const master_data = require("includes/master_data.js");
const targetCurrencies = moduleConfig.moduleSettings?.targetCurrencies || ['USD'];
const rateType = moduleConfig.moduleSettings?.rateType || 'M';
const paymentDocTypes = moduleConfig.moduleSettings?.paymentDocTypes || ['KZ', 'ZP'];
const cashDiscountTransactionKey = moduleConfig.moduleSettings?.cashDiscountTransactionKey || 'SKE';
// RBKP.RBSTAT values treated as parked supplier invoices (SAP domain RBSTAT:
// A = Parked, B = Parked and completed).
const parkedInvoiceStatuses = moduleConfig.moduleSettings?.parkedInvoiceStatuses || ['A', 'B'];
// BKPF.BSTAT values of FI documents that are not postings but can carry BSEG lines
// (D = Recurring entry document, M = Sample document, V/W/Z = Parked).
const nonPostedDocumentStatuses = ['D', 'M', 'V', 'W', 'Z'];
const toSqlList = (values) => values.map(x => `'${x}'`).join(', ');

const materializationType = tableConfig.materializationType || "table";
const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("accounts_payable", publishConfig).query(
  (ctx) => `
WITH
  CurrencyConversion AS (
    SELECT
      Client_MANDT, FromCurrency_FCURR, ToCurrency_TCURR, ConvDate, ExchangeRate_UKURS
    FROM
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'CurrencyConversion')}
    WHERE
      ToCurrency_TCURR IN UNNEST(${JSON.stringify(targetCurrencies)})
      AND ExchangeRateType_KURST = '${rateType}'
  ),

  -- master_data.getVendorsMD returns one address version per vendor (1:1 per LIFNR).
  Vendors AS (
    ${master_data.getVendorsMD(ctx, moduleConfig.sources.sapModule.datasetId)}
  ),

  -- EKBE key is MANDT, EBELN, EBELP, ZEKKN, VGABE, GJAHR, BELNR, BUZEI. Aggregate
  -- exactly to the keys of the FI join below (one row per material/invoice document and
  -- PO item), so documents with several lines, account assignments or movement types for
  -- the same PO item do not multiply the FI rows. When the document has purchase movements
  -- (101/102/501/502), movement type and amount describe those (as used by Purchase and
  -- Turnover TotalPurchases); returns (122) are kept separately for AmountOfReturn.
  POOrderHistory AS (
    SELECT
      Client_MANDT,
      PurchasingDocumentNumber_EBELN,
      ItemNumberOfPurchasingDocument_EBELP,
      MaterialDocumentYear_GJAHR,
      NumberOfMaterialDocument_BELNR,
      COALESCE(
        MIN(IF(MovementType__inventoryManagement___BWART IN ('101', '102', '501', '502'), MovementType__inventoryManagement___BWART, NULL)),
        MIN(MovementType__inventoryManagement___BWART)
      ) AS MovementType__inventoryManagement___BWART,
      IF(
        COUNTIF(MovementType__inventoryManagement___BWART IN ('101', '102', '501', '502')) > 0,
        SUM(IF(MovementType__inventoryManagement___BWART IN ('101', '102', '501', '502'), AmountInLocalCurrency_DMBTR, 0)),
        SUM(AmountInLocalCurrency_DMBTR)
      ) AS AmountInLocalCurrency_DMBTR,
      -- Keeps the existing per-line AmountOfReturn calculation (DMBTR * MENGE) for BWART 122.
      SUM(IF(MovementType__inventoryManagement___BWART = '122', AmountInLocalCurrency_DMBTR * Quantity_MENGE, 0)) AS ReturnAmountTimesQuantity
    FROM
      ${ctx.ref(moduleConfig.sources.sapPurchasing.datasetId, 'PurchaseDocumentsHistory')}
    GROUP BY
      Client_MANDT,
      PurchasingDocumentNumber_EBELN,
      ItemNumberOfPurchasingDocument_EBELP,
      MaterialDocumentYear_GJAHR,
      NumberOfMaterialDocument_BELNR
  ),

  Companies AS (
    ${master_data.getCompaniesMD(ctx, moduleConfig.sources.sapModule.datasetId)}
  ),

  AccountingInvoices AS (
    SELECT
      AccountingDocuments.Client_MANDT,
      AccountingDocuments.CompanyCode_BUKRS,
      AccountingDocuments.AccountingDocumentNumber_BELNR,
      AccountingDocuments.FiscalYear_GJAHR,
      AccountingDocuments.Documenttype_BLART AS AccountingDocumenttype_BLART,
      InvoiceDocuments.Documenttype_BLART AS InvoiceDocumenttype_BLART,
      AccountingDocuments.DocumentDateInDocument_BLDAT,
      AccountingDocuments.PostingDateInTheDocument_BUDAT,
      InvoiceDocuments.PostingDate_BUDAT,
      AccountingDocuments.FiscalPeriod_MONAT,
      AccountingDocuments.PurchasingDocumentNumber_EBELN,
      AccountingDocuments.NumberOfLineItemWithinAccountingDocument_BUZEI,
      AccountingDocuments.ClearingDate_AUGDT,
      COALESCE(AccountingDocuments.NetPaymentAmount_NEBTR, 0) AS NetPaymentAmount_NEBTR,
      COALESCE(AccountingDocuments.AmountInLocalCurrency_DMBTR, 0) AS AmountInLocalCurrency_DMBTR,
      AccountingDocuments.AccountType_KOART,
      AccountingDocuments.TransactionKey_KTOSL,
      AccountingDocuments.PostingKey_BSCHL,
      AccountingDocuments.CashDiscountDays1_ZBD1T,
      AccountingDocuments.BaselineDateForDueDateCalculation_ZFBDT,
      COALESCE(AccountingDocuments.AmountEligibleForCashDiscountInDocumentCurrency_SKFBT, 0) AS AmountEligibleForCashDiscountInDocumentCurrency_SKFBT,
      AccountingDocuments.AccountNumberOfVendorOrCreditor_LIFNR,
      AccountingDocuments.PaymentBlockKey_ZLSPR,
      AccountingDocuments.SpecialGlIndicator_UMSKZ,
      AccountingDocuments.ItemNumberOfPurchasingDocument_EBELP,
      AccountingDocuments.FollowOnDocumentType_REBZT,
      AccountingDocuments.DocumentNumberOfTheClearingDocument_AUGBL,
      AccountingDocuments.TermsOfPaymentKey_ZTERM,
      AccountingDocuments.ReasonCodeForPayments_RSTGR,
      AccountingDocuments.CashDiscountPercentage1_ZBD1P,
      AccountingDocuments.NetPaymentTermsPeriod_ZBD3T,
      AccountingDocuments.CashDiscountDays2_ZBD2T,
      AccountingDocuments.DebitcreditIndicator_SHKZG,
      AccountingDocuments.InvoiceToWhichTheTransactionBelongs_REBZG,
      AccountingDocuments.CurrencyKey_WAERS,
      AccountingDocuments.SupplyingCountry_LANDL,
      AccountingDocuments.ObjectKey_AWKEY,
      NULL AS InvStatus_RBSTAT,
      AccountingDocuments.YearOfPostingDateInTheDocument_BUDAT,
      AccountingDocuments.MonthOfPostingDateInTheDocument_BUDAT,
      AccountingDocuments.WeekOfPostingDateInTheDocument_BUDAT,
      AccountingDocuments.QuarterOfPostingDateInTheDocument_BUDAT,
      AccountingDocuments.LocalCurrency_HWAER
    FROM ${ctx.ref(moduleConfig.sources.sapFinance.datasetId, 'AccountingDocuments')} AS AccountingDocuments
    LEFT OUTER JOIN ${ctx.ref('InvoiceDocuments_Flow')} AS InvoiceDocuments
      ON
        AccountingDocuments.Client_MANDT = InvoiceDocuments.Client_MANDT
        AND AccountingDocuments.CompanyCode_BUKRS = InvoiceDocuments.CompanyCode_BUKRS
        AND LEFT(AccountingDocuments.ObjectKey_AWKEY, 10) = InvoiceDocuments.InvoiceDocNum_BELNR
        AND AccountingDocuments.FiscalYear_GJAHR = InvoiceDocuments.FiscalYear_GJAHR
        AND LTRIM(AccountingDocuments.NumberOfLineItemWithinAccountingDocument_BUZEI, '0') = LTRIM(InvoiceDocuments.InvoiceDocLineNum_BUZEI, '0')
    WHERE
      COALESCE(AccountingDocuments.DocumentStatus_BSTAT, '') NOT IN (${toSqlList(nonPostedDocumentStatuses)})
      AND (
        AccountingDocuments.AccountType_KOART = 'K'
        OR AccountingDocuments.PurchasingDocumentNumber_EBELN IS NOT NULL
        OR AccountingDocuments.Documenttype_BLART IN (${paymentDocTypes.map(x => `'${x}'`).join(', ')})
        OR AccountingDocuments.TransactionKey_KTOSL = '${cashDiscountTransactionKey}'
        OR AccountingDocuments.PostingKey_BSCHL = '31'
      )

    UNION ALL

    SELECT
      InvoiceDocuments.Client_MANDT,
      InvoiceDocuments.CompanyCode_BUKRS,
      InvoiceDocuments.InvoiceDocNum_BELNR AS AccountingDocumentNumber_BELNR,
      InvoiceDocuments.FiscalYear_GJAHR,
      CAST(NULL AS STRING) AS AccountingDocumenttype_BLART,
      CAST(NULL AS STRING) AS InvoiceDocumenttype_BLART,
      InvoiceDocuments.DocumentDate_BLDAT AS DocumentDateInDocument_BLDAT,
      InvoiceDocuments.PostingDate_BUDAT AS PostingDateInTheDocument_BUDAT,
      InvoiceDocuments.PostingDate_BUDAT,
      CAST(NULL AS STRING) AS FiscalPeriod_MONAT,
      CAST(NULL AS STRING) AS PurchasingDocumentNumber_EBELN,
      CAST(NULL AS STRING) AS NumberOfLineItemWithinAccountingDocument_BUZEI,
      CAST(NULL AS DATE) AS ClearingDate_AUGDT,
      NULL AS NetPaymentAmount_NEBTR,
      -- RMWWR is in document currency (RBKP-WAERS); LocalCurrency_HWAER stays NULL for
      -- these rows, so the currency conversion below falls back to CurrencyKey_WAERS.
      InvoiceDocuments.GrossInvAmnt_RMWWR AS AmountInLocalCurrency_DMBTR,
      CAST(NULL AS STRING) AS AccountType_KOART,
      CAST(NULL AS STRING) AS TransactionKey_KTOSL,
      CAST(NULL AS STRING) AS PostingKey_BSCHL,
      CAST(NULL AS NUMERIC) AS CashDiscountDays1_ZBD1T,
      CAST(NULL AS DATE) AS BaselineDateForDueDateCalculation_ZFBDT,
      CAST(NULL AS NUMERIC) AS AmountEligibleForCashDiscountInDocumentCurrency_SKFBT,
      InvoiceDocuments.InvoicingParty_LIFNR AS AccountNumberOfVendorOrCreditor_LIFNR,
      CAST(NULL AS STRING) AS PaymentBlockKey_ZLSPR,
      CAST(NULL AS STRING) AS SpecialGlIndicator_UMSKZ,
      CAST(NULL AS STRING) AS ItemNumberOfPurchasingDocument_EBELP,
      CAST(NULL AS STRING) AS FollowOnDocumentType_REBZT,
      CAST(NULL AS STRING) AS DocumentNumberOfTheClearingDocument_AUGBL,
      CAST(NULL AS STRING) AS TermsOfPaymentKey_ZTERM,
      CAST(NULL AS STRING) AS ReasonCodeForPayments_RSTGR,
      CAST(NULL AS NUMERIC) AS CashDiscountPercentage1_ZBD1P,
      CAST(NULL AS NUMERIC) AS NetPaymentTermsPeriod_ZBD3T,
      CAST(NULL AS NUMERIC) AS CashDiscountDays2_ZBD2T,
      CAST(NULL AS STRING) AS DebitcreditIndicator_SHKZG,
      CAST(NULL AS STRING) AS InvoiceToWhichTheTransactionBelongs_REBZG,
      Currency_WAERS AS CurrencyKey_WAERS,
      CAST(NULL AS STRING) AS SupplyingCountry_LANDL,
      CAST(NULL AS STRING) AS ObjectKey_AWKEY,
      InvoiceDocuments.InvStatus_RBSTAT,
      InvoiceDocuments.YearOfPostingDate_BUDAT,
      InvoiceDocuments.MonthOfPostingDate_BUDAT,
      InvoiceDocuments.WeekOfPostingDate_BUDAT,
      InvoiceDocuments.QuarterOfPostingDate_BUDAT,
      CAST(NULL AS STRING) AS LocalCurrency_HWAER
    FROM (
      -- One row per parked invoice header: RSEG/RBCO account assignment splits can repeat
      -- line 1, so ROW_NUMBER (not RANK) over the full RBKP key including GJAHR.
      SELECT
        InvoiceDocumentsFlow.*,
        ROW_NUMBER() OVER (
          PARTITION BY InvoiceDocumentsFlow.Client_MANDT, InvoiceDocumentsFlow.CompanyCode_BUKRS, InvoiceDocumentsFlow.InvoiceDocNum_BELNR, InvoiceDocumentsFlow.FiscalYear_GJAHR
          ORDER BY InvoiceDocumentsFlow.InvoiceDocLineNum_BUZEI
        ) AS InvoiceHeaderRank
      FROM ${ctx.ref('InvoiceDocuments_Flow')} AS InvoiceDocumentsFlow
    ) AS InvoiceDocuments
    WHERE
      InvoiceDocuments.Invstatus_RBSTAT IN (${toSqlList(parkedInvoiceStatuses)})
      AND InvoiceDocuments.InvoiceHeaderRank = 1
  ),

  AccountingInvoicesKPI AS (
    SELECT
      AccountingInvoices.*,
      Companies.CompanyText_BUTXT,
      FiscalDateDimension_BUDAT.FiscalYearPeriod AS DocFiscPeriod,
      FiscalDateDimension_KEYDATE.FiscalYearPeriod AS KeyFiscPeriod,

      -- Item is still open today (not cleared, or cleared after the current date).
      (
        AccountingInvoices.ClearingDate_AUGDT IS NULL
        OR AccountingInvoices.ClearingDate_AUGDT > CURRENT_DATE()
      ) AS IsOpenItem,
      COALESCE(AccountingInvoices.InvStatus_RBSTAT IN (${toSqlList(parkedInvoiceStatuses)}), FALSE) AS IsParkedStatus,
      -- Currency of AmountInLocalCurrency_DMBTR: BSEG DMBTR is in company code currency
      -- (T001-WAERS, = BKPF-HWAER); parked RBKP rows carry RMWWR in document currency.
      IF(
        AccountingInvoices.InvStatus_RBSTAT IS NOT NULL,
        AccountingInvoices.CurrencyKey_WAERS,
        COALESCE(NULLIF(TRIM(AccountingInvoices.LocalCurrency_HWAER), ''), Companies.CompanyCurrency_WAERS)
      ) AS AmountCurrency_WAERS,
      -- PO history amounts are attached to one FI line per document and PO item (the first
      -- stock line, else the first line) so they are not repeated across several FI lines.
      IF(
        AccountingInvoices.PurchasingDocumentNumber_EBELN IS NULL,
        NULL,
        ROW_NUMBER() OVER (
          PARTITION BY
            AccountingInvoices.Client_MANDT, AccountingInvoices.CompanyCode_BUKRS,
            AccountingInvoices.AccountingDocumentNumber_BELNR, AccountingInvoices.FiscalYear_GJAHR,
            AccountingInvoices.PurchasingDocumentNumber_EBELN, AccountingInvoices.ItemNumberOfPurchasingDocument_EBELP
          ORDER BY IF(AccountingInvoices.AccountType_KOART = 'M', 0, 1), AccountingInvoices.NumberOfLineItemWithinAccountingDocument_BUZEI
        )
      ) AS PurchaseOrderItemLineRank,

      -- SAFE.DATE_ADD: a placeholder baseline date near 9999-12-31 (ZFBDT/BLDAT
      -- are DATS, the day fields DEC 3) would otherwise fail the whole query with
      -- "Overflow in DATE + INT64"; such rows get a NULL NetDueDate.
      SAFE.DATE_ADD(
        IF(
          AccountingInvoices.AccountType_KOART = 'K' AND AccountingInvoices.BaselineDateForDueDateCalculation_ZFBDT IS NULL,
          AccountingInvoices.DocumentDateInDocument_BLDAT,
          AccountingInvoices.BaselineDateForDueDateCalculation_ZFBDT
        ),
        INTERVAL CAST(
          -- SAP DETERMINE_DUE_DATE for vendor items: an unreferenced vendor credit
          -- memo (SHKZG 'S', REBZG initial) is due immediately; otherwise ZBD3T ->
          -- ZBD2T -> ZBD1T, where a day field is initial when 0 (not only NULL).
          CASE
            WHEN AccountingInvoices.AccountType_KOART = 'K' AND AccountingInvoices.DebitcreditIndicator_SHKZG = 'S'
              AND COALESCE(TRIM(AccountingInvoices.InvoiceToWhichTheTransactionBelongs_REBZG), '') = ''
              THEN 0
            WHEN AccountingInvoices.AccountType_KOART = 'K' AND COALESCE(AccountingInvoices.NetPaymentTermsPeriod_ZBD3T, 0) <> 0
              THEN AccountingInvoices.NetPaymentTermsPeriod_ZBD3T
            WHEN AccountingInvoices.AccountType_KOART = 'K' AND COALESCE(AccountingInvoices.CashDiscountDays2_ZBD2T, 0) <> 0
              THEN AccountingInvoices.CashDiscountDays2_ZBD2T
            WHEN AccountingInvoices.AccountType_KOART = 'K'
              THEN COALESCE(AccountingInvoices.CashDiscountDays1_ZBD1T, 0)
            ELSE 0
          END
          AS INT64
        ) DAY
      ) AS NetDueDate

    FROM AccountingInvoices
    INNER JOIN
      Companies
      ON
        AccountingInvoices.Client_MANDT = Companies.Client_MANDT
        AND AccountingInvoices.CompanyCode_BUKRS = Companies.CompanyCode_BUKRS
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'fiscal_date_dim')} AS FiscalDateDimension_BUDAT
      ON
        AccountingInvoices.Client_MANDT = FiscalDateDimension_BUDAT.mandt
        AND Companies.CompanyFiscalyearVariant = FiscalDateDimension_BUDAT.periv
        AND AccountingInvoices.PostingDateInTheDocument_BUDAT = FiscalDateDimension_BUDAT.Date
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'fiscal_date_dim')} AS FiscalDateDimension_KEYDATE
      ON
        AccountingInvoices.Client_MANDT = FiscalDateDimension_KEYDATE.mandt
        AND Companies.CompanyFiscalyearVariant = FiscalDateDimension_KEYDATE.periv
        AND DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 1 DAY) = FiscalDateDimension_KEYDATE.Date
  ),

  -- One row per configured target currency. TCURR has no same-currency rows, so the rate
  -- is 1 when the source currency already is the target currency.
  AccountingInvoicesRated AS (
    SELECT
      AccountingInvoicesKPI.*,
      TargetCurrency AS TargetCurrency_TCURR,
      IF(AccountingInvoicesKPI.AmountCurrency_WAERS = TargetCurrency, 1, LocalCurrencyRate.ExchangeRate_UKURS) AS LocalExchangeRate_UKURS,
      -- SKFBT is in document currency (BKPF-WAERS).
      IF(AccountingInvoicesKPI.CurrencyKey_WAERS = TargetCurrency, 1, DocumentCurrencyRate.ExchangeRate_UKURS) AS DocumentExchangeRate_UKURS
    FROM AccountingInvoicesKPI
    CROSS JOIN UNNEST(${JSON.stringify(targetCurrencies)}) AS TargetCurrency
    LEFT JOIN CurrencyConversion AS LocalCurrencyRate
      ON
        AccountingInvoicesKPI.Client_MANDT = LocalCurrencyRate.Client_MANDT
        AND AccountingInvoicesKPI.AmountCurrency_WAERS = LocalCurrencyRate.FromCurrency_FCURR
        AND TargetCurrency = LocalCurrencyRate.ToCurrency_TCURR
        AND AccountingInvoicesKPI.PostingDateInTheDocument_BUDAT = LocalCurrencyRate.ConvDate
    LEFT JOIN CurrencyConversion AS DocumentCurrencyRate
      ON
        AccountingInvoicesKPI.Client_MANDT = DocumentCurrencyRate.Client_MANDT
        AND AccountingInvoicesKPI.CurrencyKey_WAERS = DocumentCurrencyRate.FromCurrency_FCURR
        AND TargetCurrency = DocumentCurrencyRate.ToCurrency_TCURR
        AND AccountingInvoicesKPI.PostingDateInTheDocument_BUDAT = DocumentCurrencyRate.ConvDate
  )

SELECT
  AccountingInvoicesKPI.Client_MANDT,
  AccountingInvoicesKPI.CompanyCode_BUKRS,
  AccountingInvoicesKPI.CompanyText_BUTXT,
  AccountingInvoicesKPI.AccountNumberOfVendorOrCreditor_LIFNR AS AccountNumberOfVendorOrCreditor_LIFNR,
  Vendors.NAME1 AS NAME1,
  AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
  AccountingInvoicesKPI.AccountingDocumentNumber_BELNR,
  AccountingInvoicesKPI.NumberOfLineItemWithinAccountingDocument_BUZEI,
  AccountingInvoicesKPI.DocumentNumberOfTheClearingDocument_AUGBL,
  AccountingInvoicesKPI.TermsOfPaymentKey_ZTERM,
  AccountingInvoicesKPI.AccountType_KOART,
  AccountingInvoicesKPI.ReasonCodeForPayments_RSTGR,
  AccountingInvoicesKPI.PaymentBlockKey_ZLSPR,
  AccountingInvoicesKPI.ClearingDate_AUGDT,
  AccountingInvoicesKPI.PostingDateInTheDocument_BUDAT,
  AccountingInvoicesKPI.FiscalYear_GJAHR,
  AccountingInvoicesKPI.FiscalPeriod_MONAT AS FiscalPeriod_MONAT,
  AccountingInvoicesKPI.DocFiscPeriod,
  AccountingInvoicesKPI.KeyFiscPeriod,
  AccountingInvoicesKPI.NetDueDate,
  AccountingInvoicesKPI.InvStatus_RBSTAT,
  AccountingInvoicesKPI.PostingDate_BUDAT,
  AccountingInvoicesKPI.PurchasingDocumentNumber_EBELN,
  AccountingInvoicesKPI.CurrencyKey_WAERS AS CurrencyKey_WAERS,
  AccountingInvoicesKPI.SupplyingCountry_LANDL,
  AccountingInvoicesKPI.AccountingDocumenttype_BLART,
  AccountingInvoicesKPI.InvoiceDocumenttype_BLART,
  POOrderHistory.MovementType__inventoryManagement___BWART,
  IF(AccountingInvoicesKPI.PurchaseOrderItemLineRank = 1, POOrderHistory.AmountInLocalCurrency_DMBTR, NULL) AS POOrderHistory_AmountInLocalCurrency_DMBTR,
  IF(AccountingInvoicesKPI.PurchaseOrderItemLineRank = 1, POOrderHistory.AmountInLocalCurrency_DMBTR, NULL) * AccountingInvoicesKPI.LocalExchangeRate_UKURS AS POOrderHistory_AmountInTargetCurrency_DMBTR,
  AccountingInvoicesKPI.YearOfPostingDateInTheDocument_BUDAT,
  AccountingInvoicesKPI.MonthOfPostingDateInTheDocument_BUDAT,
  AccountingInvoicesKPI.WeekOfPostingDateInTheDocument_BUDAT,
  AccountingInvoicesKPI.QuarterOfPostingDateInTheDocument_BUDAT,
  AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS AS AmountInTargetCurrency_DMBTR,
  AccountingInvoicesKPI.LocalExchangeRate_UKURS AS ExchangeRate_UKURS,
  AccountingInvoicesKPI.TargetCurrency_TCURR,



  /* Overdue Amount */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.IsOpenItem
    AND CURRENT_DATE() > AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS OverdueAmountInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.IsOpenItem
    AND CURRENT_DATE() > AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS OverdueAmountInTargetCurrency,


  /* Outstanding But Not Overdue */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.IsOpenItem
    AND CURRENT_DATE() <= AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS OutstandingButNotOverdueInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.IsOpenItem
    AND CURRENT_DATE() <= AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS OutstandingButNotOverdueInTargetCurrency,

  /* Overdue On Past Date */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K'
    AND AccountingInvoicesKPI.PostingDateInTheDocument_BUDAT < CURRENT_DATE()
    AND AccountingInvoicesKPI.NetDueDate < CURRENT_DATE()
    AND AccountingInvoicesKPI.IsOpenItem,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  )
  + IF(
    AccountingInvoicesKPI.FollowOnDocumentType_REBZT = 'Z',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS OverdueOnPastDateInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K'
    AND AccountingInvoicesKPI.PostingDateInTheDocument_BUDAT < CURRENT_DATE()
    AND AccountingInvoicesKPI.NetDueDate < CURRENT_DATE()
    AND AccountingInvoicesKPI.IsOpenItem,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  )
  + IF(
    AccountingInvoicesKPI.FollowOnDocumentType_REBZT = 'Z',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS OverdueOnPastDateInTargetCurrency,

  /* Partial Payments */
  IF(
    AccountingInvoicesKPI.FollowOnDocumentType_REBZT = 'Z',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS PartialPaymentsInSourceCurrency,

  IF(
    AccountingInvoicesKPI.FollowOnDocumentType_REBZT = 'Z',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS PartialPaymentsInTargetCurrency,

  /* Late Payments */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.ClearingDate_AUGDT > AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS LatePaymentsInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.ClearingDate_AUGDT > AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS LatePaymentsInTargetCurrency,

  /* Upcoming Payments */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K'
    AND AccountingInvoicesKPI.NetDueDate BETWEEN CURRENT_DATE() AND DATE_ADD(CURRENT_DATE(), INTERVAL 14 DAY)
    AND AccountingInvoicesKPI.IsOpenItem,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS UpcomingPaymentsInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K'
    AND AccountingInvoicesKPI.NetDueDate BETWEEN CURRENT_DATE() AND DATE_ADD(CURRENT_DATE(), INTERVAL 14 DAY)
    AND AccountingInvoicesKPI.IsOpenItem,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS UpcomingPaymentsInTargetCurrency,

  /* Potential Penalty */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.ClearingDate_AUGDT > AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) * COALESCE(SAFE_CAST(VendorConfig.LowField_LOW AS INT64), 0) AS PotentialPenaltyInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K' AND AccountingInvoicesKPI.ClearingDate_AUGDT > AccountingInvoicesKPI.NetDueDate,
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) * COALESCE(SAFE_CAST(VendorConfig.LowField_LOW AS INT64), 0) AS PotentialPenaltyInTargetCurrency,

  /* Purchase */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'M' AND POOrderHistory.MovementType__inventoryManagement___BWART IN ('101', '501'),
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    IF(
      AccountingInvoicesKPI.AccountType_KOART = 'M' AND POOrderHistory.MovementType__inventoryManagement___BWART IN ('102', '502'),
      AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * -1, 0
    )
  ) AS PurchaseInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'M' AND POOrderHistory.MovementType__inventoryManagement___BWART IN ('101', '501'),
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    IF(
      AccountingInvoicesKPI.AccountType_KOART = 'M' AND POOrderHistory.MovementType__inventoryManagement___BWART IN ('102', '502'),
      AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS * -1, 0
    )
  ) AS PurchaseInTargetCurrency,

  /* Parked Invoices */
  AccountingInvoicesKPI.IsParkedStatus AS IsParkedInvoice,

  /* Blocked Invoices: open vendor items with any payment block key (T008), as SAP C_APPaymentBlockedInvoice.
     Parked RBKP rows have no KOART and no ZLSPR, so they are never blocked. */
  IF(
    AccountingInvoicesKPI.AccountType_KOART = 'K'
    AND COALESCE(TRIM(AccountingInvoicesKPI.PaymentBlockKey_ZLSPR), '') != ''
    AND AccountingInvoicesKPI.IsOpenItem,
    TRUE, FALSE
  ) AS IsBlockedInvoice,

  /* Cash Discount Received */
  IF(
    AccountingInvoicesKPI.AccountingDocumenttype_BLART IN (${paymentDocTypes.map(x => `'${x}'`).join(', ')}) AND AccountingInvoicesKPI.TransactionKey_KTOSL = '${cashDiscountTransactionKey}',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS CashDiscountReceivedInSourceCurrency,

  IF(
    AccountingInvoicesKPI.AccountingDocumenttype_BLART IN (${paymentDocTypes.map(x => `'${x}'`).join(', ')}) AND AccountingInvoicesKPI.TransactionKey_KTOSL = '${cashDiscountTransactionKey}',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS CashDiscountReceivedInTargetCurrency,

  /* Target Cash Discount */
  IF(
    AccountingInvoicesKPI.PostingKey_BSCHL = '31',
    (AccountingInvoicesKPI.AmountEligibleForCashDiscountInDocumentCurrency_SKFBT * AccountingInvoicesKPI.CashDiscountPercentage1_ZBD1P) / 100,
    0
  ) AS TargetCashDiscountInSourceCurrency,

  IF(
    AccountingInvoicesKPI.PostingKey_BSCHL = '31',
    (AccountingInvoicesKPI.AmountEligibleForCashDiscountInDocumentCurrency_SKFBT * AccountingInvoicesKPI.DocumentExchangeRate_UKURS * AccountingInvoicesKPI.CashDiscountPercentage1_ZBD1P) / 100,
    0
  ) AS TargetCashDiscountInTargetCurrency,

  /* Amount Of Open Debit Items */
  IF(
    AccountingInvoicesKPI.Accounttype_KOART = 'K' AND AccountingInvoicesKPI.SpecialGlIndicator_UMSKZ = 'A',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR,
    0
  ) AS AmountOfOpenDebitItemsInSourceCurrency,

  IF(
    AccountingInvoicesKPI.Accounttype_KOART = 'K' AND AccountingInvoicesKPI.SpecialGlIndicator_UMSKZ = 'A',
    AccountingInvoicesKPI.AmountInLocalCurrency_DMBTR * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS AmountOfOpenDebitItemsInTargetCurrency,

  /* Amount Of Return */
  IF(
    AccountingInvoicesKPI.PurchaseOrderItemLineRank = 1,
    POOrderHistory.ReturnAmountTimesQuantity,
    0
  ) AS AmountOfReturnInSourceCurrency,

  IF(
    AccountingInvoicesKPI.PurchaseOrderItemLineRank = 1,
    POOrderHistory.ReturnAmountTimesQuantity * AccountingInvoicesKPI.LocalExchangeRate_UKURS,
    0
  ) AS AmountOfReturnInTargetCurrency

FROM AccountingInvoicesRated AS AccountingInvoicesKPI
LEFT OUTER JOIN Vendors
  ON
    AccountingInvoicesKPI.Client_MANDT = Vendors.Client_MANDT
    AND AccountingInvoicesKPI.AccountNumberOfVendorOrCreditor_LIFNR = Vendors.AccountNumberOfVendorOrCreditor_LIFNR
LEFT OUTER JOIN
  ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'VendorConfig')} AS VendorConfig
  ON Vendors.Client_MANDT = VendorConfig.Client_MANDT
    AND Vendors.AccountNumberOfVendorOrCreditor_LIFNR = ARRAY_REVERSE(SPLIT(VendorConfig.NameOfVariantVariable_NAME, '_'))[SAFE_OFFSET(0)]
LEFT JOIN POOrderHistory
  ON
    AccountingInvoicesKPI.Client_MANDT = POOrderHistory.Client_MANDT
    AND AccountingInvoicesKPI.PurchasingDocumentNumber_EBELN = POOrderHistory.PurchasingDocumentNumber_EBELN
    AND AccountingInvoicesKPI.ItemNumberOfPurchasingDocument_EBELP = POOrderHistory.ItemNumberOfPurchasingDocument_EBELP
    AND AccountingInvoicesKPI.FiscalYear_GJAHR = POOrderHistory.MaterialDocumentYear_GJAHR
    AND AccountingInvoicesKPI.ObjectKey_AWKEY = CONCAT(POOrderHistory.NumberOfMaterialDocument_BELNR, POOrderHistory.MaterialDocumentYear_GJAHR)
`
);
