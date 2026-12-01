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
const finance = require("includes/finance.js");

const materializationType = tableConfig.materializationType || "table";
const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("financial_statement", publishConfig).query(
  (ctx) => `
WITH RECURSIVE
${finance.getFsvAccountNodesCtes(ctx, moduleConfig.sources.sapModule.datasetId)},

  BaseTransactions AS (
    SELECT
      Client_MANDT AS Client,
      CompanyCode_BUKRS AS CompanyCode,
      BusinessArea_GSBER AS BusinessArea,
      LedgerInGeneralLedgerAccounting_RLDNR AS ledger,
      ProfitCenter_PRCTR AS ProfitCenter,
      CostCenter_KOSTL AS CostCenter,
      GeneralLedgerAccount_HKONT AS glaccount,
      FiscalYear_GJAHR AS FiscalYear,
      FiscalPeriod_MONAT AS FiscalPeriod,
      Indicator_AccountIsABalanceSheetAccount_XBILK AS BalanceSheetAccountIndicator,
      PlStatementAccountType_GVTYP AS PLAccountIndicator,
      -- AmountInLocalCurrency_DMBTR is in company code currency, not document currency.
      LocalCurrency_HWAER AS currency,
      SUM(AmountInLocalCurrency_DMBTR) AS period_amount
    FROM
      ${ctx.ref('AccountingDocuments')}
    GROUP BY
      Client_MANDT, CompanyCode_BUKRS, BusinessArea_GSBER, LedgerInGeneralLedgerAccounting_RLDNR,
      ProfitCenter_PRCTR, CostCenter_KOSTL, GeneralLedgerAccount_HKONT, FiscalYear_GJAHR,
      FiscalPeriod_MONAT, Indicator_AccountIsABalanceSheetAccount_XBILK, PlStatementAccountType_GVTYP,
      LocalCurrency_HWAER
  ),

  UniqueCombinations AS (
    SELECT DISTINCT
      Client,
      CompanyCode,
      BusinessArea,
      ledger,
      ProfitCenter,
      CostCenter,
      glaccount,
      BalanceSheetAccountIndicator,
      PLAccountIndicator,
      currency
    FROM
      BaseTransactions
  ),

  -- One row per fiscal year variant and period (fiscal_date_dim has one row per day).
  FiscalPeriods AS (
    SELECT
      mandt,
      periv,
      FiscalYear,
      FiscalPeriod,
      MIN(FiscalQuarter) AS FiscalQuarter
    FROM
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'fiscal_date_dim')}
    GROUP BY
      mandt, periv, FiscalYear, FiscalPeriod
  ),

  PeriodGrid AS (
    SELECT
      c.*,
      CompaniesMD.ChartOfAccounts_KTOPL AS company_ktopl,
      CompaniesMD.CompanyText_BUTXT AS CompanyText,
      p.FiscalYear,
      p.FiscalPeriod,
      p.FiscalQuarter
    FROM
      UniqueCombinations c
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sapMasterData.datasetId, 'CompaniesMD')} AS CompaniesMD
      ON
        c.Client = CompaniesMD.Client_MANDT
        AND c.CompanyCode = CompaniesMD.CompanyCode_BUKRS
    INNER JOIN
      FiscalPeriods AS p
      ON
        c.Client = p.mandt
        AND COALESCE(CompaniesMD.FiscalyearVariant_PERIV, 'K4') = p.periv
  ),

  DensedTransactions AS (
    SELECT
      g.*,
      COALESCE(t.period_amount, 0) AS period_amount
    FROM
      PeriodGrid g
    LEFT JOIN
      BaseTransactions t
      ON
        g.Client = t.Client
        AND g.CompanyCode = t.CompanyCode
        AND g.BusinessArea IS NOT DISTINCT FROM t.BusinessArea
        AND g.ledger IS NOT DISTINCT FROM t.ledger
        AND g.ProfitCenter IS NOT DISTINCT FROM t.ProfitCenter
        AND g.CostCenter IS NOT DISTINCT FROM t.CostCenter
        AND g.glaccount = t.glaccount
        AND g.BalanceSheetAccountIndicator IS NOT DISTINCT FROM t.BalanceSheetAccountIndicator
        AND g.PLAccountIndicator IS NOT DISTINCT FROM t.PLAccountIndicator
        AND g.currency IS NOT DISTINCT FROM t.currency
        AND g.FiscalYear = t.FiscalYear
        AND LTRIM(g.FiscalPeriod, '0') = LTRIM(t.FiscalPeriod, '0')
  ),

  CarryForward AS (
    SELECT
      Client,
      CompanyCode,
      BusinessArea,
      ledger,
      ProfitCenter,
      CostCenter,
      glaccount,
      FiscalYear,
      FiscalPeriod,
      FiscalQuarter,
      BalanceSheetAccountIndicator,
      PLAccountIndicator,
      currency,
      company_ktopl,
      CompanyText,
      period_amount,
      CASE
        WHEN BalanceSheetAccountIndicator = 'X' THEN
          SUM(period_amount) OVER (
            PARTITION BY
              Client, CompanyCode, ledger, BusinessArea, ProfitCenter, CostCenter, glaccount, currency,
              BalanceSheetAccountIndicator, PLAccountIndicator
            ORDER BY FiscalYear ASC, FiscalPeriod ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
          )
        ELSE
          SUM(period_amount) OVER (
            PARTITION BY
              Client, CompanyCode, ledger, BusinessArea, ProfitCenter, CostCenter, glaccount, currency,
              BalanceSheetAccountIndicator, PLAccountIndicator, FiscalYear
            ORDER BY FiscalPeriod ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
          )
      END AS amount
    FROM
      DensedTransactions
  ),

  -- Balance of each G/L account per company code, ledger and period in local currency
  -- (DMBTR), summed across business area, profit center, cost center and document currency
  -- (cumulative for balance sheet accounts, year-to-date for P&L accounts). It decides on
  -- which side of a contra item pair (FAGL_011ZC-XSOLL / XHABN) the account is reported;
  -- a zero balance counts as debit.
  AccountBalance AS (
    SELECT
      Client,
      CompanyCode,
      ledger,
      glaccount,
      FiscalYear,
      FiscalPeriod,
      SUM(amount) AS account_balance
    FROM
      CarryForward
    GROUP BY
      Client, CompanyCode, ledger, glaccount, FiscalYear, FiscalPeriod
  ),

  -- Each account row is expanded to its FSV nodes (leaf item and ancestors, one row per
  -- node). For accounts with assignments for both balance sides, a node that is relevant
  -- for one side only carries the balance only while the account balance is on that side;
  -- its periodic amount is the change of that side balance, so period amounts and
  -- cumulative amounts stay consistent when the balance changes side.
  FSVAccountNodeBalances AS (
    SELECT
      CF.*,
      FSV.ktopl AS ChartOfAccounts,
      FSV.versn AS HierarchyName,
      FSV.node AS Node,
      FSV.parent AS Parent,
      FSV.level AS Level,
      FSV.isleafnode AS IsLeafNode,
      IF(
        NOT (FSV.has_debit_assignment AND FSV.has_credit_assignment)
        OR (FSV.is_debit_relevant AND COALESCE(AB.account_balance, 0) >= 0)
        OR (FSV.is_credit_relevant AND COALESCE(AB.account_balance, 0) < 0),
        CF.amount,
        0
      ) AS side_amount
    FROM
      CarryForward AS CF
    INNER JOIN
      fsv_account_nodes AS FSV
      ON
        CF.Client = FSV.mandt
        AND CF.company_ktopl = FSV.ktopl
        AND ${finance.normalizeAlpha10('CF.glaccount')} = ${finance.normalizeAlpha10('FSV.saknr')}
    LEFT JOIN
      AccountBalance AS AB
      ON
        CF.Client = AB.Client
        AND CF.CompanyCode = AB.CompanyCode
        AND CF.ledger IS NOT DISTINCT FROM AB.ledger
        AND CF.glaccount = AB.glaccount
        AND CF.FiscalYear = AB.FiscalYear
        AND CF.FiscalPeriod = AB.FiscalPeriod
  ),

  FSVGLAccounts AS (
    SELECT
      NB.Client AS Client,
      NB.glaccount AS GeneralLedgerAccount,
      NB.ChartOfAccounts AS ChartOfAccounts,
      NB.HierarchyName AS HierarchyName,
      CAST(NULL AS STRING) AS HierarchyVersion,
      NB.CompanyCode AS CompanyCode,
      NB.BusinessArea AS BusinessArea,
      NB.ledger AS LedgerInGeneralLedgerAccounting,
      NB.ProfitCenter AS ProfitCenter,
      NB.CostCenter AS CostCenter,
      NB.BalanceSheetAccountIndicator AS BalanceSheetAccountIndicator,
      NB.PLAccountIndicator AS PLAccountIndicator,
      NB.FiscalYear AS FiscalYear,
      NB.FiscalPeriod AS FiscalPeriod,
      NB.FiscalQuarter AS FiscalQuarter,
      NB.Parent AS Parent,
      NB.Node AS Node,
      NB.Node AS FinancialStatementItem,
      NB.Level AS Level,
      NB.IsLeafNode AS IsLeafNode,
      NB.side_amount - COALESCE(
        IF(
          NB.BalanceSheetAccountIndicator = 'X',
          LAG(NB.side_amount) OVER (
            PARTITION BY
              NB.Client, NB.CompanyCode, NB.ledger, NB.BusinessArea, NB.ProfitCenter,
              NB.CostCenter, NB.glaccount, NB.currency, NB.BalanceSheetAccountIndicator,
              NB.PLAccountIndicator, NB.ChartOfAccounts, NB.HierarchyName, NB.Node
            ORDER BY NB.FiscalYear ASC, NB.FiscalPeriod ASC
          ),
          LAG(NB.side_amount) OVER (
            PARTITION BY
              NB.Client, NB.CompanyCode, NB.ledger, NB.BusinessArea, NB.ProfitCenter,
              NB.CostCenter, NB.glaccount, NB.currency, NB.BalanceSheetAccountIndicator,
              NB.PLAccountIndicator, NB.ChartOfAccounts, NB.HierarchyName, NB.Node, NB.FiscalYear
            ORDER BY NB.FiscalPeriod ASC
          )
        ),
        0
      ) AS AmountInLocalCurrency,
      NB.side_amount AS CumulativeAmountInLocalCurrency,
      NB.currency AS CurrencyKey,
      NB.CompanyText AS CompanyText
    FROM
      FSVAccountNodeBalances AS NB
  )

SELECT
  Client,
  CompanyCode,
  FiscalYear,
  FiscalPeriod,
  ChartOfAccounts,
  HierarchyName,
  BusinessArea,
  LedgerInGeneralLedgerAccounting,
  ProfitCenter,
  CostCenter,
  Node,
  ANY_VALUE(HierarchyVersion) AS HierarchyVersion,
  ANY_VALUE(Parent) AS Parent,
  ANY_VALUE(FiscalQuarter) AS FiscalQuarter,
  ANY_VALUE(FinancialStatementItem) AS FinancialStatementItem,
  ANY_VALUE(Level) AS Level,
  ANY_VALUE(IsLeafNode) AS IsLeafNode,
  BalanceSheetAccountIndicator,
  PLAccountIndicator,
  ANY_VALUE(CompanyText) AS CompanyText,
  ANY_VALUE(CurrencyKey) AS CurrencyKey,
  SUM(AmountInLocalCurrency) AS AmountInLocalCurrency,
  SUM(CumulativeAmountInLocalCurrency) AS CumulativeAmountInLocalCurrency
FROM
  FSVGLAccounts
GROUP BY
  Client,
  CompanyCode,
  ChartOfAccounts,
  HierarchyName,
  BusinessArea,
  LedgerInGeneralLedgerAccounting,
  ProfitCenter,
  CostCenter,
  FiscalYear,
  FiscalPeriod,
  Node,
  BalanceSheetAccountIndicator,
  PLAccountIndicator
`
);
