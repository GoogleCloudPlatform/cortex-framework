# Opportunities Data Product

This data product includes information about Salesforce opportunities (`Opportunity`), opportunity stage audit history (`OpportunityHistory`), opportunity contact roles (`OpportunityContactRole`), and commercial product line items (`OpportunityLineItem`) from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of commercial sales pipeline deals, revenue amounts in both transaction and corporate currencies, expected deal probabilities and close dates, pipeline stages and forecast categories, stage transition and amount revision snapshots, contact stakeholder buying roles, quoted and sold product line items with unit, list, and extended prices in transaction and corporate currencies, resolved parent account, campaign, price book, product, contact, and owner attributes, and calendar date dimensions for enterprise analytics and sales pipeline reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce commercial sales pipeline opportunities (`Opportunity`), stage and amount revision history snapshots (`OpportunityHistory`), contact stakeholder buying roles (`OpportunityContactRole`), and quoted or sold product line items (`OpportunityLineItem`), enabling downstream revenue operations, sales forecasting, pipeline velocity, win-loss analysis, buying committee attribution, product mix analytics, and lead-to-cash data products to evaluate deals across accounts, territories, stages, products, and currencies.
*   **Key Metrics & Use Cases:**
    *   **Pipeline Stage, Forecast & Win-Loss Analytics (`opportunities`):** Track open, won, and lost deal volume and value across pipeline stages (`stage_name`, `last_stage_change_date`), forecast categories (`forecast_category`, `forecast_category_name`), win probability (`probability`), close dates and slip telemetry (`close_date`, `push_count`), calendar date hierarchies (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_last_stage_change_date`, `month_of_last_stage_change_date`, `quarter_of_last_stage_change_date`, `week_of_last_stage_change_date`, `year_of_close_date`, `month_of_close_date`, `quarter_of_close_date`, `week_of_close_date`), and deal outcomes (`is_closed`, `is_won`).
    *   **Multi-Currency Deal Valuation & Sales Rep Attribution (`opportunities`):** Analyze opportunity revenue in both transaction (`amount`, `currency_iso_code`) and corporate (`amount_corporate_currency`, `corporate_currency_code`) currencies, attribute deals to parent accounts (`account_id`, `account_name`), primary contacts (`contact_id`, `contact_name`), marketing campaigns (`campaign_id`, `campaign_name`), price books (`pricebook2_id`, `pricebook_name`), and resolved sales owners (`owner_id`, `owner_name`, `owner_username`).
    *   **Stage Progression, Deal Velocity & Historical Forecast Revisions (`opportunities_history`):** Reconstruct historical pipeline conversion rates, stage dwell times, amount expansions or contractions (`amount`, `amount_corporate_currency`, `prev_amount`, `prev_amount_corporate_currency`), weighted expected revenue snapshots (`expected_revenue`, `expected_revenue_corporate_currency`, `probability`, `forecast_category`), and close date push history (`close_date`, `prev_close_date`) at the individual snapshot event grain (`opportunity_history_id`, `opportunity_id`, `opportunity_name`).
    *   **Buying Committee & Stakeholder Role Coverage (`opportunity_contact_roles`):** Evaluate multi-threading depth, primary stakeholder coverage (`is_primary`), and buying committee role composition (`role`, such as Decision Maker, Economic Buyer, Evaluator, and Executive Sponsor) across associated contacts (`contact_id`, `contact_name`) and deals (`opportunity_id`, `opportunity_name`).
    *   **Product Mix, Pricing Realization & Line-Item Revenue (`opportunity_line_items`):** Analyze quoted and sold product quantities (`quantity`), negotiated unit prices vs. catalog list prices (`unit_price`, `unit_price_corporate_currency`, `list_price`, `list_price_corporate_currency`), extended line-item totals (`total_price`, `total_price_corporate_currency`), and scheduled service delivery dates (`service_date`) across catalog products and families (`product2_id`, `product_name`, `product_family`, `product_code`, `pricebook_entry_id`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `opportunities` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Opportunities (`Opportunity`) transactional data, including commercial sales pipeline deals, revenue amounts in both transaction and corporate currencies, expected deal probabilities and close dates, pipeline stages and forecast categories, parent account linkage and resolved account name, resolved marketing campaign and price book names, primary contact linkage and resolved contact name, resolved opportunity owner details, calendar date dimensions, and audit metadata. The data is captured at the granularity of Opportunity Identifier (`opportunity_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `opportunities_history` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Opportunities History (`OpportunityHistory`) transactional audit data, including sales pipeline stage transitions, opportunity amount and expected revenue snapshots in both transaction and corporate currencies, target close dates, win probability percentages, forecast categories, prior amount and prior close date revisions, resolved parent opportunity names, and audit metadata. The data is captured at the granularity of Opportunity History Identifier (`opportunity_history_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `opportunity_contact_roles` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Opportunity Contact Roles (`OpportunityContactRole`) transactional data, including contact stakeholder buying roles on commercial sales opportunities, primary stakeholder indicators, resolved parent opportunity and contact display names, creator and modifier user references, currency codes, and audit metadata. The data is captured at the granularity of Opportunity Contact Role Identifier (`opportunity_contact_role_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `opportunity_line_items` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Opportunity Line Items (`OpportunityLineItem`) transactional data, including commercial products and services quoted or sold on sales opportunities, ordered quantities, unit sales prices, catalog list prices, and extended line item totals in both transaction and corporate currencies, scheduled service delivery dates, resolved parent opportunity and catalog product attributes, and audit metadata. The data is captured at the granularity of Opportunity Line Item Identifier (`opportunity_line_item_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  opportunities {
    string opportunity_id PK "from opportunity.id"
    string account_id "from opportunity.account_id"
    string campaign_id "from opportunity.campaign_id"
    string pricebook2_id "from opportunity.pricebook2_id"
    string owner_id "from opportunity.owner_id"
    string contact_id "from opportunity.contact_id"
    string currency_iso_code "from opportunity.currency_iso_code"
  }
  opportunities_history {
    string opportunity_history_id PK "from opportunity_history.id"
    string opportunity_id "from opportunity_history.opportunity_id"
    string currency_iso_code "from opportunity_history.currency_iso_code"
  }
  opportunity_contact_roles {
    string opportunity_contact_role_id PK "from opportunity_contact_role.id"
    string opportunity_id "from opportunity_contact_role.opportunity_id"
    string contact_id "from opportunity_contact_role.contact_id"
  }
  opportunity_line_items {
    string opportunity_line_item_id PK "from opportunity_line_item.id"
    string opportunity_id "from opportunity_line_item.opportunity_id"
    string product2_id "from opportunity_line_item.product2_id"
    string currency_iso_code "from opportunity_line_item.currency_iso_code"
  }
  account {
    string id PK
  }
  campaign {
    string id PK
  }
  contact {
    string id PK
  }
  currency_type {
    string iso_code PK
  }
  dated_conversion_rate {
    string id PK
    string iso_code
  }
  opportunity {
    string id PK
    string account_id FK
    string campaign_id FK
    string pricebook2_id FK
    string owner_id FK
    string contact_id FK
    string currency_iso_code FK
  }
  opportunity_contact_role {
    string id PK
    string opportunity_id FK
    string contact_id FK
  }
  opportunity_history {
    string id PK
    string opportunity_id FK
    string currency_iso_code FK
  }
  opportunity_line_item {
    string id PK
    string opportunity_id FK
    string product2_id FK
    string currency_iso_code FK
  }
  pricebook2 {
    string id PK
  }
  product2 {
    string id PK
  }
  user {
    string id PK
  }
  opportunity ||--|| opportunities : "grain: opportunity_id"
  opportunity_history ||--|| opportunities_history : "grain: opportunity_history_id"
  opportunity_contact_role ||--|| opportunity_contact_roles : "grain: opportunity_contact_role_id"
  opportunity_line_item ||--|| opportunity_line_items : "grain: opportunity_line_item_id"
  account ||--o{ opportunity : "has (account_id)"
  campaign ||--o{ opportunity : "influences (campaign_id)"
  contact ||--o{ opportunity : "associates (contact_id)"
  contact ||--o{ opportunity_contact_role : "plays_role (contact_id)"
  currency_type ||--o{ opportunity : "denominates (currency_iso_code)"
  currency_type ||--o{ opportunity_history : "denominates (currency_iso_code)"
  currency_type ||--o{ opportunity_line_item : "denominates (currency_iso_code)"
  dated_conversion_rate ||--o{ opportunity : "converts (currency_iso_code, close_date)"
  dated_conversion_rate ||--o{ opportunity_history : "converts (currency_iso_code, close_date)"
  dated_conversion_rate ||--o{ opportunity_line_item : "converts (currency_iso_code, close_date)"
  opportunity ||--o{ opportunity_contact_role : "has_contact_role (opportunity_id)"
  opportunity ||--o{ opportunity_history : "tracks_history (opportunity_id)"
  opportunity ||--o{ opportunity_line_item : "has_line_item (opportunity_id)"
  pricebook2 ||--o{ opportunity : "prices (pricebook2_id)"
  product2 ||--o{ opportunity_line_item : "catalogs (product2_id)"
  user ||--o{ opportunity : "owns (owner_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `account` | Accounts (`Account`) | `Salesforce` | `opportunities` |
| `campaign` | Campaigns (`Campaign`) | `Salesforce` | `opportunities` |
| `contact` | Contacts (`Contact`) | `Salesforce` | `opportunities`, `opportunity_contact_roles` |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `opportunities`, `opportunities_history`, `opportunity_line_items` |
| `dated_conversion_rate` | Dated Conversion Rates (`DatedConversionRate`) | `Salesforce` | `opportunities`, `opportunities_history`, `opportunity_line_items` |
| `opportunity` | Opportunities (`Opportunity`) | `Salesforce` | `opportunities`, `opportunities_history`, `opportunity_contact_roles`, `opportunity_line_items` |
| `opportunity_contact_role` | Opportunity Contact Roles (`OpportunityContactRole`) | `Salesforce` | `opportunity_contact_roles` |
| `opportunity_history` | Opportunity History (`OpportunityHistory`) | `Salesforce` | `opportunities_history` |
| `opportunity_line_item` | Opportunity Line Items (`OpportunityLineItem`) | `Salesforce` | `opportunity_line_items` |
| `pricebook2` | Price Books (`Pricebook2`) | `Salesforce` | `opportunities` |
| `product2` | Products (`Product2`) | `Salesforce` | `opportunity_line_items` |
| `user` | Users (`User`) | `Salesforce` | `opportunities` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`opportunities`**: Granularity is one row per Salesforce Opportunity record (`opportunity_id`), with soft-delete state tracked in-place via `is_deleted` (`opportunity.IsDeleted`). Primary key is `opportunity_id` (mapped from `opportunity.Id`).
*   **`opportunities_history`**: Granularity is one row per Salesforce Opportunity History stage/amount snapshot record (`opportunity_history_id`), with soft-delete state tracked in-place via `is_deleted` (`opportunity_history.IsDeleted`). Primary key is `opportunity_history_id` (mapped from `opportunity_history.Id`).
*   **`opportunity_contact_roles`**: Granularity is one row per Salesforce Opportunity Contact Role stakeholder association record (`opportunity_contact_role_id`), with soft-delete state tracked in-place via `is_deleted` (`opportunity_contact_role.IsDeleted`). Primary key is `opportunity_contact_role_id` (mapped from `opportunity_contact_role.Id`).
*   **`opportunity_line_items`**: Granularity is one row per Salesforce Opportunity Line Item product position record (`opportunity_line_item_id`), with soft-delete state tracked in-place via `is_deleted` (`opportunity_line_item.IsDeleted`). Primary key is `opportunity_line_item_id` (mapped from `opportunity_line_item.Id`).

### B. Joins & Relationship Logic

*   **`opportunities`**:
    *   Base table is the conformed Salesforce foundation table `opportunity` (`cortex.sfdc.foundations.sfdc`), left-joined 1:1 to `account` (`parent_account.Id = opportunity.AccountId`) to resolve `account_name` (`Name`) adjacent to `account_id`, left-joined 1:1 to `campaign` (`campaign.Id = opportunity.CampaignId`) to resolve `campaign_name` (`Name`) adjacent to `campaign_id`, left-joined 1:1 to `pricebook2` (`pricebook2.Id = opportunity.Pricebook2Id`) to resolve `pricebook_name` (`Name`) adjacent to `pricebook2_id`, left-joined 1:1 to `user` (`owner_user.Id = opportunity.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`) adjacent to `owner_id`, left-joined 1:1 to `contact` (`contact.Id = opportunity.ContactId`) to resolve `contact_name` (`Name`) adjacent to `contact_id`, left-joined 1:1 to `dated_conversion_rate` (`opportunity.CurrencyIsoCode = dated_conversion_rate.IsoCode AND opportunity.CloseDate >= dated_conversion_rate.StartDate AND opportunity.CloseDate < dated_conversion_rate.NextStartDate`), joined to `currency_type` (`source_currency.IsoCode = opportunity.CurrencyIsoCode` and corporate `currency.corporateCurrencySubquery(...)` as `corporate_currency` filtered on `IsCorporate IS TRUE AND IsActive IS TRUE` and deduplicated via `ORDER BY SystemModstamp DESC LIMIT 1`), and left-joined 1:1 to the `date_dimension` CTE (`includes/date.js`) on `DATE(opportunity.CreatedDate)`, `DATE(opportunity.LastStageChangeDate)`, and `opportunity.CloseDate` with zero row fan-out on `opportunity_id`. Other related entity identifiers (`record_type_id`, `synced_quote_id`, `last_amount_changed_history_id`, `last_close_date_changed_history_id`) are preserved as 1:1 foreign keys for downstream joins to `record_types` and `opportunities_history`.
*   **`opportunities_history`**:
    *   `opportunity_history` `LEFT JOIN` `opportunity` (`parent_opportunity`) on `opportunity_history.OpportunityId = parent_opportunity.Id`, `LEFT JOIN` `dated_conversion_rate` on `opportunity_history.CurrencyIsoCode = dated_conversion_rate.IsoCode AND opportunity_history.CloseDate >= dated_conversion_rate.StartDate AND opportunity_history.CloseDate < dated_conversion_rate.NextStartDate`, `LEFT JOIN` `currency_type` (`source_currency`) on `opportunity_history.CurrencyIsoCode = source_currency.IsoCode`, and `LEFT JOIN` `currency.corporateCurrencySubquery(...)` (`corporate_currency`) `ON TRUE`.
    *   *Rationale:* Resolves `parent_opportunity.Name` as `opportunity_name` adjacent to `opportunity_id` and converts the historical snapshot monetary amounts (`Amount`, `ExpectedRevenue`, `PrevAmount`) into corporate currency using the snapshot's target `CloseDate` with zero row fan-out on `opportunity_history_id`. Actor user reference (`created_by_id`) is preserved as a 1:1 foreign key.
*   **`opportunity_contact_roles`**:
    *   `opportunity_contact_role` `LEFT JOIN` `opportunity` (`parent_opportunity`) on `opportunity_contact_role.OpportunityId = parent_opportunity.Id`, and `LEFT JOIN` `contact` on `opportunity_contact_role.ContactId = contact.Id`.
    *   *Rationale:* Resolves `parent_opportunity.Name` as `opportunity_name` adjacent to `opportunity_id` and `contact.Name` as `contact_name` adjacent to `contact_id` at the 1:1 `opportunity_contact_role_id` grain with zero row fan-out. Creator and modifier user references (`created_by_id`, `last_modified_by_id`) are preserved as 1:1 foreign keys.
*   **`opportunity_line_items`**:
    *   `opportunity_line_item` `LEFT JOIN` `opportunity` (`parent_opportunity`) on `opportunity_line_item.OpportunityId = parent_opportunity.Id`, `LEFT JOIN` `product2` on `opportunity_line_item.Product2Id = product2.Id`, `LEFT JOIN` `dated_conversion_rate` on `opportunity_line_item.CurrencyIsoCode = dated_conversion_rate.IsoCode AND parent_opportunity.CloseDate >= dated_conversion_rate.StartDate AND parent_opportunity.CloseDate < dated_conversion_rate.NextStartDate`, `LEFT JOIN` `currency_type` (`source_currency`) on `opportunity_line_item.CurrencyIsoCode = source_currency.IsoCode`, and `LEFT JOIN` `currency.corporateCurrencySubquery(...)` (`corporate_currency`) `ON TRUE`.
    *   *Rationale:* Resolves `parent_opportunity.Name` as `opportunity_name` adjacent to `opportunity_id` and catalog `product2.Name` / `product2.Family` as `product_name` and `product_family` adjacent to `product2_id`, while converting `TotalPrice`, `UnitPrice`, and `ListPrice` into corporate currency using the parent opportunity's `CloseDate` (`parent_opportunity.CloseDate`, matching Salesforce Advanced Currency Management so the sum of `total_price_corporate_currency` across line items reconciles with `amount_corporate_currency` on `opportunities`) with zero row fan-out on `opportunity_line_item_id`. Price book entry (`pricebook_entry_id`) and user references (`created_by_id`, `last_modified_by_id`) are preserved as 1:1 foreign keys.
*   **Gotchas & Filters (`opportunities`, `opportunities_history`, `opportunity_contact_roles`, & `opportunity_line_items`):**
    *   *Soft-Delete State Propagation (`is_deleted`):* All four assets project `<alias>.IsDeleted AS is_deleted` without a `WHERE <alias>.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `opportunity_id`, `opportunity_history_id`, `opportunity_contact_role_id`, and `opportunity_line_item_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`opportunities`**: Delta updates track changes across all nine joined foundation aliases (`["opportunity", "parent_account", "campaign", "pricebook2", "owner_user", "contact", "dated_conversion_rate", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["opportunity", "parent_account", "campaign", "pricebook2", "owner_user", "contact", "dated_conversion_rate", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across those nine `SystemModstamp` columns as `source_last_updated_at` so parent account, campaign, price book, contact, user display name, and dated/static exchange rate updates propagate automatically during incremental merges.
    *   **`opportunities_history`**: Delta updates track changes across all five joined foundation aliases (`["opportunity_history", "parent_opportunity", "dated_conversion_rate", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["opportunity_history", "parent_opportunity", "dated_conversion_rate", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across those five `SystemModstamp` columns as `source_last_updated_at`.
    *   **`opportunity_contact_roles`**: Delta updates track changes across all three joined foundation aliases (`["opportunity_contact_role", "parent_opportunity", "contact"]`) via `incremental.getFilter(ctx, ["opportunity_contact_role", "parent_opportunity", "contact"], "sfdc")`, projecting `GREATEST(...)` across those three `SystemModstamp` columns as `source_last_updated_at`.
    *   **`opportunity_line_items`**: Delta updates track changes across all six joined foundation aliases (`["opportunity_line_item", "parent_opportunity", "product2", "dated_conversion_rate", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["opportunity_line_item", "parent_opportunity", "product2", "dated_conversion_rate", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across those six `SystemModstamp` columns as `source_last_updated_at`.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`opportunities`**: Single source (`builder: sfdc_product`). All 40 non-watermark standard Salesforce `Opportunity` attributes are mapped from `PascalCase` API names to `snake_case` alongside 8 resolved lookup/corporate currency fields (`account_name`, `amount_corporate_currency`, `corporate_currency_code`, `campaign_name`, `pricebook_name`, `owner_name`, `owner_username`, `contact_name`), 12 calendar date dimension attributes (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_last_stage_change_date`, `month_of_last_stage_change_date`, `quarter_of_last_stage_change_date`, `week_of_last_stage_change_date`, `year_of_close_date`, `month_of_close_date`, `quarter_of_close_date`, `week_of_close_date`), and 2 audit timestamp columns (`62` total columns). Unlike SAP `CURR` fields, Salesforce exports `Opportunity.Amount` at true face value in transaction currency (`CurrencyIsoCode`), requiring `DatedConversionRate` / `CurrencyType` exchange rate division rather than decimal exponent scaling.
*   **`opportunities_history`**: Single source (`builder: sfdc_product`). All 14 non-watermark standard Salesforce `OpportunityHistory` attributes are mapped from `PascalCase` API names to `snake_case` alongside 1 resolved parent opportunity lookup field (`opportunity_name`), 4 corporate currency fields (`amount_corporate_currency`, `corporate_currency_code`, `expected_revenue_corporate_currency`, `prev_amount_corporate_currency`), and 2 audit timestamp columns (`21` total columns).
*   **`opportunity_contact_roles`**: Single source (`builder: sfdc_product`). All 11 non-watermark standard Salesforce `OpportunityContactRole` attributes are mapped from `PascalCase` API names to `snake_case` alongside 2 resolved lookup fields (`opportunity_name`, `contact_name`) and 2 audit timestamp columns (`15` total columns). Because `OpportunityContactRole` contains no monetary amount columns, `CurrencyIsoCode` is projected directly as `currency_iso_code` without currency conversion joins.
*   **`opportunity_line_items`**: Single source (`builder: sfdc_product`). All 21 non-watermark standard Salesforce `OpportunityLineItem` attributes are mapped from `PascalCase` API names to `snake_case` alongside 3 resolved lookup fields (`opportunity_name`, `product_name`, `product_family`), 4 corporate currency fields (`corporate_currency_code`, `total_price_corporate_currency`, `unit_price_corporate_currency`, `list_price_corporate_currency`), and 2 audit timestamp columns (`30` total columns).

### E. Field Conversions & Calculations

*   **Parent Account, Campaign, Price Book, Contact, Opportunity & Product Lookups (`account_name`, `campaign_name`, `pricebook_name`, `contact_name`, `opportunity_name`, `product_name`, `product_family`):** `parent_account.Name` (`account`), `campaign.Name` (`campaign`), `pricebook2.Name` (`pricebook2`), and `contact.Name` (`contact`) on `opportunities`, `parent_opportunity.Name` (`opportunity`) on `opportunities_history`, `opportunity_contact_roles`, and `opportunity_line_items`, `contact.Name` (`contact`) on `opportunity_contact_roles`, and `product2.Name` / `product2.Family` (`product2`) on `opportunity_line_items` are resolved inline via 1:1 left joins so downstream semantic and BI queries do not require separate joins for descriptive names.
*   **Corporate Currency Conversion (`amount_corporate_currency`, `expected_revenue_corporate_currency`, `prev_amount_corporate_currency`, `total_price_corporate_currency`, `unit_price_corporate_currency`, `list_price_corporate_currency`, `corporate_currency_code`):** Uses `currency.convertToCorporateCurrency(..., { datedAlias: "dated_conversion_rate" })` (`includes/sfdc_currency.js`) to compute `ROUND(SAFE_DIVIDE(<amount_col>, COALESCE(dated_conversion_rate.ConversionRate, source_currency.ConversionRate)), corporate_currency.DecimalPlaces)` alongside `corporate_currency.IsoCode AS corporate_currency_code` from `currency_type`. Joining `dated_conversion_rate` on the disjoint half-open interval `IsoCode = CurrencyIsoCode AND <effective_date> >= dated_conversion_rate.StartDate AND <effective_date> < dated_conversion_rate.NextStartDate` (`opportunity.CloseDate` on `opportunities`, `opportunity_history.CloseDate` on `opportunities_history`, and `parent_opportunity.CloseDate` on `opportunity_line_items`) applies date-effective exchange rates when Salesforce Advanced Currency Management is enabled while automatically falling back to `source_currency.ConversionRate` (`currency_type`) with zero row fan-out.
*   **Opportunity Owner Lookup (`owner_name`, `owner_username`):** `owner_user.Name` and `owner_user.Username` (`user`) are resolved inline via left join on `opportunity.OwnerId = owner_user.Id` so downstream semantic and BI queries do not require separate lookups on opaque 18-character Salesforce User identifiers.
*   **Calendar Date Dimensions (`CreatedDate`, `LastStageChangeDate`, `CloseDate` on `opportunities`):** Uses `date.getDateDimension()` (`includes/date.js`) via the `date_dimension` CTE left-joined on `DATE(opportunity.CreatedDate)`, `DATE(opportunity.LastStageChangeDate)`, and `opportunity.CloseDate` to project calendar year (`cal_year`), month (`cal_month`), quarter (`cal_quarter`), and week (`cal_week`) attributes (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_last_stage_change_date`, `month_of_last_stage_change_date`, `quarter_of_last_stage_change_date`, `week_of_last_stage_change_date`, `year_of_close_date`, `month_of_close_date`, `quarter_of_close_date`, `week_of_close_date`).
*   **Audit Timestamps:** `GREATEST(...)` across joined foundation `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `<alias>.IsDeleted` is projected as `is_deleted` across all four data assets and updated in-place via atomic `MERGE` on `opportunity_id`, `opportunity_history_id`, `opportunity_contact_role_id`, and `opportunity_line_item_id` without a `WHERE <alias>.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 16.10.2026 | Enhancement | Added `opportunities_history`, `opportunity_contact_roles`, and `opportunity_line_items` data assets and aligned `dataformTags` across `opportunities`. |
| 13.10.2026 | Release | Initial creation and validation of the Opportunities Salesforce data product |
