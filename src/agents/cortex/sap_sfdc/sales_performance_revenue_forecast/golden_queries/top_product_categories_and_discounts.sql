-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- Ranks the top 5 product categories in @target_currency across booked SAP material group orders
-- and open Salesforce opportunity line-item pipeline for the active year (without double-counting
-- Closed-Won CRM deals), alongside average non-null line-item discount percentage.
WITH active_year AS (
  SELECT
    COALESCE(
      MAX(IF(year_of_sales_document = EXTRACT(YEAR FROM CURRENT_DATE()), year_of_sales_document, NULL)),
      MAX(year_of_sales_document),
      EXTRACT(YEAR FROM CURRENT_DATE())
    ) AS target_year
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance`
  WHERE document_currency_waerk = @target_currency
),
sap_material_lookup AS (
  -- Deduplicate materials to 1 row per normalized material number across SAP clients (MANDT)
  SELECT
    NULLIF(LTRIM(TRIM(mat.material_number_matnr), '0'), '') AS norm_matnr,
    ARRAY_AGG(
      COALESCE(grp.material_group_name_wgbez, mat.material_group_matkl)
      IGNORE NULLS
      ORDER BY mat.client_mandt ASC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS material_category_name
  FROM `{materials.project_id}.{materials.dataset_id}.materials` AS mat
  LEFT JOIN `{materials.project_id}.{materials.dataset_id}.material_groups` AS grp
    ON mat.client_mandt = grp.client_mandt
    AND mat.material_group_matkl = grp.material_group_matkl
    AND grp.language_key_spras = 'E'
  WHERE mat.language_key_spras = 'E'
    AND NULLIF(LTRIM(TRIM(mat.material_number_matnr), '0'), '') IS NOT NULL
  GROUP BY 1
),
sap_category_sales AS (
  SELECT
    COALESCE(mg.material_group_name_wgbez, m.material_group_matkl, 'Uncategorized SAP Material') AS product_category,
    sp.document_currency_waerk AS currency_code,
    COUNT(DISTINCT sp.sales_document_number_vbeln) AS sap_order_count,
    ROUND(SUM(COALESCE(sp.net_value_in_document_currency_netwr, 0)), 2) AS sap_order_net_value
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance` AS sp
  CROSS JOIN active_year AS ay
  LEFT JOIN `{materials.project_id}.{materials.dataset_id}.materials` AS m
    ON sp.client_mandt = m.client_mandt
    AND sp.material_number_matnr = m.material_number_matnr
    AND m.language_key_spras = 'E'
  LEFT JOIN `{materials.project_id}.{materials.dataset_id}.material_groups` AS mg
    ON m.client_mandt = mg.client_mandt
    AND m.material_group_matkl = mg.material_group_matkl
    AND mg.language_key_spras = 'E'
  WHERE sp.document_currency_waerk = @target_currency
    AND sp.year_of_sales_document = ay.target_year
  GROUP BY 1, 2
),
sfdc_line_items_by_category AS (
  SELECT
    COALESCE(
      mg.material_category_name,
      li.product_family,
      op.primary_product_family,
      'Uncategorized CRM Product'
    ) AS product_category,
    op.corporate_currency_code AS currency_code,
    COUNT(DISTINCT op.opportunity_id) AS sfdc_opportunity_count,
    ROUND(
      SUM(
        IF(
          COALESCE(op.is_opportunity_won, FALSE),
          COALESCE(li.total_price_corporate_currency, 0),
          0
        )
      ),
      2
    ) AS sfdc_won_line_item_value_memo,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(op.is_opportunity_closed, FALSE),
          COALESCE(li.total_price_corporate_currency, 0),
          0
        )
      ),
      2
    ) AS sfdc_open_line_item_value,
    ROUND(AVG(li.discount_percentage), 2) AS avg_line_item_discount_pct
  FROM `{opportunity_pipeline.project_id}.{opportunity_pipeline.dataset_id}.opportunity_pipeline` AS op
  CROSS JOIN active_year AS ay
  CROSS JOIN UNNEST(op.line_items) AS li
  LEFT JOIN sap_material_lookup AS mg
    ON NULLIF(LTRIM(TRIM(li.product_code), '0'), '') = mg.norm_matnr
  WHERE NOT COALESCE(op.is_deleted, FALSE)
    AND NOT COALESCE(li.is_deleted, FALSE)
    AND op.corporate_currency_code = @target_currency
    AND op.opportunity_closed_year = ay.target_year
  GROUP BY 1, 2
)
SELECT
  COALESCE(sap.product_category, sf.product_category) AS product_category,
  @target_currency AS currency_code,
  COALESCE(sap.sap_order_count, 0) AS sap_order_count,
  COALESCE(sap.sap_order_net_value, 0) AS sap_order_net_value,
  COALESCE(sf.sfdc_opportunity_count, 0) AS sfdc_opportunity_count,
  COALESCE(sf.sfdc_open_line_item_value, 0) AS sfdc_open_line_item_value,
  COALESCE(sf.sfdc_won_line_item_value_memo, 0) AS sfdc_won_line_item_value_memo,
  sf.avg_line_item_discount_pct,
  ROUND(
    COALESCE(sap.sap_order_net_value, 0) + COALESCE(sf.sfdc_open_line_item_value, 0),
    2
  ) AS combined_category_commercial_outlook
FROM sap_category_sales AS sap
FULL OUTER JOIN sfdc_line_items_by_category AS sf
  ON UPPER(TRIM(sap.product_category)) = UPPER(TRIM(sf.product_category))
  AND sap.currency_code = sf.currency_code
ORDER BY combined_category_commercial_outlook DESC, sap_order_net_value DESC
LIMIT 5
