# Contacts Data Product

This data product includes information about Salesforce contacts from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of individual customer, partner, and prospect contacts, parent account relationships and resolved account names, mailing and alternate addresses with geocodes, multi-channel communication details, organizational roles, and resolved contact owner attributes for enterprise analytics and CRM reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce contact master data (`Contact`), enabling downstream sales pipeline, opportunity contact role attribution, service case management, marketing campaign engagement, and customer 360 data products to analyze individual decision-makers and stakeholders across accounts.
*   **Key Metrics & Use Cases:**
    *   **Stakeholder & Buyer Role Coverage:** Analyze contact coverage per parent account (`account_id`, `account_name`) by seniority (`title_type`), department group (`department_group`), buyer role (`buyer_attributes`), and acquisition source (`lead_source`, `contact_source`).
    *   **Communication Reachability & Ownership Hygiene:** Track contact reachability across email (`email`, `is_email_bounced`, `email_bounced_reason`), phone channels (`phone`, `mobile_phone`, `home_phone`), mailing/other geographies (`mailing_country`, `mailing_state`, `other_country`, `other_state`), and resolved contact ownership (`owner_id`, `owner_name`, `owner_username`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `contacts` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Contacts (`Contact`) master data, including individual customer, partner, and prospect people, parent account linkage and resolved account name, mailing and alternate physical addresses with geocodes, multi-channel communication details and email bounce status, organizational role and seniority attributes, resolved contact owner details, and audit metadata. The data is captured at the granularity of Contact Identifier (`contact_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  contacts {
    string contact_id PK "from contact.id"
    string account_id "from contact.account_id"
    string owner_id "from contact.owner_id"
  }
  contact {
    string id PK
    string account_id FK
    string owner_id FK
  }
  account {
    string id PK
  }
  user {
    string id PK
  }
  contact ||--|| contacts : "grain: contact_id"
  account ||--o{ contact : "employs (account_id)"
  user ||--o{ contact : "owns (owner_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `contact` | Contacts (`Contact`) | `Salesforce` | `contacts` |
| `account` | Accounts (`Account`) | `Salesforce` | `contacts` |
| `user` | Users (`User`) | `Salesforce` | `contacts` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`contacts`**: Granularity is one row per Salesforce Contact record (`contact_id`), with soft-delete state tracked in-place via `is_deleted` (`contact.IsDeleted`). Primary key is `contact_id` (mapped from `contact.Id`).

### B. Joins & Relationship Logic

*   **`contacts`**:
    *   Base table is the conformed Salesforce foundation table `contact` (`cortex.sfdc.foundations.sfdc`), left-joined 1:1 to `account` (`parent_account.Id = contact.AccountId`) to resolve `account_name` (`Name`) adjacent to `account_id`, and left-joined 1:1 to `user` (`owner_user.Id = contact.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`) adjacent to `owner_id`, with zero row fan-out on `contact_id`. Self-referential manager linkage (`ReportsToId`) is preserved as `reports_to_id` without a self-join.
    *   *Soft-Delete State Propagation (`is_deleted`):* `contacts` projects `contact.IsDeleted AS is_deleted` without a `WHERE contact.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `contact_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`contacts`**: Delta updates track changes across all three joined foundation aliases (`["contact", "parent_account", "owner_user"]`) via `incremental.getFilter(ctx, ["contact", "parent_account", "owner_user"], "sfdc")`, projecting `GREATEST(...)` across those three `SystemModstamp` columns as `source_last_updated_at` so parent account name changes and owner display name updates propagate automatically during incremental merges.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`contacts`**: Single source (`builder: sfdc_product`). All 63 non-watermark standard Salesforce `Contact` attributes are mapped from `PascalCase` API names to `snake_case` alongside 3 resolved lookup fields (`account_name`, `owner_name`, `owner_username`) and 2 audit timestamp columns (`68` total columns). Unlike `Account`, `Contact` contains no monetary amount fields (`CurrencyIsoCode` is projected directly as `currency_iso_code` without static or dated currency conversion joins).

### E. Field Conversions & Calculations

*   **Parent Account & Owner Lookups (`account_name`, `owner_name`, `owner_username`):** `parent_account.Name` (`account`) and `owner_user.Name` / `owner_user.Username` (`user`) are resolved inline via left joins on `contact.AccountId` and `contact.OwnerId` so downstream semantic and BI queries do not require separate lookups on opaque 18-character Salesforce record identifiers.
*   **Audit Timestamps:** `GREATEST(...)` across `contact`, `parent_account`, and `owner_user` `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `contact.IsDeleted` is projected as `is_deleted` and updated in-place via atomic `MERGE` on `contact_id` without a `WHERE contact.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 12.10.2026 | Release | Initial creation and validation of the Contacts Salesforce data product |
