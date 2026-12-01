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
const clientHelper = require("includes/cortex_v6_compatibility_client.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const targetCurrencies = moduleConfig.moduleSettings?.targetCurrencies || ['USD'];
const rateType = moduleConfig.moduleSettings?.rateType || 'M';
const languages = moduleConfig.moduleSettings?.languages || ['E'];

const mandt = clientHelper.getSapClient(moduleConfig);

const materializationType = tableConfig.materializationType || "table";
const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("balance_sheet", publishConfig).query(
  (ctx) => `
--The granularity of this query is Client,Company,ChartOfAccounts,HierarchyName,BusinessArea,
--LedgerInGeneralLedgerAccounting,FiscalYear,FiscalPeriod,Hierarchy Node,Language,TargetCurrency.
WITH
  LanguageKey AS (
    SELECT
      LanguageKey_SPRAS
    FROM
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'Languages_T002')}
    WHERE LanguageKey_SPRAS IN UNNEST(${JSON.stringify(languages)})
  ),

  CurrencyConversion AS (
    SELECT
      Companies.Client_MANDT,
      MAX(Companies.FiscalYearVariant_PERIV) AS periv,
      Companies.CompanyCode_BUKRS,
      FiscalDateDimension.FiscalYear,
      FiscalDateDimension.FiscalPeriod,
      Currency.FromCurrency_FCURR,
      Currency.ToCurrency_TCURR,
      MAX_BY(Currency.ExchangeRate_UKURS, FiscalDateDimension.Date) AS ExchangeRate,
      MAX(Currency.ExchangeRate_UKURS) AS MaxExchangeRate,
      AVG(Currency.ExchangeRate_UKURS) AS AvgExchangeRate
    FROM
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'fiscal_date_dim')} AS FiscalDateDimension
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'CompaniesMD')} AS Companies
      ON
        Companies.Client_MANDT = FiscalDateDimension.MANDT
        AND Companies.FiscalYearVariant_PERIV = FiscalDateDimension.periv
        AND FiscalDateDimension.Date <= CURRENT_DATE()
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'CurrencyConversion')} AS Currency
      ON
        FiscalDateDimension.MANDT = Currency.Client_MANDT
        AND FiscalDateDimension.Date = Currency.ConvDate
        AND Companies.CurrencyCode_WAERS = Currency.FromCurrency_FCURR
    WHERE
      Currency.Client_MANDT = '${mandt}'
      AND Currency.ToCurrency_TCURR IN UNNEST(${JSON.stringify(targetCurrencies)})
      --## CORTEX-CUSTOMER Modify the exchange rate type based on your requirement
      AND Currency.ExchangeRateType_KURST = '${rateType}'
    GROUP BY
      Companies.Client_MANDT,
      Companies.CompanyCode_BUKRS,
      FiscalDateDimension.FiscalYear,
      FiscalDateDimension.FiscalPeriod,
      Currency.FromCurrency_FCURR,
      Currency.ToCurrency_TCURR
  )

SELECT
  FSV.Client,
  FSV.CompanyCode,
  FSV.FiscalYear,
  FSV.FiscalPeriod,
  FSV.ChartOfAccounts,
  FSV.HierarchyName,
  FSV.BusinessArea,
  FSV.LedgerInGeneralLedgerAccounting,
  FSV.Node,
  LanguageKey.LanguageKey_SPRAS,
  MAX(FSV.Parent) AS Parent,
  --The following text columns are language dependent.
  MAX(
    -- FSV root nodes have no FAGL_011QT text; the hierarchy name is printed instead.
    COALESCE(NodeText.HierarchyNodeDescription_NODETXT, IF(FSV.Level = 1, FSV.HierarchyName, NULL))
  ) AS NodeText,
  --For parent as root node, hierarchy name is printed as parent text.
  MAX(
    COALESCE(ParentText.HierarchyNodeDescription_NODETXT, IF(FSV.Level = 2, FSV.HierarchyName, NULL))
  ) AS ParentText,
  MAX(FSV.Level) AS Level,
  MAX(FSV.FiscalQuarter) AS FiscalQuarter,
  MAX(FSV.IsLeafNode) AS IsLeafNode,
  --The following text column is language independent.
  MAX(FSV.CompanyText) AS CompanyText,
  SUM(FSV.AmountInLocalCurrency) AS AmountInLocalCurrency,
  -- Balance from FinancialStatement (side-aware for contra items), not re-accumulated here.
  SUM(FSV.CumulativeAmountInLocalCurrency) AS CumulativeAmountInLocalCurrency,
  MAX(FSV.CurrencyKey) AS CurrencyKey,
  -- The following columns are having amount/prices in target currency.
  MAX(CurrencyConversion.ExchangeRate) AS ExchangeRate,
  MAX(CurrencyConversion.MaxExchangeRate) AS MaxExchangeRate,
  AVG(CurrencyConversion.AvgExchangeRate) AS AvgExchangeRate,
  SUM(FSV.AmountInLocalCurrency * CurrencyConversion.ExchangeRate) AS AmountInTargetCurrency,
  -- Balance translated at the period's closing rate.
  SUM(FSV.CumulativeAmountInLocalCurrency * CurrencyConversion.ExchangeRate)
    AS CumulativeAmountInTargetCurrency,
  CurrencyConversion.ToCurrency_TCURR AS TargetCurrency_TCURR

FROM
  (
    SELECT
      Client,
      CompanyCode,
      FiscalYear,
      FiscalPeriod,
      FiscalQuarter,
      ChartOfAccounts,
      HierarchyName,
      HierarchyVersion,
      BusinessArea,
      LedgerInGeneralLedgerAccounting,
      Node,
      Parent,
      FinancialStatementItem,
      Level,
      IsLeafNode,
      CompanyText,
      AmountInLocalCurrency,
      CumulativeAmountInLocalCurrency,
      CurrencyKey
    FROM ${ctx.ref('FinancialStatement')}
    -- BalanceSheetAccountIndicator = 'X'represents GLAccount for BalanceSheet
    WHERE BalanceSheetAccountIndicator = 'X'
  ) AS FSV

LEFT JOIN CurrencyConversion
  ON
    FSV.Client = CurrencyConversion.Client_MANDT
    AND FSV.CompanyCode = CurrencyConversion.CompanyCode_BUKRS
    AND FSV.CurrencyKey = CurrencyConversion.FromCurrency_FCURR
    AND FSV.FiscalYear = CurrencyConversion.FiscalYear
    AND FSV.FiscalPeriod = CurrencyConversion.FiscalPeriod
CROSS JOIN LanguageKey
LEFT JOIN
  ${ctx.ref('FSVTextsMD')} AS NodeText
  ON
    FSV.Client = NodeText.Client_MANDT
    AND FSV.HierarchyName = NodeText.HierarchyID_HRYID
    AND FSV.HierarchyVersion IS NOT DISTINCT FROM NodeText.HierarchyVersion_HRYVER
    AND FSV.Node = NodeText.HierarchyNode_HRYNODE
    AND NodeText.LanguageKey_SPRAS = LanguageKey.LanguageKey_SPRAS
LEFT JOIN
  ${ctx.ref('FSVTextsMD')} AS ParentText
  ON
    FSV.Client = ParentText.Client_MANDT
    AND FSV.HierarchyName = ParentText.HierarchyID_HRYID
    AND FSV.HierarchyVersion IS NOT DISTINCT FROM ParentText.HierarchyVersion_HRYVER
    AND FSV.Parent = ParentText.HierarchyNode_HRYNODE
    AND ParentText.LanguageKey_SPRAS = LanguageKey.LanguageKey_SPRAS
GROUP BY
  FSV.Client,
  FSV.CompanyCode,
  FSV.ChartOfAccounts,
  FSV.HierarchyName,
  FSV.BusinessArea,
  FSV.LedgerInGeneralLedgerAccounting,
  FSV.FiscalYear,
  FSV.FiscalPeriod,
  FSV.Node,
  LanguageKey.LanguageKey_SPRAS,
  CurrencyConversion.ToCurrency_TCURR
`
);
