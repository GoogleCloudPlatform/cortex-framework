# Campaigns Data Product

This data product includes information about Salesforce marketing campaigns (`Campaign`) and campaign member associations (`CampaignMember`) from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of marketing programs, lead acquisition initiatives, campaign hierarchies, start and end dates, budgeted and actual costs, expected revenue, and attributed opportunity pipeline metrics in both transaction and corporate currencies, resolved campaign owner attributes, and lead and contact campaign membership, response tracking, communication opt-out preferences, and resolved parent campaign names for enterprise CRM marketing attribution and ROI analytics.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce marketing campaigns (`Campaign`) and lead/contact campaign memberships (`CampaignMember`), enabling downstream marketing attribution, funnel conversion, pipeline generation, and campaign return-on-investment (ROI) data products to evaluate campaign reach, member response velocity, and influenced sales revenue across global currencies.
*   **Key Metrics & Use Cases:**
    *   **Campaign ROI & Multi-Currency Cost vs. Revenue Analytics (`campaigns`):** Compare allocated budget (`budgeted_cost`, `budgeted_cost_corporate_currency`) and actual spend (`actual_cost`, `actual_cost_corporate_currency`) against projected revenue (`expected_revenue`, `expected_revenue_corporate_currency`), total attributed pipeline (`amount_all_opportunities`, `amount_all_opportunities_corporate_currency`), and closed-won revenue (`amount_won_opportunities`, `amount_won_opportunities_corporate_currency`).
    *   **Lead Acquisition & Funnel Conversion Performance (`campaigns`):** Track targeted outreach volume (`number_sent`), expected response rates (`expected_response`), member responses (`number_of_responses`), associated leads (`number_of_leads`), converted leads (`number_of_converted_leads`), associated contacts (`number_of_contacts`), and generated/won opportunities (`number_of_opportunities`, `number_of_won_opportunities`) across campaign types (`type`), statuses (`status`), hierarchies (`parent_id`), and owners (`owner_id`, `owner_name`, `owner_username`).
    *   **Member Engagement, Response Velocity & Opt-Out Compliance (`campaign_members`):** Analyze lead (`lead_id`) and contact (`contact_id`) campaign participation status (`status`), response conversion (`has_responded`, `first_responded_date`), member entity classification (`type`, `lead_or_contact_id`, `lead_or_contact_owner_id`), firmographic segmentation (`company_or_account`, `title`, `lead_source`, `country`, `state`, `city`), and communication consent flags (`do_not_call`, `has_opted_out_of_email`, `has_opted_out_of_fax`) by resolved campaign (`campaign_id`, `campaign_name`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `campaigns` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Campaigns (`Campaign`) master data, including marketing programs, lead acquisition initiatives, campaign hierarchies, start and end dates, expected revenue, budgeted and actual costs, and attributed opportunity pipeline values in both transaction and corporate currencies, response and conversion counts, resolved campaign owner details, and audit metadata. The data is captured at the granularity of Campaign Identifier (`campaign_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `campaign_members` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Campaign Members (`CampaignMember`) transactional data, including associations between marketing campaigns and leads or contacts, resolved parent campaign names, member participation status and response dates, denormalized member identity, contact details, and communication opt-out preferences, and audit metadata. The data is captured at the granularity of Campaign Member Identifier (`campaign_member_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  campaigns {
    string campaign_id PK "from campaign.id"
    string owner_id "from campaign.owner_id"
    string currency_iso_code "from campaign.currency_iso_code"
  }
  campaign_members {
    string campaign_member_id PK "from campaign_member.id"
    string campaign_id "from campaign_member.campaign_id"
  }
  campaign {
    string id PK
    string owner_id FK
    string currency_iso_code FK
  }
  campaign_member {
    string id PK
    string campaign_id FK
  }
  user {
    string id PK
  }
  currency_type {
    string iso_code PK
  }
  campaign ||--|| campaigns : "grain: campaign_id"
  campaign_member ||--|| campaign_members : "grain: campaign_member_id"
  campaign ||--o{ campaign_member : "includes (campaign_id)"
  user ||--o{ campaign : "owns (owner_id)"
  currency_type ||--o{ campaign : "denominates (currency_iso_code)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `campaign` | Campaigns (`Campaign`) | `Salesforce` | `campaigns`, `campaign_members` |
| `campaign_member` | Campaign Members (`CampaignMember`) | `Salesforce` | `campaign_members` |
| `user` | Users (`User`) | `Salesforce` | `campaigns` |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `campaigns` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`campaigns`**: Granularity is one row per Salesforce Campaign record (`campaign_id`), with soft-delete state tracked in-place via `is_deleted` (`campaign.IsDeleted`). Primary key is `campaign_id` (mapped from `campaign.Id`).
*   **`campaign_members`**: Granularity is one row per Salesforce Campaign Member association record (`campaign_member_id`), with soft-delete state tracked in-place via `is_deleted` (`campaign_member.IsDeleted`). Primary key is `campaign_member_id` (mapped from `campaign_member.Id`).

### B. Joins & Relationship Logic

*   **`campaigns`**:
    *   `campaign` `LEFT JOIN` `user` (`owner_user`) on `campaign.OwnerId = owner_user.Id`.
    *   `campaign` `LEFT JOIN` `currency_type` (`source_currency`) on `campaign.CurrencyIsoCode = source_currency.IsoCode`.
    *   `campaign` `LEFT JOIN` `(${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))})` (`corporate_currency`) on `TRUE`.
    *   *Rationale:* Resolves human-readable campaign owner display attributes (`owner_name`, `owner_username`) and converts all five campaign monetary fields (`expected_revenue`, `budgeted_cost`, `actual_cost`, `amount_all_opportunities`, `amount_won_opportunities`) into corporate currency (`*_corporate_currency` alongside `corporate_currency_code`) without row fan-out (`user.Id` is the primary key of `user`, `IsoCode` is unique in `currency_type`, and `corporateCurrencySubquery` filters `IsCorporate IS TRUE AND IsActive IS TRUE` with `ORDER BY SystemModstamp DESC LIMIT 1`). Self-referential campaign hierarchy (`parent_id`) and record type references (`record_type_id`, `campaign_member_record_type_id`) are preserved as 1:1 foreign keys.
*   **`campaign_members`**:
    *   `campaign_member` `LEFT JOIN` `campaign` (`parent_campaign`) on `campaign_member.CampaignId = parent_campaign.Id`.
    *   *Rationale:* Resolves the parent campaign display name (`campaign_name`) at the 1:1 `campaign_member_id` grain. Because Salesforce's `CampaignMember` SObject natively denormalizes lead and contact identity, address, communication, and ownership fields (`name`, `first_name`, `last_name`, `salutation`, `title`, `company_or_account`, `email`, `phone`, `mobile_phone`, `street`, `city`, `state`, `postal_code`, `country`, `do_not_call`, `has_opted_out_of_email`, `has_opted_out_of_fax`, `lead_source`, `type`, `lead_or_contact_id`, `lead_or_contact_owner_id`), no redundant joins to `lead` or `contact` are required (`lead_id` and `contact_id` are preserved as 1:1 foreign keys). Because `CampaignMember` contains `CurrencyIsoCode` (`currency_iso_code`) with zero monetary amount columns, currency conversion joins are omitted.
*   **Gotchas & Filters (`campaigns` & `campaign_members`):**
    *   *Soft-Delete State Propagation (`is_deleted`):* Both `campaigns` and `campaign_members` project `<alias>.IsDeleted AS is_deleted` without a `WHERE <alias>.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `campaign_id` / `campaign_member_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`campaigns`**: Delta updates track changes across the base campaign, owner user, and currency tables (`["campaign", "owner_user", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["campaign", "owner_user", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across all four `SystemModstamp` columns as `source_last_updated_at`.
    *   **`campaign_members`**: Delta updates track changes across the campaign member and parent campaign tables (`["campaign_member", "parent_campaign"]`) via `incremental.getFilter(ctx, ["campaign_member", "parent_campaign"], "sfdc")`, projecting `GREATEST(...)` across both `SystemModstamp` columns as `source_last_updated_at` so parent campaign name updates propagate automatically.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`campaigns`**: Single source (`builder: sfdc_product`). All 34 non-watermark standard Salesforce `Campaign` attributes are mapped from `PascalCase` API names to `snake_case` in exact foundation DDIC column order alongside 6 corporate currency conversion columns (`corporate_currency_code`, `expected_revenue_corporate_currency`, `budgeted_cost_corporate_currency`, `actual_cost_corporate_currency`, `amount_all_opportunities_corporate_currency`, `amount_won_opportunities_corporate_currency`), 2 resolved owner lookup fields (`owner_name`, `owner_username`), and 2 audit timestamp columns (`44` total columns).
*   **`campaign_members`**: Single source (`builder: sfdc_product`). All 36 non-watermark standard Salesforce `CampaignMember` attributes are mapped from `PascalCase` API names to `snake_case` in exact foundation DDIC column order alongside 1 resolved parent campaign lookup field (`campaign_name`) and 2 audit timestamp columns (`39` total columns).

### E. Field Conversions & Calculations

*   **Static Corporate Currency Conversion (`campaigns` via `includes/sfdc_currency.js`):** `ExpectedRevenue`, `BudgetedCost`, `ActualCost`, `AmountAllOpportunities`, and `AmountWonOpportunities` are converted from `campaign.CurrencyIsoCode` (`currency_iso_code`) to the active corporate currency (`corporate_currency_code`) via `ROUND(SAFE_DIVIDE(<amount>, source_currency.ConversionRate), corporate_currency.DecimalPlaces)` using `currency.convertToCorporateCurrency(...)`.
*   **Resolved Lookups (`owner_name`, `owner_username`, `campaign_name`):** `owner_user.Name` and `owner_user.Username` (`user`) on `campaigns` and `parent_campaign.Name` (`campaign`) on `campaign_members` are resolved inline via 1:1 left joins so downstream semantic and BI queries do not require separate lookups on 18-character Salesforce record identifiers.
*   **Audit Timestamps:** `GREATEST(...)` across joined `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `campaign.IsDeleted` and `campaign_member.IsDeleted` are projected as `is_deleted` and updated in-place via atomic `MERGE` on `campaign_id` / `campaign_member_id` without a `WHERE <alias>.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 14.10.2026 | Release | Initial creation and validation of the Campaigns Salesforce data product. |
