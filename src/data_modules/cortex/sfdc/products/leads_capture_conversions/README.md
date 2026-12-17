# Leads Capture & Conversions Data Product

The **Leads Capture & Conversions** consumption data product provides a consolidated, analytics-ready view of the Salesforce (`sfdc`) lead capture, speed-to-lead SLA compliance, multi-channel outreach cadence, buying-committee handoff, and converted commercial opportunity pipeline (`leads_capture_conversions`), together with a pre-aggregated funnel conversion, SDR/AE performer ranking, outreach activity mix, and converted pipeline ROI cohort overview (`leads_capture_conversions_overview`).

## 1. Overview & Business Value

* **Purpose**: Combines prospective customer leads (`leads`), multi-channel outreach activities (`events` and `tasks`), converted customer accounts (`accounts`), converted contacts (`contacts`), converted commercial opportunities (`opportunities`), buying-committee contact roles on converted deals (`opportunity_contact_roles`), record types (`record_types`), and corporate currency conversions (`dated_conversion_rates`, `currency_types`) into a unified reporting and analytical layer.
* **Target Audience**: Sales Development Representatives (SDRs / BDRs), Account Executives (AEs), Sales Managers (SDR & AE Managers), Senior Sales & Marketing Leadership (CROs, CMOs, VPs of Sales & Demand Generation), and Revenue Operations (RevOps).
* **Target Personas, Key Business Questions & Analytical Measures**:

#### A. Lead Capture Hygiene, Speed-to-Lead SLA & Multi-Channel Outreach (`lead_activities`)

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Sales Development Rep (SDR / BDR)** | *"Which of my open or hot inbound leads have not been viewed (`is_unread_by_owner`), have breached our 24-hour response SLA, or are neglected (>7 days without outreach)?"* | • `is_unread_by_owner`, `is_hot_lead`, `is_within_response_sla`, `lead_response_time_hours`, `lead_response_time_days`, `is_neglected_lead`, `days_since_lead_last_activity` (`leads_capture_conversions`): Lead-level unread, warmth, SLA compliance, and neglect indicators.<br/>• `num_of_unread_leads`, `num_of_unworked_hot_leads`, `num_of_neglected_leads`, `num_of_leads_breaching_response_sla` (`leads_capture_conversions_overview`): Cohort counts of unread, unworked hot, neglected, and SLA-breaching leads. |
| **SDR Manager / Inside Sales Manager** | *"Who are my top and bottom performing SDRs by lead conversion rate, speed-to-lead SLA compliance, outreach coverage, and completed call/email/meeting volume?"* | • `lead_owner_id`, `lead_owner_name`, `lead_conversion_rate_percentage`, `lead_to_opportunity_rate_percentage`, `lead_sla_compliance_percentage`, `avg_lead_response_hours`, `lead_activity_coverage_percentage`, `avg_activities_per_lead`, `avg_activities_per_converted_lead`, `num_of_owner_performed_lead_activities` (`leads_capture_conversions_overview`): Rep-level conversion efficiency, SLA compliance, and outreach intensity.<br/>• `lead_activities` (`leads_capture_conversions`): Full chronological `ARRAY<STRUCT>` of active calls, emails, tasks, and meetings per lead. |
| **Demand Gen / Marketing Operations** | *"How many outreach touches are wasted on unqualified leads across acquisition channels (`lead_source`), and what is our average conversion cycle length?"* | • `is_unqualified_lead`, `lead_conversion_cycle_days`, `activity_count` (`leads_capture_conversions`): Disqualification flag, conversion velocity, and touch count.<br/>• `num_of_unqualified_leads`, `num_of_activities_for_unqualified_leads`, `total_lead_conversion_cycle_days`, `avg_lead_conversion_cycle_days` (`leads_capture_conversions_overview`): Wasted outreach touches on disqualified leads and average days to convert. |

#### B. Buying-Committee Handoff & Multi-Threading on Converted Opportunities (`opportunity_contact_roles`)

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **Account Executive (AE) / Sales Manager** | *"When a lead converts into an opportunity, is the converted contact actually added to the buying committee (`opportunity_contact_roles`), or is the deal single-threaded and missing a Decision Maker?"* | • `is_converted_contact_in_buying_committee`, `opportunity_contact_role_count`, `opportunity_distinct_contact_count`, `opportunity_has_decision_maker`, `opportunity_decision_maker_name`, `is_single_threaded_opportunity`, `opportunity_contact_roles` (`leads_capture_conversions`): Deal-level buying-committee handoff and multi-threading indicators plus the nested `ARRAY<STRUCT>` of contact roles.<br/>• `num_of_converted_contacts_in_buying_committee`, `num_of_converted_opportunities_with_decision_maker`, `num_of_converted_opportunities_missing_decision_maker`, `num_of_single_threaded_converted_opportunities`, `total_converted_opportunity_contact_roles`, `avg_contact_roles_per_converted_opportunity` (`leads_capture_conversions_overview`): Cohort handoff hygiene and stakeholder depth KPIs. |

#### C. Full-Funnel Lead-to-Revenue ROI & Converted Pipeline Yield

