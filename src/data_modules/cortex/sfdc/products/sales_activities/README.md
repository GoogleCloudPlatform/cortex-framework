# Sales Activities Data Product

The **Sales Activities** consumption data product provides a consolidated, analytics-ready view of Salesforce (`sfdc`) sales activities (`sales_activities`) together with a pre-aggregated rep-ranking, multi-channel activity cadence, buying-committee engagement, speed-to-lead SLA, and pipeline-exposure overview (`sales_activities_overview`).

## 1. Overview & Business Value

* **Purpose**: Unifies Salesforce calendar meetings (`events`) and action items (`tasks`) with commercial opportunities (`opportunities`), buying-committee contact roles (`opportunity_contact_roles`), prospective leads (`leads`), engaged contacts (`contacts`), customer accounts (`accounts`), calendar date dimensions, and corporate currency conversions (`dated_conversion_rates`, `currency_types`) into a unified reporting and analytical layer for ranking top vs. bottom sales performers, coaching rep activity execution and deal multi-threading, and auditing speed-to-lead SLAs.
* **Target Audience**: Sales Managers (managing Account Executives and Sales Development Representatives), Sales Operations / Revenue Operations (Sales Ops / RevOps) Executives, Account Executives (AEs), and Sales Development Representatives (SDRs).
* **Target Personas, Key Business Questions & Analytical Measures**:

#### A. Sales Manager: Ranking Top vs. Bottom Performers (Account Executives & SDRs)

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Sales Manager** | *"How do my Account Executives (AEs) rank from top to bottom on win rate, revenue generated per completed activity (`won_revenue_per_completed_activity`), and average touches required to close a won deal (`avg_activities_per_won_opportunity`)?"* | • `owner_name`, `opportunity_owner_id`, `total_won_opportunities_value`, `num_of_won_opportunities`, `opportunity_win_rate_percentage`, `won_revenue_per_completed_activity`, `avg_activities_per_opportunity`, `avg_activities_per_won_opportunity` (`sales_activities_overview`): Rep-level closed-won revenue, win rate (`%` of closed deals won), corporate-currency won revenue per completed touch (distinguishing high-leverage top performers from high-activity/low-yield reps), and average touches per won deal.<br/>• `opportunity_owner_name`, `activity_owner_name`, `is_activity_by_record_owner`, `is_opportunity_won`, `total_sale_amount_corporate_currency` (`sales_activities`): Activity-level attribution showing whether the record owner performed the touch directly (`is_activity_by_record_owner`) vs. an overlay specialist. |
| **Sales Manager** | *"Which reps are disciplined vs. negligent at working their assigned pipeline and lead queues (`opportunity_activity_coverage_percentage`, `lead_activity_coverage_percentage`), and who has the highest neglected or unworked pipeline exposure?"* | • `opportunity_activity_coverage_percentage`, `num_of_open_opportunities_without_activities`, `num_of_neglected_opportunities`, `total_unworked_open_opportunities_value`, `total_neglected_open_opportunities_value`, `num_of_owner_performed_opportunity_activities` (`sales_activities_overview`): Percentage of a rep's opportunities that have at least one completed activity, count and corporate-currency value of unworked and neglected deals, and count of touches executed directly by the opportunity owner.<br/>• `lead_activity_coverage_percentage`, `lead_conversion_rate_percentage`, `avg_activities_per_lead`, `avg_activities_per_converted_lead`, `avg_lead_response_days`, `avg_lead_task_days_to_complete`, `num_of_unworked_hot_leads` (`sales_activities_overview`): SDR ranking scorecard across lead coverage `%`, conversion rate `%`, touches per converted lead, speed-to-lead SLA, task turnaround SLA, and unworked `'Hot'` leads. |
| **Sales Manager** | *"Which reps consistently multi-thread across buying committees (`avg_contact_roles_per_opportunity`, `num_of_buying_committee_activities`) versus leaving open pipeline single-threaded or missing a Decision Maker?"* | • `avg_contact_roles_per_opportunity`, `num_of_buying_committee_activities`, `num_of_single_threaded_open_opportunities`, `total_single_threaded_open_opportunities_value`, `num_of_open_opportunities_missing_decision_maker`, `total_open_opportunities_missing_decision_maker_value` (`sales_activities_overview`): Rep-level average buying-committee size per deal, count of completed touches directly engaging registered buying-committee members, and corporate-currency pipeline exposure in single-threaded or Decision-Maker-missing open deals.<br/>• `is_engaged_contact_in_buying_committee`, `opportunity_contact_role_count`, `opportunity_has_decision_maker`, `opportunity_decision_maker_name`, `is_single_threaded_opportunity`, `opportunity_contact_roles` (`sales_activities`): Deal and activity-level buying-committee indicators and nested stakeholder roster. |

