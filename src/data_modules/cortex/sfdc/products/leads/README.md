# Leads Data Product

This data product includes information about Salesforce leads from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of prospective customers and unverified sales leads, company and firmographic metrics in both transaction and corporate currencies, primary addresses with geocodes, lead qualification status and conversion linkages, and resolved lead owner attributes for enterprise analytics and CRM funnel reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce lead transactional and funnel data (`Lead`), enabling downstream lead-to-cash funnel analytics, marketing attribution, sales development velocity tracking, and conversion reporting across accounts, contacts, and opportunities.
*   **Key Metrics & Use Cases:**
    *   **Lead Qualification & Conversion Funnel Analysis:** Track top-of-funnel volume, qualification progression (`status`, `rating`, `is_unread_by_owner`), conversion rates (`is_converted`, `converted_date`), calendar creation/conversion cohorts (`year_of_created_date`, `quarter_of_created_date`, `month_of_created_date`, `week_of_created_date`, `year_of_converted_date`, `quarter_of_converted_date`, `month_of_converted_date`, `week_of_converted_date`), and downstream converted entity attribution (`converted_account_id`, `converted_account_name`, `converted_contact_id`, `converted_contact_name`, `converted_opportunity_id`, `converted_opportunity_name`) by acquisition channel (`lead_source`).
    *   **Multi-Currency Firmographic & Territory Segmentation:** Segment prospective companies (`company`) by industry (`industry`), estimated annual revenue in both transaction (`annual_revenue`) and corporate (`annual_revenue_corporate_currency`) currencies, employee headcount (`number_of_employees`), geography (`country`, `state`, `city`), and resolved lead owner (`owner_id`, `owner_name`, `owner_username`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `leads` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Leads (`Lead`) transactional data, including prospective customers and unverified sales leads, company and firmographic attributes in both transaction and corporate currencies, physical address and geocode coordinates, qualification status and resolved conversion linkages (`ConvertedAccountId`, `ConvertedContactId`, `ConvertedOpportunityId`), resolved lead owner details, calendar date dimensions (`CreatedDate`, `ConvertedDate`), and audit metadata. The data is captured at the granularity of Lead Identifier (`lead_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  leads {
    string lead_id PK "from lead.id"
    string owner_id "from lead.owner_id"
    string converted_account_id "from lead.converted_account_id"
    string converted_contact_id "from lead.converted_contact_id"
    string converted_opportunity_id "from lead.converted_opportunity_id"
    string currency_iso_code "from lead.currency_iso_code"
  }
  lead {
    string id PK
    string owner_id FK
    string converted_account_id FK
    string converted_contact_id FK
    string converted_opportunity_id FK
    string currency_iso_code FK
  }
  user {
    string id PK
  }
  account {
    string id PK
  }
  contact {
    string id PK
  }
  opportunity {
    string id PK
  }
  currency_type {
    string iso_code PK
  }
  lead ||--|| leads : "grain: lead_id"
  user ||--o{ lead : "owns (owner_id)"
  account ||--o{ lead : "converted to (converted_account_id)"
  contact ||--o{ lead : "converted to (converted_contact_id)"
  opportunity ||--o{ lead : "converted to (converted_opportunity_id)"
  currency_type ||--o{ lead : "denominates (currency_iso_code)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `lead` | Leads (`Lead`) | `Salesforce` | `leads` |
| `user` | Users (`User`) | `Salesforce` | `leads` |
| `account` | Accounts (`Account`) | `Salesforce` | `leads` |
| `contact` | Contacts (`Contact`) | `Salesforce` | `leads` |
| `opportunity` | Opportunities (`Opportunity`) | `Salesforce` | `leads` |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `leads` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`leads`**: Granularity is one row per Salesforce Lead record (`lead_id`), with soft-delete state tracked in-place via `is_deleted` (`lead.IsDeleted`). Primary key is `lead_id` (mapped from `lead.Id`).

### B. Joins & Relationship Logic

*   **`leads`**:
    *   Base table is the conformed Salesforce foundation table `lead` (`cortex.sfdc.foundations.sfdc`), left-joined 1:1 to `user` (`owner_user.Id = lead.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`) adjacent to `owner_id`, left-joined 1:1 to `account` (`converted_account.Id = lead.ConvertedAccountId`), `contact` (`converted_contact.Id = lead.ConvertedContactId`), and `opportunity` (`converted_opportunity.Id = lead.ConvertedOpportunityId`) to resolve `converted_account_name`, `converted_contact_name`, and `converted_opportunity_name` adjacent to their foreign key identifiers, joined to `currency_type` (`source_currency.IsoCode = lead.CurrencyIsoCode` and corporate `currency.corporateCurrencySubquery(...)` as `corporate_currency` filtered on `IsCorporate IS TRUE AND IsActive IS TRUE` and deduplicated via `ORDER BY SystemModstamp DESC LIMIT 1`), and left-joined to the `date_dimension` CTE (`includes/date.js`) on `DATE(lead.CreatedDate)` and `lead.ConvertedDate` with zero row fan-out on `lead_id`. Because `Lead.OwnerId` in Salesforce is a polymorphic reference (`User` `005...` or Queue `Group` `00G...`), leads owned by a queue preserve their `owner_id` while `owner_name` and `owner_username` evaluate to `NULL`.
    *   *Soft-Delete State Propagation (`is_deleted`):* `leads` projects `lead.IsDeleted AS is_deleted` without a `WHERE lead.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `lead_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`leads`**: Delta updates track changes across all seven joined foundation aliases (`["lead", "owner_user", "converted_account", "converted_contact", "converted_opportunity", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, [...], "sfdc")`, projecting `GREATEST(...)` across those seven `SystemModstamp` columns as `source_last_updated_at` so user display name updates, converted entity renames, and exchange rate updates propagate automatically during incremental merges.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`leads`**: Single source (`builder: sfdc_product`). All 51 non-watermark standard Salesforce `Lead` attributes are mapped from `PascalCase` API names to `snake_case` alongside 7 resolved lookup/corporate currency fields (`annual_revenue_corporate_currency`, `corporate_currency_code`, `owner_name`, `owner_username`, `converted_account_name`, `converted_contact_name`, `converted_opportunity_name`), 8 calendar dimension attributes (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_converted_date`, `month_of_converted_date`, `quarter_of_converted_date`, `week_of_converted_date`), and 2 audit timestamp columns (`68` total columns). Unlike SAP `CURR` fields, Salesforce exports `Lead.AnnualRevenue` at true face value in transaction currency (`CurrencyIsoCode`), requiring static `CurrencyType` division rather than decimal exponent scaling.

### E. Field Conversions & Calculations

*   **Corporate Currency Conversion (`annual_revenue_corporate_currency`, `corporate_currency_code`):** Because Salesforce applies `DatedConversionRate` exclusively to dated `Opportunity` family objects while snapshot prospect metrics such as `Lead.AnnualRevenue` convert using static org rates in `CurrencyType`, `currency.convertToCorporateCurrency("lead.AnnualRevenue")` computes `ROUND(SAFE_DIVIDE(lead.AnnualRevenue, source_currency.ConversionRate), corporate_currency.DecimalPlaces)` alongside `corporate_currency.IsoCode AS corporate_currency_code`.
*   **Lead Owner & Converted Entity Lookups (`owner_name`, `owner_username`, `converted_account_name`, `converted_contact_name`, `converted_opportunity_name`):** `owner_user.Name` / `owner_user.Username` (`user`), `converted_account.Name` (`account`), `converted_contact.Name` (`contact`), and `converted_opportunity.Name` (`opportunity`) are resolved inline via left joins on `lead.OwnerId`, `lead.ConvertedAccountId`, `lead.ConvertedContactId`, and `lead.ConvertedOpportunityId` so downstream semantic and BI queries do not require separate lookups on opaque 18-character Salesforce record identifiers.
*   **Calendar Date Dimension Attributes (`year_of_...`, `month_of_...`, `quarter_of_...`, `week_of_...`):** Using `date.getDateDimension()` (`includes/date.js`), `DATE(lead.CreatedDate)` and `lead.ConvertedDate` are joined to `date_dimension` to project integer `cal_year`, `cal_month`, `cal_quarter`, and `cal_week` attributes for lead creation and conversion cohort filtering.
*   **Audit Timestamps:** `GREATEST(...)` across `lead`, `owner_user`, `converted_account`, `converted_contact`, `converted_opportunity`, `source_currency`, and `corporate_currency` `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `lead.IsDeleted` is projected as `is_deleted` and updated in-place via atomic `MERGE` on `lead_id` without a `WHERE lead.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 13.10.2026 | Release | Initial creation and validation of the Leads Salesforce data product |
