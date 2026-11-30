# Case Management Data Product

The **Case Management** consumption data product provides a consolidated, analytics-ready view of Salesforce (`sfdc`) customer support cases (`case_management`) together with a pre-aggregated support agent performance ranking, omnichannel communication, SLA compliance, lifecycle velocity, and backlog hygiene cohort overview (`case_management_overview`).

## 1. Overview & Business Value

* **Purpose**: Unifies Salesforce support cases (`cases`), case comments (`case_comments`), case lifecycle history (`cases_history`), and inbound/outbound email messages (`email_messages`) with customer contacts (`contacts`), parent accounts (`accounts`), record types (`record_types`), support queues (`groups`), internal user metadata (`users`), and calendar date dimensions into a unified reporting and analytical layer for ranking top vs. bottom support agents, coaching SLA execution, and auditing omnichannel support queues.
* **Target Audience**: Customer Support / Service Managers (managing Support Agents and Queues), VPs of Customer Support / Service Operations (Service Ops) Executives, and Customer Support Engineers / Case Owners.
* **Target Personas, Key Business Questions & Analytical Measures**:

#### A. Service Manager: Ranking Top vs. Bottom Support Agent Performers

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Service Manager** | *"How do my support agents rank from top to bottom on case resolution rate (`case_resolution_rate_percentage`), first-contact resolution (`first_contact_resolution_rate_percentage`), and average resolution speed (`avg_case_resolution_hours`, `avg_high_priority_case_resolution_hours`)?"* | • `case_owner_name`, `case_owner_agent_id`, `num_of_assigned_cases`, `num_of_closed_cases`, `case_resolution_rate_percentage`, `first_contact_resolution_rate_percentage`, `num_of_first_contact_resolved_cases`, `total_case_resolution_time`, `avg_case_resolution_days`, `total_case_resolution_hours`, `avg_case_resolution_hours`, `total_high_priority_case_resolution_hours`, `avg_high_priority_case_resolution_hours`, `total_closed_case_touchpoints`, `avg_touchpoints_per_closed_case` (`case_management_overview`): Agent-level resolution throughput (`%` of assigned cases resolved), First Contact Resolution rate (`%` of closed cases resolved without escalation, reopens, or agent-to-agent handoffs in `= 1` external agent response touchpoint), average resolution hours with additive numerators, and average touchpoints per closed case.<br/>• `case_owner_name`, `is_agent_assigned`, `is_first_contact_resolved`, `case_resolution_hours`, `total_customer_touchpoint_count` (`case_management`): Case-level agent or queue attribution, FCR indicator, resolution hours, and external agent touchpoint count. |
| **Service Manager** | *"Which support agents consistently meet our first-response and resolution SLAs (`first_response_sla_compliance_rate_percentage`, `sla_compliance_rate_percentage`) versus breaching SLAs or generating high reopen and escalation rates (`case_reopen_rate_percentage`, `case_escalation_rate_percentage`)?"* | • `first_response_sla_compliance_rate_percentage`, `sla_compliance_rate_percentage`, `num_of_responded_cases`, `total_first_response_hours`, `avg_first_response_hours`, `num_of_first_response_sla_breached_cases`, `num_of_resolution_sla_breached_cases`, `case_escalation_rate_percentage`, `case_reopen_rate_percentage`, `num_of_reopened_cases`, `total_case_reopens` (`case_management_overview`): Agent scorecard across first-response SLA compliance `%`, resolution SLA compliance `%`, responded case count, average first-response hours, escalation rate `%`, and reopen rate `%`.<br/>• `first_response_hours`, `is_first_response_sla_breached`, `is_resolution_sla_breached`, `reopen_count`, `is_reopened_case`, `is_case_escalated` (`case_management`): Case-level SLA breach and reopen diagnostics. |