#### B. Sales Manager & AE/SDR Coaching: Deal Cadence, Overdue Follow-Ups & Weekly Execution

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Sales Manager** | *"Which open Commit or Best Case opportunities owned by my Sales Executives have exceeded our company inactivity threshold (`neglected_opportunity_days_threshold`, default `>7` days) without any sales activity?"* | • `is_neglected_opportunity`, `days_since_opportunity_last_activity`, `opportunity_last_activity_date`, `opportunity_owner_name`, `forecast_category_name` (`sales_activities`): Configurable deal-level inactivity indicator (`tableConfig.filters.neglected_opportunity_days_threshold`, default `7` days), elapsed days since last logged touch, and opportunity owner attribution.<br/>• `num_of_neglected_opportunities`, `total_neglected_open_opportunities_value` (`sales_activities_overview`): Count and corporate-currency pipeline exposure of neglected open opportunities. |
| **Sales Manager** | *"Which reps on my team are carrying overdue or high-priority tasks on open opportunities, and how many days past due are those tasks?"* | • `is_overdue_activity`, `days_overdue`, `is_high_priority`, `activity_priority`, `activity_status`, `activity_subject`, `activity_owner_name` (`sales_activities`): Activity-level overdue flag, days past due, priority flag, subject, and assigned rep.<br/>• `num_of_overdue_opportunity_activities`, `num_of_high_priority_opportunity_activities`, `num_of_opportunities_with_overdue_tasks`, `total_overdue_open_opportunities_value` (`sales_activities_overview`): Overdue and high-priority activity counts plus opportunity counts and corporate-currency value of overdue open deals. |
| **Account Executive (AE) / SDR** | *"What open tasks and scheduled meetings do I have due this week across my open deals and hot leads, and who are the contacts and buying-committee stakeholders?"* | • `activity_start_datestamp`, `activity_end_datestamp`, `activity_date`, `activity_end_date`, `event_location`, `contact_email`, `contact_phone`, `opportunity_name`, `lead_name`, `opportunity_contact_roles` (`sales_activities`): Scheduled timestamps, meeting location, direct contact phone/email, parent deal/lead context, and nested buying-committee roster. |

#### C. Sales Operations Executive: Multi-Channel Touch Mix, Call CTI Effectiveness, Speed-to-Lead & Pipeline Risk

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Sales Operations Executive** | *"What is our activity channel mix (Meetings vs. Calls vs. Emails vs. General Tasks) per rep, industry, and country across Won vs. Lost opportunities?"* | • `activity_type`, `activity_subtype`, `is_meeting_activity`, `is_call_activity`, `is_email_activity` (`sales_activities`): Granular activity channel classification (configurable via `call_activity_subtypes` and `email_activity_subtypes` in `table_settings.default.yaml`).<br/>• `num_of_opportunity_events`, `num_of_opportunity_tasks`, `num_of_opportunity_calls`, `num_of_opportunity_emails`, `num_of_activities_on_open_opportunities`, `num_of_activities_on_won_opportunities`, `num_of_activities_on_lost_opportunities` (`sales_activities_overview`): Channel-level activity counts and completed activity totals segmented by opportunity outcome. |
| **Sales Operations Executive** | *"How much total meeting time (`duration_in_minutes`) and CTI dialer talk time (`call_duration_in_seconds`) are reps investing in opportunities versus leads, and what are our call dispositions?"* | • `duration_in_minutes`, `is_all_day_event`, `call_type`, `call_disposition`, `call_duration_in_seconds`, `call_object` (`sales_activities`): Event duration in minutes and CTI dialer call type, outcome disposition, and duration in seconds.<br/>• `total_opportunity_event_duration_minutes`, `total_opportunity_call_duration_seconds`, `total_lead_event_duration_minutes`, `total_lead_call_duration_seconds` (`sales_activities_overview`): Aggregate meeting minutes and call seconds across opportunity and lead funnels. |
| **Sales Operations Executive / VP of Sales** | *"How much open pipeline dollar value is currently sitting in opportunities with zero logged activities, neglected cadence, single-threaded buying committees, missing Decision Makers, or overdue close dates?"* | • `total_sale_amount_corporate_currency`, `is_neglected_opportunity`, `is_overdue_opportunity`, `is_single_threaded_opportunity`, `opportunity_has_decision_maker`, `opportunity_has_overdue_task` (`sales_activities`): Corporate-currency deal amount and configurable deal risk flags.<br/>• `total_open_opportunities_value`, `total_unworked_open_opportunities_value`, `total_neglected_open_opportunities_value`, `total_overdue_open_opportunities_value`, `total_single_threaded_open_opportunities_value`, `total_open_opportunities_missing_decision_maker_value` (`sales_activities_overview`): Corporate-currency pipeline exposure across unworked, neglected, overdue, single-threaded, and Decision-Maker-missing open opportunities. |

## 2. Data Assets Catalog

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `sales_activities` | Consolidated Salesforce sales activities (Events and Tasks) enriched with channel classification, record-owner effort attribution, call center CTI telemetry, meeting duration, overdue and completion SLA velocity, engaged Contact details, Lead qualification context, Opportunity pipeline and buying-committee context, calendar dimensions, and corporate currency conversions. | `Salesforce` |
| `sales_activities_overview` | Pre-aggregated Salesforce sales activities, rep performance ranking, and pipeline hygiene overview across Opportunities and Leads by creation date, country, industry, and owner, providing win and conversion rates, activity efficiency, touch cadence, multi-channel activity mix, meeting and call time investment, SLA adherence, buying-committee coverage, corporate-currency revenue at risk, and lead conversion outreach KPIs. | `Salesforce` |

### Nested `RECORD` (`ARRAY<STRUCT>`) Structures in `sales_activities`

| Nested Column | Upstream Source Table(s) | Ordering | Struct Fields (`ARRAY<STRUCT<...>>`) |
| :--- | :--- | :--- | :--- |
| `opportunity_contact_roles` | `opportunity_contact_roles` | `COALESCE(is_primary, FALSE) DESC, created_date ASC, opportunity_contact_role_id ASC` | `opportunity_contact_role_id`, `contact_id`, `contact_name`, `role`, `is_primary`, `currency_iso_code`, `created_date`, `last_modified_date`, `is_deleted` (`9` fields) |

### Pre-Aggregated KPI Measures in `sales_activities_overview`

