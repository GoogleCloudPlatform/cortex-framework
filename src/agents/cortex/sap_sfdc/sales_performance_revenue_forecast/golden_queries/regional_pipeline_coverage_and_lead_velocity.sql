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

-- Evaluates next-quarter open Salesforce pipeline coverage ratio by normalized ISO-2 country in
-- @target_currency against the remaining target revenue gap (prior-year same-quarter SAP revenue
-- minus open delivery-relevant SAP orders already scheduled for next-quarter delivery), paired
-- with top lead-source conversion value.
WITH calendar_next_q AS (
  SELECT
    IF(
      EXTRACT(QUARTER FROM CURRENT_DATE()) = 4,
      EXTRACT(YEAR FROM CURRENT_DATE()) + 1,
      EXTRACT(YEAR FROM CURRENT_DATE())
    ) AS cal_next_q_year,
    IF(
      EXTRACT(QUARTER FROM CURRENT_DATE()) = 4,
      1,
      EXTRACT(QUARTER FROM CURRENT_DATE()) + 1
    ) AS cal_next_quarter
),
open_pipeline_bounds AS (
  -- Stay anchored to the true calendar next quarter whenever open pipeline or forward open-delivery
  -- SAP backlog exists there, or when a live org has future open pipeline (earliest_future_q IS NOT
  -- NULL) alongside prior-year SAP baseline revenue in calendar_next_q; if both sides are empty in
  -- calendar_next_q while future pipeline exists, advance to earliest_future_q; otherwise fall back
  -- to latest_q for static/historical datasets whose open-pipeline window precedes calendar_next_q.
  SELECT
    LOGICAL_OR(
      opo.opportunity_closed_year = cnq.cal_next_q_year
      AND opo.opportunity_closed_quarter = cnq.cal_next_quarter
    ) AS has_cal_next_q_open,
    ARRAY_AGG(
      IF(
        (opo.opportunity_closed_year * 10 + opo.opportunity_closed_quarter)
        >= (cnq.cal_next_q_year * 10 + cnq.cal_next_quarter),
        STRUCT(
          opo.opportunity_closed_year AS target_year,
          opo.opportunity_closed_quarter AS target_quarter
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY
        opo.opportunity_closed_year ASC,
        opo.opportunity_closed_quarter ASC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS earliest_future_q,
    ARRAY_AGG(
      STRUCT(
        opo.opportunity_closed_year AS target_year,
        opo.opportunity_closed_quarter AS target_quarter
      )
      ORDER BY
        opo.opportunity_closed_year DESC,
        opo.opportunity_closed_quarter DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS latest_q
  FROM `{opportunity_pipeline.project_id}.{opportunity_pipeline.dataset_id}.opportunity_pipeline_overview` AS opo
  CROSS JOIN calendar_next_q AS cnq
  WHERE opo.corporate_currency_code = @target_currency
    AND COALESCE(opo.num_of_open_opportunities, 0) > 0
    AND opo.opportunity_closed_year IS NOT NULL
    AND opo.opportunity_closed_quarter IS NOT NULL
),
sap_cal_next_q_bounds AS (
  SELECT
    LOGICAL_OR(
      sp.year_of_sales_document = cnq.cal_next_q_year - 1
      AND sp.quarter_of_sales_document = cnq.cal_next_quarter
    ) AS has_cal_next_q_prior_year_sap,
    LOGICAL_OR(
      sp.year_of_requested_delivery = cnq.cal_next_q_year
      AND sp.quarter_of_requested_delivery = cnq.cal_next_quarter
      AND sp.overall_item_delivery_status_lfgsa IN ('A', 'B')
    ) AS has_cal_next_q_forward_booked
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance` AS sp
  CROSS JOIN calendar_next_q AS cnq
  WHERE sp.document_currency_waerk = @target_currency
    AND (
      (
        sp.year_of_sales_document = cnq.cal_next_q_year - 1
        AND sp.quarter_of_sales_document = cnq.cal_next_quarter
      )
      OR (
        sp.year_of_requested_delivery = cnq.cal_next_q_year
        AND sp.quarter_of_requested_delivery = cnq.cal_next_quarter
        AND sp.overall_item_delivery_status_lfgsa IN ('A', 'B')
      )
    )
),
target_horizon AS (
  SELECT
    CASE
      WHEN COALESCE(opb.has_cal_next_q_open, FALSE)
        OR COALESCE(scb.has_cal_next_q_forward_booked, FALSE)
        OR (opb.earliest_future_q IS NOT NULL AND COALESCE(scb.has_cal_next_q_prior_year_sap, FALSE))
        THEN cnq.cal_next_q_year
      WHEN opb.earliest_future_q IS NOT NULL
        THEN opb.earliest_future_q.target_year
      WHEN opb.latest_q IS NOT NULL
        THEN opb.latest_q.target_year
      ELSE cnq.cal_next_q_year
    END AS next_q_year,
    CASE
      WHEN COALESCE(opb.has_cal_next_q_open, FALSE)
        OR COALESCE(scb.has_cal_next_q_forward_booked, FALSE)
        OR (opb.earliest_future_q IS NOT NULL AND COALESCE(scb.has_cal_next_q_prior_year_sap, FALSE))
        THEN cnq.cal_next_quarter
      WHEN opb.earliest_future_q IS NOT NULL
        THEN opb.earliest_future_q.target_quarter
      WHEN opb.latest_q IS NOT NULL
        THEN opb.latest_q.target_quarter
      ELSE cnq.cal_next_quarter
    END AS next_quarter
  FROM calendar_next_q AS cnq
  CROSS JOIN open_pipeline_bounds AS opb
  CROSS JOIN sap_cal_next_q_bounds AS scb
),
sap_country_quarters AS (
  SELECT
    COALESCE(NULLIF(UPPER(TRIM(c.country_key_land1)), ''), 'UNSPECIFIED') AS country_iso2,
    sp.document_currency_waerk AS currency_code,
    ROUND(
      SUM(
        IF(
          sp.year_of_sales_document = th.next_q_year - 1
            AND sp.quarter_of_sales_document = th.next_quarter,
          COALESCE(sp.net_value_in_document_currency_netwr, 0),
          0
        )
      ),
      2
    ) AS prior_year_sap_baseline_revenue,
    ROUND(
      SUM(
        IF(
          sp.year_of_requested_delivery = th.next_q_year
            AND sp.quarter_of_requested_delivery = th.next_quarter
            AND sp.overall_item_delivery_status_lfgsa IN ('A', 'B'),
          COALESCE(sp.net_value_in_document_currency_netwr, 0),
          0
        )
      ),
      2
    ) AS next_quarter_booked_sap_revenue
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance` AS sp
  CROSS JOIN target_horizon AS th
  LEFT JOIN `{customers.project_id}.{customers.dataset_id}.customers` AS c
    ON sp.client_mandt = c.client_mandt
    AND sp.sold_to_party_kunnr = c.customer_number_kunnr
  WHERE sp.document_currency_waerk = @target_currency
    AND (
      (
        sp.year_of_sales_document = th.next_q_year - 1
        AND sp.quarter_of_sales_document = th.next_quarter
      )
      OR (
        sp.year_of_requested_delivery = th.next_q_year
        AND sp.quarter_of_requested_delivery = th.next_quarter
        AND sp.overall_item_delivery_status_lfgsa IN ('A', 'B')
      )
    )
  GROUP BY 1, 2
),
sfdc_next_q_pipeline AS (
  SELECT
    CASE UPPER(TRIM(COALESCE(account_billing_country, '')))
      WHEN '' THEN 'UNSPECIFIED'
      WHEN 'UNITED STATES' THEN 'US'
      WHEN 'UNITED STATES OF AMERICA' THEN 'US'
      WHEN 'USA' THEN 'US'
      WHEN 'UNITED KINGDOM' THEN 'GB'
      WHEN 'GREAT BRITAIN' THEN 'GB'
      WHEN 'UK' THEN 'GB'
      WHEN 'GERMANY' THEN 'DE'
      WHEN 'FRANCE' THEN 'FR'
      WHEN 'CANADA' THEN 'CA'
      WHEN 'JAPAN' THEN 'JP'
      WHEN 'AUSTRALIA' THEN 'AU'
      WHEN 'INDIA' THEN 'IN'
      WHEN 'SWITZERLAND' THEN 'CH'
      WHEN 'ITALY' THEN 'IT'
      WHEN 'NETHERLANDS' THEN 'NL'
      WHEN 'THE NETHERLANDS' THEN 'NL'
      WHEN 'SPAIN' THEN 'ES'
      WHEN 'BRAZIL' THEN 'BR'
      WHEN 'MEXICO' THEN 'MX'
      WHEN 'CHINA' THEN 'CN'
      WHEN 'SINGAPORE' THEN 'SG'
      WHEN 'SOUTH KOREA' THEN 'KR'
      WHEN 'SWEDEN' THEN 'SE'
      WHEN 'BELGIUM' THEN 'BE'
      WHEN 'AUSTRIA' THEN 'AT'
      WHEN 'IRELAND' THEN 'IE'
      ELSE UPPER(TRIM(account_billing_country))
    END AS country_iso2,
    corporate_currency_code AS currency_code,
    SUM(COALESCE(num_of_open_opportunities, 0)) AS open_opportunity_count,
    ROUND(SUM(COALESCE(total_open_opportunities_value, 0)), 2) AS open_unweighted_pipeline_value,
    ROUND(SUM(COALESCE(total_open_expected_value, 0)), 2) AS open_weighted_pipeline_value
  FROM `{opportunity_pipeline.project_id}.{opportunity_pipeline.dataset_id}.opportunity_pipeline_overview`
  CROSS JOIN target_horizon AS th
  WHERE corporate_currency_code = @target_currency
    AND COALESCE(num_of_open_opportunities, 0) > 0
    AND opportunity_closed_year = th.next_q_year
    AND opportunity_closed_quarter = th.next_quarter
  GROUP BY 1, 2
),
top_lead_source_by_country AS (
  SELECT
    country_iso2,
    currency_code,
    ARRAY_AGG(
      STRUCT(
        COALESCE(lead_source, 'Unspecified') AS lead_source,
        ROUND(converted_opp_value, 2) AS converted_opp_value,
        ROUND(conversion_rate_pct, 2) AS conversion_rate_pct
      )
      ORDER BY converted_opp_value DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS top_source
  FROM (
    SELECT
      CASE UPPER(TRIM(COALESCE(lead_country, '')))
        WHEN '' THEN 'UNSPECIFIED'
        WHEN 'UNITED STATES' THEN 'US'
        WHEN 'UNITED STATES OF AMERICA' THEN 'US'
        WHEN 'USA' THEN 'US'
        WHEN 'UNITED KINGDOM' THEN 'GB'
        WHEN 'GREAT BRITAIN' THEN 'GB'
        WHEN 'UK' THEN 'GB'
        WHEN 'GERMANY' THEN 'DE'
        WHEN 'FRANCE' THEN 'FR'
        WHEN 'CANADA' THEN 'CA'
        WHEN 'JAPAN' THEN 'JP'
        WHEN 'AUSTRALIA' THEN 'AU'
        WHEN 'INDIA' THEN 'IN'
        WHEN 'SWITZERLAND' THEN 'CH'
        WHEN 'ITALY' THEN 'IT'
        WHEN 'NETHERLANDS' THEN 'NL'
        WHEN 'THE NETHERLANDS' THEN 'NL'
        WHEN 'SPAIN' THEN 'ES'
        WHEN 'BRAZIL' THEN 'BR'
        WHEN 'MEXICO' THEN 'MX'
        WHEN 'CHINA' THEN 'CN'
        WHEN 'SINGAPORE' THEN 'SG'
        WHEN 'SOUTH KOREA' THEN 'KR'
        WHEN 'SWEDEN' THEN 'SE'
        WHEN 'BELGIUM' THEN 'BE'
        WHEN 'AUSTRIA' THEN 'AT'
        WHEN 'IRELAND' THEN 'IE'
        ELSE UPPER(TRIM(lead_country))
      END AS country_iso2,
      corporate_currency_code AS currency_code,
      lead_source,
      SUM(COALESCE(total_converted_opportunities_value, 0)) AS converted_opp_value,
      SAFE_DIVIDE(
        SUM(COALESCE(num_of_converted_leads, 0)),
        NULLIF(SUM(COALESCE(num_of_leads, 0)), 0)
      ) * 100.0 AS conversion_rate_pct
    FROM `{leads_capture_conversions.project_id}.{leads_capture_conversions.dataset_id}.leads_capture_conversions_overview`
    WHERE corporate_currency_code = @target_currency
    GROUP BY 1, 2, 3
  )
  GROUP BY 1, 2
)
SELECT
  th.next_q_year AS target_year,
  th.next_quarter AS target_quarter,
  COALESCE(sf.country_iso2, sap.country_iso2) AS country_iso2,
  @target_currency AS currency_code,
  COALESCE(sap.prior_year_sap_baseline_revenue, 0) AS prior_year_sap_baseline_revenue,
  COALESCE(sap.next_quarter_booked_sap_revenue, 0) AS next_quarter_booked_sap_revenue,
  ROUND(
    GREATEST(
      COALESCE(sap.prior_year_sap_baseline_revenue, 0)
      - COALESCE(sap.next_quarter_booked_sap_revenue, 0),
      0
    ),
    2
  ) AS remaining_target_revenue_gap,
  COALESCE(sf.open_opportunity_count, 0) AS next_quarter_open_opportunities,
  COALESCE(sf.open_unweighted_pipeline_value, 0) AS next_quarter_open_pipeline_value,
  COALESCE(sf.open_weighted_pipeline_value, 0) AS next_quarter_weighted_pipeline_value,
  ROUND(
    SAFE_DIVIDE(
      COALESCE(sf.open_unweighted_pipeline_value, 0),
      NULLIF(
        GREATEST(
          COALESCE(sap.prior_year_sap_baseline_revenue, 0)
          - COALESCE(sap.next_quarter_booked_sap_revenue, 0),
          0
        ),
        0
      )
    ),
    2
  ) AS pipeline_coverage_ratio,
  ls.top_source.lead_source AS top_converting_lead_source,
  COALESCE(ls.top_source.converted_opp_value, 0) AS top_lead_source_converted_value,
  COALESCE(ls.top_source.conversion_rate_pct, 0) AS top_lead_source_conversion_rate_pct
FROM sfdc_next_q_pipeline AS sf
FULL OUTER JOIN sap_country_quarters AS sap
  ON sf.country_iso2 = sap.country_iso2
  AND sf.currency_code = sap.currency_code
CROSS JOIN target_horizon AS th
LEFT JOIN top_lead_source_by_country AS ls
  ON COALESCE(sf.country_iso2, sap.country_iso2) = ls.country_iso2
  AND COALESCE(sf.currency_code, sap.currency_code) = ls.currency_code
ORDER BY next_quarter_open_pipeline_value DESC, prior_year_sap_baseline_revenue DESC
