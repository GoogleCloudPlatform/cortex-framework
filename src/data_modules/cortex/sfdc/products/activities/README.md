# Activities Data Product

This data product includes information about Salesforce activities (`Task` and `Event`) from the Sales Cloud and Service Cloud modules in the Sales and Service domains in Salesforce. It provides a standardized catalog of assigned to-do items, sales and service follow-up tasks, logged calls and emails, scheduled calendar appointments, customer meetings, start and end timestamps, durations, polymorphic contact/lead (`who_id`) and related record (`what_id`) references with resolved object types, display names, and typed foreign keys (`contact_id`, `lead_id`, `opportunity_id`, `case_id`, `campaign_id`), rolled-up parent account relationships and resolved account names, resolved activity owner attributes, call center disposition telemetry, and classic and Lightning recurrence schedules for enterprise CRM activity analytics.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce task (`Task`) and calendar event (`Event`) activity records, enabling downstream sales pipeline velocity, lead conversion engagement, customer service case follow-up, marketing campaign outreach, and rep productivity data products to analyze customer touchpoints across accounts, opportunities, cases, campaigns, contacts, and leads.
*   **Key Metrics & Use Cases:**
    *   **Sales, Service & Marketing Activity Velocity (`tasks` & `events`):** Measure completed and open task touchpoints (`status`, `is_closed`, `task_subtype`, `activity_date`, `completed_date_time`) alongside scheduled meeting volume, duration (`duration_in_minutes`), all-day vs. timed appointments (`is_all_day_event`), and calendar availability breakdown (`show_as`, `event_subtype`) across resolved target entities (`who_type`, `who_name`, `contact_id`, `lead_id`, `what_type`, `what_name`, `opportunity_id`, `case_id`, `campaign_id`) and rolled-up customer accounts (`account_id`, `account_name`).
    *   **Call Center, Meeting Cadence & Rep Productivity Analytics:** Track call volume, duration (`call_duration_in_seconds`), direction (`call_type`), and call outcome dispositions (`call_disposition`), overdue high-priority follow-ups (`priority`, `is_high_priority`), and recurring task and meeting series (`is_recurrence`, `is_recurrence2`) by assigned representative (`owner_id`, `owner_name`, `owner_username`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `tasks` | This table is based on the Salesforce Sales Cloud and Service Cloud modules in the Sales domain and provides Tasks (`Task`) activity data, including assigned to-do items, follow-up actions, logged calls and emails, polymorphic contact/lead (`who_id`) and related record (`what_id`) references with resolved object types, display names, and typed foreign keys (`contact_id`, `lead_id`, `opportunity_id`, `case_id`, `campaign_id`), rolled-up parent account linkage and resolved account name, resolved task owner details, computer telephony integration call telemetry, reminder settings, task recurrence schedules, completion timestamps, and audit metadata. The data is captured at the granularity of Task Identifier (`task_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `events` | This table is based on the Salesforce Sales Cloud and Service Cloud modules in the Sales and Service domains and provides Events (`Event`) activity data, including scheduled calendar appointments, customer meetings, start and end timestamps, duration in minutes, polymorphic contact/lead (`who_id`) and related record (`what_id`) references with resolved object types, display names, and typed foreign keys (`contact_id`, `lead_id`, `opportunity_id`, `case_id`, `campaign_id`), rolled-up parent account linkage and resolved account name, resolved event owner details, classic and Lightning recurrence series rules, reminder settings, and audit metadata. The data is captured at the granularity of Event Identifier (`event_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  tasks {
    string task_id PK "from task.id"
    string who_id "from task.who_id"
    string what_id "from task.what_id"
    string account_id "from task.account_id"
    string owner_id "from task.owner_id"
  }
  events {
    string event_id PK "from event.id"
    string who_id "from event.who_id"
    string what_id "from event.what_id"
    string account_id "from event.account_id"
    string owner_id "from event.owner_id"
  }
  task {
    string id PK
    string who_id FK
    string what_id FK
    string account_id FK
    string owner_id FK
  }
  event {
    string id PK
    string who_id FK
    string what_id FK
    string account_id FK
    string owner_id FK
  }
  contact {
    string id PK
  }
  lead {
    string id PK
  }
  account {
    string id PK
  }
  opportunity {
    string id PK
  }
  case {
    string id PK
  }
  campaign {
    string id PK
  }
  user {
    string id PK
  }
  task ||--|| tasks : "grain: task_id"
  event ||--|| events : "grain: event_id"
  contact |o--o{ task : "who_id = id"
  lead |o--o{ task : "who_id = id"
  account |o--o{ task : "what_id = id / account_id = id"
  opportunity |o--o{ task : "what_id = id"
  case |o--o{ task : "what_id = id"
  campaign |o--o{ task : "what_id = id"
  user ||--o{ task : "owns (owner_id)"
  contact |o--o{ event : "who_id = id"
  lead |o--o{ event : "who_id = id"
  account |o--o{ event : "what_id = id / account_id = id"
  opportunity |o--o{ event : "what_id = id"
  case |o--o{ event : "what_id = id"
  campaign |o--o{ event : "what_id = id"
  user ||--o{ event : "owns (owner_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `task` | Tasks (`Task`) | `Salesforce` | `tasks` |
| `event` | Events (`Event`) | `Salesforce` | `events` |
| `account` | Accounts (`Account`) | `Salesforce` | `tasks`, `events` |
| `user` | Users (`User`) | `Salesforce` | `tasks`, `events` |
| `contact` | Contacts (`Contact`) | `Salesforce` | `tasks`, `events` |
| `lead` | Leads (`Lead`) | `Salesforce` | `tasks`, `events` |
| `opportunity` | Opportunities (`Opportunity`) | `Salesforce` | `tasks`, `events` |
| `case` | Cases (`Case`) | `Salesforce` | `tasks`, `events` |
| `campaign` | Campaigns (`Campaign`) | `Salesforce` | `tasks`, `events` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`tasks`**: Granularity is one row per Salesforce Task record (`task_id`), with soft-delete state tracked in-place via `is_deleted` (`task.IsDeleted`). Primary key is `task_id` (mapped from `task.Id`).
*   **`events`**: Granularity is one row per Salesforce Event record (`event_id`), with soft-delete state tracked in-place via `is_deleted` (`event.IsDeleted`). Primary key is `event_id` (mapped from `event.Id`).

### B. Joins & Relationship Logic

*   **`tasks` & `events`**:
    *   Base tables are the conformed Salesforce foundation tables `task` (`tasks.js`) and `event` (`events.js`) from `cortex.sfdc.foundations.sfdc`. Each asset left-joins 1:1 to `account` (`parent_account.Id = COALESCE(<activity>.AccountId, CASE WHEN STARTS_WITH(<activity>.WhatId, '001') THEN <activity>.WhatId END)`) to resolve both `account_name` (`parent_account.Name`) adjacent to `account_id` and `what_name` when `WhatId` references an Account (`parent_account.Id = <activity>.WhatId`), and left-joins 1:1 to `user` (`owner_user.Id = <activity>.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`) adjacent to `owner_id`, with zero row fan-out on `task_id` / `event_id`. When a task is assigned to a Salesforce Queue (`Group` `00G...`) or an event is assigned to a shared/resource Calendar (`023...`) rather than a `User` (`005...`), `owner_id` retains the queue or calendar identifier and `owner_name` / `owner_username` evaluate to `NULL`.
    *   *Polymorphic Activity References (`who_id`, `what_id`) & Base-Object Resolution (`includes/polymorphic_helper.js`):*
        *   **`WhoId` Resolution (`who_type`, `who_name`, `contact_id`, `lead_id`):** In Salesforce, `WhoId` is platform-restricted to `Contact` (`003`) and `Lead` (`00Q`) (custom SObjects cannot be referenced by `WhoId`). Both `tasks.js` and `events.js` left-join `contact` (`who_contact.Id = <activity>.WhoId`) and `lead` (`who_lead.Id = <activity>.WhoId`) and use `includes/polymorphic_helper.js` to resolve `who_type`, `who_name` (`COALESCE(who_contact.Name, who_lead.Name)`), `contact_id`, and `lead_id` immediately after `who_id`.
        *   **`WhatId` Resolution (`what_type`, `what_name`, `opportunity_id`, `case_id`, `campaign_id`):** Both `tasks.js` and `events.js` left-join `opportunity` (`what_opportunity.Id = <activity>.WhatId`), `case` (`what_case.Id = <activity>.WhatId`), and `campaign` (`what_campaign.Id = <activity>.WhatId`), reuse the single `parent_account` join for `Account` (`parent_account.Id = <activity>.WhatId`), and use `includes/polymorphic_helper.js` to resolve `what_type` (classifying `Account` `001`, `Opportunity` `006`, `Case` `500`, `Campaign` `701`, `Contract` `800`, `Order` `801`, `Asset` `02i`, `Product2` `01t`, `Quote` `0Q0`, `Solution` `501`, `WorkOrder` `0WO`, and `ServiceAppointment` `08p`), `what_name` (`COALESCE(CASE WHEN parent_account.Id = <activity>.WhatId THEN parent_account.Name END, what_opportunity.Name, what_case.Subject, what_case.CaseNumber, what_campaign.Name)`), `opportunity_id`, `case_id`, and `campaign_id` immediately after `what_id`. Unjoined custom SObjects (`__c`, whose Salesforce Record IDs always start with `a00`..`aZZ`) are classified as `'CustomObject'` in `what_type` while retaining their raw 18-character ID in `what_id`.
        *   **Recurrence Parent (`recurrence_activity_id`):** Self-referential parent activity ID (`RecurrenceActivityId`) is preserved as `recurrence_activity_id` on both `tasks` and `events`.
    *   *Soft-Delete State Propagation (`is_deleted`):* Both `tasks` and `events` project `<activity>.IsDeleted AS is_deleted` without a `WHERE <activity>.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `task_id` / `event_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns (`Data_Quality_Score__c`, `Data_Quality_Description__c`) are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`tasks`**: Delta updates track changes across the core task and all joined lookup/polymorphic aliases (`["task", "who_contact", "who_lead", "what_opportunity", "what_case", "what_campaign", "parent_account", "owner_user"]`) via `incremental.getFilter(...)`, projecting `GREATEST(...)` across all joined `SystemModstamp` columns as `source_last_updated_at` so name or subject updates on any referenced entity propagate automatically into `who_name`, `what_name`, `account_name`, and `owner_name`.
    *   **`events`**: Delta updates track changes across the core event and all joined lookup/polymorphic aliases (`["event", "who_contact", "who_lead", "what_opportunity", "what_case", "what_campaign", "parent_account", "owner_user"]`) via `incremental.getFilter(...)`, projecting `GREATEST(...)` across all joined `SystemModstamp` columns as `source_last_updated_at`.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`tasks`**: Single source (`builder: sfdc_product`). All 39 non-watermark standard Salesforce `Task` attributes are mapped from `PascalCase` API names to `snake_case` in exact foundation DDIC column order alongside 9 polymorphic `WhoId`/`WhatId` resolution columns (`who_type`, `who_name`, `contact_id`, `lead_id`, `what_type`, `what_name`, `opportunity_id`, `case_id`, `campaign_id`), 3 resolved lookup fields (`owner_name`, `owner_username`, `account_name`), and 2 audit timestamp columns (`53` total columns).
*   **`events`**: Single source (`builder: sfdc_product`). All 48 non-watermark standard Salesforce `Event` attributes are mapped from `PascalCase` API names to `snake_case` in exact foundation DDIC column order alongside 9 polymorphic `WhoId`/`WhatId` resolution columns (`who_type`, `who_name`, `contact_id`, `lead_id`, `what_type`, `what_name`, `opportunity_id`, `case_id`, `campaign_id`), 3 resolved lookup fields (`account_name`, `owner_name`, `owner_username`), and 2 audit timestamp columns (`62` total columns). Unlike `Account` or `Lead`, neither `Task` nor `Event` contains monetary amount fields (`CurrencyIsoCode` is projected directly as `currency_iso_code` without static or dated currency conversion joins).

### E. Field Conversions & Calculations

*   **Polymorphic `WhoId` & `WhatId` Resolution (`includes/polymorphic_helper.js`):** Standard 3-character Salesforce SObject key prefixes (`003`, `00Q`, `001`, `006`, `500`, `701`, `800`, `801`, `02i`, `01t`, `0Q0`, `501`, `0WO`, `08p`, plus `'a'` custom SObject prefix detection) and 1:1 `LEFT JOIN`s to `contact`, `lead`, `opportunity`, `case`, `campaign`, and `account` (`parent_account`) decompose opaque polymorphic identifiers into explicit object types (`who_type`, `what_type`), human-readable names (`who_name`, `what_name`), and typed foreign keys (`contact_id`, `lead_id`, `opportunity_id`, `case_id`, `campaign_id`) across both `tasks` and `events`.
*   **Rolled-Up Account & Owner Lookups (`account_name`, `owner_name`, `owner_username`):** `parent_account.Name` (`account`) and `owner_user.Name` / `owner_user.Username` (`user`) are resolved inline via left joins on `COALESCE(<activity>.AccountId, CASE WHEN STARTS_WITH(<activity>.WhatId, '001') THEN <activity>.WhatId END)` and `<activity>.OwnerId` so downstream semantic and BI queries do not require separate lookups on opaque 18-character Salesforce record identifiers.
*   **Audit Timestamps:** `GREATEST(...)` across `<activity>`, `who_contact`, `who_lead`, `what_opportunity`, `what_case`, `what_campaign`, `parent_account`, and `owner_user` `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `task.IsDeleted` and `event.IsDeleted` are projected as `is_deleted` and updated in-place via atomic `MERGE` on `task_id` / `event_id` without a `WHERE <activity>.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 14.10.2026 | Release | Initial creation and validation of the Activities (`tasks` and `events`) Salesforce data product |
