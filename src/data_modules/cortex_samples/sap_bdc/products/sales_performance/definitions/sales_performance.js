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
const materializationType = tableConfig.materializationType || "view";
const date = require("includes/date.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "sales_order",
    "sales_order_item",
  ]
);

const filters = tableConfig.filters || {};
if (
  filters.delivery_status_complete !== undefined &&
  filters.open_delivery_statuses === undefined
) {
  const legacyCompleteStatuses = Array.isArray(filters.delivery_status_complete)
    ? filters.delivery_status_complete
        .map((v) => String(v).trim().toUpperCase())
        .filter((v) => v.length > 0)
    : null;
  const isDefaultLegacyCompleteStatus =
    legacyCompleteStatuses !== null &&
    legacyCompleteStatuses.length === 1 &&
    legacyCompleteStatuses[0] === "C";
  if (!isDefaultLegacyCompleteStatus) {
    throw new Error(
      "sales_performance: tableConfig.filters.delivery_status_complete is no longer supported; " +
        "migrate your override to tableConfig.filters.open_delivery_statuses (default ['A', 'B'])."
    );
  }
}

const resolveFilterList = (key, value, fallback) => {
  if (value === undefined || value === null) {
    return fallback;
  }
  if (!Array.isArray(value)) {
    throw new Error(
      `sales_performance: tableConfig.filters.${key} must be an array, got ${JSON.stringify(value)}.`
    );
  }
  return value.map((v) => String(v).trim().toUpperCase()).filter((v) => v.length > 0);
};

const buildInPredicate = (sqlExpr, values) =>
  values.length > 0 ? `${sqlExpr} IN (${sql_helper.formatFilterArray(values)})` : "FALSE";

const openDeliveryStatuses = resolveFilterList(
  "open_delivery_statuses",
  filters.open_delivery_statuses,
  ["A", "B"]
);

const isDeliveryOverdueCondition = `header.RequestedDeliveryDate IS NOT NULL
      AND CURRENT_DATE() > header.RequestedDeliveryDate
      AND COALESCE(TRIM(item.SalesDocumentRjcnReason), '') = ''
      AND NOT COALESCE(item.IsReturnsItem, FALSE)
      AND COALESCE(item.OrderQuantity, CAST(0 AS NUMERIC)) > CAST(0 AS NUMERIC)
      AND ${buildInPredicate("UPPER(COALESCE(TRIM(item.TotalDeliveryStatus), ''))", openDeliveryStatuses)}`;

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
date_dimension AS (
  ${date.getDateDimension()}
)
SELECT
  header.SalesOrder AS sales_order,
  item.SalesOrderItem AS sales_order_item,
  header.SalesOrderType AS sales_order_type,
  header.SalesOrderDate AS sales_order_date,
  header.SalesOrganization AS sales_organization,
  header.OrganizationDivision AS organization_division,
  header.DistributionChannel AS distribution_channel,
  header.SoldToParty AS sold_to_party,
  customer.CustomerName AS customer_name,
  item.ProductGroup AS product_group,
  item.Product AS product,
  item.SalesOrderItemText AS sales_order_item_text,
  item.OrderQuantity AS order_quantity,
  item.OrderQuantityUnit AS order_quantity_unit,
  header.TotalNetAmount AS total_net_amount,
  item.NetAmount AS net_amount,
  item.TransactionCurrency AS transaction_currency,
  item.DeliveryStatus AS delivery_status,
  item.TotalDeliveryStatus AS total_delivery_status,
  header.RequestedDeliveryDate AS requested_delivery_date,
  header.DeliveryBlockReason AS delivery_block_reason,
  header.OverallTotalDeliveryStatus AS overall_total_delivery_status,
  CASE
    WHEN ${isDeliveryOverdueCondition}
      THEN TRUE
    ELSE FALSE
  END AS is_delivery_overdue,
  dimensional_document_date.cal_year AS year_of_sales_document,
  dimensional_document_date.cal_month AS month_of_sales_document,
  dimensional_document_date.cal_quarter AS quarter_of_sales_document,
  dimensional_delivery_date.cal_year AS year_of_requested_delivery,
  dimensional_delivery_date.cal_month AS month_of_requested_delivery,
  dimensional_delivery_date.cal_quarter AS quarter_of_requested_delivery,
  header.SalesOrderProcessingType AS sales_order_processing_type,
  item.SalesOrderItemCategory AS sales_order_item_category,
  item.SalesOrderItemType AS sales_order_item_type,
  item.SalesDocumentRjcnReason AS sales_document_rjcn_reason,
  CASE
    WHEN COALESCE(TRIM(item.SalesDocumentRjcnReason), '') != '' THEN TRUE
    ELSE FALSE
  END AS is_rejected,
  COALESCE(item.IsReturnsItem, FALSE) AS is_returns_item,
  item.StatisticalValueControl AS statistical_value_control,
  CASE
    WHEN COALESCE(TRIM(item.StatisticalValueControl), '') != '' THEN CAST(0 AS NUMERIC)
    ELSE item.NetAmount
  END AS signed_net_amount
FROM ${ctx.ref(moduleConfig.sources.sapBdcSalesOrder.projectId, moduleConfig.sources.sapBdcSalesOrder.datasetId, "salesorder")} AS header
JOIN ${ctx.ref(moduleConfig.sources.sapBdcSalesOrder.projectId, moduleConfig.sources.sapBdcSalesOrder.datasetId, "salesorderitem")} AS item
  ON header.SalesOrder = item.SalesOrder
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapBdcCustomer.projectId, moduleConfig.sources.sapBdcCustomer.datasetId, "customer")} AS customer
  ON header.SoldToParty = customer.Customer
LEFT JOIN date_dimension AS dimensional_document_date
  ON header.SalesOrderDate = dimensional_document_date.date
LEFT JOIN date_dimension AS dimensional_delivery_date
  ON header.RequestedDeliveryDate = dimensional_delivery_date.date
`
);