| Target Persona | Key Business Question | Measures & Fields Made Available (`column`: description) |
| :--- | :--- | :--- |
| **CRO / CMO / VP of Sales** | *"Which lead sources, industries, and regions generate the highest converted pipeline value, Closed Won revenue, and won revenue per captured lead?"* | • `total_sale_amount_corporate_currency`, `opportunity_expected_value_corporate_currency`, `is_opportunity_closed`, `is_opportunity_won` (`leads_capture_conversions`): Corporate-currency deal value, probability-weighted expected revenue, and outcome flags.<br/>• `total_converted_opportunities_value`, `total_open_converted_opportunities_value`, `total_won_converted_opportunities_value`, `total_lost_converted_opportunities_value`, `total_converted_expected_value`, `lead_to_won_rate_percentage`, `converted_opportunity_win_rate_percentage`, `won_revenue_per_lead`, `won_revenue_per_converted_lead`, `won_revenue_per_completed_activity` (`leads_capture_conversions_overview`): Full-funnel revenue yield and unit economics. |

## 2. Data Assets Catalog

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `leads_capture_conversions` | Consolidated Salesforce lead capture and conversion grain model (`143` columns, `uniqueKeys: ["lead_id"]`) combining lead firmographics, qualification status, speed-to-lead response SLA metrics, multi-channel outreach activity rollups (including pre-conversion activities reparented by `convertLead()`), converted account and contact profiles, converted opportunity commercial attributes, buying-committee handoff metrics, nested `lead_activities` and `opportunity_contact_roles` `ARRAY<STRUCT>` fields, calendar dimensions, and corporate currency conversions. | `Salesforce` |
| `leads_capture_conversions_overview` | Pre-aggregated Salesforce lead capture and conversion cohort overview (`83` columns: `1` surrogate key `overview_id`, `12` creation-time outcome-invariant monthly cohort dimensions, `68` KPI measures including additive numerators and deduplicated converted-opportunity measures, `2` audit columns) providing lead funnel volume, speed-to-lead SLA compliance, SDR/AE performer ranking ratios, multi-channel outreach counts, buying-committee handoff coverage, and converted opportunity pipeline and Closed Won revenue measures. | `Salesforce` |

### Nested `RECORD` (`ARRAY<STRUCT>`) Structures

| Nested Column | Upstream Source Table(s) | Ordering | Struct Fields (`ARRAY<STRUCT<...>>`) |
| :--- | :--- | :--- | :--- |
| `lead_activities` | `events`, `tasks` (`sfdc_activities`) | `IF(activity_date IS NULL, 1, 0) ASC, activity_date ASC, activity_created_datestamp ASC, activity_id ASC` | `activity_id`, `activity_type`, `activity_subtype`, `owner_id`, `activity_owner_name`, `activity_owner_username`, `is_activity_by_lead_owner`, `activity_priority`, `is_high_priority`, `activity_status`, `is_activity_closed`, `is_call_activity`, `is_email_activity`, `is_overdue_task`, `activity_date`, `activity_end_date`, `activity_start_datestamp`, `activity_end_datestamp`, `activity_completed_datestamp`, `activity_created_datestamp`, `activity_subject`, `duration_in_minutes`, `call_type`, `call_disposition`, `call_duration_in_seconds`, `task_days_to_complete`, `is_deleted` (`27` fields) |
| `opportunity_contact_roles` | `opportunity_contact_roles` (`sfdc_opportunities`) | `COALESCE(is_primary, FALSE) DESC, created_date ASC, opportunity_contact_role_id ASC` | `opportunity_contact_role_id`, `contact_id`, `contact_name`, `role`, `is_primary`, `currency_iso_code`, `created_date`, `last_modified_date`, `is_deleted` (`9` fields) |

### Pre-Aggregated KPI Measures (SQL Derivations)