| Category | Measure Column | SQL Expression (`Opportunity` Branch / `Lead` Branch) | Description |
| :--- | :--- | :--- | :--- |
| **Opportunity Funnel & Activity Coverage** | `num_of_opportunities` | `COUNT(opportunity_id)` / `NULL` | Total count of opportunities created in the cohort. |
| **Opportunity Funnel & Activity Coverage** | `num_of_opportunities_with_activities` | `COUNTIF(completed_activity_count > 0)` / `NULL` | Count of opportunities with at least one completed sales activity. |
| **Opportunity Funnel & Activity Coverage** | `num_of_opportunities_without_activities` | `COUNTIF(completed_activity_count = 0)` / `NULL` | Count of opportunities with zero completed sales activities. |
| **Opportunity Funnel & Activity Coverage** | `num_of_open_opportunities_without_activities` | `COUNTIF(NOT is_opportunity_closed AND completed_activity_count = 0)` / `NULL` | Count of open opportunities with zero completed sales activities. |
| **Opportunity Funnel & Activity Coverage** | `num_of_opportunity_activities` | `SUM(completed_activity_count)` / `NULL` | Total count of completed sales activities linked to opportunities. |
| **Opportunity Funnel & Activity Coverage** | `num_of_activities_on_open_opportunities` | `SUM(IF(NOT is_opportunity_closed, completed_activity_count, 0))` / `NULL` | Count of completed sales activities linked to open opportunities. |
| **Opportunity Funnel & Activity Coverage** | `num_of_open_opportunities` | `COUNTIF(NOT is_opportunity_closed)` / `NULL` | Count of open opportunities in the cohort. |
| **Opportunity Funnel & Activity Coverage** | `num_of_activities_on_won_opportunities` | `SUM(IF(is_opportunity_closed AND is_opportunity_won, completed_activity_count, 0))` / `NULL` | Count of completed sales activities linked to closed-won opportunities. |
| **Opportunity Funnel & Activity Coverage** | `num_of_won_opportunities` | `COUNTIF(is_opportunity_closed AND is_opportunity_won)` / `NULL` | Count of closed-won opportunities in the cohort. |
| **Opportunity Funnel & Activity Coverage** | `num_of_activities_on_lost_opportunities` | `SUM(IF(is_opportunity_closed AND NOT is_opportunity_won, completed_activity_count, 0))` / `NULL` | Count of completed sales activities linked to closed-lost opportunities. |
| **Opportunity Funnel & Activity Coverage** | `num_of_lost_opportunities` | `COUNTIF(is_opportunity_closed AND NOT is_opportunity_won)` / `NULL` | Count of closed-lost opportunities in the cohort. |
| **Opportunity Cadence & Risk Counts** | `num_of_neglected_opportunities` | `COUNTIF(NOT is_opportunity_closed AND COALESCE(days_since_last_activity, age) > ${neglectedOpportunityDaysThreshold})` / `NULL` | Count of open opportunities exceeding the configured inactivity threshold (`neglected_opportunity_days_threshold`, default `7` days). |
| **Opportunity Cadence & Risk Counts** | `num_of_overdue_opportunities` | `COUNTIF(NOT is_opportunity_closed AND close_date < CURRENT_DATE())` / `NULL` | Count of open opportunities whose target close date is in the past. |
| **Opportunity Cadence & Risk Counts** | `num_of_opportunities_with_overdue_tasks` | `COUNTIF(has_overdue_task OR overdue_activity_count > 0)` / `NULL` | Count of opportunities carrying at least one overdue open task. |
| **Buying Committee (`opportunity_contact_roles`)** | `num_of_single_threaded_open_opportunities` | `COUNTIF(NOT is_opportunity_closed AND distinct_contact_count <= ${singleThreadedContactThreshold})` / `NULL` | Count of open opportunities at or below `single_threaded_contact_threshold` (default `1` distinct contact). |
| **Buying Committee (`opportunity_contact_roles`)** | `num_of_open_opportunities_missing_decision_maker` | `COUNTIF(NOT is_opportunity_closed AND NOT has_decision_maker_contact)` / `NULL` | Count of open opportunities lacking a configured `decision_maker_roles` contact role. |
| **Buying Committee (`opportunity_contact_roles`)** | `total_opportunity_contact_role_count` | `SUM(contact_role_count)` / `NULL` | Total count of active buying-committee contact roles across opportunities in the cohort. |
| **Buying Committee (`opportunity_contact_roles`)** | `avg_contact_roles_per_opportunity` | `AVG(contact_role_count)` / `NULL` | Average number of buying-committee contact roles linked per opportunity. |
| **Buying Committee (`opportunity_contact_roles`)** | `num_of_buying_committee_activities` | `SUM(buying_committee_activity_count)` / `NULL` | Count of completed opportunity activities where the engaged contact is a registered buying-committee member. |
| **Sales Manager AE Rep Ranking & Efficiency** | `num_of_owner_performed_opportunity_activities` | `SUM(owner_performed_activity_count)` / `NULL` | Count of completed opportunity activities executed directly by the opportunity record owner (`owner_id = opportunity_owner_id`). |
| **Sales Manager AE Rep Ranking & Efficiency** | `opportunity_win_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_closed AND is_won) * 100.0, COUNTIF(is_closed)), 2)` / `NULL` | Percentage of closed opportunities won (`0–100`) to rank AE closing effectiveness. |
| **Sales Manager AE Rep Ranking & Efficiency** | `opportunity_activity_coverage_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(completed_activity_count > 0) * 100.0, COUNT(opportunity_id)), 2)` / `NULL` | Percentage of opportunities with at least one completed activity (`0–100`) to rank pipeline follow-up discipline. |
| **Sales Manager AE Rep Ranking & Efficiency** | `avg_activities_per_opportunity` | `SAFE_DIVIDE(SUM(completed_activity_count), COUNT(opportunity_id))` / `NULL` | Average number of completed sales activities logged per opportunity. |
| **Sales Manager AE Rep Ranking & Efficiency** | `avg_activities_per_won_opportunity` | `SAFE_DIVIDE(SUM(IF(is_closed AND is_won, completed_activity_count, 0)), COUNTIF(is_closed AND is_won))` / `NULL` | Average number of completed sales activities per closed-won opportunity. |
| **Sales Manager AE Rep Ranking & Efficiency** | `won_revenue_per_completed_activity` | `SAFE_DIVIDE(SUM(IF(is_closed AND is_won, amount_corporate_currency, 0)), SUM(completed_activity_count))` / `NULL` | Closed-won corporate-currency revenue generated per completed sales activity (activity ROI efficiency). |
| **Opportunity Activity Channel Mix & SLA** | `num_of_open_opportunity_activities` | `SUM(open_activity_count)` / `NULL` | Total count of open or in-progress activities linked to opportunities. |
| **Opportunity Activity Channel Mix & SLA** | `num_of_overdue_opportunity_activities` | `SUM(overdue_activity_count)` / `NULL` | Total count of overdue open activities linked to opportunities. |
| **Opportunity Activity Channel Mix & SLA** | `num_of_high_priority_opportunity_activities` | `SUM(high_priority_activity_count)` / `NULL` | Total count of high-priority tasks linked to opportunities. |
| **Opportunity Activity Channel Mix & SLA** | `num_of_opportunity_events` | `SUM(completed_event_count)` / `NULL` | Total count of completed calendar meetings (`Event`) linked to opportunities. |
| **Opportunity Activity Channel Mix & SLA** | `num_of_opportunity_tasks` | `SUM(completed_task_count)` / `NULL` | Total count of completed tasks (`Task`) linked to opportunities. |
| **Opportunity Activity Channel Mix & SLA** | `num_of_opportunity_calls` | `SUM(completed_call_count)` / `NULL` | Total count of completed phone/CTI call activities linked to opportunities. |
| **Opportunity Activity Channel Mix & SLA** | `num_of_opportunity_emails` | `SUM(completed_email_count)` / `NULL` | Total count of completed email activities linked to opportunities. |
| **Opportunity Effort & Velocity** | `total_opportunity_event_duration_minutes` | `SUM(total_event_duration_minutes)` / `NULL` | Total duration in minutes of completed calendar meetings linked to opportunities. |
| **Opportunity Effort & Velocity** | `total_opportunity_call_duration_seconds` | `SUM(total_call_duration_seconds)` / `NULL` | Total duration in seconds of completed phone/CTI calls linked to opportunities. |
| **Opportunity Effort & Velocity** | `total_opportunity_task_days_to_complete` | `SUM(total_task_days_to_complete)` / `NULL` | Total number of calendar days elapsed to complete tasks across opportunities in the cohort. |
| **Opportunity Effort & Velocity** | `avg_opportunity_task_days_to_complete` | `SAFE_DIVIDE(SUM(total_task_days_to_complete), SUM(completed_with_days_count))` / `NULL` | Average number of calendar days required to complete tasks on opportunities. |
| **Corporate-Currency Pipeline Exposure** | `total_opportunities_value` | `SUM(amount_corporate_currency)` / `NULL` | Total corporate-currency sale value of all opportunities in the cohort. |
| **Corporate-Currency Pipeline Exposure** | `total_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed, amount_corporate_currency, 0))` / `NULL` | Total corporate-currency sale value of open opportunities in the cohort. |
| **Corporate-Currency Pipeline Exposure** | `total_won_opportunities_value` | `SUM(IF(is_opportunity_closed AND is_opportunity_won, amount_corporate_currency, 0))` / `NULL` | Total corporate-currency sale value of closed-won opportunities in the cohort. |
| **Corporate-Currency Pipeline Exposure** | `total_lost_opportunities_value` | `SUM(IF(is_opportunity_closed AND NOT is_opportunity_won, amount_corporate_currency, 0))` / `NULL` | Total corporate-currency sale value of closed-lost opportunities in the cohort. |
| **Corporate-Currency Pipeline Exposure** | `total_neglected_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed AND neglected, amount_corporate_currency, 0))` / `NULL` | Corporate-currency sale value of neglected open opportunities (`> neglected_opportunity_days_threshold` days without activity). |
| **Corporate-Currency Pipeline Exposure** | `total_overdue_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed AND close_date < CURRENT_DATE(), amount_corporate_currency, 0))` / `NULL` | Corporate-currency sale value of open opportunities past their target close date. |
| **Corporate-Currency Pipeline Exposure** | `total_unworked_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed AND completed_activity_count = 0, amount_corporate_currency, 0))` / `NULL` | Corporate-currency sale value of open opportunities with zero completed sales activities. |
| **Corporate-Currency Pipeline Exposure** | `total_single_threaded_open_opportunities_value` | `SUM(IF(NOT is_opportunity_closed AND distinct_contact_count <= ${singleThreadedContactThreshold}, amount_corporate_currency, 0))` / `NULL` | Corporate-currency sale value of open opportunities at or below `single_threaded_contact_threshold`. |
| **Corporate-Currency Pipeline Exposure** | `total_open_opportunities_missing_decision_maker_value` | `SUM(IF(NOT is_opportunity_closed AND NOT has_decision_maker_contact, amount_corporate_currency, 0))` / `NULL` | Corporate-currency sale value of open opportunities lacking a configured `decision_maker_roles` contact role. |
| **Lead Funnel & Activity Coverage** | `num_of_lead_activities` | `NULL` / `SUM(completed_activity_count)` | Total count of completed sales activities linked to leads (including pre-conversion touches on converted leads). |
| **Lead Funnel & Activity Coverage** | `num_of_leads` | `NULL` / `COUNT(lead_id)` | Total count of leads in the cohort. |
| **Lead Funnel & Activity Coverage** | `num_of_leads_with_activities` | `NULL` / `COUNTIF(completed_activity_count > 0)` | Count of leads with at least one completed sales activity. |
| **Lead Funnel & Activity Coverage** | `num_of_unworked_leads` | `NULL` / `COUNTIF(completed_activity_count = 0)` | Count of leads with zero completed sales activities. |
| **Lead Hygiene & Speed-to-Lead SLA** | `num_of_hot_leads` | `NULL` / `COUNTIF(UPPER(lead_rating) IN (${hotLeadRatings}))` | Count of high-priority leads matching `hot_lead_ratings` (default `['HOT']`). |
| **Lead Hygiene & Speed-to-Lead SLA** | `num_of_unworked_hot_leads` | `NULL` / `COUNTIF(UPPER(lead_rating) IN (${hotLeadRatings}) AND NOT is_lead_converted AND completed_activity_count = 0)` | Count of unconverted high-priority leads with zero completed sales activities. |
| **Lead Hygiene & Speed-to-Lead SLA** | `num_of_converted_leads` | `NULL` / `COUNTIF(is_lead_converted)` | Count of converted leads in the cohort. |
| **Lead Hygiene & Speed-to-Lead SLA** | `num_of_activities_for_converted_leads` | `NULL` / `SUM(IF(is_lead_converted, completed_activity_count, 0))` | Count of completed sales activities logged against converted leads. |
| **Lead Hygiene & Speed-to-Lead SLA** | `num_of_unqualified_leads` | `NULL` / `COUNTIF(UPPER(lead_status) IN (${unqualifiedLeadStatuses}))` | Count of unqualified leads matching `unqualified_lead_statuses` in the cohort. |
| **Lead Hygiene & Speed-to-Lead SLA** | `num_of_activities_for_unqualified_leads` | `NULL` / `SUM(IF(UPPER(lead_status) IN (${unqualifiedLeadStatuses}), completed_activity_count, 0))` | Count of completed sales activities logged against unqualified leads. |
| **Sales Manager SDR Rep Ranking & Efficiency** | `lead_conversion_rate_percentage` | `NULL` / `ROUND(SAFE_DIVIDE(COUNTIF(is_lead_converted) * 100.0, COUNT(lead_id)), 2)` | Percentage of leads converted to opportunities (`0–100`) to rank SDR qualification effectiveness. |
| **Sales Manager SDR Rep Ranking & Efficiency** | `lead_activity_coverage_percentage` | `NULL` / `ROUND(SAFE_DIVIDE(COUNTIF(completed_activity_count > 0) * 100.0, COUNT(lead_id)), 2)` | Percentage of leads with at least one completed activity (`0–100`) to rank SDR queue coverage discipline. |
| **Sales Manager SDR Rep Ranking & Efficiency** | `avg_activities_per_lead` | `NULL` / `SAFE_DIVIDE(SUM(completed_activity_count), COUNT(lead_id))` | Average number of completed sales activities logged per lead. |
| **Sales Manager SDR Rep Ranking & Efficiency** | `avg_activities_per_converted_lead` | `NULL` / `SAFE_DIVIDE(SUM(IF(is_lead_converted, completed_activity_count, 0)), COUNTIF(is_lead_converted))` | Average number of completed sales activities per converted lead. |
| **Lead Activity Channel Mix & SLA** | `num_of_open_lead_activities` | `NULL` / `SUM(open_activity_count)` | Total count of open or in-progress activities linked to leads. |
| **Lead Activity Channel Mix & SLA** | `num_of_overdue_lead_activities` | `NULL` / `SUM(overdue_activity_count)` | Total count of overdue open activities linked to leads. |
| **Lead Activity Channel Mix & SLA** | `num_of_high_priority_lead_activities` | `NULL` / `SUM(high_priority_activity_count)` | Total count of high-priority tasks linked to leads. |
| **Lead Activity Channel Mix & SLA** | `num_of_lead_events` | `NULL` / `SUM(completed_event_count)` | Total count of completed calendar meetings (`Event`) linked to leads. |
| **Lead Activity Channel Mix & SLA** | `num_of_lead_tasks` | `NULL` / `SUM(completed_task_count)` | Total count of completed tasks (`Task`) linked to leads. |
| **Lead Activity Channel Mix & SLA** | `num_of_lead_calls` | `NULL` / `SUM(completed_call_count)` | Total count of completed phone/CTI call activities linked to leads. |
| **Lead Activity Channel Mix & SLA** | `num_of_lead_emails` | `NULL` / `SUM(completed_email_count)` | Total count of completed email activities linked to leads. |
| **Lead Effort & Speed-to-Lead Velocity** | `total_lead_event_duration_minutes` | `NULL` / `SUM(total_event_duration_minutes)` | Total duration in minutes of completed calendar meetings linked to leads. |
| **Lead Effort & Speed-to-Lead Velocity** | `total_lead_call_duration_seconds` | `NULL` / `SUM(total_call_duration_seconds)` | Total duration in seconds of completed phone/CTI calls linked to leads. |
| **Lead Effort & Speed-to-Lead Velocity** | `total_lead_task_days_to_complete` | `NULL` / `SUM(total_task_days_to_complete)` | Total number of calendar days elapsed to complete tasks across leads in the cohort. |
| **Lead Effort & Speed-to-Lead Velocity** | `avg_lead_task_days_to_complete` | `NULL` / `SAFE_DIVIDE(SUM(total_task_days_to_complete), SUM(completed_with_days_count))` | Average number of calendar days required to complete tasks on leads. |
| **Lead Effort & Speed-to-Lead Velocity** | `total_lead_response_days` | `NULL` / `SUM(first_lead_response_days)` | Total number of calendar days from lead creation to first outreach activity across leads in the cohort. |
| **Lead Effort & Speed-to-Lead Velocity** | `avg_lead_response_days` | `NULL` / `AVG(first_lead_response_days)` | Average number of calendar days from lead creation to first outreach activity. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    accounts {
        STRING account_id PK
        STRING owner_id
        STRING industry
        STRING billing_country
    }
    contacts {
        STRING contact_id PK
        STRING account_id FK
        STRING owner_id FK
        STRING title
        STRING department
    }
    currency_types {
        STRING currency_type_id PK
        STRING iso_code FK
        BOOL is_active
    }
    dated_conversion_rates {
        STRING dated_conversion_rate_id PK
        STRING iso_code FK
        DATE start_date
        DATE next_start_date
    }
    events {
        STRING event_id PK
        STRING account_id FK
        STRING who_id FK
        STRING what_id FK
        STRING owner_id FK
        DATE activity_date
        TIMESTAMP created_date
    }
    leads {
        STRING lead_id PK
        STRING owner_id FK
        STRING converted_account_id FK
        STRING converted_contact_id FK
        STRING converted_opportunity_id FK
        TIMESTAMP created_date
    }
    opportunities {
        STRING opportunity_id PK
        STRING account_id FK
        STRING contact_id FK
        STRING owner_id FK
        STRING currency_iso_code FK
        DATE close_date
        TIMESTAMP created_date
    }
    opportunity_contact_roles {
        STRING opportunity_contact_role_id PK
        STRING opportunity_id FK
        STRING contact_id FK
        STRING role
        BOOL is_primary
    }
    sales_activities {
        STRING activity_id PK "from events.event_id UNION ALL tasks.task_id"
        STRING account_id FK
        STRING opportunity_id FK
        STRING lead_id FK
        STRING contact_id FK
        STRING owner_id
        STRING activity_type
        STRING activity_subtype
        RECORD opportunity_contact_roles "from opportunity_contact_roles"
    }
    sales_activities_overview {
        STRING overview_id PK "SHA-256 cohort surrogate key"
        STRING source_list "Opportunity | Lead"
        STRING country
        STRING industry
        STRING owner_name
        DATE created_date
        INT64 num_of_opportunities
        INT64 num_of_leads
        NUMERIC total_open_opportunities_value
    }
    tasks {
        STRING task_id PK
        STRING account_id FK
        STRING who_id FK
        STRING what_id FK
        STRING owner_id FK
        DATE activity_date
        TIMESTAMP created_date
    }

    contacts }o--o| accounts : "LEFT JOIN: account_id=account_id"
    contacts ||--o{ opportunity_contact_roles : "contact_id=contact_id"
    events }o--o| contacts : "LEFT JOIN: who_id=contact_id"
    events }o--o| leads : "LEFT JOIN: who_id=lead_id"
    events }o--o| opportunities : "LEFT JOIN: what_id=opportunity_id"
    events ||--|| sales_activities : "UNION ALL grain: activity_id"
    leads }o--|| sales_activities_overview : "aggregates into Lead branch"
    opportunities }o--o| accounts : "LEFT JOIN: account_id=account_id"
    opportunities }o--o| currency_types : "LEFT JOIN: currency_iso_code=iso_code"
    opportunities }o--o{ dated_conversion_rates : "LEFT JOIN: currency_iso_code=iso_code"
    opportunities ||--o{ opportunity_contact_roles : "LEFT JOIN (contact_role_metrics): opportunity_id=opportunity_id"
    opportunities }o--|| sales_activities_overview : "aggregates into Opportunity branch"
    opportunity_contact_roles }o--|| sales_activities : "aggregates into opportunity_contact_roles (opportunity_id)"
    opportunity_contact_roles }o--|| sales_activities_overview : "pre-aggregates 1:1 by opportunity_id"
    sales_activities }o--o| sales_activities_overview : "pre-aggregates 1:1 by opportunity_id / lead_id"
    tasks }o--o| contacts : "LEFT JOIN: who_id=contact_id"
    tasks }o--o| leads : "LEFT JOIN: who_id=lead_id"
    tasks }o--o| opportunities : "LEFT JOIN: what_id=opportunity_id"
    tasks ||--|| sales_activities : "UNION ALL grain: activity_id"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `accounts` | Curated Salesforce Accounts source-aligned data product (`cortex.sfdc.products.accounts`) | `Salesforce` | `sales_activities`, `sales_activities_overview` |
