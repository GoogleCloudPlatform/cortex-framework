# Opportunity Pipeline Data Product

The **Opportunity Pipeline** consumption data product provides a consolidated, analytics-ready view of the Salesforce (`sfdc`) commercial sales pipeline (`opportunity_pipeline`) together with a pre-aggregated pipeline KPI, buying-committee, commercial discount, and velocity cohort overview (`opportunity_pipeline_overview`).

## 1. Overview & Business Value

* **Purpose**: Combines commercial opportunity headers (`opportunities`), buying-committee contact roles (`opportunity_contact_roles`), line-item product and pricing details (`opportunity_line_items`), historical stage and amount progression snapshots (`opportunities_history`), catalog products and price books (`products`, `price_book_headers`, `price_book_entries`), customer accounts (`accounts`), record types (`record_types`), calendar date dimensions, and corporate currency conversions (`dated_conversion_rates`, `currency_types`) into a unified reporting and analytical layer.
* **Target Audience**: Account Executives (AEs), Senior Sales Management (CROs, VPs of Sales, Regional Directors), Revenue Operations (RevOps), Deal Desk & Pricing Teams, and Financial Planning & Analysis (FP&A).
* **Target Personas, Key Business Questions & Analytical Measures**:

#### A. Buying-Committee Coverage & Multi-Threading Hygiene (`contact_roles`)

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Account Executive (AE) / Sales Manager** | *"How many open deals in my Q3 Commit forecast are single-threaded (0 or 1 contact attached), and who is the primary contact?"* | • `is_single_threaded_opportunity` (`opportunity_pipeline`): Open opportunity engaged with at most one distinct contact.<br/>• `num_of_single_threaded_open_opportunities` (`opportunity_pipeline_overview`): Count of single-threaded open opportunities.<br/>• `primary_contact_name`, `primary_contact_role`, `contact_roles` (`opportunity_pipeline`): Primary buyer name, role, and full nested buying-committee array. |
| **CRO / VP of Sales** | *"How much open pipeline dollar value is at risk because only a single contact is engaged?"* | • `total_single_threaded_open_opportunities_value` (`opportunity_pipeline_overview`): Total corporate-currency sale value of single-threaded open opportunities. |
| **Sales Manager / Deal Desk** | *"Which reps have late-stage open deals (`Negotiation/Review`) with no identified Decision Maker or Economic Buyer?"* | • `has_decision_maker_contact`, `decision_maker_contact_name` (`opportunity_pipeline`): Indicator and name of the identified Decision Maker, Economic Buyer, or Executive Sponsor.<br/>• `num_of_open_opportunities_missing_decision_maker` (`opportunity_pipeline_overview`): Count of open opportunities lacking a Decision Maker role.<br/>• `total_open_opportunities_missing_decision_maker_value` (`opportunity_pipeline_overview`): Corporate-currency pipeline exposure of open deals missing a Decision Maker. |
| **Sales Leadership / RevOps** | *"Do our Closed Won deals have higher stakeholder depth than Closed Lost deals, and how many open deals have zero contacts?"* | • `contact_role_count`, `distinct_contact_count` (`opportunity_pipeline`): Stakeholder role count and distinct contact count per deal.<br/>• `avg_contact_roles_per_opportunity`, `total_contact_role_count` (`opportunity_pipeline_overview`): Average and total buying-committee roles across any segment.<br/>• `num_of_open_opportunities_without_contacts` (`opportunity_pipeline_overview`): Count of open opportunities with zero linked contacts. |

#### B. Commercial Product Mix, Bundling & Discount Governance (`line_items`)

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **RevOps / Deal Desk** | *"Where is discount leakage highest across price books, product families, and regions (extended catalog list price vs. contracted sale value)?"* | • `total_line_item_list_amount_corporate_currency`, `total_line_item_sale_amount_corporate_currency`, `total_discount_amount_corporate_currency`, `overall_discount_percentage`, `line_items` (`opportunity_pipeline`): Deal-level and nested SKU-level list price, contracted sale price, and discount realization.<br/>• `total_list_price_value`, `total_line_item_sale_value`, `total_discount_value` (`opportunity_pipeline_overview`): Aggregate catalog list value, contracted line-item sale value, and discount value in corporate currency. |
| **Sales Leadership / Deal Desk** | *"What percentage of won deals required a discount across Enterprise vs. Mid-Market segments?"* | • `num_of_discounted_opportunities` (`opportunity_pipeline_overview`): Count of opportunities carrying a positive line-item discount. |
| **RevOps / Forecast Governance** | *"Which reps are carrying open Commit pipeline that still has no product line items attached, and what is the unitemized dollar exposure?"* | • `has_opportunity_line_item`, `line_item_count` (`opportunity_pipeline`): Line-item presence flag and SKU count.<br/>• `num_of_open_opportunities_without_line_items`, `total_unitemized_open_opportunities_value` (`opportunity_pipeline_overview`): Count and corporate-currency value of open opportunities lacking product line items. |
| **Product Marketing / CRO** | *"How often are reps bundling multiple distinct products, and does multi-product bundling increase win rate and deal size?"* | • `distinct_product_count`, `distinct_product_family_count`, `primary_product_name`, `primary_product_family` (`opportunity_pipeline`): Product breadth and primary product attribution.<br/>• `num_of_multi_product_opportunities`, `total_distinct_product_count`, `avg_distinct_products_per_opportunity` (`opportunity_pipeline_overview`): Count of multi-product bundled deals, total distinct products, and average distinct products per opportunity. |