| Category | Measure Column | SQL Expression (`FROM leads_capture_conversions`) | Description |
| :--- | :--- | :--- | :--- |
| **Core Funnel & Capture Hygiene** | `num_of_leads` | `COUNT(lead_id)` | Total count of active (`NOT is_deleted`) leads in the cohort. |
| **Core Funnel & Capture Hygiene** | `num_of_converted_leads` | `COUNTIF(is_converted)` | Total count of converted leads. |
| **Core Funnel & Capture Hygiene** | `num_of_open_leads` | `COUNTIF(NOT is_converted)` | Total count of unconverted leads. |
| **Core Funnel & Capture Hygiene** | `num_of_unread_leads` | `COUNTIF(is_unread_by_owner)` | Count of leads not yet viewed by their assigned owner. |
| **Core Funnel & Capture Hygiene** | `num_of_hot_leads` | `COUNTIF(is_hot_lead)` | Count of leads rated as hot (`filters.hot_lead_ratings`). |
| **Core Funnel & Capture Hygiene** | `num_of_unworked_hot_leads` | `COUNTIF(is_hot_lead AND completed_activity_count = 0)` | Count of hot leads with zero completed outreach activities. |
| **Core Funnel & Capture Hygiene** | `num_of_unqualified_leads` | `COUNTIF(is_unqualified_lead)` | Count of leads with an unqualified status (`filters.unqualified_lead_statuses`). |
| **Core Funnel & Capture Hygiene** | `num_of_neglected_leads` | `COUNTIF(is_neglected_lead)` | Count of active open leads exceeding `filters.neglected_lead_days_threshold` days without outreach. |
| **Core Funnel & Capture Hygiene** | `num_of_leads_with_activities` | `COUNTIF(activity_count > 0)` | Count of leads touched by at least one outreach activity. |
| **Core Funnel & Capture Hygiene** | `num_of_converted_leads_with_activities` | `COUNTIF(is_converted AND activity_count > 0)` | Count of converted leads touched by at least one outreach activity. |
| **Core Funnel & Capture Hygiene** | `num_of_leads_without_activities` | `COUNTIF(activity_count = 0)` | Count of leads with zero logged outreach activities. |
| **Core Funnel & Capture Hygiene** | `num_of_leads_with_overdue_tasks` | `COUNTIF(overdue_activity_count > 0)` | Count of leads carrying at least one overdue open task. |
| **Speed-to-Lead SLA & Velocity** | `num_of_leads_within_response_sla` | `COUNTIF(is_within_response_sla)` | Count of leads whose first completed outreach occurred within `filters.sla_response_hours_threshold` hours. |
| **Speed-to-Lead SLA & Velocity** | `num_of_leads_breaching_response_sla` | `COUNTIF(is_within_response_sla IS FALSE)` | Count of leads whose first completed outreach or open uncontacted age exceeded the SLA threshold. |
| **Speed-to-Lead SLA & Velocity** | `lead_sla_compliance_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_within_response_sla), NULLIF(COUNTIF(is_within_response_sla IS NOT NULL), 0)) * 100, 2)` | Percentage of SLA-eligible leads meeting the speed-to-lead SLA. |
| **Speed-to-Lead SLA & Velocity** | `total_lead_response_hours` | `COALESCE(ROUND(SUM(lead_response_time_hours), 2), 0)` | Additive sum of elapsed hours from lead creation to first completed outreach activity. |
| **Speed-to-Lead SLA & Velocity** | `avg_lead_response_hours` | `ROUND(AVG(lead_response_time_hours), 2)` | Average elapsed hours from lead creation to first completed outreach activity. |
| **Speed-to-Lead SLA & Velocity** | `total_lead_response_days` | `COALESCE(SUM(lead_response_time_days), 0)` | Additive sum of elapsed calendar days from lead creation to first completed outreach activity. |
| **Speed-to-Lead SLA & Velocity** | `avg_lead_response_days` | `ROUND(AVG(lead_response_time_days), 2)` | Average elapsed calendar days from lead creation to first completed outreach activity. |
| **Speed-to-Lead SLA & Velocity** | `total_lead_conversion_cycle_days` | `COALESCE(SUM(lead_conversion_cycle_days), 0)` | Additive sum of calendar days from lead creation to conversion. |
| **Speed-to-Lead SLA & Velocity** | `avg_lead_conversion_cycle_days` | `ROUND(AVG(lead_conversion_cycle_days), 2)` | Average calendar days from lead creation to conversion. |
| **Speed-to-Lead SLA & Velocity** | `total_open_lead_age_days` | `COALESCE(SUM(IF(NOT is_converted, lead_age_days, 0)), 0)` | Additive sum of open lead age in calendar days across unconverted leads. |
| **Speed-to-Lead SLA & Velocity** | `avg_open_lead_age_days` | `ROUND(AVG(IF(NOT is_converted, lead_age_days, NULL)), 2)` | Average age in calendar days of unconverted open leads. |
| **Speed-to-Lead SLA & Velocity** | `total_days_since_lead_last_activity` | `COALESCE(SUM(days_since_lead_last_activity), 0)` | Additive sum of calendar days since the last completed outreach activity on active open leads. |
| **Speed-to-Lead SLA & Velocity** | `avg_days_since_lead_last_activity` | `ROUND(AVG(days_since_lead_last_activity), 2)` | Average calendar days since the most recent completed outreach activity on active open leads. |
| **SDR & AE Performer Ranking** | `lead_conversion_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_converted), NULLIF(COUNT(lead_id), 0)) * 100, 2)` | Percentage of leads converted. |
| **SDR & AE Performer Ranking** | `lead_to_opportunity_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(opportunity_id IS NOT NULL), NULLIF(COUNT(lead_id), 0)) * 100, 2)` | Percentage of leads generating a commercial Opportunity. |
| **SDR & AE Performer Ranking** | `lead_to_won_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(is_opportunity_closed AND is_opportunity_won), NULLIF(COUNT(lead_id), 0)) * 100, 2)` | Percentage of leads resulting in a Closed Won Opportunity. |
| **SDR & AE Performer Ranking** | `converted_opportunity_win_rate_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(opp.is_opportunity_closed AND opp.is_opportunity_won), NULLIF(COUNTIF(opp.is_opportunity_closed), 0)) * 100, 2)` | Win rate percentage across distinct closed converted Opportunities in the cohort. |
| **SDR & AE Performer Ranking** | `lead_activity_coverage_percentage` | `ROUND(SAFE_DIVIDE(COUNTIF(activity_count > 0), NULLIF(COUNT(lead_id), 0)) * 100, 2)` | Percentage of leads touched by at least one outreach activity. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_lead_activities` | `COALESCE(SUM(activity_count), 0)` | Total active outreach activities logged across leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `avg_activities_per_lead` | `ROUND(AVG(activity_count), 2)` | Average number of outreach activities per lead. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_converted_lead_activities` | `COALESCE(SUM(IF(is_converted, activity_count, 0)), 0)` | Additive sum of outreach activities logged across converted leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `avg_activities_per_converted_lead` | `ROUND(AVG(IF(is_converted, activity_count, NULL)), 2)` | Average number of outreach activities per converted lead. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_completed_lead_activities` | `COALESCE(SUM(completed_activity_count), 0)` | Total completed outreach activities across leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_open_lead_activities` | `COALESCE(SUM(open_activity_count), 0)` | Total open or scheduled outreach activities across leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_overdue_lead_activities` | `COALESCE(SUM(overdue_activity_count), 0)` | Total overdue open tasks across leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_high_priority_lead_activities` | `COALESCE(SUM(high_priority_activity_count), 0)` | Total high-priority tasks across leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `num_of_owner_performed_lead_activities` | `COALESCE(SUM(owner_performed_activity_count), 0)` | Total outreach activities performed directly by the assigned `User` `lead_owner_id`. |
| **Multi-Channel Outreach (`lead_activities`)** | `num_of_activities_for_unqualified_leads` | `COALESCE(SUM(IF(is_unqualified_lead, activity_count, 0)), 0)` | Total outreach activities expended on unqualified leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_completed_events` | `COALESCE(SUM(completed_event_count), 0)` | Total completed calendar meetings (`events`). |
| **Multi-Channel Outreach (`lead_activities`)** | `total_completed_tasks` | `COALESCE(SUM(completed_task_count), 0)` | Total completed tasks. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_completed_calls` | `COALESCE(SUM(completed_call_count), 0)` | Total completed call activities (`filters.call_activity_subtypes`, `call_type IS NOT NULL`, or `call_duration_in_seconds > 0`). |
| **Multi-Channel Outreach (`lead_activities`)** | `total_completed_emails` | `COALESCE(SUM(completed_email_count), 0)` | Total completed email activities (`filters.email_activity_subtypes`). |
| **Multi-Channel Outreach (`lead_activities`)** | `total_event_duration_minutes` | `COALESCE(SUM(total_event_duration_minutes), 0)` | Cumulative duration in minutes of completed calendar events on leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_call_duration_seconds` | `COALESCE(SUM(total_call_duration_seconds), 0)` | Cumulative CTI call duration in seconds on leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `total_lead_task_days_to_complete` | `COALESCE(SUM(total_task_days_to_complete), 0)` | Additive sum of task completion days across completed tasks on leads. |
| **Multi-Channel Outreach (`lead_activities`)** | `avg_lead_task_days_to_complete` | `ROUND(SAFE_DIVIDE(SUM(total_task_days_to_complete), NULLIF(SUM(completed_task_with_dates_count), 0)), 2)` | Task-weighted average calendar days to complete tasks on leads. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_converted_opportunities` | `COUNT(opp.opportunity_id)` | Count of distinct converted Opportunities in the cohort. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_open_converted_opportunities` | `COUNTIF(NOT opp.is_opportunity_closed)` | Count of distinct open converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_won_converted_opportunities` | `COUNTIF(opp.is_opportunity_closed AND opp.is_opportunity_won)` | Count of distinct Closed Won converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_lost_converted_opportunities` | `COUNTIF(opp.is_opportunity_closed AND NOT opp.is_opportunity_won)` | Count of distinct Closed Lost converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_converted_contacts_in_buying_committee` | `COUNTIF(is_converted_contact_in_buying_committee)` | Count of converted leads whose converted Contact is in the Opportunity buying committee. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_converted_opportunities_with_decision_maker` | `COUNTIF(opp.opportunity_has_decision_maker)` | Count of distinct converted Opportunities with a Decision Maker role. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_converted_opportunities_missing_decision_maker` | `COUNTIF(NOT opp.is_opportunity_closed AND NOT opp.opportunity_has_decision_maker)` | Count of distinct open converted Opportunities missing a Decision Maker role. |
| **Buying-Committee Handoff & Pipeline ROI** | `num_of_single_threaded_converted_opportunities` | `COUNTIF(opp.is_single_threaded_opportunity)` | Count of distinct open converted Opportunities that are single-threaded. |
| **Buying-Committee Handoff & Pipeline ROI** | `total_converted_opportunity_contact_roles` | `COALESCE(SUM(opp.opportunity_contact_role_count), 0)` | Deduplicated sum of buying-committee contact roles across distinct converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `avg_contact_roles_per_converted_opportunity` | `ROUND(AVG(opp.opportunity_contact_role_count), 2)` | Average buying-committee contact roles per distinct converted Opportunity. |
| **Buying-Committee Handoff & Pipeline ROI** | `total_converted_opportunities_value` | `COALESCE(SUM(opp.total_sale_amount_corporate_currency), 0)` | Deduplicated corporate-currency value of distinct converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `total_open_converted_opportunities_value` | `COALESCE(SUM(IF(NOT opp.is_opportunity_closed, opp.total_sale_amount_corporate_currency, 0)), 0)` | Deduplicated corporate-currency value of distinct open converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `total_won_converted_opportunities_value` | `COALESCE(SUM(IF(opp.is_opportunity_closed AND opp.is_opportunity_won, opp.total_sale_amount_corporate_currency, 0)), 0)` | Deduplicated corporate-currency value of distinct Closed Won converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `total_lost_converted_opportunities_value` | `COALESCE(SUM(IF(opp.is_opportunity_closed AND NOT opp.is_opportunity_won, opp.total_sale_amount_corporate_currency, 0)), 0)` | Deduplicated corporate-currency value of distinct Closed Lost converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `total_converted_expected_value` | `COALESCE(SUM(opp.opportunity_expected_value_corporate_currency), 0)` | Deduplicated probability-weighted expected value of distinct converted Opportunities in corporate currency. |
| **Buying-Committee Handoff & Pipeline ROI** | `avg_converted_opportunity_value` | `ROUND(AVG(opp.total_sale_amount_corporate_currency), 2)` | Average corporate-currency deal size across distinct converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `avg_won_converted_opportunity_value` | `ROUND(AVG(IF(opp.is_opportunity_closed AND opp.is_opportunity_won, opp.total_sale_amount_corporate_currency, NULL)), 2)` | Average corporate-currency deal size across distinct Closed Won converted Opportunities. |
| **Buying-Committee Handoff & Pipeline ROI** | `won_revenue_per_lead` | `ROUND(SAFE_DIVIDE(COALESCE(opp_metrics.total_won_converted_opportunities_value, 0), NULLIF(lead_metrics.num_of_leads, 0)), 2)` | Deduplicated Closed Won corporate-currency revenue per captured lead. |
| **Buying-Committee Handoff & Pipeline ROI** | `won_revenue_per_converted_lead` | `ROUND(SAFE_DIVIDE(COALESCE(opp_metrics.total_won_converted_opportunities_value, 0), NULLIF(lead_metrics.num_of_converted_leads, 0)), 2)` | Deduplicated Closed Won corporate-currency revenue per converted lead. |
| **Buying-Committee Handoff & Pipeline ROI** | `won_revenue_per_completed_activity` | `ROUND(SAFE_DIVIDE(COALESCE(opp_metrics.total_won_converted_opportunities_value, 0), NULLIF(lead_metrics.total_completed_lead_activities, 0)), 2)` | Deduplicated Closed Won corporate-currency revenue per completed outreach activity. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    accounts {
        STRING account_id PK
        STRING owner_id
        STRING industry
    }
    contacts {
        STRING contact_id PK
        STRING account_id FK
        STRING title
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
        STRING who_id FK
        STRING owner_id FK
        DATE activity_date
    }
    leads {
        STRING lead_id PK
        STRING owner_id FK
        STRING record_type_id FK
        STRING converted_account_id FK
        STRING converted_contact_id FK
        STRING converted_opportunity_id FK
        STRING currency_iso_code FK
        DATE converted_date
        TIMESTAMP created_date
    }
    leads_capture_conversions {
        STRING lead_id PK "from leads.lead_id"
        STRING lead_owner_id
        STRING converted_account_id FK
        STRING converted_contact_id FK
        STRING opportunity_id FK
        STRING opportunity_owner_id
        RECORD lead_activities "from events UNION ALL tasks"
        RECORD opportunity_contact_roles "from opportunity_contact_roles"
    }
    leads_capture_conversions_overview {
        STRING overview_id PK "SHA-256 cohort key"
        STRING lead_country
        STRING lead_industry
        STRING lead_rating
        STRING lead_source
        DATE lead_created_date
        INT64 num_of_leads
        INT64 num_of_converted_leads
        NUMERIC total_converted_opportunities_value
    }
    opportunities {
        STRING opportunity_id PK
        STRING account_id FK
        STRING contact_id FK
        STRING owner_id FK
        STRING record_type_id FK
        STRING currency_iso_code FK
        DATE close_date
    }
    opportunity_contact_roles {
        STRING opportunity_contact_role_id PK
        STRING opportunity_id FK
        STRING contact_id FK
        STRING role
        BOOL is_primary
    }
    record_types {
        STRING record_type_id PK
        STRING name
        STRING sobject_type
    }
    tasks {
        STRING task_id PK
        STRING who_id FK
        STRING owner_id FK
        DATE activity_date
    }

    events }o--|| leads_capture_conversions : "aggregates into lead_activities (lead_id)"
    leads ||--o{ events : "LEFT JOIN (lead_activity_metrics): lead_id=who_id"
    leads ||--|| leads_capture_conversions : "grain: lead_id"
    leads ||--o{ tasks : "LEFT JOIN (lead_activity_metrics): lead_id=who_id"
    leads }o--o| accounts : "LEFT JOIN: converted_account_id=account_id"
    leads }o--o| contacts : "LEFT JOIN: converted_contact_id=contact_id"
    leads }o--o| opportunities : "LEFT JOIN: converted_opportunity_id=opportunity_id"
    leads }o--o| record_types : "LEFT JOIN: record_type_id=record_type_id"
    leads_capture_conversions }o--|| leads_capture_conversions_overview : "aggregates into cohort (overview_id)"
    opportunities ||--o{ opportunity_contact_roles : "LEFT JOIN (contact_role_metrics): opportunity_id=opportunity_id"
    opportunities }o--o{ dated_conversion_rates : "LEFT JOIN: currency_iso_code=iso_code"
    opportunities }o--o| currency_types : "LEFT JOIN: currency_iso_code=iso_code"
    opportunities }o--o| record_types : "LEFT JOIN: record_type_id=record_type_id"
    opportunity_contact_roles }o--|| leads_capture_conversions : "aggregates into opportunity_contact_roles (opportunity_id)"
    tasks }o--|| leads_capture_conversions : "aggregates into lead_activities (lead_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `accounts` | Curated Salesforce Accounts source-aligned data product (`cortex.sfdc.products.accounts`) | `Salesforce` | `leads_capture_conversions` |