| `contacts` | Curated Salesforce Contacts source-aligned data product (`cortex.sfdc.products.contacts`) | `Salesforce` | `sales_activities` |
| `currency_types` | Active & Corporate Currency Types source-aligned data product (`cortex.sfdc.products.currency_and_conversion`) | `Salesforce` | `sales_activities` |
| `dated_conversion_rates` | Dated Currency Conversion Rates source-aligned data product (`cortex.sfdc.products.currency_and_conversion`) | `Salesforce` | `sales_activities` |
| `events` | Curated Salesforce Calendar Events source-aligned data asset (`cortex.sfdc.products.activities`) | `Salesforce` | `sales_activities` |
| `leads` | Curated Salesforce Leads source-aligned data product (`cortex.sfdc.products.leads`) | `Salesforce` | `sales_activities`, `sales_activities_overview` |
| `opportunities` | Curated Salesforce Opportunities header data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `sales_activities`, `sales_activities_overview` |
| `opportunity_contact_roles` | Curated Opportunity Buying-Committee Contact Roles data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `sales_activities`, `sales_activities_overview` |
| `sales_activities` | Consolidated Sales Activities intra-module table (`cortex.sfdc.products.sales_activities`) | `Salesforce` | `sales_activities_overview` |
| `tasks` | Curated Salesforce Tasks source-aligned data asset (`cortex.sfdc.products.activities`) | `Salesforce` | `sales_activities` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys
* **`sales_activities`**: Grain is strictly one row per Salesforce activity record (`uniqueKeys: ["activity_id"]`), formed by a schema-aligned `UNION ALL` of `sfdc_activities.events` (`activity_type = 'Event'`) and `sfdc_activities.tasks` (`activity_type = 'Task'`). One-to-many buying-committee roles (`sfdc_opportunities.opportunity_contact_roles`) are pre-aggregated 1:1 by `opportunity_id` in the `contact_role_metrics` CTE into scalar buying-committee indicators and the nested `opportunity_contact_roles` `ARRAY<STRUCT<...>>` (`RECORD`) column, preventing row fan-out.
* **`sales_activities_overview`**: Grain is one row per monthly analytical funnel cohort (`uniqueKeys: ["overview_id"]`, a deterministic SHA-256 hash over the 9 cohort dimensions `source_list`, `country`, `industry`, `opportunity_owner_id`, `lead_owner_id`, `created_date` truncated to `MONTH`, `created_month`, `created_quarter`, `created_year`, with `ANY_VALUE(owner_name)` projected as a descriptive attribute), combining an `'Opportunity'` branch and a `'Lead'` branch via `UNION ALL`. Child activities (`opportunity_activity_metrics`, `lead_activity_metrics` from intra-module `sales_activities`) and buying-committee roles (`opportunity_contact_role_metrics`) are pre-aggregated 1:1 by `opportunity_id` and `lead_id` (excluding soft-deleted child records in counts/sums while retaining `MAX(source_last_updated_at)` across all records) **before** joining to `opportunity_pipeline_base` and `lead_funnel_base`.