#### C. Pipeline Expansion, Contraction, Velocity & Risk Exposure (`stage_history`)

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **CRO / FP&A / VP of Sales** | *"How much did our pipeline expand or contract compared to initial deal entry amounts, and how much dollar value was lost to deal down-sizing before close?"* | • `initial_amount_corporate_currency`, `net_amount_change_corporate_currency`, `amount_increase_count`, `amount_decrease_count`, `stage_history` (`opportunity_pipeline`): Initial recorded amount, net lifecycle amount delta, and full chronological snapshot array.<br/>• `total_initial_opportunities_value`, `total_pipeline_expansion_value`, `total_pipeline_contraction_value`, `num_of_expanded_opportunities`, `num_of_contracted_opportunities` (`opportunity_pipeline_overview`): Aggregate initial value, gross expansion dollars, gross contraction dollars, and expanded/contracted deal counts. |
| **CRO / Sales Manager** | *"How much open pipeline dollar value is currently sitting in stalled deals or past-due close dates?"* | • `is_stalled_opportunity`, `is_overdue_close_date`, `has_overdue_task`, `days_in_current_stage`, `days_since_last_activity` (`opportunity_pipeline`): Deal-level stall, overdue close date, overdue task, and inactivity indicators.<br/>• `num_of_stalled_opportunities`, `total_stalled_open_opportunities_value`, `num_of_overdue_open_opportunities`, `total_overdue_open_opportunities_value`, `num_of_opportunities_with_overdue_tasks` (`opportunity_pipeline_overview`): Deal counts and corporate-currency exposure for stalled and overdue open pipeline. |
| **Sales Manager / RevOps** | *"What is our average sales cycle length, stage dwell time, win rate, and close-date push frequency across territories and record types?"* | • `opportunity_age_days`, `distinct_stage_count`, `push_count`, `close_date_push_count` (`opportunity_pipeline`): Deal cycle age, distinct stages visited, and close-date slip counts.<br/>• `opportunity_win_rate_percentage`, `avg_opportunity_age_days`, `avg_days_in_current_stage`, `avg_distinct_stages_visited`, `num_of_pushed_opportunities`, `total_close_date_pushes` (`opportunity_pipeline_overview`): Cohort win rate, average cycle length, stage dwell time, funnel stage complexity, and cumulative close-date push events. |

## 2. Data Assets Catalog

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `opportunity_pipeline` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides the consolidated Opportunity Pipeline consumption model, combining commercial sales opportunity records with customer account attributes, owner and record type metadata, campaign and buying-committee contact role attribution, calendar date dimensions, stage progression history and deal velocity metrics, product catalog and price book realization metrics, nested line-item, stage-history, and contact-role arrays, and corporate currency conversions. The data is captured at the granularity of Opportunity Identifier (`opportunity_id`), enabling executive pipeline analytics and sales operations reporting. | `Salesforce` |
| `opportunity_pipeline_overview` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides the aggregated Opportunity Pipeline Overview consumption model, delivering opportunity counts, win rates, pipeline risk and hygiene indicators, buying-committee and multi-threading coverage measures, corporate currency sale and expected revenue values, product line-item bundling and discount realization totals, and stage progression and deal velocity measures (including additive numerators alongside averages) across open, won, and lost cohorts keyed by deterministic cohort identifier (`overview_id`). | `Salesforce` |

### Nested `RECORD` (`ARRAY<STRUCT>`) Structures in `opportunity_pipeline`