#### B. Service Manager & Support Agent Coaching: Queue Triage, Customer Replies & Stale Backlog

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Service Manager** | *"Which open high-priority or strategic-account cases are currently awaiting an agent reply (`is_awaiting_agent_reply`), unresponded (`num_of_unresponded_open_cases`), or stale past our inactivity threshold (`stale_case_days_threshold`, default `>7` days)?"* | • `is_awaiting_agent_reply`, `is_stale_open_case`, `days_since_last_interaction`, `first_agent_response_datestamp`, `is_high_priority_case`, `account_annual_revenue_corporate_currency`, `corporate_currency_code` (`case_management`): Configurable stale-case flag (`tableConfig.filters.stale_case_days_threshold`, default `7` days), customer-awaiting-reply indicator, elapsed inactivity days (`NULL` when closed), and parent account corporate-currency revenue.<br/>• `num_of_open_cases_awaiting_agent_reply`, `num_of_unresponded_open_cases`, `num_of_stale_open_cases`, `total_case_age`, `avg_open_case_age_days`, `num_of_open_unassigned_cases` (`case_management_overview`): Cohort counts of open cases awaiting agent reply, unresponded open cases, stale open cases, and unassigned queue cases. |
| **Customer Support Engineer / Case Owner** | *"What is the complete chronological thread of customer emails (`email_messages`), internal and published comments (`case_comments`), and status/owner transitions (`case_history`) on my open and escalated cases, and who is the customer contact?"* | • `case_number`, `case_subject`, `case_description`, `contact_name`, `contact_title`, `contact_email`, `contact_phone`, `account_name`, `account_owner_name`, `case_comments`, `case_history`, `email_messages` (`case_management`): Full ticket context, resolved customer contact details, Account Executive owner, and nested `ARRAY<STRUCT>` arrays for comments, history transitions, and email threads. |

#### C. VP of Customer Support / Service Operations: Omnichannel Volume, Handoffs & Issue Root Causes

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Service Operations Executive** | *"What is our omnichannel communication mix across inbound/outbound emails (`total_inbound_case_emails`, `total_outbound_case_emails`) and published/internal comments (`total_published_case_comments`, `total_internal_case_comments`) by case origin, record type, and issue reason?"* | • `case_origin`, `case_record_type_name`, `case_type`, `case_reason`, `case_comment_count`, `published_comment_count`, `internal_comment_count`, `email_message_count`, `inbound_email_count`, `outbound_email_count`, `bounced_email_count`, `opened_email_count` (`case_management`): Case-level omnichannel comment and email telemetry.<br/>• `total_case_comments`, `total_published_case_comments`, `total_internal_case_comments`, `avg_comments_per_case`, `total_case_emails`, `total_inbound_case_emails`, `total_outbound_case_emails`, `avg_emails_per_case` (`case_management_overview`): Cohort-level comment and email volume and averages per case. |
| **Service Operations Executive / VP of Support** | *"Which issue types, root-cause reasons, industries, and countries drive the highest queue/agent handoff reassignments (`total_owner_reassignments`) and case reopens (`total_case_reopens`)?"* | • `owner_change_count`, `status_change_count`, `priority_change_count`, `escalation_event_count`, `reopen_count`, `is_reassigned_case`, `is_reopened_case` (`case_management`): Case-level transition and handoff counts derived from `cases_history`.<br/>• `num_of_reassigned_cases`, `total_owner_reassignments`, `num_of_reopened_cases`, `total_case_reopens` (`case_management_overview`): Aggregated reassignment and reopen counts across product/issue and account dimensions. |