### B. Joins & Relationship Logic
* **Polymorphic `what_id` and `who_id` Resolution**:
  * In Salesforce, `what_id` links an activity to a commercial object (`Opportunity` when `what_id LIKE '006%'`, `Account` when `what_id LIKE '001%'`, `Case` when `what_id LIKE '500%'`, `Campaign` when `what_id LIKE '701%'`), while `who_id` links an activity to a person (`Lead` when `who_id LIKE '00Q%'`, `Contact` when `who_id LIKE '003%'`).
  * `sales_activities` performs `LEFT JOIN`s from `activities` to `sfdc_opportunities.opportunities` (`what_id = opportunity_id`), `sfdc_leads.leads` (`who_id = lead_id`), and `sfdc_contacts.contacts` (`who_id = contact_id`), resolving parent account context across `COALESCE(activities.account_id, opportunities.account_id, contacts.account_id, leads.converted_account_id)`.
* **Buying-Committee Membership & Direct Owner Effort Attribution (`contact_role_metrics` CTE)**:
  * Aggregates `sfdc_opportunities.opportunity_contact_roles` per `opportunity_id` to compute `opportunity_contact_role_count`, `opportunity_has_decision_maker`, `opportunity_decision_maker_name`, `is_single_threaded_opportunity`, and the ordered `opportunity_contact_roles` array.
  * Evaluates `is_engaged_contact_in_buying_committee` by checking whether `contacts.contact_id` matches `opportunities.contact_id` or appears in `UNNEST(contact_role_metrics.role_contact_ids)`, and `is_activity_by_record_owner` (`COALESCE(activities.owner_id = opportunities.owner_id, activities.owner_id = leads.owner_id, FALSE)`) to separate direct AE/SDR record-owner effort from specialist/overlay touches.