| `contacts` | Curated Salesforce Contacts source-aligned data product (`cortex.sfdc.products.contacts`) | `Salesforce` | `leads_capture_conversions` |
| `currency_types` | Active & Corporate Currency Types source-aligned data product (`cortex.sfdc.products.currency_and_conversion`) | `Salesforce` | `leads_capture_conversions` |
| `dated_conversion_rates` | Dated Currency Conversion Rates source-aligned data product (`cortex.sfdc.products.currency_and_conversion`) | `Salesforce` | `leads_capture_conversions` |
| `events` | Curated Salesforce Calendar Events source-aligned data asset (`cortex.sfdc.products.activities`) | `Salesforce` | `leads_capture_conversions` |
| `leads` | Curated Salesforce Leads source-aligned data product (`cortex.sfdc.products.leads`) | `Salesforce` | `leads_capture_conversions` |
| `leads_capture_conversions` | Consolidated Leads Capture Conversions intra-module table (`cortex.sfdc.products.leads_capture_conversions`) | `Salesforce` | `leads_capture_conversions_overview` |
| `opportunities` | Curated Salesforce Opportunities header data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `leads_capture_conversions` |
| `opportunity_contact_roles` | Curated Opportunity Buying-Committee Contact Roles data asset (`cortex.sfdc.products.opportunities`) | `Salesforce` | `leads_capture_conversions` |
| `record_types` | Curated Salesforce Record Types configuration data asset (`cortex.sfdc.products.configuration`) | `Salesforce` | `leads_capture_conversions` |
| `tasks` | Curated Salesforce Tasks source-aligned data asset (`cortex.sfdc.products.activities`) | `Salesforce` | `leads_capture_conversions` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys
* **`leads_capture_conversions`**: Grain is strictly one row per Salesforce lead record (`uniqueKeys: ["lead_id"]`). One-to-many outreach activities (`sfdc_activities.events` with `NOT COALESCE(is_child, FALSE)` and `sfdc_activities.tasks`) are pre-aggregated 1:1 by `lead_id` in `lead_activity_metrics` into scalar outreach and SLA rollups (`total_task_days_to_complete`, `avg_task_days_to_complete`, etc.) plus the nested `lead_activities` `ARRAY<STRUCT<...>>` (`RECORD`) column, excluding `is_deleted = TRUE` child rows from business rollups while retaining `MAX(source_last_updated_at)` across all child rows:
  * **Direct Lead Link**: Matches any outreach activity where `who_id = leads.lead_id`.
  * **Same-Day Contact Deduplication**: On conversion, active Contact-fallback outreach (`is_contact_fallback_eligible AND who_id = leads.converted_contact_id`) flows through the encapsulated `converted_leads_by_contact` CTE emitted by `includes/sfdc_lead_conversion.js` (internally encapsulating `converted_leads_dedup` -> `converted_leads_windowed` -> `converted_leads_bounds` -> `converted_leads_monotonic` without leaking internal CTEs), which selects one surviving converted Lead per `(converted_contact_id, converted_date)` deterministically by earliest `leads.created_date ASC, lead_id ASC` and projects `winner.lead_created_datestamp` as `lead_created_datestamp` (distinct from the published `DATE` column `lead_created_date`).
  * **UTC Creation Lower Bound**: Enforces `activity.created_date >= lead_created_datestamp` (retaining `>= 2`-day backdated migrations when `converted_date < DATE_SUB(DATE(lead_created_datestamp), INTERVAL 1 DAY)`) and falls back to `activity_date >= LEAST(DATE(lead_created_datestamp), converted_date)` when `activity.created_date IS NULL`.
  * **Polymorphic `what_id` Filter**: Accepts activities whose `what_id` is `NULL` or matches the surviving Lead's `converted_account_id` or pre-conversion `converted_opportunity_id` created strictly before `opportunities.created_date` (even after the converted Opportunity is soft-deleted; tasks reparented onto a non-surviving same-day sibling's distinct Opportunity are excluded so `converted_opportunity_id` stays 1:1).
  * **Dated & Monotonic Undated Windows (`36`-Hour / `D+1 12:00 UTC` Upper Bound)**: Partitions dated activities into `(prev_converted_date, converted_date]` with `activity.created_date < TIMESTAMP_ADD(TIMESTAMP(converted_date), INTERVAL 36 HOUR)` (`D+1 12:00 UTC`, UTC-12 end of date `D`), and partitions undated `activity_date IS NULL` activities into pairwise-disjoint half-open `[prev_conversion_window_end_ts, conversion_window_end_ts)` windows (`next_lead_created_datestamp` for sequential post-conversion repeat Leads in `[converted_date, D+1 12:00 UTC)`, or `D+1 12:00 UTC` otherwise), smoothed monotonically via running `MAX` in `converted_leads_monotonic` so dominated concurrent windows collapse into empty `[E, E)` intervals. Because Salesforce stores `Lead.ConvertedDate` as a `DATE` without timezone metadata, `D-1 UTC` APAC morning repeat Leads (created before `D 00:00 UTC` on local date `D`) fall back to `D+1 12:00 UTC`, while concurrent Americas repeat Leads created on day `D` morning UTC can truncate the earlier Lead's undated window.
  * **Opportunity Contact Roles**: One-to-many buying-committee roles (`sfdc_opportunities.opportunity_contact_roles`) are pre-aggregated 1:1 by `opportunity_id` in `contact_role_metrics` into scalar indicators and `opportunity_contact_roles` `ARRAY<STRUCT<...>>`.