## 2. Data Assets Catalog

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `case_management` | This table is based on the Salesforce Service Cloud module in the Service domain and provides the consolidated Case Management consumption model, combining curated support case records with case comments, case lifecycle history, and inbound and outbound email messages alongside customer contact attributes, parent account details, record type metadata, omnichannel engagement rollups, SLA response and resolution velocity metrics, nested comment, history, and email arrays, and calendar date dimensions. The data is captured at the granularity of Case Identifier (`case_id`), enabling executive service operations analytics and support agent coaching. | `Salesforce` |
| `case_management_overview` | This table is based on the Salesforce Service Cloud module in the Service domain and provides the aggregated Case Management Overview consumption model, delivering support agent performance ranking ratios, SLA compliance rates, first contact resolution rates, omnichannel comment and email volume, lifecycle reopen and reassignment counts, and backlog hygiene measures (including additive numerators alongside averages) across case origin, priority, type, reason, record type, support agent or queue owner, account type, industry, billing country, and monthly creation calendar dimensions keyed by deterministic cohort identifier (`overview_id`). | `Salesforce` |

### Nested `RECORD` (`ARRAY<STRUCT>`) Structures in `case_management`

| Nested Column | Upstream Source Table(s) | Ordering | Struct Fields (`ARRAY<STRUCT<...>>`) |
| :--- | :--- | :--- | :--- |
| `case_comments` | `case_comments` | `created_date ASC, case_comment_id ASC` | `case_comment_id`, `case_id`, `is_published`, `comment_body`, `created_by_id`, `created_date`, `last_modified_date`, `last_modified_by_id`, `is_deleted` (`9` fields, non-deleted rows) |
| `case_history` | `cases_history` | `created_date ASC, case_history_id ASC` | `case_history_id`, `case_id`, `field`, `data_type`, `old_value`, `new_value`, `created_by_id`, `created_date`, `is_deleted` (`9` fields, non-deleted rows) |
| `email_messages` | `email_messages` | `COALESCE(message_date, created_date) ASC, email_message_id ASC` | `email_message_id`, `case_id`, `activity_id`, `subject`, `from_name`, `from_address`, `to_address`, `incoming`, `has_attachment`, `status`, `message_date`, `is_externally_visible`, `is_opened`, `first_opened_date`, `last_opened_date`, `is_bounced`, `created_date`, `last_modified_date`, `is_deleted` (`19` fields, non-deleted rows) |

### Pre-Aggregated KPI Measures in `case_management_overview`

