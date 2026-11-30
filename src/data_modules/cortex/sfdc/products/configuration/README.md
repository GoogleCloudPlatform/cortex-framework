# Configuration Data Product

This data product includes information about Salesforce organization configuration and security setup objects from the Sales Cloud and Service Cloud modules in the Sales and Service domains in Salesforce. It provides a standardized catalog of system users, object record type definitions, organizational role hierarchies, security profiles, public groups and queues, and organization-level tenant settings to support ownership attribution, hierarchy rollup, security governance, and record classification across CRM reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce organization user records (`User`), record type definitions (`RecordType`), organizational roles (`UserRole`), security profiles (`Profile`), public groups and queues (`Group`), and tenant organization settings (`Organization`). This enables downstream sales, service, and marketing data products to enrich accounts, opportunities, cases, leads, tasks, and events with record owner, creator, modifier, sales manager, role hierarchy, profile permission, queue ownership, record classification, and tenant fiscal/sharing context.
*   **Key Metrics & Use Cases:**
    *   **Sales Ownership & Role Hierarchy Attribution:** Resolve record owners (`OwnerId`), creators (`CreatedById`), modifiers (`LastModifiedById`), management reporting chains (`manager_id`, `delegated_approver_id`), and organizational role hierarchies (`user_roles.user_role_id`, `user_roles.parent_role_id`, `user_roles.rollup_description`, `user_roles.forecast_user_id`).
    *   **Security Profile & Access Governance:** Audit user license types (`profiles.user_type`, `profiles.user_license_id`), Single Sign-On enforcement (`profiles.is_sso_enabled`), and administrative or feature permission assignments (`profiles.permissions_*`) across assigned user profiles (`users.profile_id`).
    *   **Queue & Public Group Routing Analysis:** Resolve polymorphic record ownership (`OwnerId` referencing a `Group` queue on `Lead` or `Case`) and sharing group definitions (`groups.group_id`, `groups.type`, `groups.related_id`, `groups.does_send_email_to_members`, `groups.does_include_bosses`).
    *   **CRM Process & Record Type Classification:** Classify transactional and master records across standard and custom SObjects (`record_types.sobject_type`) by record type display name (`record_types.name`), developer API name (`record_types.developer_name`), and business process association (`record_types.business_process_id`).
    *   **Tenant Fiscal Year & Sharing Baseline Analysis:** Inspect organization-level fiscal calendar boundaries (`organizations.fiscal_year_start_month`, `organizations.uses_start_date_as_fiscal_year_name`), default locale and time zone settings (`organizations.default_locale_sid_key`, `organizations.time_zone_sid_key`, `organizations.language_locale_key`), and organization-wide sharing defaults (`organizations.default_account_access`, `organizations.default_opportunity_access`, `organizations.default_case_access`, `organizations.default_lead_access`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `groups` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Groups (`Group`) master data, including public groups, queues, role and territory sharing groups, developer API names, notification email addresses, hierarchy rollup indicators, and ownership metadata. The data is captured at the granularity of Group Identifier (`group_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `organizations` | This table is based on the Salesforce Sales Cloud and Service Cloud modules in the Sales and Service domains and provides Organizations (`Organization`) master data, including tenant edition and instance details, corporate address and contact information, default locale, time zone, and language keys, fiscal year settings, organization-wide sharing defaults, and administrative preferences. The data is captured at the granularity of Organization Identifier (`organization_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `profiles` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Profiles (`Profile`) master data, including security profile names, assigned user license identifiers and categories, Single Sign-On settings, administrative and feature permission indicators, and audit metadata. The data is captured at the granularity of Profile Identifier (`profile_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `record_types` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Record Types (`RecordType`) master data, including display names, unique API developer names, associated standard and custom SObject types, business process bindings, and active status flags. The data is captured at the granularity of Record Type Identifier (`record_type_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `user_roles` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides User Roles (`UserRole`) master data, including role names, developer API names, organizational role hierarchy parent linkages, forecast rollup descriptions, account owner record access settings, and partner or customer portal bindings. The data is captured at the granularity of User Role Identifier (`user_role_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `users` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Users (`User`) master data, including user identity, contact details, organizational hierarchy, security profile and role assignments, locale and currency settings, and active status flags. The data is captured at the granularity of User Identifier (`user_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  groups {
    string group_id PK "from group.id"
  }
  group {
    string id PK
  }
  organizations {
    string organization_id PK "from organization.id"
  }
  organization {
    string id PK
  }
  profiles {
    string profile_id PK "from profile.id"
  }
  profile {
    string id PK
  }
  record_types {
    string record_type_id PK "from record_type.id"
  }
  record_type {
    string id PK
  }
  user_roles {
    string user_role_id PK "from user_role.id"
  }
  user_role {
    string id PK
  }
  users {
    string user_id PK "from user.id"
  }
  user {
    string id PK
  }
  group ||--|| groups : "grain: group_id"
  organization ||--|| organizations : "grain: organization_id"
  profile ||--|| profiles : "grain: profile_id"
  record_type ||--|| record_types : "grain: record_type_id"
  user_role ||--|| user_roles : "grain: user_role_id"
  user ||--|| users : "grain: user_id"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `group` | Groups (`Group`) | `Salesforce` | `groups` |
| `organization` | Organizations (`Organization`) | `Salesforce` | `organizations` |
| `profile` | Profiles (`Profile`) | `Salesforce` | `profiles` |
| `record_type` | Record Types (`RecordType`) | `Salesforce` | `record_types` |
| `user` | Users (`User`) | `Salesforce` | `users` |
| `user_role` | User Roles (`UserRole`) | `Salesforce` | `user_roles` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`groups`**: Granularity is one row per Salesforce Group or Queue record. Primary key is `group_id` (mapped from `group.Id`).
*   **`organizations`**: Granularity is one row per Salesforce Organization tenant record. Primary key is `organization_id` (mapped from `organization.Id`).
*   **`profiles`**: Granularity is one row per Salesforce Profile record. Primary key is `profile_id` (mapped from `profile.Id`).
*   **`record_types`**: Granularity is one row per Salesforce Record Type record. Primary key is `record_type_id` (mapped from `record_type.Id`).
*   **`user_roles`**: Granularity is one row per Salesforce User Role record. Primary key is `user_role_id` (mapped from `user_role.Id`).
*   **`users`**: Granularity is one row per Salesforce User record. Primary key is `user_id` (mapped from `user.Id`).

### B. Joins & Relationship Logic

*   **`groups`**:
    *   Direct projection from the conformed Salesforce foundation table `group` (`cortex.sfdc.foundations.sfdc`), aliased in SQL as `AS group_record` because `GROUP` is a reserved SQL keyword in BigQuery and ZetaSQL.
    *   *Rationale:* `Group` is a self-contained setup SObject representing public groups, queues, and role/territory sharing groups with no child fan-out at the group header grain (`related_id` and `owner_id` are preserved as 1:1 foreign key attributes).
    *   *Gotchas & Filters:* The Salesforce `Group` setup object does not have an `IsDeleted` column, and physical deletions of public groups or queues in the source table do not propagate automatically under `incremental` materialization—synchronizing hard deletes requires a full refresh (`table` rebuild).
*   **`organizations`**:
    *   Direct projection from the conformed Salesforce foundation table `organization` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `Organization` is a singleton tenant configuration SObject in Salesforce with one record per Salesforce instance/org and no child fan-out.
    *   *Gotchas & Filters:* Because `Organization` represents the Salesforce tenant itself, it cannot be deleted and does not have an `IsDeleted` column.
*   **`profiles`**:
    *   Direct projection from the conformed Salesforce foundation table `profile` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `Profile` is a self-contained security setup SObject in Salesforce with no child fan-out at the profile grain; license attributes (`user_license_id`, `user_type`) and administrative/feature boolean permission flags (`permissions_*`) are stored directly on the `Profile` record.
    *   *Gotchas & Filters:* The Salesforce `Profile` setup object does not have an `IsDeleted` column, and physical deletions of custom profiles in the source table do not propagate automatically under `incremental` materialization—synchronizing hard deletes requires a full refresh (`table` rebuild).
*   **`record_types`**:
    *   Direct projection from the conformed Salesforce foundation table `record_type` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `RecordType` is a self-contained master data SObject in Salesforce with no child or lookup fan-out at the record type definition grain.
    *   *Gotchas & Filters:* Unlike standard transactional SObjects (`Account`, `Opportunity`), the Salesforce `RecordType` setup object does not have an `IsDeleted` column (`IsActive` governs whether a record type is enabled), and physical deletions in the source table (for example, deleting an inactive record type via Setup/Tooling API or rebuilding a scratch org) do not propagate automatically under `incremental` materialization—synchronizing hard deletes requires a full refresh (`table` rebuild).
*   **`user_roles`**:
    *   Direct projection from the conformed Salesforce foundation table `user_role` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `UserRole` is a self-contained organizational hierarchy setup SObject in Salesforce with no child fan-out at the role grain; self-referential hierarchy links (`parent_role_id`), forecast manager bindings (`forecast_user_id`), and partner portal links (`portal_account_id`, `portal_account_owner_id`) are preserved as 1:1 foreign key attributes.
    *   *Gotchas & Filters:* The Salesforce `UserRole` setup object does not have an `IsDeleted` column, and physical deletions in the source table (for example, deleting an unassigned role in Setup) do not propagate automatically under `incremental` materialization—synchronizing hard deletes requires a full refresh (`table` rebuild).
*   **`users`**:
    *   Direct projection from the conformed Salesforce foundation table `user` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `User` is a self-contained master data SObject in Salesforce with no child fan-out at the user grain; hierarchy and role/profile foreign keys (`manager_id`, `delegated_approver_id`, `user_role_id`, `profile_id`, `account_id`, `contact_id`, `individual_id`, `call_center_id`) are preserved as 1:1 foreign key attributes.
    *   *Gotchas & Filters:* In Salesforce, `User` records cannot be deleted (only deactivated via `IsActive = FALSE`, which updates `SystemModstamp` and propagates normally via incremental merge), so the `User` SObject does not have an `IsDeleted` column. Any out-of-band physical row removal in upstream landing/foundation tables (for example, sandbox reset or data purge) does not propagate automatically under `incremental` materialization—synchronizing hard removals requires a full refresh (`table` rebuild). Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`groups`**: Delta updates are performed using `group_record.SystemModstamp` via `incremental.getFilter(ctx, ["group_record"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(group_record.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`organizations`**: Delta updates are performed using `organization.SystemModstamp` via `incremental.getFilter(ctx, ["organization"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(organization.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`profiles`**: Delta updates are performed using `profile.SystemModstamp` via `incremental.getFilter(ctx, ["profile"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(profile.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`record_types`**: Delta updates are performed using `record_type.SystemModstamp` via `incremental.getFilter(ctx, ["record_type"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(record_type.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`user_roles`**: Delta updates are performed using `user_role.SystemModstamp` via `incremental.getFilter(ctx, ["user_role"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(user_role.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`users`**: Delta updates are performed using `user.SystemModstamp` via `incremental.getFilter(ctx, ["user"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`groups`**: Single source (`builder: sfdc_product`). Standard Salesforce `Group` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `group_id`, `Name` -> `name`, `DeveloperName` -> `developer_name`, `RelatedId` -> `related_id`, `Type` -> `type`, `Email` -> `email`, `OwnerId` -> `owner_id`, `DoesSendEmailToMembers` -> `does_send_email_to_members`, `DoesIncludeBosses` -> `does_include_bosses`, `CreatedDate` -> `created_date`, `CreatedById` -> `created_by_id`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`, `Description` -> `description`).
*   **`organizations`**: Single source (`builder: sfdc_product`). Standard Salesforce `Organization` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `organization_id`, `Name` -> `name`, `Division` -> `division`, `Street` -> `street`, `City` -> `city`, `State` -> `state`, `PostalCode` -> `postal_code`, `Country` -> `country`, `DefaultLocaleSidKey` -> `default_locale_sid_key`, `TimeZoneSidKey` -> `time_zone_sid_key`, `LanguageLocaleKey` -> `language_locale_key`, `FiscalYearStartMonth` -> `fiscal_year_start_month`, `UsesStartDateAsFiscalYearName` -> `uses_start_date_as_fiscal_year_name`, `OrganizationType` -> `organization_type`, `InstanceName` -> `instance_name`, `IsSandbox` -> `is_sandbox`, `IsReadOnly` -> `is_read_only`, `CreatedDate` -> `created_date`, `CreatedById` -> `created_by_id`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`, etc.).
*   **`profiles`**: Single source (`builder: sfdc_product`). Standard Salesforce `Profile` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `profile_id`, `Name` -> `name`, `UserLicenseId` -> `user_license_id`, `UserType` -> `user_type`, `IsSsoEnabled` -> `is_sso_enabled`, `Description` -> `description`, `CreatedDate` -> `created_date`, `CreatedById` -> `created_by_id`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`, `LastViewedDate` -> `last_viewed_date`, `LastReferencedDate` -> `last_referenced_date`, and `480` `Permissions*` boolean indicators -> `permissions_*`).
*   **`record_types`**: Single source (`builder: sfdc_product`). Standard Salesforce `RecordType` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `record_type_id`, `Name` -> `name`, `DeveloperName` -> `developer_name`, `NamespacePrefix` -> `namespace_prefix`, `Description` -> `description`, `BusinessProcessId` -> `business_process_id`, `SobjectType` -> `sobject_type`, `IsActive` -> `is_active`, `CreatedById` -> `created_by_id`, `CreatedDate` -> `created_date`, `LastModifiedById` -> `last_modified_by_id`, `LastModifiedDate` -> `last_modified_date`).
*   **`user_roles`**: Single source (`builder: sfdc_product`). Standard Salesforce `UserRole` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `user_role_id`, `Name` -> `name`, `ParentRoleId` -> `parent_role_id`, `RollupDescription` -> `rollup_description`, `OpportunityAccessForAccountOwner` -> `opportunity_access_for_account_owner`, `CaseAccessForAccountOwner` -> `case_access_for_account_owner`, `ContactAccessForAccountOwner` -> `contact_access_for_account_owner`, `ForecastUserId` -> `forecast_user_id`, `MayForecastManagerShare` -> `may_forecast_manager_share`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`, `DeveloperName` -> `developer_name`, `PortalAccountId` -> `portal_account_id`, `PortalType` -> `portal_type`, `PortalAccountOwnerId` -> `portal_account_owner_id`).
*   **`users`**: Single source (`builder: sfdc_product`). Standard Salesforce `User` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `user_id`, `Username` -> `username`, `LastName` -> `last_name`, `FirstName` -> `first_name`, `Name` -> `name`, `Email` -> `email`, `IsActive` -> `is_active`, `UserRoleId` -> `user_role_id`, `ProfileId` -> `profile_id`, `ManagerId` -> `manager_id`, `CreatedDate` -> `created_date`, `CreatedById` -> `created_by_id`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`, etc.).

### E. Field Conversions & Calculations

*   **Audit Timestamps:** Across all six data assets (`groups`, `organizations`, `profiles`, `record_types`, `user_roles`, and `users`), `SystemModstamp` is wrapped with `IFNULL(..., TIMESTAMP('1900-01-01 00:00:00+00'))` for `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 15.10.2026 | Enhancement | Added `groups`, `organizations`, `profiles`, and `user_roles` data assets and aligned `dataformTags` across `configuration`. |
| 14.10.2026 | Release | Initial creation and validation of the Configuration Salesforce data product. |
