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
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const materializationType = tableConfig.materializationType || "view";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("stock_characteristics_config", publishConfig).query(
  (ctx) => `
SELECT DISTINCT
  mandt AS Client_MANDT,
  -- Project the same blank-normalized keys that the snapshot joins compare
  -- (IFNULL(..., '')), so '' and NULL source values yield one config row.
  COALESCE(bstaus_sg, '') AS StockCharacteristic_BSTAUS_SG,
  COALESCE(sobkz, '') AS SpecialStockIndicator_SOBKZ,
  CASE
    WHEN sobkz = 'K' AND bstaus_sg = 'A' THEN 'VendorManaged'
    -- SOBKZ blank (no special stock) arrives as '' or NULL after replication;
    -- NULL != 'K' is NULL, so blank-SOBKZ unrestricted stock was left unmapped.
    WHEN COALESCE(sobkz, '') != 'K' AND bstaus_sg = 'A' THEN 'Unrestricted'
    WHEN bstaus_sg = 'B' THEN 'QualityInspection'
    WHEN bstaus_sg = 'D' THEN 'Blocked'
    WHEN bstaus_sg = 'H' THEN 'InTransit'
    WHEN bstaus_sg = 'E' THEN 'Restricted'
    WHEN bstaus_sg = 'C' THEN 'BlockedReturns'
    WHEN bstaus_sg = 'F' THEN 'StockTransfer'
    WHEN bstaus_sg = 'Q' THEN 'Unrestricted Use Material Provided To Vendor'
    WHEN bstaus_sg = 'K' THEN 'Customer Consigment, Unrestricted Use'
  END AS StockCharacteristic
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'matdoc')}
`
);