* **Converted-Lead Contact Fallback (`includes/sfdc_lead_conversion.js`)**:
  * For Contact-linked activities (`activities.lead_id IS NULL AND activities.contact_id IS NOT NULL`), `sales_activities` joins the encapsulated `converted_leads_by_contact` CTE (which hides internal deduplication, windowing, bound resolution, and monotonic smoothing sub-CTEs inside a single top-level CTE). Same-day conversions per `(converted_contact_id, converted_date)` deterministically pick the earliest-created surviving Lead (`created_date ASC, lead_id ASC`) and project `winner.lead_created_datestamp` as `lead_created_datestamp`.
  * `buildConvertedContactActivityPredicate` enforces a polymorphic `what_id` filter (`NULL`, `converted_account_id`, or pre-conversion `converted_opportunity_id` created strictly before `opportunities.created_date`, preserved via `dimension_watermarks.raw_opportunity_created_date` even when the converted Opportunity is soft-deleted), a UTC lower bound (`>= lead_created_datestamp` with `>= 2`-day backdated migration tolerance when `converted_date < DATE_SUB(DATE(lead_created_datestamp), INTERVAL 1 DAY)` and a `LEAST(DATE(lead_created_datestamp), converted_date)` fallback when `activity_created_datestamp IS NULL`), and a unified `36`-hour (`D+1 12:00 UTC`, UTC-12 end of calendar date `D`) upper bound across both dated `(prev_converted_date, converted_date]` and monotonic undated `[prev_conversion_window_end_ts, conversion_window_end_ts)` windows.
  * **Timezone Ambiguity (`Lead.ConvertedDate`)**: Because Salesforce stores `Lead.ConvertedDate` as a `DATE` without timezone metadata, `D-1 UTC` APAC morning repeat Leads (created before `D 00:00 UTC` on local date `D`) fall back to the `D+1 12:00 UTC` bound for the prior Lead, whereas concurrent Americas repeat Leads created on day `D` morning UTC (within `[D 00:00 UTC, D+1 12:00 UTC)`) can truncate the earlier Lead's undated window to the newer Lead's `created_date`.