| Category | Measure Column | SQL Expression (`FROM case_management`) | Description |
| :--- | :--- | :--- | :--- |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_created_cases` | `COUNT(case_id)` | Total count of non-deleted Cases created in the dimension cohort. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_assigned_cases` | `COUNTIF(is_agent_assigned)` | Count of Cases assigned to an individual support agent User. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_open_cases` | `COUNTIF(NOT is_case_closed)` | Count of currently open Cases in the cohort. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_closed_cases` | `COUNTIF(is_case_closed)` | Count of closed Cases in the cohort. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_responded_cases` | `COUNTIF(first_agent_response_datestamp IS NOT NULL)` | Count of Cases in the cohort that have received at least one external support agent response. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_open_escalated_cases` | `COUNTIF(NOT is_case_closed AND is_case_escalated)` | Count of currently open Cases flagged as escalated. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_open_high_priority_cases` | `COUNTIF(NOT is_case_closed AND is_high_priority_case)` | Count of currently open high-priority Cases. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_open_medium_priority_cases` | `COUNTIF(NOT is_case_closed AND UPPER(case_priority) IN (${mediumPriorityValues}))` | Count of currently open medium-priority Cases. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_open_low_priority_cases` | `COUNTIF(NOT is_case_closed AND UPPER(case_priority) IN (${lowPriorityValues}))` | Count of currently open low-priority Cases. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_open_unassigned_cases` | `COUNTIF(NOT is_case_closed AND NOT is_agent_assigned)` | Count of currently open Cases assigned to a Queue Group. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_closed_high_priority_cases` | `COUNTIF(is_case_closed AND is_high_priority_case)` | Count of closed high-priority Cases. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_closed_medium_priority_cases` | `COUNTIF(is_case_closed AND UPPER(case_priority) IN (${mediumPriorityValues}))` | Count of closed medium-priority Cases. |
| **Case Volume & Queue Status (Cortex 6 Parity)** | `num_of_closed_low_priority_cases` | `COUNTIF(is_case_closed AND UPPER(case_priority) IN (${lowPriorityValues}))` | Count of closed low-priority Cases. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_case_age` | `SUM(IF(NOT is_case_closed, case_age_days, 0))` | Additive sum of elapsed age in calendar days across currently open Cases. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_case_resolution_time` | `SUM(COALESCE(case_resolution_days, 0))` | Additive sum of resolution duration in calendar days across closed Cases. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_case_resolution_hours` | `ROUND(SUM(COALESCE(case_resolution_hours, 0)), 2)` | Additive sum of resolution duration in hours across closed Cases. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_high_priority_case_resolution_time` | `SUM(IF(is_case_closed AND is_high_priority_case, COALESCE(case_resolution_days, 0), 0))` | Additive sum of resolution duration in calendar days across closed high-priority Cases. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_high_priority_case_resolution_hours` | `ROUND(SUM(IF(is_case_closed AND is_high_priority_case, COALESCE(case_resolution_hours, 0), 0)), 2)` | Additive sum of resolution duration in hours across closed high-priority Cases. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_first_response_hours` | `ROUND(SUM(COALESCE(first_response_hours, 0)), 2)` | Additive sum of first-response hours across Cases in the cohort. |
| **Case Age & Resolution Totals (Additive Numerators)** | `total_closed_case_touchpoints` | `SUM(IF(is_case_closed, total_customer_touchpoint_count, 0))` | Additive sum of external agent touchpoints across closed Cases. |
| **Service Manager Agent Ranking & SLA Compliance** | `case_resolution_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_case_closed) * 100.0, NULLIF(COUNT(case_id), 0)), 2)` | Percentage of created Cases that have been resolved (`0-100`). |
| **Service Manager Agent Ranking & SLA Compliance** | `first_contact_resolution_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_first_contact_resolved) * 100.0, NULLIF(COUNTIF(is_case_closed), 0)), 2)` | Percentage of closed Cases resolved on first contact (`0-100`). |
| **Service Manager Agent Ranking & SLA Compliance** | `sla_compliance_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_case_closed AND NOT is_resolution_sla_breached) * 100.0, NULLIF(COUNTIF(is_case_closed OR is_resolution_sla_breached), 0)), 2)` | Percentage of resolved or SLA-breached Cases resolved within priority-tiered resolution SLA (`0-100`). |
| **Service Manager Agent Ranking & SLA Compliance** | `first_response_sla_compliance_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(first_agent_response_datestamp IS NOT NULL AND NOT is_first_response_sla_breached) * 100.0, NULLIF(COUNTIF(first_agent_response_datestamp IS NOT NULL OR is_first_response_sla_breached), 0)), 2)` | Percentage of responded or SLA-breached Cases meeting the first-response SLA hours threshold (`0-100`). |
| **Service Manager Agent Ranking & SLA Compliance** | `case_escalation_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_case_escalated) * 100.0, NULLIF(COUNT(case_id), 0)), 2)` | Percentage of Cases escalated (`0-100`). |
| **Service Manager Agent Ranking & SLA Compliance** | `case_reopen_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_reopened_case) * 100.0, NULLIF(COUNTIF(is_case_closed OR is_reopened_case), 0)), 2)` | Percentage of closed or reopened Cases that were reopened at least once (`0-100`). |
| **Service Manager Agent Ranking & SLA Compliance** | `avg_case_resolution_days` | `AVG(case_resolution_days)` | Average calendar days to resolve closed Cases. |
| **Service Manager Agent Ranking & SLA Compliance** | `avg_case_resolution_hours` | `AVG(case_resolution_hours)` | Average hours to resolve closed Cases. |
| **Service Manager Agent Ranking & SLA Compliance** | `avg_high_priority_case_resolution_hours` | `AVG(IF(is_case_closed AND is_high_priority_case, case_resolution_hours, NULL))` | Average hours to resolve closed high-priority Cases. |
| **Service Manager Agent Ranking & SLA Compliance** | `avg_first_response_hours` | `AVG(first_response_hours)` | Average hours from Case creation to first external support agent response. |
| **Service Manager Agent Ranking & SLA Compliance** | `avg_touchpoints_per_closed_case` | `AVG(IF(is_case_closed, CAST(total_customer_touchpoint_count AS NUMERIC), NULL))` | Average external agent touchpoints (published agent comments + outbound emails) per closed Case. |
| **Service Manager Agent Ranking & SLA Compliance** | `num_of_first_contact_resolved_cases` | `COUNTIF(is_first_contact_resolved)` | Count of closed Cases resolved on first contact. |
| **Omnichannel Comment & Email Engagement** | `total_case_comments` | `SUM(case_comment_count)` | Additive sum of Case Comments logged across the cohort. |
| **Omnichannel Comment & Email Engagement** | `total_published_case_comments` | `SUM(published_comment_count)` | Total externally visible (published) Case Comments logged across the cohort. |
| **Omnichannel Comment & Email Engagement** | `total_internal_case_comments` | `SUM(internal_comment_count)` | Total internal-only (unpublished) Case Comments logged across the cohort. |
| **Omnichannel Comment & Email Engagement** | `avg_comments_per_case` | `AVG(CAST(case_comment_count AS NUMERIC))` | Average number of Case Comments per Case. |
| **Omnichannel Comment & Email Engagement** | `total_case_emails` | `SUM(email_message_count)` | Additive sum of non-draft Email Messages linked to Cases in the cohort. |
| **Omnichannel Comment & Email Engagement** | `total_inbound_case_emails` | `SUM(inbound_email_count)` | Total inbound customer Email Messages received across the cohort. |
| **Omnichannel Comment & Email Engagement** | `total_outbound_case_emails` | `SUM(outbound_email_count)` | Total external human outbound support agent Email Messages sent across the cohort. |
| **Omnichannel Comment & Email Engagement** | `avg_emails_per_case` | `AVG(CAST(email_message_count AS NUMERIC))` | Average number of Email Messages per Case. |
| **Omnichannel Comment & Email Engagement** | `num_of_open_cases_awaiting_agent_reply` | `COUNTIF(is_awaiting_agent_reply)` | Count of open Cases where the latest inbound customer email is awaiting an outbound agent reply. |
| **Omnichannel Comment & Email Engagement** | `num_of_unresponded_open_cases` | `COUNTIF(NOT is_case_closed AND first_agent_response_datestamp IS NULL)` | Count of open Cases with zero external agent responses. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `avg_open_case_age_days` | `AVG(IF(NOT is_case_closed, CAST(case_age_days AS NUMERIC), NULL))` | Average age in calendar days of currently open Cases. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `num_of_stale_open_cases` | `COUNTIF(is_stale_open_case)` | Count of open Cases exceeding `stale_case_days_threshold` without interaction. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `num_of_first_response_sla_breached_cases` | `COUNTIF(is_first_response_sla_breached)` | Count of Cases breaching `first_response_sla_hours_threshold`. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `num_of_resolution_sla_breached_cases` | `COUNTIF(is_resolution_sla_breached)` | Count of Cases breaching priority-tiered resolution SLA thresholds. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `num_of_reopened_cases` | `COUNTIF(is_reopened_case)` | Count of Cases reopened at least once. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `total_case_reopens` | `SUM(reopen_count)` | Total reopen transitions recorded across the cohort. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `num_of_reassigned_cases` | `COUNTIF(is_reassigned_case)` | Count of Cases reassigned across owners or queues at least once. |
| **Lifecycle Velocity, Reopen & Backlog Hygiene** | `total_owner_reassignments` | `SUM(owner_change_count)` | Total owner/queue handoff transitions recorded across the cohort. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    accounts {
        STRING account_id PK
        STRING owner_id
        STRING industry
        STRING billing_country
        NUMERIC annual_revenue_corporate_currency
    }
    case_comments {
        STRING case_comment_id PK
        STRING parent_id FK
        STRING created_by_id FK
        BOOL is_published
        TIMESTAMP created_date
    }
    case_management {
        STRING case_id PK "from cases.case_id"
        STRING account_id FK
        STRING contact_id FK
        STRING case_record_type_id FK
        STRING case_owner_id FK
        RECORD case_comments "from case_comments"
        RECORD case_history "from cases_history"
        RECORD email_messages "from email_messages"
    }
    case_management_overview {
        STRING overview_id PK "SHA-256 cohort key"
        STRING case_origin
        STRING case_priority
        STRING case_owner_id
        DATE case_created_date
        INT64 num_of_created_cases
        INT64 num_of_responded_cases
        NUMERIC sla_compliance_rate_percentage
        NUMERIC first_contact_resolution_rate_percentage
    }
    cases {
        STRING case_id PK
        STRING account_id FK
        STRING contact_id FK
        STRING record_type_id FK
        STRING owner_id FK
        STRING status
        STRING priority
        TIMESTAMP created_date
        TIMESTAMP closed_date
    }
    cases_history {
        STRING case_history_id PK
        STRING case_id FK
        STRING field
        STRING data_type
        STRING old_value
        STRING new_value
        TIMESTAMP created_date
    }
    contacts {
        STRING contact_id PK
        STRING account_id FK
        STRING title
        STRING department
        STRING email
    }
    email_messages {
        STRING email_message_id PK
        STRING parent_id FK
        BOOL incoming
        STRING status
        BOOL is_externally_visible
        STRING automation_type
        TIMESTAMP message_date
    }
    groups {
        STRING group_id PK
        STRING name
        STRING developer_name
    }
    record_types {
        STRING record_type_id PK
        STRING name
        STRING sobject_type
    }
    users {
        STRING user_id PK
        STRING user_type
    }

    case_comments }o--o| users : "LEFT JOIN: created_by_id=user_id"
    case_comments }o--|| case_management : "aggregates into case_comments (parent_id)"
    case_management }o--|| case_management_overview : "aggregates into cohort (overview_id)"
    cases }o--o| accounts : "LEFT JOIN: account_id=account_id"
    cases ||--o{ case_comments : "LEFT JOIN (comment_metrics): case_id=parent_id"
    cases ||--|| case_management : "grain: case_id"
    cases ||--o{ cases_history : "LEFT JOIN (history_metrics): case_id=case_id"
    cases }o--o| contacts : "LEFT JOIN: contact_id=contact_id"
    cases ||--o{ email_messages : "LEFT JOIN (email_metrics): case_id=parent_id"
    cases }o--o| groups : "LEFT JOIN: owner_id=group_id"
    cases }o--o| record_types : "LEFT JOIN: record_type_id=record_type_id"
    cases_history }o--|| case_management : "aggregates into case_history (case_id)"
    email_messages }o--|| case_management : "aggregates into email_messages (parent_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `accounts` | Curated Salesforce Accounts source-aligned data product (`cortex.sfdc.products.accounts`) | `Salesforce` | `case_management` |
