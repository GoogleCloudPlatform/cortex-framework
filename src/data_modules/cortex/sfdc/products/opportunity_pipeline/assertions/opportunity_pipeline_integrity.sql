-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 4: Salesforce Opportunity Pipeline Consumption Integrity
-- Target Models: opportunity_pipeline (consumption data product)
-- Salesforce Reference: Opportunity, OpportunityHistory, OpportunityLineItem, and OpportunityContactRole
--   domain invariants for closed-deal metric guards, stage velocity, line-item discount bounds,
--   buying-committee contact roles, and null-safe expected value calculations.
--
-- Validates that:
--   1. Closed opportunities (is_opportunity_closed = TRUE) keep open-only velocity and hygiene flags NULL/FALSE
--      (days_in_current_stage IS NULL, days_since_last_activity IS NULL, NOT is_overdue_close_date,
--      NOT is_stalled_opportunity, NOT is_single_threaded_opportunity).
--   2. Stage history counts match nested active stage_history array cardinality, amount_increase_count +
--      amount_decrease_count <= history_snapshot_count, net_amount_change_corporate_currency equals
--      total_sale_amount_corporate_currency - initial_amount_corporate_currency within tolerance,
--      and no soft-deleted rows appear in stage_history.
--   3. Line item counts match nested active line_items array cardinality, distinct_product_count <= line_item_count,
--      discounts are non-negative, zero-list-price items/opportunities keep discount percentages NULL,
--      and no soft-deleted rows appear in line_items.
--   4. Contact role counts match nested active contact_roles array cardinality, distinct_contact_count <=
--      contact_role_count, has_decision_maker_contact aligns with decision_maker_contact_id,
--      and no soft-deleted rows appear in contact_roles.
--   5. Early-stage opportunities with NULL total_sale_amount preserve NULL expected value columns rather than
--      coercing unpriced pipeline to 0.
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. opportunity_id)
--   tolerance: Maximum allowed numeric rounding delta (e.g. 0.01)

SELECT
  t.`${entity_key_col}` AS entity_key,
  t.is_opportunity_closed,
  t.total_sale_amount,
  t.total_sale_amount_corporate_currency,
  t.initial_amount_corporate_currency,
  t.net_amount_change_corporate_currency,
  t.line_item_count,
  t.contact_role_count,
  t.history_snapshot_count
FROM
  ${self()} AS t
WHERE
  (
    COALESCE(t.is_opportunity_closed, FALSE) IS TRUE
    AND (
      t.days_in_current_stage IS NOT NULL
      OR t.days_since_last_activity IS NOT NULL
      OR COALESCE(t.is_overdue_close_date, FALSE) IS TRUE
      OR COALESCE(t.is_stalled_opportunity, FALSE) IS TRUE
      OR COALESCE(t.is_single_threaded_opportunity, FALSE) IS TRUE
    )
  )
  OR t.history_snapshot_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.stage_history), 0)
  OR t.distinct_stage_count IS NULL
  OR t.distinct_stage_count < 0
  OR t.distinct_stage_count > COALESCE(t.history_snapshot_count, 0) + 1
  OR t.amount_increase_count IS NULL
  OR t.amount_decrease_count IS NULL
  OR (t.amount_increase_count + t.amount_decrease_count) > COALESCE(t.history_snapshot_count, 0)
  OR (
    t.total_sale_amount_corporate_currency IS NULL
    AND t.initial_amount_corporate_currency IS NULL
    AND t.net_amount_change_corporate_currency IS NOT NULL
  )
  OR (
    (
      t.total_sale_amount_corporate_currency IS NOT NULL
      OR t.initial_amount_corporate_currency IS NOT NULL
    )
    AND (
      t.net_amount_change_corporate_currency IS NULL
      OR ABS(
        t.net_amount_change_corporate_currency - (
          COALESCE(t.total_sale_amount_corporate_currency, 0)
          - COALESCE(
            t.initial_amount_corporate_currency,
            t.total_sale_amount_corporate_currency,
            0
          )
        )
      ) > CAST(${tolerance} AS NUMERIC)
    )
  )
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.stage_history) AS sh
    WHERE COALESCE(sh.is_deleted, FALSE) IS TRUE
  )
  OR t.line_item_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.line_items), 0)
  OR t.distinct_product_count IS NULL
  OR t.distinct_product_count < 0
  OR t.distinct_product_count > COALESCE(t.line_item_count, 0)
  OR COALESCE(t.total_discount_amount_corporate_currency, 0) < 0
  OR (
    COALESCE(t.total_line_item_list_amount_corporate_currency, 0) <= 0
    AND t.overall_discount_percentage IS NOT NULL
  )
  OR (
    COALESCE(t.total_line_item_list_amount_corporate_currency, 0) > 0
    AND (
      t.overall_discount_percentage IS NULL
      OR t.overall_discount_percentage < 0
      OR t.overall_discount_percentage > 100
    )
  )
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.line_items) AS li
    WHERE
      COALESCE(li.is_deleted, FALSE) IS TRUE
      OR COALESCE(li.discount_amount_corporate_currency, 0) < 0
      OR (
        li.discount_percentage IS NOT NULL
        AND (li.discount_percentage < 0 OR li.discount_percentage > 100)
      )
  )
  OR t.contact_role_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.contact_roles), 0)
  OR t.distinct_contact_count IS NULL
  OR t.distinct_contact_count < 0
  OR t.distinct_contact_count > COALESCE(t.contact_role_count, 0)
  OR COALESCE(t.has_decision_maker_contact, FALSE) IS DISTINCT FROM (
    t.decision_maker_contact_id IS NOT NULL
  )
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.contact_roles) AS cr
    WHERE COALESCE(cr.is_deleted, FALSE) IS TRUE
  )
  OR (
    t.total_sale_amount IS NULL
    AND (
      t.opportunity_expected_value IS NOT NULL
      OR t.opportunity_expected_value_corporate_currency IS NOT NULL
    )
  )