* **Excluded Custom & Package Columns**: Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Materialization Strategy & Nested `RECORD` (`ARRAY<STRUCT>`) Materialization
* `sales_activities` is materialized by default as an `incremental` table (partitioned by `activity_created_date` at `MONTH` grain), while `sales_activities_overview` is materialized by default as a `table` (`CREATE OR REPLACE TABLE` partitioned by `created_date` at `MONTH` grain) so cohort counts, rates, and vacated soft-deleted cohorts recompute cleanly on every run without leaving zero-count zombie rows. Customers who prefer a zero-storage reporting layer can override `materializationType: view` in `tableSettings` (`publish_config.js` automatically omits physical `partitionBy`/`clusterBy` clauses for views while preserving identical calculation logic and real-time `CURRENT_DATE()` evaluation).
* **BigQuery `MERGE` Compatibility with Nested `ARRAY<STRUCT>` Columns**: `sales_activities` uses a scalar `uniqueKeys: ["activity_id"]` key and avoids `SELECT DISTINCT` or `GROUP BY` on the outer query, allowing BigQuery `MERGE` to update and insert the `opportunity_contact_roles` `ARRAY<STRUCT>` column deterministically.
* **Full-Array & Cohort Re-Aggregation on Delta Updates**: Each incremental `MERGE` run recomputes only the deduplicated `activity_id` set in `changed_activities`, covering:
  * activities updated at or after the target table's latest `source_last_updated_at` minus a 30-minute late-arrival lookback window;
  * currently open Salesforce activities, refreshing `is_overdue_activity` and `days_overdue`;
  * activities recorded as open in the existing `sales_activities` table so scheduled `Event` rows transition to `Completed` once their end time passes;
  * activities linked to open opportunities whose recomputed `days_since_opportunity_last_activity`, `is_neglected_opportunity`, `is_overdue_opportunity`, or `currency_conversion_date` values differ from the stored target row, or to updated opportunities, buying-committee contact roles, leads, contacts, accounts, or currency rates; and
  * Contact-fallback eviction and sibling reconciliation scoped strictly to changed Leads via `${ctx.self()}`: direct Lead eviction (`existing_lead_activities.lead_id = leads.lead_id`) clears or re-evaluates stale `lead_id` attribution when a Lead unconverts, soft-deletes, or changes `converted_contact_id`, and changed-Lead-scoped prior-Contact sibling reconciliation (`STARTS_WITH(existing_contact_activities.who_id, '003')` with `leads.converted_contact_id IS DISTINCT FROM existing_contact_activities.who_id`, collapsed to distinct `prior_contacts` before joining `activities`) re-evaluates all Contact-fallback activities on that Lead's former Contact (`activities.contact_id = prior_contacts.prior_contact_id`) so unblocked sibling Leads claim them cleanly without scanning unrelated history. Rare admin `ConvertedContactId` reassignments on a shadowing Lead with no prior Contact-fallback (`003%`) activities in `sales_activities` (including zero-activity or direct-`00Q`-activity-only Leads) require a full refresh (`--full-refresh`).
  `changed_opportunities` derives the affected `opportunity_id` keys from `activities INNER JOIN changed_activities` to scope `contact_role_metrics`, while `GREATEST(...) AS source_last_updated_at` retains the latest update timestamp across all linked upstream records (including soft-deleted dimensions) before rolling up into `sales_activities_overview`.