| `case_comments` | Curated Salesforce Case Comments source-aligned data asset (`cortex.sfdc.products.cases`) | `Salesforce` | `case_management` |
| `case_management` | Consolidated Case Management intra-module table (`cortex.sfdc.products.case_management`) | `Salesforce` | `case_management_overview` |
| `cases` | Curated Salesforce Cases header source-aligned data asset (`cortex.sfdc.products.cases`) | `Salesforce` | `case_management` |
| `cases_history` | Curated Salesforce Case History source-aligned data asset (`cortex.sfdc.products.cases`) | `Salesforce` | `case_management` |
| `contacts` | Curated Salesforce Contacts source-aligned data product (`cortex.sfdc.products.contacts`) | `Salesforce` | `case_management` |
| `email_messages` | Curated Salesforce Case Email Messages source-aligned data asset (`cortex.sfdc.products.cases`) | `Salesforce` | `case_management` |
| `groups` | Curated Salesforce Groups and Queues source-aligned data asset (`cortex.sfdc.products.configuration`) | `Salesforce` | `case_management` |
| `record_types` | Curated Salesforce Record Types source-aligned data asset (`cortex.sfdc.products.configuration`) | `Salesforce` | `case_management` |
| `users` | Curated Salesforce Users source-aligned data asset (`cortex.sfdc.products.configuration`) | `Salesforce` | `case_management` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys
* **`case_management`**: Grain is strictly one row per Salesforce support case (`uniqueKeys: ["case_id"]`). One-to-many child records from `sfdc_cases.case_comments`, `sfdc_cases.cases_history`, and `sfdc_cases.email_messages` are pre-aggregated 1:1 by `case_id` in CTEs (`comment_metrics`, `history_metrics`, `email_metrics`) into both top-level scalar rollups and ordered `ARRAY<STRUCT<...>>` (`RECORD`) columns (`case_comments`, `case_history`, `email_messages`), preventing row fan-out while conditionally excluding `is_deleted = TRUE` child rows from business rollups.
* **`case_management_overview`**: Grain is one row per monthly support cohort (`uniqueKeys: ["overview_id"]`), where `overview_id` is a deterministic `TO_HEX(SHA256(TO_JSON_STRING(STRUCT(...))))` hash across `14` outcome-invariant case, owner ID, account, and monthly creation calendar dimensions (projecting `ANY_VALUE(case_owner_name) AS case_owner_name` outside `GROUP BY` and excluding `is_deleted = TRUE` cases) to expose `50` pre-aggregated KPI measures (including `num_of_responded_cases` and additive `total_*` numerators alongside all `avg_*` columns).

