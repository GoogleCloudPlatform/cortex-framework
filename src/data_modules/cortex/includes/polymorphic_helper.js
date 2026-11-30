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

/**
 * Standard Salesforce 3-character SObject Record ID key prefixes and
 * polymorphic reference resolution helpers (WhoId, WhatId).
 *
 * Note on Salesforce Polymorphic Lookups:
 * - WhoId (Name): Platform-restricted by Salesforce strictly to Contact ('003')
 *   and Lead ('00Q'). Custom SObjects (__c) cannot be referenced by WhoId.
 * - WhatId (Related To): Can reference standard objects (Account '001',
 *   Opportunity '006', Case '500', Campaign '701', Contract '800', Order '801',
 *   Asset '02i', Product2 '01t', Quote '0Q0', Solution '501', WorkOrder '0WO',
 *   ServiceAppointment '08p', etc.) as well as any Custom SObject (__c)
 *   that has "Allow Activities" enabled in Salesforce Object Manager.
 *   Custom SObject Record IDs always start with 'a' ('a00'..'aZZ'), though the
 *   exact 3-character prefix is dynamically assigned per Salesforce org and can
 *   differ between Sandbox and Production unless cloned.
 */

const KEY_PREFIXES = Object.freeze({
  ACCOUNT: "001",
  CONTACT: "003",
  USER: "005",
  OPPORTUNITY: "006",
  OPPORTUNITY_HISTORY: "008",
  ORGANIZATION: "00D",
  USER_ROLE: "00E",
  GROUP: "00G",
  OPPORTUNITY_CONTACT_ROLE: "00K",
  REPORT: "00O",
  LEAD: "00Q",
  TASK: "00T",
  EVENT: "00U",
  CASE_COMMENT: "00a",
  PROFILE: "00e",
  OPPORTUNITY_LINE_ITEM: "00k",
  CAMPAIGN_MEMBER: "00v",
  RECORD_TYPE: "012",
  CASE_HISTORY: "017",
  CURRENCY_TYPE: "01L",
  DASHBOARD: "01Z",
  PRICEBOOK2: "01s",
  PRODUCT2: "01t",
  PRICEBOOK_ENTRY: "01u",
  ASSET: "02i",
  EMAIL_MESSAGE: "02s",
  CONVERSION_RATE: "04w",
  DATED_CONVERSION_RATE: "04u",
  CONTENT_DOCUMENT: "069",
  CONTENT_DOCUMENT_LINK: "06A",
  SERVICE_APPOINTMENT: "08p",
  QUOTE: "0Q0",
  PERMISSION_SET: "0PS",
  WORK_ORDER: "0WO",
  CASE: "500",
  SOLUTION: "501",
  CAMPAIGN: "701",
  CONTRACT: "800",
  ORDER: "801",
});

/**
 * Salesforce allocates 3-character key prefixes starting with 'a' ('a00'..'aZZ')
 * to custom SObjects (__c).
 */
const CUSTOM_OBJECT_PREFIX_START = "a";

/**
 * Returns a SQL CASE expression that extracts the record ID when it starts
 * with the specified 3-character Salesforce key prefix, or NULL otherwise.
 *
 * @param {string} idExpr SQL expression for the polymorphic ID column (e.g., "task.WhoId").
 * @param {string} prefix 3-character Salesforce SObject key prefix (e.g., KEY_PREFIXES.CONTACT).
 * @return {string} SQL CASE expression string.
 */
function extractIdByPrefix(idExpr, prefix) {
  return `CASE WHEN STARTS_WITH(${idExpr}, '${prefix}') THEN ${idExpr} END`;
}

/**
 * Returns a SQL CASE expression classifying a polymorphic WhoId column
 * into its target Salesforce SObject type ('Contact', 'Lead', 'Other', or NULL).
 *
 * @param {string} whoIdExpr SQL expression for the WhoId column (e.g., "task.WhoId").
 * @param {!Object=} options Optional joined table aliases for Contact and Lead:
 *   - contactAlias: Joined Contact table alias (default: "who_contact").
 *   - leadAlias: Joined Lead table alias (default: "who_lead").
 * @return {string} SQL CASE expression string.
 */
function resolveWhoType(
  whoIdExpr,
  {
    contactAlias = "who_contact",
    leadAlias = "who_lead",
  } = {}
) {
  return `CASE
    WHEN ${contactAlias}.Id IS NOT NULL OR STARTS_WITH(${whoIdExpr}, '${KEY_PREFIXES.CONTACT}') THEN 'Contact'
    WHEN ${leadAlias}.Id IS NOT NULL OR STARTS_WITH(${whoIdExpr}, '${KEY_PREFIXES.LEAD}') THEN 'Lead'
    WHEN ${whoIdExpr} IS NOT NULL THEN 'Other'
    ELSE NULL
  END`;
}