* **`leads_capture_conversions_overview`**: Grain is one row per creation-time monthly cohort (`uniqueKeys: ["overview_id"]`), where `overview_id` is a deterministic `TO_HEX(SHA256(TO_JSON_STRING(STRUCT(...))))` hash across `12` outcome-invariant lead, currency, and monthly-truncated creation calendar dimensions (filtering `WHERE NOT COALESCE(leads_capture_conversions.is_deleted, FALSE)`) to expose `68` pre-aggregated KPI measures (with opportunity-level counts, revenue totals/averages, contact-role counts, and `converted_opportunity_win_rate_percentage` deduplicated per `(overview_id, opportunity_id)` via `cohort_distinct_opportunities`).

### B. Joins & Relationship Logic
* **Lead Outreach Pre-Aggregation (`converted_leads_by_contact`, `converted_contact_watermarks`, `lead_matched_events`, `lead_matched_tasks`, `lead_activities_union`, `lead_activities_enriched`, and `lead_activity_metrics` CTEs)**:
  * Uses `includes/sfdc_lead_conversion.js` to emit the encapsulated `converted_leads_by_contact` CTE, deduplicating active converted leads per `(converted_contact_id, converted_date)` by immutable `leads.created_date ASC, lead_id ASC` with `winner.lead_created_datestamp AS lead_created_datestamp`, deriving pairwise-disjoint `(prev_converted_date, converted_date]` dated windows and monotonic half-open `[prev_conversion_window_end_ts, conversion_window_end_ts)` undated windows with a unified `36`-hour (`D+1 12:00 UTC`) upper bound (`next_lead_created_datestamp` for sequential repeat leads in `[converted_date, D+1 12:00 UTC)`, or `D+1 12:00 UTC` otherwise, collapsing dominated concurrent windows to empty `[E, E)` intervals; subject to `Lead.ConvertedDate` `DATE`-only timezone ambiguity for `D-1 UTC` APAC morning repeat leads vs Americas day-`D` morning concurrent leads) and UTC `lead_created_datestamp` lower bounds (tolerating `>= 2`-day backdated migrations and falling back to `activity_date >= LEAST(DATE(lead_created_datestamp), converted_date)` when `activity.created_date IS NULL`), preserves `opportunities.created_date` across soft-deleted converted Opportunities in `changed_leads_info`, tracks contact-level lead watermarks across all leads currently pointing to that Contact in `converted_contact_watermarks`, and combines `sfdc_activities.events` (`NOT COALESCE(events.is_child, FALSE)`) and `sfdc_activities.tasks` scoped to `changed_leads_info` (matching both `who_id = lead_id` and pre-conversion Contact-fallback activities via `is_contact_fallback_eligible AND who_id = converted_contact_id`), while guarding `is_activity_by_lead_owner` with `STARTS_WITH(COALESCE(la.owner_id, ''), '005') AND la.owner_id = la.lead_owner_id`.
  * Aggregates active rows 1:1 by `lead_id` to compute `lead_first_response_datestamp` (completed activities only), `lead_last_activity_datestamp` (completed activities `<= CURRENT_TIMESTAMP()`), channel-specific completed activity counts (`completed_event_count`, `completed_task_count`, `completed_call_count`, `completed_email_count`), completed meeting minutes, CTI call seconds, total and average task completion days, and the chronological `lead_activities` repeated `STRUCT`.