### B. Joins & Relationship Logic
* **Source-Aligned Product Composition & Queue/User Resolution**:
  * Joins `sfdc_cases.cases` (`FROM`) with `sfdc_accounts.accounts` (`account_id`), `sfdc_contacts.contacts` (`contact_id`), `sfdc_configuration.record_types` (`record_type_id`), and `sfdc_configuration.groups` (`owner_id = group_id`), resolving owner display names across both individual agents (`cases.owner_name`) and support queues (`owner_groups.name`), tightening `is_agent_assigned` to `STARTS_WITH(owner_id, '005')`, and providing an org-level corporate currency code fallback for accountless B2C cases.
* **Omnichannel First-Response, Awaiting-Reply & First Contact Resolution Logic**:
  * Joins `sfdc_configuration.users` on `case_comments.created_by_id = user_id` to restrict `first_published_comment_datestamp` and `agent_published_comment_count` to internal support agents (`user_type = 'Standard'`), excluding Customer Portal / Experience Cloud self-service comments.
  * Filters `outbound_email_count`, `first_outbound_email_datestamp`, and `last_outbound_email_datestamp` to external human outbound emails (`NOT incoming AND status != '5' AND is_externally_visible AND automation_type IS NULL`), excluding unsent Service Console drafts, Email-to-Case auto-responses, and internal-only emails.
  * Deduplicates `owner_change_count` on `DataType = 'EntityId'` (with timestamp fallback) and tracks human-to-human `agent_handoff_count` (`old_value LIKE '005%'`) separately from initial Queue intake (`old_value LIKE '00G%'`).
  * Detects `reopen_count` across `Field = 'STATUS'` transitions from closed statuses (`closed_status_values` plus statuses observed on `cases WHERE is_closed`) to open statuses, as well as transitions into `reopened_status_values`.
  * Flags `is_first_contact_resolved` when a closed, non-escalated case has zero reopens (`reopen_count = 0`), zero human-to-human agent handoffs (`agent_handoff_count = 0`), and exactly one external agent response touchpoint (`agent_published_comment_count + outbound_email_count = 1`).
