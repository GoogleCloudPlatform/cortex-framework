/**
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "incremental";
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "organization_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  organization.Id AS organization_id,
  organization.Name AS name,
  organization.Division AS division,
  organization.Street AS street,
  organization.City AS city,
  organization.State AS state,
  organization.PostalCode AS postal_code,
  organization.Country AS country,
  organization.Latitude AS latitude,
  organization.Longitude AS longitude,
  organization.GeocodeAccuracy AS geocode_accuracy,
  organization.Phone AS phone,
  organization.Fax AS fax,
  organization.PrimaryContact AS primary_contact,
  organization.DefaultLocaleSidKey AS default_locale_sid_key,
  organization.TimeZoneSidKey AS time_zone_sid_key,
  organization.LanguageLocaleKey AS language_locale_key,
  organization.ReceivesInfoEmails AS receives_info_emails,
  organization.ReceivesAdminInfoEmails AS receives_admin_info_emails,
  organization.PreferencesRequireOpportunityProducts AS preferences_require_opportunity_products,
  organization.PreferencesEmailSenderIdCompliance AS preferences_email_sender_id_compliance,
  organization.PreferencesTransactionSecurityPolicy AS preferences_transaction_security_policy,
  organization.PreferencesConsentManagementEnabled AS preferences_consent_management_enabled,
  organization.PreferencesAutoSelectIndividualOnMerge AS preferences_auto_select_individual_on_merge,
  organization.PreferencesLightningLoginEnabled AS preferences_lightning_login_enabled,
  organization.PreferencesOnlyLLPermUserAllowed AS preferences_only_ll_perm_user_allowed,
  organization.FiscalYearStartMonth AS fiscal_year_start_month,
  organization.UsesStartDateAsFiscalYearName AS uses_start_date_as_fiscal_year_name,
  organization.DefaultAccountAccess AS default_account_access,
  organization.DefaultContactAccess AS default_contact_access,
  organization.DefaultOpportunityAccess AS default_opportunity_access,
  organization.DefaultLeadAccess AS default_lead_access,
  organization.DefaultCaseAccess AS default_case_access,
  organization.DefaultCalendarAccess AS default_calendar_access,
  organization.DefaultPricebookAccess AS default_pricebook_access,
  organization.DefaultCampaignAccess AS default_campaign_access,
  organization.DelegatedAuthenticationServiceUrl AS delegated_authentication_service_url,
  organization.ComplianceBccEmail AS compliance_bcc_email,
  organization.UiSkin AS ui_skin,
  organization.SignupCountryIsoCode AS signup_country_iso_code,
  organization.TrialExpirationDate AS trial_expiration_date,
  organization.NumKnowledgeService AS num_knowledge_service,
  organization.OrganizationType AS organization_type,
  organization.NamespacePrefix AS namespace_prefix,
  organization.InstanceName AS instance_name,
  organization.IsSandbox AS is_sandbox,
  organization.WebToCaseDefaultOrigin AS web_to_case_default_origin,
  organization.MonthlyPageViewsUsed AS monthly_page_views_used,
  organization.MonthlyPageViewsEntitlement AS monthly_page_views_entitlement,
  organization.IsReadOnly AS is_read_only,
  organization.CreatedDate AS created_date,
  organization.CreatedById AS created_by_id,
  organization.LastModifiedDate AS last_modified_date,
  organization.LastModifiedById AS last_modified_by_id,
  IFNULL(organization.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcModule.datasetId, "organization")} AS organization
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["organization"], "sfdc")
])}
`
);