### D. ERP Source System Differences (ECC vs. S/4HANA)
* Not applicable. This data product is specific to **Salesforce (`sfdc`)** and uses unified definitions under `definitions/sales_activities.js` and `definitions/sales_activities_overview.js`.

### E. Configurable Company-Norm Thresholds (`table_settings.default.yaml` `filters`) & Calculations
All company-specific inactivity cadences, buying-committee thresholds, and picklist classifications are parameterized via `filters` in `table_settings.default.yaml` (and overridable per customer in `config.yaml` `tableSettings` / `inlineTableSettings`):
* **`neglected_opportunity_days_threshold`** (default `7`): Number of calendar days without activity before an open opportunity is flagged as `is_neglected_opportunity` and counted in `num_of_neglected_opportunities` / `total_neglected_open_opportunities_value`.
* **`single_threaded_contact_threshold`** (default `1`): Maximum distinct buying-committee contact count (`<= threshold`) for an open opportunity to be flagged as `is_single_threaded_opportunity` and counted in `num_of_single_threaded_open_opportunities` / `total_single_threaded_open_opportunities_value`.
* **`decision_maker_roles`** (default `['DECISION MAKER', 'ECONOMIC BUYER', 'ECONOMIC DECISION MAKER', 'EXECUTIVE SPONSOR']`): Uppercase contact role titles classified as Decision Makers (`opportunity_has_decision_maker`, `opportunity_decision_maker_name`, `num_of_open_opportunities_missing_decision_maker`, `total_open_opportunities_missing_decision_maker_value`).
* **`call_activity_subtypes`** (default `['call']`) and **`email_activity_subtypes`** (default `['email', 'listemail']`): Lowercase `activity_subtype` values classified as `is_call_activity` and `is_email_activity`.
* **`completed_activity_statuses`** (default `['COMPLETED']`): Uppercase task status values classified as completed in `sales_activities_overview` (`UPPER(COALESCE(activity_status, '')) IN (...)`).
* **`hot_lead_ratings`** (default `['HOT']`) and **`unqualified_lead_statuses`** (default `['UNQUALIFIED']`): Uppercase lead rating and status values used for `num_of_hot_leads`, `num_of_unworked_hot_leads`, `num_of_unqualified_leads`, and `num_of_activities_for_unqualified_leads`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 22.10.2026 | Release | Initial creation and validation of the Sales Activities Salesforce data product |