* **Excluded Custom & Package Columns**: Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Materialization & Incremental Load Strategy
* **`case_management`** (`uniqueKeys: ["case_id"]`) is materialized as an `incremental` table partitioned monthly by `case_created_date` and clustered by `["is_case_closed", "case_priority", "case_owner_id"]`, using the `changed_cases` CTE across 1:1 dimension watermarks (`cases`, `accounts`, `contacts`, `record_types`, `groups`), active open cases, and independent `UNION DISTINCT` child branches (`case_comments` + `users`, `cases_history`, `email_messages`).
* **`case_management_overview`** (`uniqueKeys: ["overview_id"]`) is materialized by default as a `table` (`CREATE OR REPLACE TABLE` partitioned monthly by `case_created_date` and clustered by `["case_priority", "case_origin", "case_owner_id"]`), ensuring clean outcome-invariant monthly cohort recomputation without zombie-row accumulation. Customers who prefer a zero-storage reporting layer can override `materializationType: view` in `tableSettings` (`publish_config.js` automatically omits physical `partitionBy`/`clusterBy` clauses for views while preserving identical calculation logic and real-time cohort aggregation over `case_management`).

### D. ERP Source System Differences (ECC vs. S/4HANA)
* Not applicable. This data product is specific to **Salesforce (`sfdc`)** and uses unified definitions under `definitions/case_management.js` and `definitions/case_management_overview.js`.

