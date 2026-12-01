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
const materializationType = tableConfig.materializationType || "incremental";
const date = require("includes/date.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");
const incremental = require("includes/incremental.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "sales_document_number_vbeln",
    "sales_document_item_number_posnr"
  ]
);

const filters = tableConfig.filters || {};
const safeLanguage = sql_helper.escapeSqlStringLiteral(filters.language ?? "E");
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

const deliverableDocumentCategories = resolveFilterList(
  "deliverable_document_categories",
  filters.deliverable_document_categories,
  ["C", "I"]
);
const nonCommercialDocumentCategories = resolveFilterList(
  "non_commercial_document_categories",
  filters.non_commercial_document_categories,
  ["0", "A", "B", "D", "G"]
);
const negativeValueDocumentCategories = resolveFilterList(
  "negative_value_document_categories",
  filters.negative_value_document_categories,
  ["H", "K"]
);
const openDeliveryStatuses = resolveFilterList(
  "open_delivery_statuses",
  filters.open_delivery_statuses,
  ["A", "B"]
);
const isDeliveryOverdueCondition = `header.requested_delivery_date_vdatu IS NOT NULL
      AND CURRENT_DATE() > header.requested_delivery_date_vdatu
      AND ${buildInPredicate("UPPER(COALESCE(TRIM(header.document_category_vbtyp), ''))", deliverableDocumentCategories)}
      AND COALESCE(TRIM(item.rejection_reason_abgru), '') = ''
      AND COALESCE(TRIM(item.returns_item_shkzg), '') = ''
      AND ${buildInPredicate("UPPER(COALESCE(TRIM(item_status.overall_delivery_status_of_the_item_lfgsa), ''))", openDeliveryStatuses)}
      AND COALESCE(delivered_quantity.total_delivered_quantity, CAST(0 AS NUMERIC)) < item.cumulative_order_quantity_kwmeng`;
const deliveredQuantityExpr = `CASE
    WHEN COALESCE(TRIM(item.returns_item_shkzg), '') != ''
    THEN CAST(0 AS NUMERIC)
    ELSE COALESCE(delivered_quantity.total_delivered_quantity, CAST(0 AS NUMERIC))
  END`;

