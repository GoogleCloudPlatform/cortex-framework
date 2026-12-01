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
 * Normalizes a 10-character SAP ALPHA account or node identifier (CONVERSION_EXIT_ALPHA_INPUT).
 * Purely numeric values are left-padded with zeros to 10 characters; alphanumeric values are trimmed.
 * @param {string} expr SQL expression to normalize.
 * @returns {string} SQL CASE expression producing a 10-character normalized string.
 */
function normalizeAlpha10(expr) {
  return `CASE
    WHEN REGEXP_CONTAINS(TRIM(${expr}), r'^[0-9]+$') THEN LPAD(TRIM(${expr}), 10, '0')
    ELSE TRIM(${expr})
  END`;
}

module.exports = {
  normalizeAlpha10
};