/**
 * Returns a SQL COALESCE expression resolving the display name of the
 * polymorphic WhoId target across Contact and Lead.
 *
 * @param {!Object=} options Optional joined table aliases for Contact and Lead:
 *   - contactAlias: Joined Contact table alias (default: "who_contact").
 *   - leadAlias: Joined Lead table alias (default: "who_lead").
 * @return {string} SQL COALESCE expression string.
 */
function resolveWhoName({
  contactAlias = "who_contact",
  leadAlias = "who_lead",
} = {}) {
  return `COALESCE(${contactAlias}.Name, ${leadAlias}.Name)`;
}

/**
 * Returns a SQL CASE expression classifying a polymorphic WhatId column
 * into its target Salesforce SObject type ('Account', 'Opportunity', 'Case',
 * 'Campaign', 'Contract', 'Order', 'Asset', 'Product2', 'Quote', 'Solution',
 * 'WorkOrder', 'ServiceAppointment', 'CustomObject', 'Other', or NULL).
 *
 * @param {string} whatIdExpr SQL expression for the WhatId column (e.g., "task.WhatId").
 * @param {!Object=} options Optional configuration:
 *   - accountAlias: Joined Account table alias (default: "parent_account").
 *   - opportunityAlias: Joined Opportunity table alias (default: "what_opportunity").
 *   - caseAlias: Joined Case table alias (default: "what_case").
 *   - campaignAlias: Joined Campaign table alias (default: "what_campaign").
 * @return {string} SQL CASE expression string.
 */
function resolveWhatType(
  whatIdExpr,
  {
    accountAlias = "parent_account",
    opportunityAlias = "what_opportunity",
    caseAlias = "what_case",
    campaignAlias = "what_campaign",
  } = {}
) {
  return `CASE
    WHEN (${accountAlias}.Id IS NOT NULL AND ${accountAlias}.Id = ${whatIdExpr}) OR STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.ACCOUNT}') THEN 'Account'
    WHEN ${opportunityAlias}.Id IS NOT NULL OR STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.OPPORTUNITY}') THEN 'Opportunity'
    WHEN ${caseAlias}.Id IS NOT NULL OR STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.CASE}') THEN 'Case'
    WHEN ${campaignAlias}.Id IS NOT NULL OR STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.CAMPAIGN}') THEN 'Campaign'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.CONTRACT}') THEN 'Contract'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.ORDER}') THEN 'Order'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.ASSET}') THEN 'Asset'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.PRODUCT2}') THEN 'Product2'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.QUOTE}') THEN 'Quote'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.SOLUTION}') THEN 'Solution'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.WORK_ORDER}') THEN 'WorkOrder'
    WHEN STARTS_WITH(${whatIdExpr}, '${KEY_PREFIXES.SERVICE_APPOINTMENT}') THEN 'ServiceAppointment'
    WHEN STARTS_WITH(${whatIdExpr}, '${CUSTOM_OBJECT_PREFIX_START}') THEN 'CustomObject'
    WHEN ${whatIdExpr} IS NOT NULL THEN 'Other'
    ELSE NULL
  END`;
}

/**
 * Returns a SQL COALESCE expression resolving the display name or subject
 * of the polymorphic WhatId target across joined standard SObjects.
 *
 * @param {(string|!Object)=} whatIdExprOrOptions SQL expression for the WhatId column
 *   (e.g., "task.WhatId") or options object.
 * @param {!Object=} maybeOptions Optional configuration when `whatIdExpr` is passed first:
 *   - accountAlias: Joined Account table alias (default: "parent_account").
 *   - opportunityAlias: Joined Opportunity table alias (default: "what_opportunity").
 *   - caseAlias: Joined Case table alias (default: "what_case").
 *   - campaignAlias: Joined Campaign table alias (default: "what_campaign").
 * @return {string} SQL COALESCE expression string.
 */
function resolveWhatName(whatIdExprOrOptions = {}, maybeOptions = {}) {
  const hasWhatIdArg = typeof whatIdExprOrOptions === "string";
  const options = hasWhatIdArg ? maybeOptions || {} : whatIdExprOrOptions || {};
  const whatIdExpr = hasWhatIdArg ? whatIdExprOrOptions : options.whatIdExpr || null;
  const {
    accountAlias = "parent_account",
    opportunityAlias = "what_opportunity",
    caseAlias = "what_case",
    campaignAlias = "what_campaign",
  } = options;
  const accountNameExpr = whatIdExpr
    ? `CASE WHEN ${accountAlias}.Id = ${whatIdExpr} THEN ${accountAlias}.Name END`
    : `${accountAlias}.Name`;
  const exprs = [
    accountNameExpr,
    `${opportunityAlias}.Name`,
    `${caseAlias}.Subject`,
    `${caseAlias}.CaseNumber`,
    `${campaignAlias}.Name`,
  ];
  return `COALESCE(\n    ${exprs.join(",\n    ")}\n  )`;
}

module.exports = {
  CUSTOM_OBJECT_PREFIX_START,
  KEY_PREFIXES,
  extractIdByPrefix,
  resolveWhoType,
  resolveWhoName,
  resolveWhatType,
  resolveWhatName,
};
