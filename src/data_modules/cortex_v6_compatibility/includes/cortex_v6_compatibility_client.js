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
 * SAP client (MANDT) helper for cortex_v6_compatibility models.
 *
 * Cortex 6 reporting views filtered on the configured SAP client
 * (`{{ mandt }}`). In Cortex 7 the client is the required `mandt` setting of
 * the upstream SAP foundation module (`moduleSettings.mandt`), exposed to data
 * products as `config.product[<moduleId>].sources.<depKey>.moduleSettings`.
 */

// SAP client numbers are 3 characters (DDIC data element MANDT, type CLNT 3).
const SAP_CLIENT_PATTERN = /^[0-9A-Za-z]{3}$/;

/**
 * Returns the validated SAP client of the foundation bound to `depKey`.
 *
 * Throws at compile time instead of emitting SQL that filters on an undefined
 * or unsafe value.
 *
 * @param {object} moduleConfig `config.product[moduleContext.moduleId]`.
 * @param {string} [depKey="sapModule"] Dependency key of the SAP foundation.
 * @returns {string} SAP client, e.g. "100".
 */
function getSapClient(moduleConfig, depKey = "sapModule") {
  const source = moduleConfig?.sources?.[depKey];
  const raw = source?.moduleSettings?.mandt;
  const client = raw === undefined || raw === null ? "" : String(raw).trim();
  if (!SAP_CLIENT_PATTERN.test(client)) {
    throw new Error(
      `cortex_v6_compatibility: invalid SAP client (mandt) ${JSON.stringify(raw)} for ` +
        `dependency '${depKey}'. Set moduleSettings.mandt (3 characters, e.g. "100") on ` +
        `the SAP foundation module bound to '${depKey}'.`
    );
  }
  return client;
}

module.exports = {
  getSapClient,
};
