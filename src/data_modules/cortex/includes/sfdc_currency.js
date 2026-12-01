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
 * Reusable Salesforce multi-currency helper for static (CurrencyType) and
 * dated (DatedConversionRate with CurrencyType fallback) corporate currency conversions.
 */

/**
 * Returns a SQL subquery selecting the single active corporate currency
 * (IsCorporate IS TRUE AND IsActive IS TRUE) deduplicated deterministically by SystemModstamp.
 *
 * @param {string} currencyTypeTableRef Reference to the currency_type foundation table.
 * @return {string} SQL SELECT subquery string.
 */
function corporateCurrencySubquery(currencyTypeTableRef) {
  return `SELECT
    IsoCode,
    DecimalPlaces,
    SystemModstamp
  FROM
    ${currencyTypeTableRef}
  WHERE
    IsCorporate IS TRUE
    AND IsActive IS TRUE
  ORDER BY
    SystemModstamp DESC
  LIMIT 1`;
}

/**
 * Converts a transaction-currency amount expression into Salesforce corporate currency
 * using either dated conversion rates (with static CurrencyType fallback) or static
 * CurrencyType conversion rates, rounded to corporate_currency.DecimalPlaces.
 *
 * @param {string} amountExpr SQL expression for the transaction-currency amount.
 * @param {!Object=} options Optional alias configuration:
 *   - datedAlias: Table alias of dated_conversion_rate (null for static mode).
 *   - sourceAlias: Table alias of currency_type joined on transaction currency IsoCode.
 *   - corporateAlias: Table alias of corporate currency subquery.
 * @return {string} SQL expression computing rounded corporate currency amount.
 */
function convertToCorporateCurrency(
  amountExpr,
  {
    datedAlias = null,
    sourceAlias = "source_currency",
    corporateAlias = "corporate_currency",
  } = {}
) {
  const rateExpr = datedAlias
    ? `COALESCE(${datedAlias}.ConversionRate, ${sourceAlias}.ConversionRate)`
    : `${sourceAlias}.ConversionRate`;
  return `ROUND(SAFE_DIVIDE(${amountExpr}, ${rateExpr}), ${corporateAlias}.DecimalPlaces)`;
}

module.exports = {
  corporateCurrencySubquery,
  convertToCorporateCurrency,
};