### E. Configurable Company-Norm Thresholds (`table_settings.default.yaml` `filters`) & Calculations
All company-specific SLA targets, inactivity thresholds, and picklist classifications are parameterized via `filters` in `table_settings.default.yaml` (`case_management` configures all 9 SLA, stale-case, priority, and status filters; `case_management_overview` configures the 2 medium/low priority picklist arrays and references `is_high_priority_case` and precomputed SLA/stale boolean flags from `case_management`):
* **`stale_case_days_threshold`** (default `7`): Number of calendar days without any comment, email, or history update before an open case is flagged as `is_stale_open_case` and counted in `num_of_stale_open_cases`.
* **`first_response_sla_hours_threshold`** (default `24`): Maximum hours from case creation to first external agent response before a case is flagged as `is_first_response_sla_breached` and counted in `num_of_first_response_sla_breached_cases` / `first_response_sla_compliance_rate_percentage`.
* **`high_priority_resolution_sla_hours_threshold`** (default `24`) and **`resolution_sla_days_threshold`** (default `5`): Priority-tiered resolution SLA targets (hours for `high_priority_values`, `resolution_sla_days_threshold * 24` elapsed hours for standard priorities) used for `is_resolution_sla_breached`, `num_of_resolution_sla_breached_cases`, and `sla_compliance_rate_percentage`.
* **`high_priority_values`** (default `['HIGH', 'CRITICAL']` on `case_management`), **`medium_priority_values`** (default `['MEDIUM']` on `case_management_overview`), and **`low_priority_values`** (default `['LOW']` on `case_management_overview`): Uppercase priority picklist values used for `is_high_priority_case`, priority-tiered SLA evaluation, and `num_of_{open,closed}_{high,medium,low}_priority_cases`.
* **`escalated_status_values`** (default `['ESCALATED']`), **`closed_status_values`** (default `['CLOSED']`), **`reopened_status_values`** (default `['REOPENED']`), and **`waiting_on_customer_status_values`** (default `['WAITING ON CUSTOMER', 'PENDING CUSTOMER']`): Uppercase status picklist classifications used for `is_case_escalated`, `escalation_event_count`, `reopen_count`, `is_reopened_case`, and `is_waiting_on_customer`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 22.10.2026 | Release | Initial creation and validation of the Case Management Salesforce data product |
