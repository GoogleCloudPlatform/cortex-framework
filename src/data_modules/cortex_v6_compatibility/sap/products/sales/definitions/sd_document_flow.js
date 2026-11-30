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

publisher.publish("sd_document_flow", publishConfig).query(
  (ctx) => `
SELECT
  SO.mandt AS Client_MANDT,
  SO.VBELV AS SalesOrder_VBELV,
  SO.POSNV AS SalesItem_POSNV,
  -- Delivery keys come from the order -> delivery link (equal to
  -- Deliveries.VBELV/POSNV when an invoice exists) so they are also filled for
  -- delivered-but-not-yet-billed items.
  SO.VBELN AS DeliveryNumber_VBELV,
  SO.POSNN AS DeliveryItem_POSNV,
  Deliveries.VBELN AS InvoiceNumber_VBELN,
  Deliveries.POSNN AS InvoiceItem_POSNN,
  SO.RFMNG AS DeliveredQty_RFMNG,
  SO.MEINS AS DeliveredUoM_MEINS,
  Deliveries.RFMNG AS InvoiceQty_RFMNG,
  Deliveries.MEINS AS InvoiceUoM_MEINS,
  Deliveries.RFWRT AS InvoiceValue_RFWRT,
  Deliveries.WAERS AS InvoiceCurrency_WAERS
FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'vbfa')} AS SO
LEFT OUTER JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'vbfa')} AS Deliveries
  ON SO.VBELN = Deliveries.VBELV AND SO.mandt = Deliveries.mandt
    AND SO.POSNN = Deliveries.POSNV
    -- Invoice filter belongs in the ON clause: in WHERE it turned the LEFT JOIN
    -- into an inner join and dropped delivered-but-not-yet-billed flows.
    AND Deliveries.vbtyp_n IN ('M')
WHERE SO.vbtyp_V = 'C'
  AND SO.vbtyp_n IN ('J', 'T')
`
);