| Nested Column | Upstream Source Table(s) | Ordering | Struct Fields (`ARRAY<STRUCT<...>>`) |
| :--- | :--- | :--- | :--- |
| `line_items` | `opportunity_line_items`, `products`, `price_book_entries` | `IF(sort_order IS NULL, 1, 0) ASC, sort_order ASC, opportunity_line_item_id ASC` | `opportunity_line_item_id`, `sort_order`, `product_id`, `product_name`, `product_code`, `product_family`, `stock_keeping_unit`, `quantity_unit_of_measure`, `price_book_entry_id`, `use_standard_price`, `quantity`, `list_price`, `list_price_corporate_currency`, `catalog_unit_price_corporate_currency`, `unit_price`, `unit_price_corporate_currency`, `total_price`, `total_price_corporate_currency`, `discount_amount_corporate_currency`, `discount_percentage`, `service_date`, `is_deleted` (`22` fields) |
| `stage_history` | `opportunities_history` | `created_date ASC, opportunity_history_id ASC` | `opportunity_history_id`, `stage_name`, `forecast_category`, `probability`, `amount`, `amount_corporate_currency`, `prev_amount_corporate_currency`, `expected_revenue_corporate_currency`, `close_date`, `prev_close_date`, `created_date`, `created_by_id`, `is_deleted` (`13` fields) |
| `contact_roles` | `opportunity_contact_roles` | `COALESCE(is_primary, FALSE) DESC, created_date ASC, opportunity_contact_role_id ASC` | `opportunity_contact_role_id`, `contact_id`, `contact_name`, `role`, `is_primary`, `currency_iso_code`, `created_date`, `last_modified_date`, `is_deleted` (`9` fields) |

### Pre-Aggregated KPI Measures in `opportunity_pipeline_overview`