publisher
  .publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig)
  .preOps((ctx) =>
    ctx.incremental()
      ? [`ALTER TABLE ${ctx.self()} ADD COLUMN IF NOT EXISTS delivered_quantity_lfimg NUMERIC`]
      : []
  )
  .query(
  (ctx) => {
    const watermarkFilter = incremental.getFilter(ctx, [
      "header.source_last_updated_at",
      "item.source_last_updated_at",
      "header_status.source_last_updated_at",
      "item_status.source_last_updated_at",
      "customer.source_last_updated_at",
      "product.source_last_updated_at",
      "salesorg.source_last_updated_at",
      "division.source_last_updated_at",
      "delivered_quantity.source_last_updated_at"
    ]);
    return `
WITH date_dimension AS (
  ${date.getDateDimension()}
),
delivered_quantity AS (
  SELECT
    lips.client_mandt,
    lips.internal_reference_document_number_vgbel,
    lips.internal_reference_document_item_vgpos,
    SUM(
      CASE
        WHEN COALESCE(TRIM(lips.returns_item_shkzg), '') = ''
          AND (
            COALESCE(TRIM(lips.sd_document_category_vgtyp), '') = ''
            OR UPPER(TRIM(lips.sd_document_category_vgtyp)) = UPPER(COALESCE(TRIM(ref_header.document_category_vbtyp), ''))
          )
          AND lips.sales_unit_vrkme IS NOT DISTINCT FROM ref_item.sales_unit_vrkme
        THEN COALESCE(lips.actual_quantity_delivered_in_sales_units_lfimg, CAST(0 AS NUMERIC))
        ELSE CAST(0 AS NUMERIC)
      END
    ) AS total_delivered_quantity,
    MAX(lips.source_last_updated_at) AS source_last_updated_at
  FROM ${ctx.ref(moduleConfig.sources.sapDeliveryDocuments.datasetId, "delivery_document_items")} AS lips
  JOIN ${ctx.ref(moduleConfig.sources.sapSalesDocuments.datasetId, "sales_document_items")} AS ref_item
    ON lips.client_mandt = ref_item.client_mandt
    AND lips.internal_reference_document_number_vgbel = ref_item.document_number_vbeln
    AND lips.internal_reference_document_item_vgpos = ref_item.item_number_posnr
  JOIN ${ctx.ref(moduleConfig.sources.sapSalesDocuments.datasetId, "sales_document_headers")} AS ref_header
    ON ref_item.client_mandt = ref_header.client_mandt
    AND ref_item.document_number_vbeln = ref_header.document_number_vbeln
  GROUP BY
    lips.client_mandt,
    lips.internal_reference_document_number_vgbel,
    lips.internal_reference_document_item_vgpos
)${ctx.when(
  ctx.incremental(),
  `,
existing_state AS (
  SELECT
    client_mandt,
    sales_document_number_vbeln,
    sales_document_item_number_posnr,
    LOGICAL_OR(COALESCE(is_delivery_overdue, FALSE)) AS is_delivery_overdue,
    MAX(delivered_quantity_lfimg) AS delivered_quantity_lfimg
  FROM ${ctx.self()}
  WHERE is_delivery_overdue IS TRUE
    OR COALESCE(delivered_quantity_lfimg, CAST(0 AS NUMERIC)) != CAST(0 AS NUMERIC)
  GROUP BY
    client_mandt,
    sales_document_number_vbeln,
    sales_document_item_number_posnr
)`,
  ""
)}
SELECT
  item.client_mandt AS client_mandt,
  item.document_number_vbeln AS sales_document_number_vbeln,
  item.item_number_posnr AS sales_document_item_number_posnr,
  COALESCE(salesorg.language_key_spras, '${safeLanguage}') AS language_key_spras,
  header.sales_organization_vkorg AS sales_organization_vkorg,
  salesorg.name_vtext AS sales_organization_name_vtext,
  header.division_spart AS division_spart,
  division.name_vtext AS division_name_vtext,
  header.sold_to_party_kunnr AS sold_to_party_kunnr,
  customer.name1_name1 AS customer_name_name1,
  item.material_number_matnr AS material_number_matnr,
  product.material_text_maktx AS material_text_maktx,
  item.net_value_of_the_sales_document_item_in_document_currency_netwr AS net_value_in_document_currency_netwr,
  header.document_currency_waerk AS document_currency_waerk,
  header.requested_delivery_date_vdatu AS requested_delivery_date_vdatu,
  header.delivery_block_lifsk AS delivery_block_lifsk,
  item_status.delivery_status_lfsta AS item_delivery_status_lfsta,
  item_status.overall_delivery_status_of_the_item_lfgsa AS overall_item_delivery_status_lfgsa,
  header_status.delivery_status_lfstk AS header_delivery_status_lfstk,
  header_status.overall_delivery_status_lfgsk AS overall_header_delivery_status_lfgsk,
  dimensional_document_date.cal_year AS year_of_sales_document,
  dimensional_document_date.cal_month AS month_of_sales_document,
  dimensional_document_date.cal_quarter AS quarter_of_sales_document,
  dimensional_delivery_date.cal_year AS year_of_requested_delivery,
  dimensional_delivery_date.cal_month AS month_of_requested_delivery,
  dimensional_delivery_date.cal_quarter AS quarter_of_requested_delivery,
  CASE
    WHEN ${isDeliveryOverdueCondition}
    THEN TRUE
    ELSE FALSE
  END AS is_delivery_overdue,
  header.document_category_vbtyp AS document_category_vbtyp,
  header.document_type_auart AS document_type_auart,
  item.rejection_reason_abgru AS rejection_reason_abgru,
  CASE
    WHEN COALESCE(TRIM(item.rejection_reason_abgru), '') != '' THEN TRUE
    ELSE FALSE
  END AS is_rejected,
  item.returns_item_shkzg AS returns_item_shkzg,
  item.statistical_values_kowrr AS statistical_values_kowrr,
  item.cumulative_order_quantity_kwmeng AS cumulative_order_quantity_kwmeng,
  item.sales_unit_vrkme AS sales_unit_vrkme,
  ${deliveredQuantityExpr} AS delivered_quantity_lfimg,
  CASE
    WHEN COALESCE(TRIM(item.statistical_values_kowrr), '') != ''
      OR ${buildInPredicate("UPPER(COALESCE(TRIM(header.document_category_vbtyp), ''))", nonCommercialDocumentCategories)}
    THEN CAST(0 AS NUMERIC)
    WHEN ${buildInPredicate("UPPER(COALESCE(TRIM(header.document_category_vbtyp), ''))", negativeValueDocumentCategories)}
    THEN -1 * item.net_value_of_the_sales_document_item_in_document_currency_netwr
    ELSE item.net_value_of_the_sales_document_item_in_document_currency_netwr
  END AS signed_net_value_in_document_currency,
  GREATEST(
    IFNULL(header.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(item.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(header_status.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(item_status.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(customer.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(product.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(salesorg.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(division.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(delivered_quantity.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM ${ctx.ref(moduleConfig.sources.sapSalesDocuments.datasetId, "sales_document_items")} AS item
JOIN ${ctx.ref(moduleConfig.sources.sapSalesDocuments.datasetId, "sales_document_headers")} AS header
  ON item.client_mandt = header.client_mandt
  AND item.document_number_vbeln = header.document_number_vbeln
JOIN ${ctx.ref(moduleConfig.sources.sapSalesDocuments.datasetId, "sales_document_header_statuses")} AS header_status
  ON header.client_mandt = header_status.client_mandt
  AND header.document_number_vbeln = header_status.sales_document_vbeln
JOIN ${ctx.ref(moduleConfig.sources.sapSalesDocuments.datasetId, "sales_document_item_statuses")} AS item_status
  ON item.client_mandt = item_status.client_mandt
  AND item.document_number_vbeln = item_status.sales_document_vbeln
  AND item.item_number_posnr = item_status.sales_document_item_posnr
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapCustomers.datasetId, "customers")} AS customer
  ON header.client_mandt = customer.client_mandt
  AND header.sold_to_party_kunnr = customer.customer_number_kunnr
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapMaterials.datasetId, "materials")} AS product
  ON item.client_mandt = product.client_mandt
  AND item.material_number_matnr = product.material_number_matnr
  AND product.language_key_spras = '${safeLanguage}'
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapSalesOrganizationalStructure.datasetId, "sales_organizations")} AS salesorg
  ON header.client_mandt = salesorg.client_mandt
  AND header.sales_organization_vkorg = salesorg.sales_organization_vkorg
  AND salesorg.language_key_spras = '${safeLanguage}'
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapSalesOrganizationalStructure.datasetId, "divisions")} AS division
  ON header.client_mandt = division.client_mandt
  AND header.division_spart = division.division_spart
  AND division.language_key_spras = '${safeLanguage}'
LEFT JOIN delivered_quantity AS delivered_quantity
  ON item.client_mandt = delivered_quantity.client_mandt
  AND item.document_number_vbeln = delivered_quantity.internal_reference_document_number_vgbel
  AND item.item_number_posnr = delivered_quantity.internal_reference_document_item_vgpos
LEFT JOIN date_dimension AS dimensional_document_date
  ON header.document_date_audat = dimensional_document_date.date
LEFT JOIN date_dimension AS dimensional_delivery_date
  ON header.requested_delivery_date_vdatu = dimensional_delivery_date.date
${ctx.when(
  ctx.incremental(),
  `LEFT JOIN existing_state
  ON item.client_mandt = existing_state.client_mandt
  AND item.document_number_vbeln = existing_state.sales_document_number_vbeln
  AND item.item_number_posnr = existing_state.sales_document_item_number_posnr`,
  ""
)}
${sql_helper.buildDynamicWhere([
  ctx.when(
    ctx.incremental(),
    `(${watermarkFilter} OR (COALESCE((${isDeliveryOverdueCondition}), FALSE) != COALESCE(existing_state.is_delivery_overdue, FALSE)) OR ((${deliveredQuantityExpr}) != COALESCE(existing_state.delivered_quantity_lfimg, CAST(0 AS NUMERIC))))`,
    ""
  )
])}
`;
  }
);