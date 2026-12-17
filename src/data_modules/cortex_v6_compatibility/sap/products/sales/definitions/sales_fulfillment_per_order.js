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

const materializationType = tableConfig.materializationType || "table";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("sales_fulfillment_per_order", publishConfig).query(
  (ctx) => `
WITH
  SO AS (
    SELECT
      SO.Client_MANDT,
      SO.SalesOrder_VBELV,
      SO.SalesItem_POSNV,
      -- Delivered-but-not-yet-billed flows carry a NULL invoice currency; fall
      -- back to the order currency so they are not split into a separate group
      -- or dropped by the currency join below.
      COALESCE(SO.InvoiceCurrency_WAERS, SO.Currency_WAERK) AS InvoiceCurrency_WAERS,
      SO.MaterialNumber_MATNR,
      SO.MaterialText_MAKTX,
      SO.DeliveredUoM_MEINS,
      SO.ProductHierarchy_PRODH,
      SO.Language_SPRAS,
      SUM(SO.DeliveredQty_RFMNG) AS DeliveredQty,
      (SUM(SO.DeliveredQty_RFMNG) - IFNULL(SUM(SO.InvoiceQty_RFMNG), 0)) AS DeliveredPendingBilling
    FROM ${ctx.ref('SalesStatus_Items')} AS SO
    GROUP BY
      SO.Client_MANDT, SO.SalesOrder_VBELV, SO.SalesItem_POSNV,
      SO.Currency_WAERK, SO.DeliveredUoM_MEINS,
      COALESCE(SO.InvoiceCurrency_WAERS, SO.Currency_WAERK),
      SalesUnit_VRKME, MaterialNumber_MATNR, MaterialText_MAKTX,
      ProductHierarchy_PRODH, Language_SPRAS
  )
SELECT
  -- Keys fall back to SalesOrders_V2 so unfulfilled order items (no matching
  -- document flow) keep their identity instead of collapsing into NULL keys.
  COALESCE(SO.Client_MANDT, vbap.Client_MANDT) AS Client_MANDT,
  COALESCE(SO.SalesOrder_VBELV, vbap.SalesDocument_VBELN) AS SalesOrder_VBELV,
  -- VBFA.POSNV and VBAP.POSNR are both NUMC 6 in SAP; replicated VBFA.POSNV
  -- may arrive as INT64 or STRING. Keep the published INT64 type of SalesItem_POSNV.
  COALESCE(SAFE_CAST(SO.SalesItem_POSNV AS INT64), SAFE_CAST(vbap.Item_POSNR AS INT64)) AS SalesItem_POSNV,
  COALESCE(SO.MaterialNumber_MATNR, vbap.MaterialNumber_MATNR) AS MaterialNumber_MATNR,
  SO.MaterialText_MAKTX,
  vbap.SalesUnit_VRKME,
  vbap.Currency_WAERK,
  SO.DeliveredQty,
  SO.DeliveredUoM_MEINS,
  SO.DeliveredPendingBilling,
  vbap.SalesOrganization_VKORG,
  vbap.Plant_WERKS,
  vbap.StorageLocation_LGORT,
  SO.Language_SPRAS,
  SUM(vbap.CumulativeOrderQuantity_KWMENG) AS SalesQty,
  SUM(vbap.NetPrice_NETWR) AS NetPrice,
  (SUM(vbap.CumulativeOrderQuantity_KWMENG) - IFNULL(SO.DeliveredQty, 0)) AS PendingDelivery
FROM ${ctx.ref('SalesOrders_V2')} AS vbap
LEFT OUTER JOIN SO
  ON SO.Client_MANDT = vbap.Client_MANDT
    AND SO.MaterialNumber_MATNR = vbap.MaterialNumber_MATNR
    AND SO.InvoiceCurrency_WAERS = vbap.Currency_WAERK
    AND SO.SalesOrder_VBELV = vbap.SalesDocument_VBELN
    AND SAFE_CAST(SO.SalesItem_POSNV AS INT64) = SAFE_CAST(vbap.Item_POSNR AS INT64)
GROUP BY
  COALESCE(SO.Client_MANDT, vbap.Client_MANDT),
  COALESCE(SO.SalesOrder_VBELV, vbap.SalesDocument_VBELN),
  COALESCE(SAFE_CAST(SO.SalesItem_POSNV AS INT64), SAFE_CAST(vbap.Item_POSNR AS INT64)),
  vbap.SalesUnit_VRKME, vbap.Currency_WAERK,
  COALESCE(SO.MaterialNumber_MATNR, vbap.MaterialNumber_MATNR), SO.MaterialText_MAKTX,
  SO.DeliveredUoM_MEINS, SO.DeliveredQty,
  SO.DeliveredPendingBilling, vbap.SalesOrganization_VKORG, vbap.Plant_WERKS,
  vbap.StorageLocation_LGORT, SO.Language_SPRAS
`
);
