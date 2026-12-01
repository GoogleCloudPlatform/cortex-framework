# Financial Analysis Agent

Pre-built BigQuery Conversational Analytics Data Agent template for Corporate Financial Controllers, FP&A Analysts, and Working Capital Managers operating on **SAP S/4HANA** or **SAP ECC** Finance & Controlling (`sap_fi`, `sap_co`, `sap_mm`).

## Required Cortex Data Products

Ensure the following Data Products are enabled under `data.modules.products` in `config.yaml` before running `cortex-create-ca-agents`:

### Primary Finance Consumption Data Products
- `financial_statements` (`cortex.sap.products.financial_statements` — `balance_sheet`, `profit_and_loss`)
- `accounts_payable_insights` (`cortex.sap.products.accounts_payable_insights` — `accounts_payable_insights`, `accounts_payable_aging_by_vendor`, `accounts_payable_turnover_by_fiscal_period`, `cash_discount_utilization_by_fiscal_period`, `days_payable_outstanding_by_fiscal_period`)
- `accounts_receivable_insights` (`cortex.sap.products.accounts_receivable_insights` — `accounts_receivable_insights`, `accounts_receivable_aging_by_customer`, `billing_and_collections_by_fiscal_period`, `days_sales_outstanding_by_fiscal_period`, `fiscal_periods_by_company_code`)

### Supporting Drill-Down Data Products
- `cost_and_profit_centers` (`cortex.sap.products.cost_and_profit_centers` — `cost_centers`, `profit_centers`)
- `budget_allocations` (`cortex.sap.products.budget_allocations` — `budget_balances`, `budget_documents`)

## Example `config.yaml` Usage

```yaml
conversationalAnalytics:
  enabled: true
  agents:
    - agentId: cortex-sap-financial-analysis-agent
      enabled: true
      contextVersion: published
      agentSettings: "../src/agents/cortex/sap/financial_analysis/agent_settings.yaml"
```

## Customization Notes
- **Reporting Currency & Language**: All five golden SQL queries accept `@target_currency` (`target_currency = @target_currency`) and filter English text descriptions (`language_key_spras = 'E'`, `language_spras = 'E'`). Adjust `moduleSettings.targetCurrencies` on the Finance Consumption Data Products and update `system_instruction.md` if your primary corporate reporting currency or logon language differs.
