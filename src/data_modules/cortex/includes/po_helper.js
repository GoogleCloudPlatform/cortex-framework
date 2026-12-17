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
 * Generates a SQL expression to calculate the open quantity.
 * The open quantity is the non-negative difference between the target and
 * scheduled quantities, zeroed when delivery is completed ('X') or when any
 * optional suppression flag is non-blank.
 * @param {number|string} targetQuantity The target quantity SQL expression.
 * @param {number|string} scheduledQuantity The scheduled or received quantity SQL expression.
 * @param {string} deliveryCompletedFlag A flag expression indicating delivery completion ('X' for true).
 * @param {!Array<string>} [zeroingFlags=[]] Optional flag expressions whose non-blank values zero open quantity.
 * @return {string} A SQL expression for the open quantity.
 */
function getOpenQuantity(
  targetQuantity,
  scheduledQuantity,
  deliveryCompletedFlag,
  zeroingFlags = []
) {
  if (
    !Array.isArray(zeroingFlags) ||
    zeroingFlags.some((flag) => typeof flag !== "string" || flag.trim() === "")
  ) {
    throw new Error(
      "getOpenQuantity: zeroingFlags must be an array of non-blank SQL expressions"
    );
  }
  const flagChecks = zeroingFlags.map(
    (flag) => `COALESCE(TRIM(CAST(${flag} AS STRING)), '') != ''`
  );
  const conditions = [
    `COALESCE(TRIM(CAST(${deliveryCompletedFlag} AS STRING)), '') = 'X'`,
    ...flagChecks,
    `(COALESCE(${targetQuantity}, 0) - COALESCE(${scheduledQuantity}, 0)) <= 0`,
  ];
  return `IF(
    ${conditions.join("\n      OR ")},
    0,
    COALESCE(${targetQuantity}, 0) - COALESCE(${scheduledQuantity}, 0)
  )`;
}

module.exports = {
  getOpenQuantity
};
