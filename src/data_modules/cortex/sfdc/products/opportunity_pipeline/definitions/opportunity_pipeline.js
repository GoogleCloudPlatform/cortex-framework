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
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const DEFAULT_DECISION_MAKER_ROLES = [
  "Decision Maker",
  "Economic Buyer",
  "Executive Sponsor",
  "Economic Decision Maker"
];
const filters = tableConfig.filters || {};
const configuredDecisionMakerRoles =
  Array.isArray(filters.decision_maker_roles) &&
  filters.decision_maker_roles.length > 0
    ? filters.decision_maker_roles
    : DEFAULT_DECISION_MAKER_ROLES;
const decisionMakerRoles = configuredDecisionMakerRoles.map((role) =>
  String(role).toUpperCase()
);
const singleThreadedContactThreshold = sql_helper.resolveFiniteNumber(
  filters.single_threaded_contact_threshold,
  1
);
const stalledOpportunityDaysThreshold = sql_helper.resolveFiniteNumber(
  filters.stalled_opportunity_days_threshold,
  14
);

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "opportunity_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH corporate_currency AS (
  SELECT
    iso_code AS iso_code,
    decimal_places AS decimal_places,
    source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "currency_types")}
  WHERE
    is_corporate IS TRUE
    AND is_active IS TRUE
  ORDER BY
    source_last_updated_at DESC,
    currency_type_id DESC
  LIMIT 1
),
currency_types_dedup AS (
  SELECT
    iso_code,
    conversion_rate,
    decimal_places,
    source_last_updated_at
  FROM (
    SELECT
      iso_code AS iso_code,
      conversion_rate AS conversion_rate,
      decimal_places AS decimal_places,
      source_last_updated_at AS source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY iso_code
        ORDER BY is_active DESC, source_last_updated_at DESC, currency_type_id DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "currency_types")}
  )
  WHERE
    _rn = 1
),
dated_conversion_rates_dedup AS (
  SELECT
    iso_code,
    start_date,
    next_start_date,
    conversion_rate,
    source_last_updated_at
  FROM (
    SELECT
      iso_code AS iso_code,
      start_date AS start_date,
      next_start_date AS next_start_date,
      conversion_rate AS conversion_rate,
      source_last_updated_at AS source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY iso_code, start_date
        ORDER BY source_last_updated_at DESC, dated_conversion_rate_id DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "dated_conversion_rates")}
  )
  WHERE
    _rn = 1
),
changed_opportunities AS (
  ${ctx.when(
    ctx.incremental(),
    `SELECT DISTINCT
      opportunities.opportunity_id AS opportunity_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
      ON opportunities.account_id = accounts.account_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS record_types
      ON opportunities.record_type_id = record_types.record_type_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcProductsAndPricing.datasetId, "price_book_headers")} AS price_book_headers
      ON opportunities.pricebook2_id = price_book_headers.price_book_header_id
    LEFT JOIN
      dated_conversion_rates_dedup AS dated_conversion_rates
      ON opportunities.currency_iso_code = dated_conversion_rates.iso_code
      AND opportunities.close_date >= dated_conversion_rates.start_date
      AND opportunities.close_date < dated_conversion_rates.next_start_date
    LEFT JOIN
      currency_types_dedup AS currency_types
      ON opportunities.currency_iso_code = currency_types.iso_code
    LEFT JOIN
      corporate_currency AS corporate_currency
      ON TRUE
    WHERE
      ${incremental.getFilter(ctx, [
        "opportunities.source_last_updated_at",
        "accounts.source_last_updated_at",
        "record_types.source_last_updated_at",
        "price_book_headers.source_last_updated_at",
        "dated_conversion_rates.source_last_updated_at",
        "currency_types.source_last_updated_at",
        "corporate_currency.source_last_updated_at"
      ])}
      OR (NOT COALESCE(opportunities.is_closed, FALSE) AND NOT COALESCE(opportunities.is_deleted, FALSE))
    UNION DISTINCT
    SELECT
      oli.opportunity_id AS opportunity_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_line_items")} AS oli
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcProductsAndPricing.datasetId, "products")} AS prod
      ON oli.product2_id = prod.product_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcProductsAndPricing.datasetId, "price_book_entries")} AS pbe
      ON oli.pricebook_entry_id = pbe.price_book_entry_id
    WHERE
      oli.opportunity_id IS NOT NULL
      AND ${incremental.getFilter(ctx, [
        "oli.source_last_updated_at",
        "prod.source_last_updated_at",
        "pbe.source_last_updated_at"
      ])}
    UNION DISTINCT
    SELECT
      oh.opportunity_id AS opportunity_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities_history")} AS oh
    WHERE
      oh.opportunity_id IS NOT NULL
      AND ${incremental.getFilter(ctx, ["oh.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      ocr.opportunity_id AS opportunity_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
    WHERE
      ocr.opportunity_id IS NOT NULL
      AND ${incremental.getFilter(ctx, ["ocr.source_last_updated_at"])}`,
    `SELECT
      opportunities.opportunity_id AS opportunity_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities`
  )}
),
opportunity_fx AS (
  SELECT
    opportunity_id AS opportunity_id,
    current_stage_name AS current_stage_name,
    header_contact_id AS header_contact_id,
    COALESCE(dcr_conversion_rate, ct_conversion_rate) AS conversion_rate,
    COALESCE(ct_decimal_places, 2) AS transaction_decimal_places,
    COALESCE(corporate_decimal_places, 2) AS corporate_decimal_places,
    dcr_source_last_updated_at AS dcr_source_last_updated_at,
    ct_source_last_updated_at AS ct_source_last_updated_at,
    corp_source_last_updated_at AS corp_source_last_updated_at
  FROM (
    SELECT
      opportunities.opportunity_id AS opportunity_id,
      opportunities.stage_name AS current_stage_name,
      opportunities.contact_id AS header_contact_id,
      dated_conversion_rates.conversion_rate AS dcr_conversion_rate,
      currency_types.conversion_rate AS ct_conversion_rate,
      currency_types.decimal_places AS ct_decimal_places,
      corporate_currency.decimal_places AS corporate_decimal_places,
      dated_conversion_rates.source_last_updated_at AS dcr_source_last_updated_at,
      currency_types.source_last_updated_at AS ct_source_last_updated_at,
      corporate_currency.source_last_updated_at AS corp_source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY opportunities.opportunity_id
        ORDER BY
          dated_conversion_rates.start_date DESC,
          dated_conversion_rates.source_last_updated_at DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
    INNER JOIN
      changed_opportunities AS changed_opportunities
      ON opportunities.opportunity_id = changed_opportunities.opportunity_id
    LEFT JOIN
      dated_conversion_rates_dedup AS dated_conversion_rates
      ON opportunities.currency_iso_code = dated_conversion_rates.iso_code
      AND opportunities.close_date >= dated_conversion_rates.start_date
      AND opportunities.close_date < dated_conversion_rates.next_start_date
    LEFT JOIN
      currency_types_dedup AS currency_types
      ON opportunities.currency_iso_code = currency_types.iso_code
    LEFT JOIN
      corporate_currency AS corporate_currency
      ON TRUE
  )
  WHERE
    _rn = 1
),
line_item_metrics AS (
  SELECT
    oli.opportunity_id AS opportunity_id,
    COUNTIF(NOT COALESCE(oli.is_deleted, FALSE)) AS line_item_count,
    COUNT(
      DISTINCT IF(NOT COALESCE(oli.is_deleted, FALSE), oli.product2_id, NULL)
    ) AS distinct_product_count,
    COUNT(
      DISTINCT IF(
        NOT COALESCE(oli.is_deleted, FALSE),
        COALESCE(prod.family, oli.product_family),
        NULL
      )
    ) AS distinct_product_family_count,
    ARRAY_AGG(
      IF(
        NOT COALESCE(oli.is_deleted, FALSE),
        STRUCT(
          oli.product2_id AS id,
          COALESCE(prod.name, oli.product_name, oli.name) AS name,
          COALESCE(prod.family, oli.product_family) AS family
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY oli.total_price_corporate_currency DESC, IF(oli.sort_order IS NULL, 1, 0) ASC, oli.sort_order ASC, oli.opportunity_line_item_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].id AS primary_product_id,
    ARRAY_AGG(
      IF(
        NOT COALESCE(oli.is_deleted, FALSE),
        STRUCT(
          oli.product2_id AS id,
          COALESCE(prod.name, oli.product_name, oli.name) AS name,
          COALESCE(prod.family, oli.product_family) AS family
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY oli.total_price_corporate_currency DESC, IF(oli.sort_order IS NULL, 1, 0) ASC, oli.sort_order ASC, oli.opportunity_line_item_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].name AS primary_product_name,
    ARRAY_AGG(
      IF(
        NOT COALESCE(oli.is_deleted, FALSE),
        STRUCT(
          oli.product2_id AS id,
          COALESCE(prod.name, oli.product_name, oli.name) AS name,
          COALESCE(prod.family, oli.product_family) AS family
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY oli.total_price_corporate_currency DESC, IF(oli.sort_order IS NULL, 1, 0) ASC, oli.sort_order ASC, oli.opportunity_line_item_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].family AS primary_product_family,
    SUM(
      IF(NOT COALESCE(oli.is_deleted, FALSE), COALESCE(oli.quantity, 0), 0)
    ) AS total_line_item_quantity,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(oli.is_deleted, FALSE),
          ROUND(
            SAFE_DIVIDE(
              COALESCE(oli.quantity, 0) * COALESCE(
                oli.list_price,
                pbe.unit_price,
                oli.unit_price,
                0
              ),
              opportunity_fx.conversion_rate
            ),
            COALESCE(opportunity_fx.corporate_decimal_places, 2)
          ),
          0
        )
      ),
      COALESCE(ANY_VALUE(opportunity_fx.corporate_decimal_places), 2)
    ) AS total_line_item_list_amount_corporate_currency,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(oli.is_deleted, FALSE),
          COALESCE(oli.total_price_corporate_currency, 0),
          0
        )
      ),
      COALESCE(ANY_VALUE(opportunity_fx.corporate_decimal_places), 2)
    ) AS total_line_item_sale_amount_corporate_currency,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(oli.is_deleted, FALSE),
          ROUND(
            SAFE_DIVIDE(
              GREATEST(
                COALESCE(oli.quantity, 0) * COALESCE(
                  oli.list_price,
                  pbe.unit_price,
                  oli.unit_price,
                  0
                ) - COALESCE(oli.total_price, 0),
                0
              ),
              opportunity_fx.conversion_rate
            ),
            COALESCE(opportunity_fx.corporate_decimal_places, 2)
          ),
          0
        )
      ),
      COALESCE(ANY_VALUE(opportunity_fx.corporate_decimal_places), 2)
    ) AS total_discount_amount_corporate_currency,
    ARRAY_AGG(
      IF(
        NOT COALESCE(oli.is_deleted, FALSE),
        STRUCT(
          oli.opportunity_line_item_id AS opportunity_line_item_id,
          oli.sort_order AS sort_order,
          oli.product2_id AS product_id,
          COALESCE(prod.name, oli.product_name, oli.name) AS product_name,
          COALESCE(prod.product_code, pbe.product_code, oli.product_code) AS product_code,
          COALESCE(prod.family, oli.product_family) AS product_family,
          prod.stock_keeping_unit AS stock_keeping_unit,
          prod.quantity_unit_of_measure AS quantity_unit_of_measure,
          oli.pricebook_entry_id AS price_book_entry_id,
          pbe.use_standard_price AS use_standard_price,
          oli.quantity AS quantity,
          oli.list_price AS list_price,
          oli.list_price_corporate_currency AS list_price_corporate_currency,
          ROUND(
            SAFE_DIVIDE(pbe.unit_price, opportunity_fx.conversion_rate),
            COALESCE(opportunity_fx.corporate_decimal_places, 2)
          ) AS catalog_unit_price_corporate_currency,
          oli.unit_price AS unit_price,
          oli.unit_price_corporate_currency AS unit_price_corporate_currency,
          oli.total_price AS total_price,
          oli.total_price_corporate_currency AS total_price_corporate_currency,
          ROUND(
            SAFE_DIVIDE(
              GREATEST(
                COALESCE(oli.quantity, 0) * COALESCE(
                  oli.list_price,
                  pbe.unit_price,
                  oli.unit_price,
                  0
                ) - COALESCE(oli.total_price, 0),
                0
              ),
              opportunity_fx.conversion_rate
            ),
            COALESCE(opportunity_fx.corporate_decimal_places, 2)
          ) AS discount_amount_corporate_currency,
          CASE
            WHEN COALESCE(oli.quantity, 0) * COALESCE(
              oli.list_price,
              pbe.unit_price,
              oli.unit_price,
              0
            ) > 0
              THEN ROUND(
                SAFE_DIVIDE(
                  GREATEST(
                    COALESCE(oli.quantity, 0) * COALESCE(
                      oli.list_price,
                      pbe.unit_price,
                      oli.unit_price,
                      0
                    ) - COALESCE(oli.total_price, 0),
                    0
                  ),
                  COALESCE(oli.quantity, 0) * COALESCE(
                    oli.list_price,
                    pbe.unit_price,
                    oli.unit_price,
                    0
                  )
                ) * 100,
                2
              )
            ELSE NULL
          END AS discount_percentage,
          oli.service_date AS service_date,
          oli.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY IF(oli.sort_order IS NULL, 1, 0) ASC, oli.sort_order ASC, oli.opportunity_line_item_id ASC
    ) AS line_items,
    MAX(
      GREATEST(
        IFNULL(oli.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(prod.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(pbe.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
      )
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_line_items")} AS oli
  INNER JOIN
    changed_opportunities AS changed_opportunities
    ON oli.opportunity_id = changed_opportunities.opportunity_id
  LEFT JOIN
    opportunity_fx AS opportunity_fx
    ON oli.opportunity_id = opportunity_fx.opportunity_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcProductsAndPricing.datasetId, "products")} AS prod
    ON oli.product2_id = prod.product_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcProductsAndPricing.datasetId, "price_book_entries")} AS pbe
    ON oli.pricebook_entry_id = pbe.price_book_entry_id
  GROUP BY
    oli.opportunity_id
),
stage_history_metrics AS (
  SELECT
    oh.opportunity_id AS opportunity_id,
    COUNTIF(NOT COALESCE(oh.is_deleted, FALSE)) AS history_snapshot_count,
    COUNT(
      DISTINCT IF(NOT COALESCE(oh.is_deleted, FALSE), oh.stage_name, NULL)
    ) + IF(
      ANY_VALUE(opportunity_fx.current_stage_name) IS NOT NULL
      AND NOT COALESCE(
        LOGICAL_OR(
          NOT COALESCE(oh.is_deleted, FALSE)
          AND oh.stage_name = opportunity_fx.current_stage_name
        ),
        FALSE
      ),
      1,
      0
    ) AS distinct_stage_count,
    COUNTIF(
      NOT COALESCE(oh.is_deleted, FALSE)
      AND oh.close_date IS NOT NULL
      AND oh.prev_close_date IS NOT NULL
      AND oh.close_date > oh.prev_close_date
    ) AS close_date_push_count,
    COUNTIF(
      NOT COALESCE(oh.is_deleted, FALSE)
      AND oh.amount IS NOT NULL
      AND oh.prev_amount IS NOT NULL
      AND oh.amount > oh.prev_amount
    ) AS amount_increase_count,
    COUNTIF(
      NOT COALESCE(oh.is_deleted, FALSE)
      AND oh.amount IS NOT NULL
      AND oh.prev_amount IS NOT NULL
      AND oh.amount < oh.prev_amount
    ) AS amount_decrease_count,
    ROUND(
      SAFE_DIVIDE(
        ARRAY_AGG(
          IF(
            NOT COALESCE(oh.is_deleted, FALSE),
            oh.amount,
            NULL
          ) IGNORE NULLS
          ORDER BY oh.created_date ASC, oh.opportunity_history_id ASC
          LIMIT 1
        )[SAFE_OFFSET(0)],
        ANY_VALUE(opportunity_fx.conversion_rate)
      ),
      COALESCE(ANY_VALUE(opportunity_fx.corporate_decimal_places), 2)
    ) AS initial_amount_corporate_currency,
    ARRAY_AGG(
      IF(
        NOT COALESCE(oh.is_deleted, FALSE),
        STRUCT(
          oh.opportunity_history_id AS opportunity_history_id,
          oh.stage_name AS stage_name,
          oh.forecast_category AS forecast_category,
          oh.probability AS probability,
          oh.amount AS amount,
          oh.amount_corporate_currency AS amount_corporate_currency,
          oh.prev_amount_corporate_currency AS prev_amount_corporate_currency,
          oh.expected_revenue_corporate_currency AS expected_revenue_corporate_currency,
          oh.close_date AS close_date,
          oh.prev_close_date AS prev_close_date,
          oh.created_date AS created_date,
          oh.created_by_id AS created_by_id,
          oh.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY oh.created_date ASC, oh.opportunity_history_id ASC
    ) AS stage_history,
    MAX(
      IFNULL(oh.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities_history")} AS oh
  INNER JOIN
    changed_opportunities AS changed_opportunities
    ON oh.opportunity_id = changed_opportunities.opportunity_id
  LEFT JOIN
    opportunity_fx AS opportunity_fx
    ON oh.opportunity_id = opportunity_fx.opportunity_id
  GROUP BY
    oh.opportunity_id
),
contact_role_metrics AS (
  SELECT
    ocr.opportunity_id AS opportunity_id,
    COUNTIF(NOT COALESCE(ocr.is_deleted, FALSE)) AS contact_role_count,
    COUNT(
      DISTINCT IF(NOT COALESCE(ocr.is_deleted, FALSE), ocr.contact_id, NULL)
    ) AS distinct_contact_count,
    LOGICAL_OR(
      NOT COALESCE(ocr.is_deleted, FALSE) AND COALESCE(ocr.is_primary, FALSE)
    ) AS has_primary_contact_role,
    LOGICAL_OR(
      NOT COALESCE(ocr.is_deleted, FALSE)
      AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)})
    ) AS has_decision_maker_contact,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name,
          ocr.role AS role
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].contact_id AS primary_role_contact_id,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name,
          ocr.role AS role
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].contact_name AS primary_role_contact_name,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name,
          ocr.role AS role
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].role AS primary_contact_role,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND ocr.contact_id = opportunity_fx.header_contact_id,
        STRUCT(
          ocr.contact_name AS contact_name,
          ocr.role AS role
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].contact_name AS header_contact_name,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND ocr.contact_id = opportunity_fx.header_contact_id,
        STRUCT(
          ocr.contact_name AS contact_name,
          ocr.role AS role
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].role AS header_contact_role,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)}),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].contact_id AS decision_maker_contact_id,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)}),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].contact_name AS decision_maker_contact_name,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE),
        STRUCT(
          ocr.opportunity_contact_role_id AS opportunity_contact_role_id,
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name,
          ocr.role AS role,
          ocr.is_primary AS is_primary,
          ocr.currency_iso_code AS currency_iso_code,
          ocr.created_date AS created_date,
          ocr.last_modified_date AS last_modified_date,
          ocr.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
    ) AS contact_roles,
    MAX(
      IFNULL(ocr.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
  INNER JOIN
    changed_opportunities AS changed_opportunities
    ON ocr.opportunity_id = changed_opportunities.opportunity_id
  LEFT JOIN
    opportunity_fx AS opportunity_fx
    ON ocr.opportunity_id = opportunity_fx.opportunity_id
  GROUP BY
    ocr.opportunity_id
)
SELECT
  opportunities.opportunity_id AS opportunity_id,
  opportunities.is_deleted AS is_deleted,
  opportunities.name AS opportunity_name,
  opportunities.description AS opportunity_description,
  opportunities.account_id AS account_id,
  COALESCE(accounts.name, opportunities.account_name) AS account_name,
  accounts.type AS account_type,
  accounts.owner_id AS account_owner_id,
  accounts.industry AS account_industry,
  accounts.billing_country AS account_billing_country,
  accounts.shipping_country AS account_shipping_country,
  accounts.created_date AS account_created_datestamp,
  opportunities.owner_id AS opportunity_owner_id,
  opportunities.owner_name AS opportunity_owner_name,
  opportunities.owner_username AS opportunity_owner_username,
  opportunities.record_type_id AS opportunity_record_type_id,
  record_types.name AS opportunity_record_type_name,
  opportunities.type AS opportunity_type,
  opportunities.lead_source AS lead_source,
  opportunities.next_step AS next_step,
  opportunities.stage_name AS opportunity_stage_name,
  opportunities.forecast_category AS forecast_category,
  opportunities.forecast_category_name AS forecast_category_name,
  opportunities.probability AS opportunity_probability,
  opportunities.is_closed AS is_opportunity_closed,
  opportunities.is_won AS is_opportunity_won,
  opportunities.campaign_id AS campaign_id,
  opportunities.campaign_name AS campaign_name,
  COALESCE(opportunities.contact_id, contact_role_metrics.primary_role_contact_id) AS primary_contact_id,
  CASE
    WHEN opportunities.contact_id IS NOT NULL
      THEN COALESCE(opportunities.contact_name, contact_role_metrics.header_contact_name)
    ELSE contact_role_metrics.primary_role_contact_name
  END AS primary_contact_name,
  CASE
    WHEN opportunities.contact_id IS NOT NULL
      THEN contact_role_metrics.header_contact_role
    ELSE contact_role_metrics.primary_contact_role
  END AS primary_contact_role,
  COALESCE(contact_role_metrics.contact_role_count, 0) AS contact_role_count,
  COALESCE(contact_role_metrics.distinct_contact_count, 0) AS distinct_contact_count,
  COALESCE(contact_role_metrics.has_primary_contact_role, FALSE) AS has_primary_contact_role,
  COALESCE(contact_role_metrics.has_decision_maker_contact, FALSE) AS has_decision_maker_contact,
  contact_role_metrics.decision_maker_contact_id AS decision_maker_contact_id,
  contact_role_metrics.decision_maker_contact_name AS decision_maker_contact_name,
  CASE
    WHEN NOT opportunities.is_closed
      AND COALESCE(contact_role_metrics.distinct_contact_count, 0) <= ${singleThreadedContactThreshold}
      THEN TRUE
    ELSE FALSE
  END AS is_single_threaded_opportunity,
  opportunities.close_date AS opportunity_close_date,
  opportunities.created_date AS opportunity_created_datestamp,
  opportunities.last_modified_date AS opportunity_last_modified_datestamp,
  opportunities.last_stage_change_date AS opportunity_last_stage_change_datestamp,
  opportunities.last_activity_date AS opportunity_last_activity_date,
  opportunities.fiscal_year AS fiscal_year,
  opportunities.fiscal_quarter AS fiscal_quarter,
  DATE(opportunities.created_date) AS opportunity_created_date,
  opportunities.year_of_created_date AS opportunity_created_year,
  opportunities.quarter_of_created_date AS opportunity_created_quarter,
  opportunities.month_of_created_date AS opportunity_created_month,
  opportunities.week_of_created_date AS opportunity_created_week,
  opportunities.year_of_close_date AS opportunity_closed_year,
  opportunities.quarter_of_close_date AS opportunity_closed_quarter,
  opportunities.month_of_close_date AS opportunity_closed_month,
  opportunities.week_of_close_date AS opportunity_closed_week,
  opportunities.push_count AS push_count,
  opportunities.has_open_activity AS has_open_activity,
  opportunities.has_overdue_task AS has_overdue_task,
  CASE
    WHEN opportunities.is_closed
      THEN GREATEST(DATE_DIFF(opportunities.close_date, DATE(opportunities.created_date), DAY), 0)
    ELSE GREATEST(DATE_DIFF(CURRENT_DATE(), DATE(opportunities.created_date), DAY), 0)
  END AS opportunity_age_days,
  CASE
    WHEN NOT opportunities.is_closed
      THEN GREATEST(
        DATE_DIFF(
          CURRENT_DATE(),
          COALESCE(DATE(opportunities.last_stage_change_date), DATE(opportunities.created_date)),
          DAY
        ),
        0
      )
    ELSE NULL
  END AS days_in_current_stage,
  CASE
    WHEN NOT opportunities.is_closed
      THEN GREATEST(DATE_DIFF(CURRENT_DATE(), opportunities.last_activity_date, DAY), 0)
    ELSE NULL
  END AS days_since_last_activity,
  CASE
    WHEN NOT opportunities.is_closed AND opportunities.close_date < CURRENT_DATE()
      THEN TRUE
    ELSE FALSE
  END AS is_overdue_close_date,
  CASE
    WHEN NOT opportunities.is_closed
      AND (
        opportunities.last_activity_date IS NULL
        OR DATE_DIFF(CURRENT_DATE(), opportunities.last_activity_date, DAY) > ${stalledOpportunityDaysThreshold}
      )
      AND DATE_DIFF(
        CURRENT_DATE(),
        COALESCE(DATE(opportunities.last_stage_change_date), DATE(opportunities.created_date)),
        DAY
      ) > ${stalledOpportunityDaysThreshold}
      THEN TRUE
    ELSE FALSE
  END AS is_stalled_opportunity,
  COALESCE(stage_history_metrics.history_snapshot_count, 0) AS history_snapshot_count,
  COALESCE(
    stage_history_metrics.distinct_stage_count,
    IF(opportunities.stage_name IS NOT NULL, 1, 0)
  ) AS distinct_stage_count,
  COALESCE(stage_history_metrics.close_date_push_count, 0) AS close_date_push_count,
  COALESCE(stage_history_metrics.amount_increase_count, 0) AS amount_increase_count,
  COALESCE(stage_history_metrics.amount_decrease_count, 0) AS amount_decrease_count,
  COALESCE(
    stage_history_metrics.initial_amount_corporate_currency,
    opportunities.amount_corporate_currency
  ) AS initial_amount_corporate_currency,
  CASE
    WHEN opportunities.amount_corporate_currency IS NULL
      AND stage_history_metrics.initial_amount_corporate_currency IS NULL
      THEN NULL
    ELSE ROUND(
      COALESCE(opportunities.amount_corporate_currency, 0) - COALESCE(
        stage_history_metrics.initial_amount_corporate_currency,
        opportunities.amount_corporate_currency,
        0
      ),
      COALESCE(opportunity_fx.corporate_decimal_places, 2)
    )
  END AS net_amount_change_corporate_currency,
  opportunities.has_opportunity_line_item AS has_opportunity_line_item,
  opportunities.pricebook2_id AS price_book_id,
  COALESCE(price_book_headers.name, opportunities.pricebook_name) AS price_book_name,
  price_book_headers.is_standard AS is_standard_price_book,
  price_book_headers.is_active AS is_price_book_active,
  COALESCE(line_item_metrics.line_item_count, 0) AS line_item_count,
  COALESCE(line_item_metrics.distinct_product_count, 0) AS distinct_product_count,
  COALESCE(line_item_metrics.distinct_product_family_count, 0) AS distinct_product_family_count,
  line_item_metrics.primary_product_id AS primary_product_id,
  line_item_metrics.primary_product_name AS primary_product_name,
  line_item_metrics.primary_product_family AS primary_product_family,
  COALESCE(line_item_metrics.total_line_item_quantity, 0) AS total_line_item_quantity,
  COALESCE(line_item_metrics.total_line_item_list_amount_corporate_currency, 0) AS total_line_item_list_amount_corporate_currency,
  COALESCE(line_item_metrics.total_line_item_sale_amount_corporate_currency, 0) AS total_line_item_sale_amount_corporate_currency,
  COALESCE(line_item_metrics.total_discount_amount_corporate_currency, 0) AS total_discount_amount_corporate_currency,
  CASE
    WHEN COALESCE(line_item_metrics.total_line_item_list_amount_corporate_currency, 0) > 0
      THEN ROUND(
        SAFE_DIVIDE(
          COALESCE(line_item_metrics.total_discount_amount_corporate_currency, 0),
          line_item_metrics.total_line_item_list_amount_corporate_currency
        ) * 100,
        2
      )
    ELSE NULL
  END AS overall_discount_percentage,
  opportunities.currency_iso_code AS currency_iso_code,
  opportunities.corporate_currency_code AS corporate_currency_code,
  SAFE_DIVIDE(
    1,
    opportunity_fx.conversion_rate
  ) AS currency_exchange_rate,
  opportunities.close_date AS currency_conversion_date,
  opportunities.amount AS total_sale_amount,
  opportunities.amount_corporate_currency AS total_sale_amount_corporate_currency,
  ROUND(
    opportunities.amount * (opportunities.probability / 100),
    COALESCE(opportunity_fx.transaction_decimal_places, 2)
  ) AS opportunity_expected_value,
  ROUND(
    opportunities.amount_corporate_currency * (opportunities.probability / 100),
    COALESCE(opportunity_fx.corporate_decimal_places, 2)
  ) AS opportunity_expected_value_corporate_currency,
  line_item_metrics.line_items AS line_items,
  stage_history_metrics.stage_history AS stage_history,
  contact_role_metrics.contact_roles AS contact_roles,
  GREATEST(
    IFNULL(opportunities.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(accounts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(record_types.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(price_book_headers.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(opportunity_fx.dcr_source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(opportunity_fx.ct_source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(opportunity_fx.corp_source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(line_item_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(stage_history_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contact_role_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
INNER JOIN
  changed_opportunities AS changed_opportunities
  ON opportunities.opportunity_id = changed_opportunities.opportunity_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
  ON opportunities.account_id = accounts.account_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS record_types
  ON opportunities.record_type_id = record_types.record_type_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcProductsAndPricing.datasetId, "price_book_headers")} AS price_book_headers
  ON opportunities.pricebook2_id = price_book_headers.price_book_header_id
LEFT JOIN
  opportunity_fx AS opportunity_fx
  ON opportunities.opportunity_id = opportunity_fx.opportunity_id
LEFT JOIN
  line_item_metrics AS line_item_metrics
  ON opportunities.opportunity_id = line_item_metrics.opportunity_id
LEFT JOIN
  stage_history_metrics AS stage_history_metrics
  ON opportunities.opportunity_id = stage_history_metrics.opportunity_id
LEFT JOIN
  contact_role_metrics AS contact_role_metrics
  ON opportunities.opportunity_id = contact_role_metrics.opportunity_id
`
);
