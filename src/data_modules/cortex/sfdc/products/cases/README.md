# Cases Data Product

This data product includes information about Salesforce cases (`Case`), case comments (`CaseComment`), case field audit history (`CaseHistory`), and case-related email messages (`EmailMessage`) from the Service Cloud module in the Service domain in Salesforce. It provides a standardized catalog of customer support tickets, service requests, issue classifications, priority and escalation states, closure lifecycle timestamps, web-to-case supplied contact attributes, parent account and contact relationships with resolved display names, resolved case owner attributes, calendar date dimensions, internal and external support comments, field modification audit trails, and inbound and outbound email communications with resolved parent case numbers for enterprise service analytics and CRM reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce service case and support ticket records (`Case`), case comments (`CaseComment`), case field audit history events (`CaseHistory`), and case-related email communications (`EmailMessage`), enabling downstream case management, SLA resolution tracking, customer health scoring, agent response velocity, audit compliance, and customer 360 data products to analyze customer issues across accounts, contacts, and communication channels.
*   **Key Metrics & Use Cases:**
    *   **Case Volume, Backlog & SLA Resolution Velocity (`cases`):** Track inbound support ticket volume, open backlog (`is_closed = FALSE`), escalated ticket counts (`is_escalated = TRUE`), time-to-closure (`TIMESTAMP_DIFF(closed_date, created_date, HOUR)`), and calendar date hierarchies (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_closed_date`, `month_of_closed_date`, `quarter_of_closed_date`, `week_of_closed_date`) segmented by `priority`, `status`, `origin`, `type`, and `reason`.
    *   **Account, Contact & Agent Workload Attribution (`cases`):** Analyze support ticket concentration by customer account (`account_id`, `account_name`) and contact (`contact_id`, `contact_name`), and evaluate agent vs. queue assignment (`owner_id`, `owner_name`, `owner_username`).
    *   **Agent Collaboration & Customer Portal Commentary (`case_comments`):** Measure comment frequency, first-comment latency, and external portal visibility (`is_published`) across plain-text (`comment_body`) and rich-text (`comment_body_richtext`) case notes linked to parent tickets (`parent_id`, `case_number`).
    *   **Case Lifecycle Transitions & Audit Trail (`cases_history`):** Reconstruct status dwell times, priority escalations, ownership handoffs, and field-level modifications (`field`, `data_type`, `old_value`, `new_value`, `created_date`, `created_by_id`) at the individual change event grain (`case_history_id`, `case_id`, `case_number`).
    *   **Email-to-Case Communication & Response Analytics (`email_messages`):** Evaluate inbound customer inquiries vs. outbound agent replies (`incoming`), first-response time (`message_date`), email thread depth (`thread_identifier`, `reply_to_email_message_id`), delivery and open tracking (`status`, `is_tracked`, `is_opened`, `first_opened_date`, `last_opened_date`, `is_bounced`), and Email-to-Case routing attribution (`source`, `automation_type`, `email_routing_address_id`, `email_template_id`) by parent case (`parent_id`, `case_number`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `case_comments` | This table is based on the Salesforce Service Cloud module in the Service domain and provides Case Comments (`CaseComment`) transactional data, including internal agent notes and external customer portal comments associated with support cases, resolved parent case numbers, publication visibility indicators, plain-text and rich-text comment bodies, author and modification user references, and audit metadata. The data is captured at the granularity of Case Comment Identifier (`case_comment_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `cases` | This table is based on the Salesforce Service Cloud module in the Service domain and provides Cases (`Case`) transactional data, including customer support tickets, service requests, issue classifications, escalation and closure lifecycle timestamps, web-to-case supplied contact attributes, parent account and contact linkage with resolved display names, resolved case owner details, calendar date dimensions, and audit metadata. The data is captured at the granularity of Case Identifier (`case_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `cases_history` | This table is based on the Salesforce Service Cloud module in the Service domain and provides Cases History (`CaseHistory`) transactional audit data, including field-level change events, status transitions, priority escalations, ownership reassignments, resolved parent case numbers, prior and updated field values, and audit metadata. The data is captured at the granularity of Case History Identifier (`case_history_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `email_messages` | This table is based on the Salesforce Service Cloud module in the Service domain and provides Email Messages (`EmailMessage`) transactional data, including inbound customer emails and outbound agent responses associated with support cases, resolved parent case numbers, sender and recipient addresses, subject lines and plain-text or HTML message bodies, email thread and message correlation identifiers, delivery and open tracking timestamps, Email-to-Case routing references, and audit metadata. The data is captured at the granularity of Email Message Identifier (`email_message_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  case_comments {
    string case_comment_id PK "from case_comment.id"
    string parent_id "from case_comment.parent_id"
  }
  cases {
    string case_id PK "from case.id"
    string contact_id "from case.contact_id"
    string account_id "from case.account_id"
    string owner_id "from case.owner_id"
  }
  cases_history {
    string case_history_id PK "from case_history.id"
    string case_id "from case_history.case_id"
  }
  email_messages {
    string email_message_id PK "from email_message.id"
    string parent_id "from email_message.parent_id"
  }
  case_comment {
    string id PK
    string parent_id FK
  }
  case {
    string id PK
    string contact_id FK
    string account_id FK
    string owner_id FK
  }
  case_history {
    string id PK
    string case_id FK
  }
  email_message {
    string id PK
    string parent_id FK
  }
  contact {
    string id PK
  }
  account {
    string id PK
  }
  user {
    string id PK
  }
  case_comment ||--|| case_comments : "grain: case_comment_id"
  case ||--|| cases : "grain: case_id"
  case_history ||--|| cases_history : "grain: case_history_id"
  email_message ||--|| email_messages : "grain: email_message_id"
  case ||--o{ case_comment : "has_comment (parent_id)"
  case ||--o{ case_history : "tracks_history (case_id)"
  case ||--o{ email_message : "has_email (parent_id)"
  contact ||--o{ case : "submits (contact_id)"
  account ||--o{ case : "belongs_to (account_id)"
  user ||--o{ case : "owns (owner_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `account` | Accounts (`Account`) | `Salesforce` | `cases` |
| `case` | Cases (`Case`) | `Salesforce` | `case_comments`, `cases`, `cases_history`, `email_messages` |
| `case_comment` | Case Comments (`CaseComment`) | `Salesforce` | `case_comments` |
| `case_history` | Case History (`CaseHistory`) | `Salesforce` | `cases_history` |
| `contact` | Contacts (`Contact`) | `Salesforce` | `cases` |
| `email_message` | Email Messages (`EmailMessage`) | `Salesforce` | `email_messages` |
| `user` | Users (`User`) | `Salesforce` | `cases` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`case_comments`**: Granularity is one row per Salesforce Case Comment record (`case_comment_id`), with soft-delete state tracked in-place via `is_deleted` (`case_comment.IsDeleted`). Primary key is `case_comment_id` (mapped from `case_comment.Id`).
*   **`cases`**: Granularity is one row per Salesforce Case record (`case_id`), with soft-delete state tracked in-place via `is_deleted` (`case_record.IsDeleted`). Primary key is `case_id` (mapped from `case_record.Id`).
*   **`cases_history`**: Granularity is one row per Salesforce Case History field audit event record (`case_history_id`), with soft-delete state tracked in-place via `is_deleted` (`COALESCE(case_history.IsDeleted, FALSE) OR COALESCE(parent_case.IsDeleted, FALSE)`). Primary key is `case_history_id` (mapped from `case_history.Id`).
*   **`email_messages`**: Granularity is one row per Salesforce Email Message record associated with a support case (`email_message.ParentId IS NOT NULL`), with soft-delete state tracked in-place via `is_deleted` (`email_message.IsDeleted`). Primary key is `email_message_id` (mapped from `email_message.Id`).

### B. Joins & Relationship Logic

*   **`case_comments`**:
    *   `case_comment` `LEFT JOIN` `case` (`parent_case`) on `case_comment.ParentId = parent_case.Id`.
    *   *Rationale:* Resolves the human-readable sequential case number (`case_number`) adjacent to `parent_id` at the 1:1 `case_comment_id` grain (`case.Id` is the primary key of `case`, guaranteeing zero row fan-out). Author and modifier user references (`created_by_id`, `last_modified_by_id`) are preserved as 1:1 foreign keys.
*   **`cases`**:
    *   Base table is the conformed Salesforce foundation table `case` (`cortex.sfdc.foundations.sfdc`, aliased in SQL as `case_record` because `CASE` is a reserved keyword in BigQuery Standard SQL / ZetaSQL), left-joined 1:1 to `contact` (`parent_contact.Id = case_record.ContactId`) to resolve `contact_name` (`Name`) adjacent to `contact_id`, left-joined 1:1 to `account` (`parent_account.Id = case_record.AccountId`) to resolve `account_name` (`Name`) adjacent to `account_id`, and left-joined 1:1 to `user` (`owner_user.Id = case_record.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`) adjacent to `owner_id`, with zero row fan-out on `case_id`. Self-referential parent case linkage (`ParentId`) is preserved as `parent_id` without a self-join.
    *   *Polymorphic Case Ownership (`User` vs. Queue `Group`):* In Salesforce Service Cloud, `Case.OwnerId` is polymorphic and may reference either a `User` (`005...` prefix) or a support Queue (`Group` with `00G...` prefix). When a case is assigned to a `User`, `owner_name` and `owner_username` resolve from `user`; when a case is waiting in a Queue (`00G...`), `owner_id` retains the queue identifier while `owner_name` and `owner_username` evaluate to `NULL`.
*   **`cases_history`**:
    *   `case_history` `LEFT JOIN` `case` (`parent_case`) on `case_history.CaseId = parent_case.Id`.
    *   *Rationale:* Resolves the human-readable sequential case number (`case_number`) adjacent to `case_id` at the 1:1 `case_history_id` grain with zero row fan-out. Actor user reference (`created_by_id`) is preserved as a 1:1 foreign key.
*   **`email_messages`**:
    *   `email_message` `LEFT JOIN` `case` (`parent_case`) on `email_message.ParentId = parent_case.Id`.
    *   *Rationale:* Resolves the human-readable sequential case number (`case_number`) adjacent to `parent_id` at the 1:1 `email_message_id` grain with zero row fan-out. Because Salesforce orgs with Enhanced Email enabled also store non-Case emails in the `EmailMessage` table (where `ParentId IS NULL`, linked via `RelatedToId` to other CRM records), the `email_messages` data asset as part of the `cases` data product filters `email_message.ParentId IS NOT NULL` in `email_messages.js` to scope the table strictly to Case-linked email communications while preserving `related_to_id`, `activity_id`, `from_id`, `reply_to_email_message_id`, `email_template_id`, and `email_routing_address_id` as 1:1 foreign keys.
*   **Gotchas & Filters (`case_comments`, `cases`, `cases_history`, & `email_messages`):**
    *   *Soft-Delete State Propagation (`is_deleted`):* All four assets expose `is_deleted` without a `WHERE <alias>.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer watermark), Dataform's atomic `MERGE` updates `is_deleted` in-place on `case_comment_id`, `case_id`, `case_history_id`, and `email_message_id` (`cases_history` computes `COALESCE(case_history.IsDeleted, FALSE) OR COALESCE(parent_case.IsDeleted, FALSE) AS is_deleted` because `CaseHistory` only exposes an immutable `CreatedDate` watermark in foundation `case_history`, allowing cascading parent `Case` deletions and undeletions tracked via `parent_case.SystemModstamp` to update `is_deleted` incrementally, whereas standalone `CaseHistory` soft-delete changes after the initial 10-minute `CreatedDate` lookback window require a full refresh). Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`case_comments`**: Delta updates track changes across the case comment and parent case tables (`["case_comment", "parent_case"]`) via `incremental.getFilter(ctx, ["case_comment", "parent_case"], "sfdc")`, projecting `GREATEST(...)` across both `SystemModstamp` columns as `source_last_updated_at`.
    *   **`cases`**: Delta updates track changes across all four joined foundation aliases (`["case_record", "parent_contact", "parent_account", "owner_user"]`) via `incremental.getFilter(ctx, ["case_record", "parent_contact", "parent_account", "owner_user"], "sfdc")`, projecting `GREATEST(...)` across those four `SystemModstamp` columns as `source_last_updated_at` so contact name, parent account name, and owner display name updates propagate automatically during incremental merges.
    *   **`cases_history`**: Because Salesforce's `CaseHistory` SObject is an append-only audit log that exposes immutable `CreatedDate` as its watermark and does not have a `SystemModstamp` or `LastModifiedDate` column, `cases_history.js` explicitly qualifies `"case_history.CreatedDate"` in `incremental.getFilter(ctx, ["case_history.CreatedDate", "parent_case"], "sfdc")` and projects `GREATEST(IFNULL(case_history.CreatedDate, ...), IFNULL(parent_case.SystemModstamp, ...))` as `source_last_updated_at`. Cascading parent `Case` Recycle Bin transitions advance `parent_case.SystemModstamp` and update `is_deleted` incrementally, whereas standalone `CaseHistory` changes occurring after the initial 10-minute `CreatedDate` lookback window do not advance `CreatedDate` in foundation `case_history` and require a full refresh.
    *   **`email_messages`**: Delta updates track changes across the email message and parent case tables (`["email_message", "parent_case"]`) via `incremental.getFilter(ctx, ["email_message", "parent_case"], "sfdc")`, projecting `GREATEST(...)` across both `SystemModstamp` columns as `source_last_updated_at`.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`case_comments`**: Single source (`builder: sfdc_product`). All 10 non-watermark standard Salesforce `CaseComment` attributes are mapped from `PascalCase` API names to `snake_case` alongside 1 resolved parent case lookup field (`case_number`) and 2 audit timestamp columns (`13` total columns).
*   **`cases`**: Single source (`builder: sfdc_product`). All 37 non-watermark standard Salesforce `Case` attributes are mapped from `PascalCase` API names to `snake_case` alongside 4 resolved lookup fields (`contact_name`, `account_name`, `owner_name`, `owner_username`), 8 calendar date dimension attributes (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_closed_date`, `month_of_closed_date`, `quarter_of_closed_date`, `week_of_closed_date`), and 2 audit timestamp columns (`51` total columns). Unlike `Account` or `Lead`, `Case` contains no monetary amount fields (`CurrencyIsoCode` is projected directly as `currency_iso_code` without static or dated currency conversion joins).
*   **`cases_history`**: Single source (`builder: sfdc_product`). All 9 standard Salesforce `CaseHistory` attributes are mapped from `PascalCase` API names to `snake_case` (`Id` -> `case_history_id`, `IsDeleted` -> `is_deleted`, `CaseId` -> `case_id`, `CreatedById` -> `created_by_id`, `CreatedDate` -> `created_date`, `Field` -> `field`, `DataType` -> `data_type`, `OldValue` -> `old_value`, `NewValue` -> `new_value`) alongside 1 resolved parent case lookup field (`case_number`) and 2 audit timestamp columns (`12` total columns).
*   **`email_messages`**: Single source (`builder: sfdc_product`). All 41 non-watermark standard Salesforce `EmailMessage` attributes are mapped from `PascalCase` API names to `snake_case` alongside 1 resolved parent case lookup field (`case_number`) and 2 audit timestamp columns (`44` total columns).

### E. Field Conversions & Calculations

*   **Contact, Account, Owner & Parent Case Lookups (`contact_name`, `account_name`, `owner_name`, `owner_username`, `case_number`):** `parent_contact.Name` (`contact`), `parent_account.Name` (`account`), and `owner_user.Name` / `owner_user.Username` (`user`) on `cases`, and `parent_case.CaseNumber` (`case`) on `case_comments`, `cases_history`, and `email_messages`, are resolved inline via 1:1 left joins so downstream semantic and BI queries do not require separate lookups on opaque 18-character Salesforce record identifiers.
*   **Calendar Date Dimensions (`CreatedDate`, `ClosedDate` on `cases`):** Uses `date.getDateDimension()` (`includes/date.js`) via the `date_dimension` CTE left-joined on `DATE(case_record.CreatedDate)` and `DATE(case_record.ClosedDate)` to project calendar year (`cal_year`), month (`cal_month`), quarter (`cal_quarter`), and week (`cal_week`) attributes (`year_of_created_date`, `month_of_created_date`, `quarter_of_created_date`, `week_of_created_date`, `year_of_closed_date`, `month_of_closed_date`, `quarter_of_closed_date`, `week_of_closed_date`).
*   **Audit Timestamps:** `GREATEST(...)` across joined watermark columns (`SystemModstamp` for `case_record`, `parent_contact`, `parent_account`, `owner_user`, `case_comment`, `email_message`, and `parent_case`; `CreatedDate` for `case_history`, defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `<alias>.IsDeleted` is projected as `is_deleted` on `case_comments`, `cases`, and `email_messages`, and `COALESCE(case_history.IsDeleted, FALSE) OR COALESCE(parent_case.IsDeleted, FALSE)` is projected as `is_deleted` on `cases_history`, updating in-place via atomic `MERGE` on `case_comment_id`, `case_id`, `case_history_id`, and `email_message_id` without a `WHERE <alias>.IsDeleted IS FALSE` filter (with standalone `CaseHistory` soft-delete changes outside the 10-minute `CreatedDate` lookback window requiring a full refresh).

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 16.10.2026 | Enhancement | Added `case_comments`, `cases_history`, and `email_messages` data assets and aligned `dataformTags` across `cases`. |
| 13.10.2026 | Release | Initial creation and validation of the Cases Salesforce data product |