| Category | Measure Column | SQL Expression (`FROM opportunity_pipeline`) | Description |
| :--- | :--- | :--- | :--- |
| **Core Pipeline Volume & Value** | `num_of_opportunities` | `COUNT(opportunity_id)` | Total count of active opportunities in the cohort. |
| **Core Pipeline Volume & Value** | `num_of_open_opportunities` | `COUNTIF(NOT is_opportunity_closed)` | Total count of open opportunities. |
| **Core Pipeline Volume & Value** | `num_of_won_opportunities` | `COUNTIF(is_opportunity_closed AND is_opportunity_won)` | Total count of closed-won opportunities. |
| **Core Pipeline Volume & Value** | `num_of_lost_opportunities` | `COUNTIF(is_opportunity_closed AND NOT is_opportunity_won)` | Total count of closed-lost opportunities. |
| **Core Pipeline Volume & Value** | `opportunity_win_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_opportunity_closed AND is_opportunity_won), NULLIF(COUNTIF(is_opportunity_closed), 0)) * 100, 2)` | Percentage of closed opportunities in the cohort won. |
| **Core Pipeline Volume & Value** | `total_opportunities_value` | `SUM(total_sale_amount_corporate_currency)` | Total sale amount of all opportunities in corporate currency. |
| **Core Pipeline Volume & Value** | `total_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed, total_sale_amount_corporate_currency, 0))` | Total sale amount of open opportunities in corporate currency. |
| **Core Pipeline Volume & Value** | `total_won_opportunities_value` | `SUM(IF(is_opportunity_closed AND is_opportunity_won, total_sale_amount_corporate_currency, 0))` | Total sale amount of closed-won opportunities in corporate currency. |
| **Core Pipeline Volume & Value** | `total_lost_opportunities_value` | `SUM(IF(is_opportunity_closed AND NOT is_opportunity_won, total_sale_amount_corporate_currency, 0))` | Total sale amount of closed-lost opportunities in corporate currency. |
| **Core Pipeline Volume & Value** | `total_expected_value` | `SUM(opportunity_expected_value_corporate_currency)` | Total probability-weighted expected revenue in corporate currency. |
| **Core Pipeline Volume & Value** | `total_open_expected_value` | `SUM(IF(NOT is_opportunity_closed, opportunity_expected_value_corporate_currency, 0))` | Open probability-weighted expected revenue in corporate currency. |
| **Buying Committee (`contact_roles`)** | `total_contact_role_count` | `SUM(contact_role_count)` | Total count of active buying-committee contact roles across opportunities. |
| **Buying Committee (`contact_roles`)** | `avg_contact_roles_per_opportunity` | `AVG(contact_role_count)` | Average number of active buying-committee contact roles per opportunity. |
| **Buying Committee (`contact_roles`)** | `num_of_single_threaded_open_opportunities` | `COUNTIF(is_single_threaded_opportunity)` | Count of open opportunities with at most one distinct contact engaged. |
| **Buying Committee (`contact_roles`)** | `total_single_threaded_open_opportunities_value` | `SUM(IF(is_single_threaded_opportunity, total_sale_amount_corporate_currency, 0))` | Corporate-currency value of single-threaded open opportunities. |
| **Buying Committee (`contact_roles`)** | `num_of_open_opportunities_missing_decision_maker` | `COUNTIF(NOT is_opportunity_closed AND NOT has_decision_maker_contact)` | Count of open opportunities lacking a Decision Maker or Economic Buyer role. |
| **Buying Committee (`contact_roles`)** | `total_open_opportunities_missing_decision_maker_value` | `SUM(IF(NOT is_opportunity_closed AND NOT has_decision_maker_contact, total_sale_amount_corporate_currency, 0))` | Corporate-currency value of open opportunities missing a Decision Maker. |
| **Buying Committee (`contact_roles`)** | `num_of_open_opportunities_without_contacts` | `COUNTIF(NOT is_opportunity_closed AND distinct_contact_count = 0)` | Count of open opportunities with zero associated buying-committee contacts. |
| **Commercial Mix & Discounts (`line_items`)** | `total_line_item_count` | `SUM(line_item_count)` | Total count of active product line items across opportunities. |
| **Commercial Mix & Discounts (`line_items`)** | `total_line_item_quantity` | `SUM(total_line_item_quantity)` | Total product quantity across active opportunity line items. |
| **Commercial Mix & Discounts (`line_items`)** | `total_list_price_value` | `SUM(total_line_item_list_amount_corporate_currency)` | Total extended catalog list price across active line items in corporate currency. |
| **Commercial Mix & Discounts (`line_items`)** | `total_line_item_sale_value` | `SUM(total_line_item_sale_amount_corporate_currency)` | Total contracted line-item sale amount in corporate currency. |
| **Commercial Mix & Discounts (`line_items`)** | `total_discount_value` | `SUM(total_discount_amount_corporate_currency)` | Total line-item discount amount in corporate currency. |
| **Commercial Mix & Discounts (`line_items`)** | `num_of_open_opportunities_without_line_items` | `COUNTIF(NOT is_opportunity_closed AND line_item_count = 0)` | Count of open opportunities without active product line items. |
| **Commercial Mix & Discounts (`line_items`)** | `total_unitemized_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed AND line_item_count = 0, total_sale_amount_corporate_currency, 0))` | Corporate-currency value of open opportunities without product line items. |
| **Commercial Mix & Discounts (`line_items`)** | `num_of_discounted_opportunities` | `COUNTIF(total_discount_amount_corporate_currency > 0)` | Count of opportunities with a positive line-item discount. |
| **Commercial Mix & Discounts (`line_items`)** | `num_of_multi_product_opportunities` | `COUNTIF(distinct_product_count > 1)` | Count of opportunities bundling more than one distinct product. |
| **Commercial Mix & Discounts (`line_items`)** | `total_distinct_product_count` | `SUM(distinct_product_count)` | Additive sum of distinct catalog product counts across opportunities. |
| **Commercial Mix & Discounts (`line_items`)** | `avg_distinct_products_per_opportunity` | `AVG(distinct_product_count)` | Average number of distinct catalog products per opportunity. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_opportunity_age_days` | `SUM(opportunity_age_days)` | Additive sum of opportunity sales cycle or open age in days. |
| **Velocity, Expansion & Risk (`stage_history`)** | `avg_opportunity_age_days` | `AVG(opportunity_age_days)` | Average opportunity sales cycle (closed) or open age (open) in days. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_days_in_current_stage` | `SUM(days_in_current_stage)` | Additive sum of elapsed days spent in the current pipeline stage for open deals. |
| **Velocity, Expansion & Risk (`stage_history`)** | `avg_days_in_current_stage` | `AVG(days_in_current_stage)` | Average elapsed days spent in the current pipeline stage for open deals. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_distinct_stages_visited` | `SUM(distinct_stage_count)` | Additive sum of distinct pipeline stages visited across opportunities. |
| **Velocity, Expansion & Risk (`stage_history`)** | `avg_distinct_stages_visited` | `AVG(distinct_stage_count)` | Average number of distinct pipeline stages visited across history. |
| **Velocity, Expansion & Risk (`stage_history`)** | `num_of_pushed_opportunities` | `COUNTIF(COALESCE(push_count, 0) > 0 OR COALESCE(close_date_push_count, 0) > 0)` | Count of opportunities whose close date was pushed out. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_close_date_pushes` | `SUM(close_date_push_count)` | Total historical close-date push transitions across opportunities. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_initial_opportunities_value` | `SUM(initial_amount_corporate_currency)` | Total earliest recorded opportunity amount in corporate currency. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_pipeline_expansion_value` | `SUM(GREATEST(COALESCE(net_amount_change_corporate_currency, 0), 0))` | Gross positive net amount expansion across opportunities in corporate currency. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_pipeline_contraction_value` | `SUM(LEAST(COALESCE(net_amount_change_corporate_currency, 0), 0))` | Gross negative net amount contraction across opportunities in corporate currency. |
| **Velocity, Expansion & Risk (`stage_history`)** | `num_of_expanded_opportunities` | `COUNTIF(net_amount_change_corporate_currency > 0)` | Count of opportunities that grew in value relative to initial amount. |
| **Velocity, Expansion & Risk (`stage_history`)** | `num_of_contracted_opportunities` | `COUNTIF(net_amount_change_corporate_currency < 0)` | Count of opportunities that shrank in value relative to initial amount. |
| **Velocity, Expansion & Risk (`stage_history`)** | `num_of_stalled_opportunities` | `COUNTIF(is_stalled_opportunity)` | Count of open opportunities stalled (>14 days without stage or activity change). |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_stalled_open_opportunities_value` | `SUM(IF(is_stalled_opportunity, total_sale_amount_corporate_currency, 0))` | Corporate-currency value of stalled open opportunities. |
| **Velocity, Expansion & Risk (`stage_history`)** | `num_of_overdue_open_opportunities` | `COUNTIF(is_overdue_close_date)` | Count of open opportunities with a past target close date. |
| **Velocity, Expansion & Risk (`stage_history`)** | `total_overdue_open_opportunities_value` | `SUM(IF(is_overdue_close_date, total_sale_amount_corporate_currency, 0))` | Corporate-currency value of open opportunities with a past target close date. |
| **Velocity, Expansion & Risk (`stage_history`)** | `num_of_opportunities_with_overdue_tasks` | `COUNTIF(has_overdue_task)` | Count of opportunities carrying overdue tasks. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  OPPORTUNITY_PIPELINE {
    STRING opportunity_id PK "from opportunities.opportunity_id"
  }
  OPPORTUNITIES {
    STRING opportunity_id PK
    STRING account_id FK
    STRING currency_iso_code FK
    STRING pricebook2_id FK
    STRING record_type_id FK
  }
  DATED_CONVERSION_RATES {
    STRING dated_conversion_rate_id PK
    STRING iso_code FK
  }
  CURRENCY_TYPES {
    STRING currency_type_id PK
    STRING iso_code FK
  }
  OPPORTUNITY_LINE_ITEMS {
    STRING opportunity_line_item_id PK
    STRING opportunity_id FK
    STRING pricebook_entry_id FK
    STRING product2_id FK
  }
  PRODUCTS {
    STRING product_id PK
  }
  PRICE_BOOK_ENTRIES {
    STRING price_book_entry_id PK
  }
  OPPORTUNITIES_HISTORY {
    STRING opportunity_history_id PK
    STRING opportunity_id FK
  }
  OPPORTUNITY_CONTACT_ROLES {
    STRING opportunity_contact_role_id PK
    STRING opportunity_id FK
  }
  ACCOUNTS {
    STRING account_id PK
  }
  RECORD_TYPES {
    STRING record_type_id PK
  }
  PRICE_BOOK_HEADERS {
    STRING price_book_header_id PK
  }
  OPPORTUNITY_PIPELINE_OVERVIEW {
    STRING overview_id PK "SHA-256 cohort key"
  }
  OPPORTUNITIES }o--o{ DATED_CONVERSION_RATES : "LEFT: currency_iso_code=iso_code"
  OPPORTUNITIES }o--o{ CURRENCY_TYPES : "LEFT: currency_iso_code=iso_code"
  OPPORTUNITY_LINE_ITEMS }o--|| OPPORTUNITIES : "INNER: opportunity_id=opportunity_id"
  OPPORTUNITY_LINE_ITEMS }o--o| PRODUCTS : "LEFT: product2_id=product_id"
  OPPORTUNITY_LINE_ITEMS }o--o| PRICE_BOOK_ENTRIES : "LEFT: pricebook_entry_id=price_book_entry_id"
  OPPORTUNITIES_HISTORY }o--|| OPPORTUNITIES : "INNER: opportunity_id=opportunity_id"
  OPPORTUNITY_CONTACT_ROLES }o--|| OPPORTUNITIES : "INNER: opportunity_id=opportunity_id"
  OPPORTUNITIES }o--o| ACCOUNTS : "LEFT: account_id=account_id"
  OPPORTUNITIES }o--o| RECORD_TYPES : "LEFT: record_type_id=record_type_id"
  OPPORTUNITIES }o--o| PRICE_BOOK_HEADERS : "LEFT: pricebook2_id=price_book_header_id"
  OPPORTUNITIES |o--o{ OPPORTUNITY_LINE_ITEMS : "LEFT: opportunity_id=opportunity_id"
  OPPORTUNITIES |o--o{ OPPORTUNITIES_HISTORY : "LEFT: opportunity_id=opportunity_id"
  OPPORTUNITIES |o--o{ OPPORTUNITY_CONTACT_ROLES : "LEFT: opportunity_id=opportunity_id"
  OPPORTUNITIES ||--|| OPPORTUNITY_PIPELINE : "grain: opportunity_id"
  OPPORTUNITY_PIPELINE }o--|| OPPORTUNITY_PIPELINE_OVERVIEW : "grain: overview_id"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `accounts` | Curated Salesforce Accounts source-aligned data product (`cortex.sfdc.products.accounts`) | `Salesforce` | `opportunity_pipeline` |
| `currency_types` | Active & Corporate Currency Types source-aligned data product (`cortex.sfdc.products.currency_and_conversion`) | `Salesforce` | `opportunity_pipeline` |
| `dated_conversion_rates` | Dated Currency Conversion Rates source-aligned data product (`cortex.sfdc.products.currency_and_conversion`) | `Salesforce` | `opportunity_pipeline` |
| `opportunities` | Curated Salesforce Opportunities header data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `opportunity_pipeline` |
| `opportunities_history` | Curated Opportunity Stage & Amount History data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `opportunity_pipeline` |
| `opportunity_contact_roles` | Curated Opportunity Buying-Committee Contact Roles data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `opportunity_pipeline` |
| `opportunity_line_items` | Curated Opportunity Product Line Items data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `opportunity_pipeline` |
| `opportunity_pipeline` | Consolidated Opportunity Pipeline intra-module table (`cortex.sfdc.products.opportunity_pipeline`) | `Salesforce` | `opportunity_pipeline_overview` |
| `price_book_entries` | Curated Price Book Entries catalog pricing data asset (`cortex.sfdc.products.products_and_pricing`) | `Salesforce` | `opportunity_pipeline` |
| `price_book_headers` | Curated Price Book Headers catalog data asset (`cortex.sfdc.products.products_and_pricing`) | `Salesforce` | `opportunity_pipeline` |
| `products` | Curated Products master data asset (`cortex.sfdc.products.products_and_pricing`) | `Salesforce` | `opportunity_pipeline` |
| `record_types` | Curated Salesforce Record Types configuration data asset (`cortex.sfdc.products.configuration`) | `Salesforce` | `opportunity_pipeline` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys
* **`opportunity_pipeline`**: Grain is strictly one row per Salesforce opportunity record (`uniqueKeys: ["opportunity_id"]`). One-to-many child relationships (`opportunity_line_items` enriched with `products` and `price_book_entries`, `opportunities_history`, and `opportunity_contact_roles`) are pre-aggregated by `opportunity_id` in dedicated CTEs (`line_item_metrics`, `stage_history_metrics`, `contact_role_metrics`) into both scalar rollup KPIs and nested `ARRAY<STRUCT<...>>` (`RECORD`) columns (`line_items`, `stage_history`, `contact_roles`), preventing row fan-out while conditionally excluding `is_deleted = TRUE` child rows from business rollups.
* **`opportunity_pipeline_overview`**: Grain is one row per monthly analytical cohort (`overview_id`), where `overview_id` is a deterministic `TO_HEX(SHA256(TO_JSON_STRING(STRUCT(...))))` hash across `19` outcome-invariant account, commercial type, product family, currency, and monthly/quarterly/annual calendar/fiscal dimensions (excluding `is_deleted = TRUE` deals) to expose `47` pre-aggregated KPI measures (including additive numerators alongside `avg_*` columns and blended open/won/lost cohort win rates).

### B. Joins & Relationship Logic
* **Account, Record Type & Price Book Header Enrichment**: `opportunity_pipeline` performs `LEFT JOIN`s from `sfdc_opportunities.opportunities` to `sfdc_accounts.accounts` (`account_id`), `sfdc_configuration.record_types` (`record_type_id`), and `sfdc_products_and_pricing.price_book_headers` (`pricebook2_id = price_book_header_id`).
* **Deduplicated Currency & Per-Opportunity FX Resolution (`corporate_currency`, `currency_types_dedup`, `dated_conversion_rates_dedup`, `opportunity_fx` CTEs)**: Deduplicates `currency_types` on `iso_code` (`currency_types_dedup`) and `dated_conversion_rates` on `(iso_code, start_date)` (`dated_conversion_rates_dedup`) via `QUALIFY ROW_NUMBER() = 1`, and resolves a single deterministic exchange rate (`opportunity_fx.currency_exchange_rate` and `corporate_decimal_places`) per `opportunity_id` at `opportunities.close_date` (falling back to static `currency_types_dedup` when `close_date IS NULL`, matching `opportunities.js`).
* **Buying-Committee Contact Role Rollup (`contact_role_metrics` CTE)**: Aggregates `sfdc_opportunities.opportunity_contact_roles` per `opportunity_id` (excluding `is_deleted = TRUE` rows inside the aggregate expressions while retaining `MAX(source_last_updated_at)` across all child rows) to resolve atomic primary contact attribution (`opportunities.contact_id` matched to its corresponding `opportunity_contact_roles` entry, falling back atomically to `contact_role_metrics` when `opportunities.contact_id IS NULL`), stakeholder depth (`contact_role_count`, `distinct_contact_count`), executive decision-maker coverage (`has_decision_maker_contact`, `decision_maker_contact_id`, `decision_maker_contact_name`), single-threaded open deal risk (`is_single_threaded_opportunity`), and the ordered `contact_roles` repeated `STRUCT`.
* **Product Line Item & Catalog Pricing Rollup (`line_item_metrics` CTE)**: Joins `sfdc_opportunities.opportunity_line_items` with `sfdc_products_and_pricing.products` (`product2_id = product_id`), `sfdc_products_and_pricing.price_book_entries` (`pricebook_entry_id = price_book_entry_id`), and `opportunity_fx` (`opportunity_id`), computing extended list price and line-item discount amounts in transaction currency first (`COALESCE(oli.list_price, pbe.unit_price, oli.unit_price, 0) * COALESCE(oli.quantity, 0)`) before converting once at the opportunity's effective exchange rate and `corporate_decimal_places` to eliminate per-unit FX rounding drift and static-vs-dated rate mismatches.
* **Stage History Progression Rollup (`stage_history_metrics` CTE)**: Joins `sfdc_opportunities.opportunities_history` with `opportunity_fx` (`opportunity_id`), evaluating amount expansion/contraction counts in transaction currency (`oh.amount` vs. `oh.prev_amount`), converting initial recorded amount (`oh.amount`) at the opportunity's consistent effective exchange rate, unioning `opportunities.stage_name` into `distinct_stage_count`, and building the chronological `stage_history` repeated `STRUCT`.
* **Excluded Custom & Package Columns**: Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy & Nested `RECORD` (`ARRAY<STRUCT>`) Materialization
* `opportunity_pipeline` (`uniqueKeys: ["opportunity_id"]`) is materialized as an `incremental` table partitioned monthly by `opportunity_created_date` and clustered by `["is_opportunity_closed", "forecast_category_name", "opportunity_owner_id"]`.
* `opportunity_pipeline_overview` (`overview_id`) is materialized as a `table` partitioned monthly by `opportunity_created_date` and clustered by `["opportunity_type", "account_industry", "primary_product_family"]`, aggregating directly over `opportunity_pipeline` (`WHERE NOT COALESCE(opportunity_pipeline.is_deleted, FALSE)`). Customers who prefer a zero-storage reporting layer can override `materializationType: view` in `tableSettings` (`publish_config.js` automatically omits physical `partitionBy`/`clusterBy` clauses for views while preserving identical calculation logic).
* **Incremental Pushdown (`changed_opportunities` CTE) & Daily Open-Deal Refresh**: On incremental runs (`ctx.when(ctx.incremental(), ...)`), `opportunity_pipeline` pre-computes `changed_opportunities` using pushed-down `UNION DISTINCT` branches across parent/1:1 lookup/currency watermarks (plus active open opportunities `NOT COALESCE(opportunities.is_closed, FALSE) AND NOT COALESCE(opportunities.is_deleted, FALSE)`) and each 1:N child table (`opportunity_line_items`/`products`/`price_book_entries`, `opportunities_history`, `opportunity_contact_roles`), avoiding multi-table 1:N Cartesian joins on incremental runs and scanning only `opportunities` on full refresh.

### D. ERP Source System Differences (ECC vs. S/4HANA)
* Not applicable. This data product is specific to **Salesforce (`sfdc`)** and uses unified definitions under `definitions/opportunity_pipeline.js` and `definitions/opportunity_pipeline_overview.js`.

### E. Field Conversions & Calculations
* **Corporate Currency Conversion & Expected Revenue**:
  * Standardized on Cortex 7 `currency_iso_code`, `corporate_currency_code`, and `*_corporate_currency` naming across all top-level and `STRUCT` fields.
  * `total_sale_amount_corporate_currency` and `corporate_currency_code` are sourced from `opportunities.amount_corporate_currency` and `opportunities.corporate_currency_code`.
  * `opportunity_expected_value`: `ROUND(opportunities.amount * (opportunities.probability / 100), 2)`.
  * `opportunity_expected_value_corporate_currency`: `ROUND(opportunities.amount_corporate_currency * (opportunities.probability / 100), 2)`.
* **Configurable Buying-Committee & Deal-Hygiene Thresholds (`table_settings.default.yaml` -> `filters`)**:
  * Organization-specific picklist classifications and deal-hygiene thresholds are parameterized under `opportunity_pipeline.filters` in `table_settings.default.yaml` (and overridable in `config.yaml` via `tableSettings` or `inlineTableSettings` without modifying shipped SQL):
    * `decision_maker_roles` (default: `["Decision Maker", "Economic Buyer", "Executive Sponsor", "Economic Decision Maker"]`): Case-insensitively matched via `UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)})` (escaping single quotes and returning `NULL` for empty arrays) to derive `has_decision_maker_contact`, `decision_maker_contact_id`, and `decision_maker_contact_name`.
    * `single_threaded_contact_threshold` (default: `1`, validated via `sql_helper.resolveFiniteNumber`): Maximum distinct buying-committee contact count (`COALESCE(contact_role_metrics.distinct_contact_count, 0) <= ${singleThreadedContactThreshold}`) for an open opportunity to be flagged as `is_single_threaded_opportunity`.
    * `stalled_opportunity_days_threshold` (default: `14`, validated via `sql_helper.resolveFiniteNumber`): Inactivity and stage-dwell day threshold (`> ${stalledOpportunityDaysThreshold}` days without activity or stage progression) for an open opportunity to be flagged as `is_stalled_opportunity`.
* **Deal Velocity & Risk Indicators**:
  * `opportunity_age_days`: `GREATEST(DATE_DIFF(opportunities.close_date, DATE(opportunities.created_date), DAY), 0)` for closed opportunities; `GREATEST(DATE_DIFF(CURRENT_DATE(), DATE(opportunities.created_date), DAY), 0)` for open opportunities.
  * `days_in_current_stage` and `days_since_last_activity`: Clamped via `GREATEST(..., 0)` and evaluated only when `NOT opportunities.is_closed` (`NULL` for closed deals).
  * `is_overdue_close_date`: `NOT opportunities.is_closed AND opportunities.close_date < CURRENT_DATE()`.
  * `is_stalled_opportunity`: Open opportunity with no logged activity in `> ${stalledOpportunityDaysThreshold}` days (or `last_activity_date IS NULL`) and `days_in_current_stage > ${stalledOpportunityDaysThreshold}` (default `14` days).
  * `initial_amount_corporate_currency` & `net_amount_change_corporate_currency`: `COALESCE(stage_history_metrics.initial_amount_corporate_currency, opportunities.amount_corporate_currency)` (converted at the opportunity's effective exchange rate `opportunity_fx`) and `ROUND(COALESCE(opportunities.amount_corporate_currency, 0) - COALESCE(stage_history_metrics.initial_amount_corporate_currency, opportunities.amount_corporate_currency, 0), 2)` when either amount is non-null.
* **Product Pricing & Discount Realization**:
  * Extended list price per active line item is computed in transaction currency first (`COALESCE(oli.list_price, pbe.unit_price, oli.unit_price, 0) * COALESCE(oli.quantity, 0)`) and converted once at `opportunity_fx.currency_exchange_rate` and `corporate_decimal_places`.
  * `total_discount_amount_corporate_currency`: Sum of positive active line-item discounts converted from transaction currency at `opportunity_fx.currency_exchange_rate`.
  * `overall_discount_percentage`: `ROUND(SAFE_DIVIDE(total_discount_amount_corporate_currency, total_line_item_list_amount_corporate_currency) * 100, 2)` when `total_line_item_list_amount_corporate_currency > 0` (`NULL` otherwise).

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 21.10.2026 | Release | Initial creation and validation of the Opportunity Pipeline Salesforce data product |