* **Converted Account, Contact, Opportunity & Buying-Committee Resolution**:
  * Joins `sfdc_leads.leads` to active (`NOT COALESCE(is_deleted, FALSE)`) `sfdc_opportunities.opportunities` (`converted_opportunity_id = opportunity_id`), `sfdc_accounts.accounts` (`COALESCE(leads.converted_account_id, opportunities.account_id) = account_id`), `sfdc_contacts.contacts` (`COALESCE(leads.converted_contact_id, opportunities.contact_id, contact_role_metrics.primary_role_contact.contact_id) = contact_id`), `sfdc_configuration.record_types`, and deduplicated `dated_conversion_rates` / `currency_types`, suppressing stale `leads.converted_*_name` fallbacks when the referenced entity has been soft-deleted.
  * Reuses pre-computed calendar dimensions (`year_of_*`, `quarter_of_*`, `month_of_*`, `week_of_*`) directly from `sfdc_leads.leads` and `sfdc_opportunities.opportunities` without re-joining `date_dimension`.
* **Excluded Custom & Package Columns**: Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy & Nested `RECORD` (`ARRAY<STRUCT>`) Materialization
* `leads_capture_conversions` (`uniqueKeys: ["lead_id"]`) is materialized as an `incremental` table partitioned monthly by `lead_created_date` and clustered by `["is_converted", "lead_status", "lead_owner_id"]`, while `leads_capture_conversions_overview` (`uniqueKeys: ["overview_id"]`) is materialized as a `table` partitioned monthly by `lead_created_date` and clustered by `["lead_source", "lead_rating", "lead_industry"]` (or can be configured with `materializationType: view` in `table_settings`).
* **Incremental Pushdown (`changed_leads` CTE) & Daily Open-Record Refresh**: `leads_capture_conversions` pre-computes `changed_leads` using pushed-down `UNION DISTINCT` branches for `events`, `tasks`, `opportunity_contact_roles`, sibling converted leads sharing `converted_contact_id` (so new, edited, or soft-deleted converted leads recompute all sibling converted leads on that Contact), and `${ctx.self()}` predicate-exit reconciliation branches covering prior `lead_activities` (`events` / `tasks` whose `who_id` moves away or `events.is_child` flips `TRUE`) and prior `converted_contact_id` siblings when `leads.converted_contact_id` changes, `is_converted` flips `FALSE`, or `is_deleted` flips `TRUE` (joining `sfdc_leads.leads` for converted siblings and guarding against spurious recomputes on Opportunity/OCR-derived target `converted_contact_id` fallbacks where `leads.converted_contact_id IS NULL` via `is_converted_contact_in_buying_committee`, `opportunities.contact_id`, and `UNNEST(prior_lead.opportunity_contact_roles)`), alongside upstream header watermarks (`source_last_updated_at`) plus active unconverted leads and open converted opportunities, folds `converted_contact_watermarks.max_contact_lead_updated_at` into outer `GREATEST(..., source_last_updated_at)` so recomputed siblings advance their watermark when leads join or update on that Contact (while preserving stateless full-refresh timestamp parity when a lead leaves the Contact), and `INNER JOIN`s `leads`, `lead_activities_union`, and `contact_role_metrics` (via `changed_converted_opportunities`) so BigQuery only rebuilds arrays for changed or active records and refreshes wall-clock `CURRENT_DATE()` / `CURRENT_TIMESTAMP()` metrics daily.

### D. ERP Source System Differences (ECC vs. S/4HANA)
* Not applicable. This data product is specific to **Salesforce (`sfdc`)** and uses unified definitions under `definitions/leads_capture_conversions.js` and `definitions/leads_capture_conversions_overview.js`.

### E. Field Conversions & Calculations
* **Corporate Currency Conversion & Expected Revenue**:
  * Standardized on Cortex 7 `currency_iso_code`, `corporate_currency_code`, and `*_corporate_currency` naming across all fields (`total_sale_amount_corporate_currency`, `opportunity_expected_value_corporate_currency`, `annual_revenue_corporate_currency`), joining `currency_types` without `is_active IS TRUE` so historical records in deactivated currencies resolve cleanly.
* **Configurable Company-Norm Thresholds (`table_settings.default.yaml` -> `filters`)**:
  * All company-specific SLA targets, inactivity cadences, buying-committee thresholds, and picklist classifications are parameterized under `leads_capture_conversions.filters` in `table_settings.default.yaml` (and consumed in `leads_capture_conversions.js` with defensive non-empty array fallbacks and single-quote escaping):
    * `sla_response_hours_threshold` (default `24`): Maximum elapsed hours from `lead_created_datestamp` to `lead_first_response_datestamp` for `is_within_response_sla`.
    * `neglected_lead_days_threshold` (default `7`): Calendar days without outreach activity before an active unconverted lead is flagged as `is_neglected_lead`.
    * `single_threaded_contact_threshold` (default `1`): Maximum distinct active buying-committee contact count (`<= threshold`) on an open converted opportunity for `is_single_threaded_opportunity`.
    * `decision_maker_roles` (default `["Decision Maker", "Economic Buyer", "Executive Sponsor", "Economic Decision Maker"]`): Case-insensitively matched to derive `opportunity_has_decision_maker` and `opportunity_decision_maker_name`.
    * `call_activity_subtypes` (default `["call"]`), `email_activity_subtypes` (default `["email", "listemail"]`), `completed_activity_statuses` (default `["Completed"]`), `hot_lead_ratings` (default `["Hot"]`), and `unqualified_lead_statuses` (default `["Unqualified"]`).

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 22.10.2026 | Initial Release | Initial creation and validation of the Leads Capture & Conversions Salesforce data product |
