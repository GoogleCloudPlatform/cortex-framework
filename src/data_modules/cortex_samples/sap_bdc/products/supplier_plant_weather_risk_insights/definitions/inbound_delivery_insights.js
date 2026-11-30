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
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const wxCommon = require("includes/weathernext_spatial_common.js");

// Default filters from table_settings.default.yaml:
// sap_client, inbound_delivery_categories_vbtyp, ocean_incoterms, critical_material_types, schedule_variance_thresholds
const cfg = wxCommon.getWeatherAndScheduleConfig(moduleConfig, tableConfig);
const C = wxCommon.CONSTANTS;
const dhMandtFilterClause = cfg.sapClient
  ? `\n      AND TRIM(CAST(dh.mandt AS STRING)) = '${cfg.sapClient}'`
  : "";
const diMandtFilterClause = cfg.sapClient
  ? `\n      AND TRIM(CAST(di.mandt AS STRING)) = '${cfg.sapClient}'`
  : "";
const dhMandtPartitionClause = cfg.sapClient
  ? "\n          NULLIF(TRIM(CAST(dh.mandt AS STRING)), ''),"
  : "";
const diMandtPartitionClause = cfg.sapClient
  ? "\n          NULLIF(TRIM(CAST(di.mandt AS STRING)), ''),"
  : "";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "delivery_document",
    "delivery_document_item",
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH po_items AS (
  SELECT
    purchase_order,
    purchase_order_item,
    material,
    plant,
    storage_location,
    order_quantity,
    po_quantity_unit,
    net_amount,
    net_price_amount,
    net_price_quantity,
    order_price_unit,
    is_completely_delivered,
    is_returns_item,
    goods_receipt_is_expected,
    unlimited_overdelivery_allowed,
    item_deletion_code,
    underdeliv_tol_pct,
    overdeliv_tol_pct,
    underdelivery_tolerance_limit,
    overdelivery_tolerance_limit,
    material_group,
    material_type,
    purchase_order_item_text,
    purchasing_group,
    item_supplier,
    item_supplying_supplier,
    item_supplying_plant,
    item_company_code,
    item_document_currency,
    item_purchase_order_date
  FROM (
    SELECT
      NULLIF(TRIM(poi.PurchaseOrder), '') AS purchase_order,
      NULLIF(TRIM(poi.PurchaseOrderItem), '') AS purchase_order_item,
      NULLIF(TRIM(poi.Material), '') AS material,
      NULLIF(TRIM(poi.Plant), '') AS plant,
      NULLIF(TRIM(poi.StorageLocation), '') AS storage_location,
      poi.OrderQuantity AS order_quantity,
      NULLIF(TRIM(poi.PurchaseOrderQuantityUnit), '') AS po_quantity_unit,
      poi.NetAmount AS net_amount,
      poi.NetPriceAmount AS net_price_amount,
      poi.NetPriceQuantity AS net_price_quantity,
      NULLIF(TRIM(poi.OrderPriceUnit), '') AS order_price_unit,
      poi.IsCompletelyDelivered AS is_completely_delivered,
      COALESCE(poi.IsReturnsItem, FALSE) AS is_returns_item,
      COALESCE(poi.GoodsReceiptIsExpected, TRUE) AS goods_receipt_is_expected,
      COALESCE(poi.UnlimitedOverdeliveryIsAllowed, FALSE) AS unlimited_overdelivery_allowed,
      COALESCE(
        NULLIF(TRIM(poi.PurgDocumentItemDeletionCode), ''),
        NULLIF(TRIM(poi.PurchasingDocumentDeletionCode), '')
      ) AS item_deletion_code,
      NULLIF(CAST(poi.UnderdelivTolrtdLmtRatioInPct AS FLOAT64), 0.0) AS underdeliv_tol_pct,
      NULLIF(CAST(poi.OverdelivTolrtdLmtRatioInPct AS FLOAT64), 0.0) AS overdeliv_tol_pct,
      COALESCE(
        (CAST(poi.UnderdelivTolrtdLmtRatioInPct AS FLOAT64) * CAST(poi.OrderQuantity AS FLOAT64)) / 100.0,
        0.0
      ) AS underdelivery_tolerance_limit,
      COALESCE(
        (CAST(poi.OverdelivTolrtdLmtRatioInPct AS FLOAT64) * CAST(poi.OrderQuantity AS FLOAT64)) / 100.0,
        0.0
      ) AS overdelivery_tolerance_limit,
      NULLIF(TRIM(poi.MaterialGroup), '') AS material_group,
      NULLIF(TRIM(poi.MaterialType), '') AS material_type,
      NULLIF(TRIM(poi.PurchaseOrderItemText), '') AS purchase_order_item_text,
      NULLIF(TRIM(poi.PurchasingGroup), '') AS purchasing_group,
      NULLIF(TRIM(poi.Supplier), '') AS item_supplier,
      NULLIF(TRIM(poi.SupplyingSupplier), '') AS item_supplying_supplier,
      NULLIF(TRIM(poi.SupplyingPlant), '') AS item_supplying_plant,
      NULLIF(TRIM(poi.CompanyCode), '') AS item_company_code,
      NULLIF(TRIM(poi.DocumentCurrency), '') AS item_document_currency,
      poi.PurchaseOrderDate AS item_purchase_order_date,
      ROW_NUMBER() OVER (
        PARTITION BY TRIM(poi.PurchaseOrder), LTRIM(TRIM(poi.PurchaseOrderItem), '0')
        ORDER BY poi.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcPurchaseOrder.projectId, moduleConfig.sources.sapBdcPurchaseOrder.datasetId, "purchaseorderitem")} AS poi
    WHERE
      poi.PurchaseOrder IS NOT NULL
  )
  WHERE
    _rn = 1
),

po_headers AS (
  SELECT
    purchase_order,
    supplier,
    header_supplying_supplier,
    header_supplying_plant,
    manual_supplier_address_id,
    purchasing_organization,
    company_code,
    purchase_order_date,
    creation_date,
    document_currency,
    purchase_order_type,
    purchase_order_subtype,
    incoterms_classification,
    incoterms_transfer_location,
    tax_return_country,
    vat_registration_country,
    language
  FROM (
    SELECT
      NULLIF(TRIM(poh.PurchaseOrder), '') AS purchase_order,
      NULLIF(TRIM(poh.Supplier), '') AS supplier,
      NULLIF(TRIM(poh.SupplyingSupplier), '') AS header_supplying_supplier,
      NULLIF(TRIM(poh.SupplyingPlant), '') AS header_supplying_plant,
      NULLIF(TRIM(poh.ManualSupplierAddressID), '') AS manual_supplier_address_id,
      NULLIF(TRIM(poh.PurchasingOrganization), '') AS purchasing_organization,
      NULLIF(TRIM(poh.CompanyCode), '') AS company_code,
      poh.PurchaseOrderDate AS purchase_order_date,
      poh.CreationDate AS creation_date,
      NULLIF(TRIM(poh.DocumentCurrency), '') AS document_currency,
      NULLIF(TRIM(poh.PurchaseOrderType), '') AS purchase_order_type,
      NULLIF(TRIM(poh.PurchaseOrderSubtype), '') AS purchase_order_subtype,
      NULLIF(TRIM(poh.IncotermsClassification), '') AS incoterms_classification,
      NULLIF(TRIM(poh.IncotermsTransferLocation), '') AS incoterms_transfer_location,
      NULLIF(TRIM(poh.TaxReturnCountry), '') AS tax_return_country,
      NULLIF(TRIM(poh.VATRegistrationCountry), '') AS vat_registration_country,
      NULLIF(TRIM(poh.Language), '') AS language,
      ROW_NUMBER() OVER (
        PARTITION BY poh.PurchaseOrder
        ORDER BY poh.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcPurchaseOrder.projectId, moduleConfig.sources.sapBdcPurchaseOrder.datasetId, "purchaseorder")} AS poh
    WHERE
      poh.PurchaseOrder IS NOT NULL
  )
  WHERE
    _rn = 1
),

po_schedule_lines_dedup AS (
  SELECT
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderScheduleLine,
    ScheduleLineDeliveryDate,
    SchedLineStscDeliveryDate,
    GoodsIssueDate,
    LoadingDate,
    ScheduleLineOrderQuantity,
    ScheduleLineOpenQuantity,
    RoughGoodsReceiptQty,
    StockTransferDeliveredQuantity,
    ScheduleLineIssuedQuantity,
    OpenPurchaseOrderNetAmount,
    IsCompletelyDelivered,
    IsReturnsItem
  FROM (
    SELECT
      NULLIF(TRIM(pos.PurchaseOrder), '') AS PurchaseOrder,
      NULLIF(TRIM(pos.PurchaseOrderItem), '') AS PurchaseOrderItem,
      NULLIF(TRIM(pos.PurchaseOrderScheduleLine), '') AS PurchaseOrderScheduleLine,
      pos.ScheduleLineDeliveryDate,
      pos.SchedLineStscDeliveryDate,
      pos.GoodsIssueDate,
      pos.LoadingDate,
      pos.ScheduleLineOrderQuantity,
      pos.ScheduleLineOpenQuantity,
      pos.RoughGoodsReceiptQty,
      pos.StockTransferDeliveredQuantity,
      pos.ScheduleLineIssuedQuantity,
      pos.OpenPurchaseOrderNetAmount,
      pos.IsCompletelyDelivered,
      pos.IsReturnsItem,
      ROW_NUMBER() OVER (
        PARTITION BY pos.PurchaseOrder, pos.PurchaseOrderItem, pos.PurchaseOrderScheduleLine
        ORDER BY pos.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcPurchaseOrder.projectId, moduleConfig.sources.sapBdcPurchaseOrder.datasetId, "purchaseorderscheduleline")} AS pos
    WHERE
      pos.PurchaseOrder IS NOT NULL
  )
  WHERE
    _rn = 1
),

po_schedule_lines AS (
  SELECT
    pos.PurchaseOrder AS purchase_order,
    pos.PurchaseOrderItem AS purchase_order_item,
    COUNT(DISTINCT pos.PurchaseOrderScheduleLine) AS schedule_line_count,
    MIN(pos.ScheduleLineDeliveryDate) AS earliest_schedule_line_delivery_date,
    MAX(pos.ScheduleLineDeliveryDate) AS latest_schedule_line_delivery_date,
    MIN(pos.SchedLineStscDeliveryDate) AS statistical_delivery_date,
    MIN(pos.GoodsIssueDate) AS schedule_line_goods_issue_date,
    MIN(pos.LoadingDate) AS schedule_line_loading_date,
    SUM(COALESCE(CAST(pos.ScheduleLineOrderQuantity AS FLOAT64), 0.0)) AS schedule_line_ordered_quantity,
    SUM(COALESCE(CAST(pos.ScheduleLineOpenQuantity AS FLOAT64), 0.0)) AS schedule_line_open_quantity,
    -- In SAP S/4HANA CDS (I_PurOrdScheduleLineAPI01 / BDC purchaseorderscheduleline),
    -- EKET.WEMNG (Quantity of Goods Received) is exposed under the CDS element name RoughGoodsReceiptQty
    -- and equals ScheduleLineOrderQuantity - ScheduleLineOpenQuantity.
    SUM(
      GREATEST(
        0.0,
        COALESCE(CAST(pos.ScheduleLineOrderQuantity AS FLOAT64), 0.0) - COALESCE(CAST(pos.ScheduleLineOpenQuantity AS FLOAT64), 0.0),
        COALESCE(CAST(pos.RoughGoodsReceiptQty AS FLOAT64), 0.0)
      )
    ) AS quantity_of_goods_received_wemng,
    SUM(COALESCE(CAST(pos.StockTransferDeliveredQuantity AS FLOAT64), 0.0)) AS stock_transfer_delivered_quantity,
    SUM(COALESCE(CAST(pos.ScheduleLineIssuedQuantity AS FLOAT64), 0.0)) AS schedule_line_issued_quantity,
    CAST(SUM(COALESCE(pos.OpenPurchaseOrderNetAmount, 0)) AS NUMERIC) AS open_po_net_amount,
    LOGICAL_AND(COALESCE(pos.IsCompletelyDelivered, FALSE)) AS schedule_line_is_completely_delivered,
    LOGICAL_OR(COALESCE(pos.IsReturnsItem, FALSE)) AS schedule_line_is_returns_item
  FROM
    po_schedule_lines_dedup AS pos
  GROUP BY
    pos.PurchaseOrder,
    pos.PurchaseOrderItem
),

organization_addresses AS (
  SELECT
    address_id,
    city_name,
    postal_code,
    region,
    country
  FROM (
    SELECT
      NULLIF(TRIM(addr.AddressID), '') AS address_id,
      NULLIF(TRIM(addr.CityName), '') AS city_name,
      NULLIF(TRIM(addr.PostalCode), '') AS postal_code,
      NULLIF(TRIM(addr.Region), '') AS region,
      NULLIF(TRIM(addr.Country), '') AS country,
      ROW_NUMBER() OVER (
        PARTITION BY TRIM(addr.AddressID)
        ORDER BY
          CASE WHEN NULLIF(TRIM(addr.AddressRepresentationCode), '') IS NULL THEN 0 ELSE 1 END ASC,
          addr.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcAddress.projectId, moduleConfig.sources.sapBdcAddress.datasetId, "organizationaddress")} AS addr
    WHERE
      NULLIF(TRIM(addr.AddressID), '') IS NOT NULL
  )
  WHERE
    _rn = 1
),

suppliers AS (
  SELECT
    sup.supplier,
    sup.supplier_name,
    COALESCE(sup.supplier_country, addr.country) AS supplier_country,
    COALESCE(sup.supplier_city, addr.city_name) AS supplier_city,
    COALESCE(sup.supplier_postal_code, addr.postal_code) AS supplier_postal_code,
    COALESCE(sup.supplier_region, addr.region) AS supplier_region,
    sup.supplier_plant,
    sup.deletion_indicator
  FROM (
    SELECT
      NULLIF(TRIM(s.Supplier), '') AS supplier,
      NULLIF(TRIM(s.SupplierName), '') AS supplier_name,
      NULLIF(TRIM(s.Country), '') AS supplier_country,
      NULLIF(TRIM(s.CityName), '') AS supplier_city,
      NULLIF(TRIM(s.PostalCode), '') AS supplier_postal_code,
      NULLIF(TRIM(s.Region), '') AS supplier_region,
      NULLIF(TRIM(s.SupplierPlant), '') AS supplier_plant,
      NULLIF(TRIM(s.AddressID), '') AS address_id,
      COALESCE(s.DeletionIndicator, s.PurchasingIsBlocked, s.PostingIsBlocked, FALSE) AS deletion_indicator,
      ROW_NUMBER() OVER (
        PARTITION BY s.Supplier
        ORDER BY s.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcSupplier.projectId, moduleConfig.sources.sapBdcSupplier.datasetId, "supplier")} AS s
    WHERE
      s.Supplier IS NOT NULL
  ) AS sup
  LEFT JOIN
    organization_addresses AS addr
    ON sup.address_id = addr.address_id
  WHERE
    sup._rn = 1
),

companies AS (
  SELECT
    company_code,
    company_code_name,
    company_currency
  FROM (
    SELECT
      NULLIF(TRIM(co.Company), '') AS company_code,
      NULLIF(TRIM(co.CompanyName), '') AS company_code_name,
      NULLIF(TRIM(co.CompanyCurrency), '') AS company_currency,
      ROW_NUMBER() OVER (
        PARTITION BY co.Company
        ORDER BY co.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcCompany.projectId, moduleConfig.sources.sapBdcCompany.datasetId, "company")} AS co
    WHERE
      co.Company IS NOT NULL
  )
  WHERE
    _rn = 1
),

plants AS (
  SELECT
    pl.plant,
    pl.plant_name,
    COALESCE(pl.plant_country, addr.country) AS plant_country,
    addr.city_name AS plant_city,
    addr.postal_code AS plant_postal_code,
    addr.region AS plant_region
  FROM (
    SELECT
      NULLIF(TRIM(p.Plant), '') AS plant,
      NULLIF(TRIM(p.PlantName), '') AS plant_name,
      NULLIF(TRIM(p.Country), '') AS plant_country,
      NULLIF(TRIM(p.AddressID), '') AS address_id,
      ROW_NUMBER() OVER (
        PARTITION BY p.Plant
        ORDER BY p.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcPlant.projectId, moduleConfig.sources.sapBdcPlant.datasetId, "plant")} AS p
    WHERE
      p.Plant IS NOT NULL
  ) AS pl
  LEFT JOIN
    organization_addresses AS addr
    ON pl.address_id = addr.address_id
  WHERE
    pl._rn = 1
),

products AS (
  SELECT
    product,
    product_type,
    product_group,
    base_unit,
    gross_weight,
    weight_unit
  FROM (
    SELECT
      NULLIF(TRIM(pr.Product), '') AS product,
      NULLIF(TRIM(pr.ProductType), '') AS product_type,
      NULLIF(TRIM(pr.ProductGroup), '') AS product_group,
      NULLIF(TRIM(pr.BaseUnit), '') AS base_unit,
      pr.GrossWeight AS gross_weight,
      NULLIF(TRIM(pr.WeightUnit), '') AS weight_unit,
      ROW_NUMBER() OVER (
        PARTITION BY pr.Product
        ORDER BY pr.__TIMESTAMP DESC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcProduct.projectId, moduleConfig.sources.sapBdcProduct.datasetId, "product")} AS pr
    WHERE
      pr.Product IS NOT NULL
  )
  WHERE
    _rn = 1
),

-- SAP BDC Delivery Headers (LIKP via Delta Sharing) deduplicated on latest recordstamp before filtering tombstones
delivery_headers_dedup AS (
  SELECT
    client_mandt,
    document_number_vbeln,
    vendor_account_number_lifnr,
    bill_of_lading_bolnr,
    external_delivery_note_id_lifex,
    reference_document_number_xblnr,
    means_of_transport_id_traid,
    shipping_point_receiving_point_vstel,
    route_route,
    means_of_transport_type_traty,
    incoterms_part1_inco1,
    sales_document_category_vbtyp,
    delivery_date_lfdat,
    creation_date_erdat,
    planned_goods_movement_date_wadat,
    loading_date_lddat,
    proof_of_delivery_date_podat,
    actual_goods_movement_date_wadat_ist
  FROM (
    SELECT
      NULLIF(TRIM(CAST(dh.mandt AS STRING)), '') AS client_mandt,
      CASE
        WHEN REGEXP_CONTAINS(TRIM(CAST(dh.vbeln AS STRING)), r'^[0-9]{1,10}$')
          THEN LPAD(TRIM(CAST(dh.vbeln AS STRING)), 10, '0')
        ELSE NULLIF(TRIM(CAST(dh.vbeln AS STRING)), '')
      END AS document_number_vbeln,
      CASE
        WHEN REGEXP_CONTAINS(TRIM(CAST(dh.lifnr AS STRING)), r'^[0-9]{1,10}$')
          THEN LPAD(TRIM(CAST(dh.lifnr AS STRING)), 10, '0')
        ELSE NULLIF(TRIM(CAST(dh.lifnr AS STRING)), '')
      END AS vendor_account_number_lifnr,
      NULLIF(TRIM(dh.bolnr), '') AS bill_of_lading_bolnr,
      NULLIF(TRIM(dh.lifex), '') AS external_delivery_note_id_lifex,
      NULLIF(TRIM(dh.xblnr), '') AS reference_document_number_xblnr,
      NULLIF(TRIM(dh.traid), '') AS means_of_transport_id_traid,
      NULLIF(TRIM(dh.vstel), '') AS shipping_point_receiving_point_vstel,
      NULLIF(TRIM(dh.route), '') AS route_route,
      NULLIF(TRIM(dh.traty), '') AS means_of_transport_type_traty,
      NULLIF(TRIM(dh.inco1), '') AS incoterms_part1_inco1,
      NULLIF(TRIM(dh.vbtyp), '') AS sales_document_category_vbtyp,
      dh.lfdat AS delivery_date_lfdat,
      dh.erdat AS creation_date_erdat,
      dh.wadat AS planned_goods_movement_date_wadat,
      dh.lddat AS loading_date_lddat,
      dh.podat AS proof_of_delivery_date_podat,
      dh.wadat_ist AS actual_goods_movement_date_wadat_ist,
      COALESCE(UPPER(TRIM(CAST(dh.is_deleted AS STRING))), '') AS is_deleted_str,
      COALESCE(UPPER(TRIM(CAST(dh.operation_flag AS STRING))), '') AS operation_flag_str,
      ROW_NUMBER() OVER (
        PARTITION BY${dhMandtPartitionClause}
          CASE
            WHEN REGEXP_CONTAINS(TRIM(CAST(dh.vbeln AS STRING)), r'^[0-9]{1,10}$')
              THEN LPAD(TRIM(CAST(dh.vbeln AS STRING)), 10, '0')
            ELSE NULLIF(TRIM(CAST(dh.vbeln AS STRING)), '')
          END
        ORDER BY dh.recordstamp DESC, CAST(dh.mandt AS STRING) ASC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcDeliveryHeader.projectId, moduleConfig.sources.sapBdcDeliveryHeader.datasetId, cfg.bdcDeliveryHeaderTable)} AS dh
    WHERE
      dh.vbeln IS NOT NULL${dhMandtFilterClause}
  )
  WHERE
    _rn = 1
    AND is_deleted_str NOT IN ('TRUE', 'X', '1')
    AND operation_flag_str != 'D'
),

-- SAP BDC Delivery Items (LIPS via Delta Sharing) deduplicated on latest recordstamp before filtering tombstones
delivery_items_dedup AS (
  SELECT
    client_mandt,
    document_number_vbeln,
    item_number_posnr,
    internal_reference_document_number_vgbel,
    internal_reference_document_item_vgpos,
    actual_quantity_delivered_in_sales_units_lfimg,
    net_weight_ntgew,
    base_unit_of_measure_meins,
    material_number_matnr,
    plant_werks,
    storage_location_lgort,
    sd_document_category_vbtyv
  FROM (
    SELECT
      NULLIF(TRIM(CAST(di.mandt AS STRING)), '') AS client_mandt,
      CASE
        WHEN REGEXP_CONTAINS(TRIM(CAST(di.vbeln AS STRING)), r'^[0-9]{1,10}$')
          THEN LPAD(TRIM(CAST(di.vbeln AS STRING)), 10, '0')
        ELSE NULLIF(TRIM(CAST(di.vbeln AS STRING)), '')
      END AS document_number_vbeln,
      CASE
        WHEN REGEXP_CONTAINS(TRIM(CAST(di.posnr AS STRING)), r'^[0-9]{1,6}$')
          THEN LPAD(TRIM(CAST(di.posnr AS STRING)), 6, '0')
        ELSE NULLIF(TRIM(CAST(di.posnr AS STRING)), '')
      END AS item_number_posnr,
      CASE
        WHEN REGEXP_CONTAINS(TRIM(CAST(di.vgbel AS STRING)), r'^[0-9]{1,10}$')
          THEN LPAD(TRIM(CAST(di.vgbel AS STRING)), 10, '0')
        ELSE NULLIF(TRIM(CAST(di.vgbel AS STRING)), '')
      END AS internal_reference_document_number_vgbel,
      CASE
        WHEN REGEXP_CONTAINS(TRIM(CAST(di.vgpos AS STRING)), r'^[0-9]{1,6}$')
          THEN LPAD(TRIM(CAST(di.vgpos AS STRING)), 6, '0')
        WHEN REGEXP_CONTAINS(TRIM(CAST(di.posnv AS STRING)), r'^[0-9]{1,6}$')
          THEN LPAD(TRIM(CAST(di.posnv AS STRING)), 6, '0')
        WHEN NOT REGEXP_CONTAINS(COALESCE(TRIM(CAST(di.vgpos AS STRING)), ''), r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
          THEN COALESCE(
            NULLIF(TRIM(CAST(di.vgpos AS STRING)), ''),
            NULLIF(TRIM(CAST(di.posnv AS STRING)), '')
          )
        ELSE NULLIF(TRIM(CAST(di.posnv AS STRING)), '')
      END AS internal_reference_document_item_vgpos,
      CAST(di.lfimg AS NUMERIC) AS actual_quantity_delivered_in_sales_units_lfimg,
      CAST(di.ntgew AS NUMERIC) AS net_weight_ntgew,
      NULLIF(TRIM(di.meins), '') AS base_unit_of_measure_meins,
      NULLIF(TRIM(di.matnr), '') AS material_number_matnr,
      NULLIF(TRIM(di.werks), '') AS plant_werks,
      NULLIF(TRIM(di.lgort), '') AS storage_location_lgort,
      NULLIF(TRIM(di.vbtyv), '') AS sd_document_category_vbtyv,
      COALESCE(UPPER(TRIM(CAST(di.is_deleted AS STRING))), '') AS is_deleted_str,
      COALESCE(UPPER(TRIM(CAST(di.operation_flag AS STRING))), '') AS operation_flag_str,
      ROW_NUMBER() OVER (
        PARTITION BY${diMandtPartitionClause}
          CASE
            WHEN REGEXP_CONTAINS(TRIM(CAST(di.vbeln AS STRING)), r'^[0-9]{1,10}$')
              THEN LPAD(TRIM(CAST(di.vbeln AS STRING)), 10, '0')
            ELSE NULLIF(TRIM(CAST(di.vbeln AS STRING)), '')
          END,
          CASE
            WHEN REGEXP_CONTAINS(TRIM(CAST(di.posnr AS STRING)), r'^[0-9]{1,6}$')
              THEN LPAD(TRIM(CAST(di.posnr AS STRING)), 6, '0')
            ELSE NULLIF(TRIM(CAST(di.posnr AS STRING)), '')
          END
        ORDER BY di.recordstamp DESC, CAST(di.mandt AS STRING) ASC
      ) AS _rn
    FROM
      ${ctx.ref(moduleConfig.sources.sapBdcDeliveryItem.projectId, moduleConfig.sources.sapBdcDeliveryItem.datasetId, cfg.bdcDeliveryItemTable)} AS di
    WHERE
      di.vbeln IS NOT NULL${diMandtFilterClause}
  )
  WHERE
    _rn = 1
    AND is_deleted_str NOT IN ('TRUE', 'X', '1')
    AND operation_flag_str != 'D'
),

-- Inbound / Purchase-Order-linked SAP deliveries
delivery_items_raw AS (
  SELECT
    deliv_item.client_mandt,
    deliv_item.document_number_vbeln AS delivery_document,
    deliv_item.item_number_posnr AS delivery_document_item,
    deliv_item.internal_reference_document_number_vgbel AS purchase_order,
    deliv_item.internal_reference_document_item_vgpos AS purchase_order_item_vgpos,
    deliv_item.actual_quantity_delivered_in_sales_units_lfimg AS delivery_quantity,
    deliv_item.net_weight_ntgew,
    deliv_item.base_unit_of_measure_meins AS delivery_base_unit,
    deliv_item.material_number_matnr AS delivery_material,
    deliv_item.plant_werks AS delivery_plant,
    deliv_item.storage_location_lgort AS delivery_storage_location,
    deliv_header.vendor_account_number_lifnr AS delivery_vendor,

    deliv_header.bill_of_lading_bolnr,
    deliv_header.shipping_point_receiving_point_vstel AS shipping_point,
    deliv_header.route_route AS route_id,
    deliv_header.means_of_transport_type_traty,
    deliv_header.incoterms_part1_inco1,
    deliv_header.delivery_date_lfdat AS planned_delivery_date,
    deliv_header.creation_date_erdat AS delivery_creation_date,
    deliv_header.planned_goods_movement_date_wadat,
    deliv_header.loading_date_lddat,
    COALESCE(
      deliv_header.proof_of_delivery_date_podat,
      deliv_header.actual_goods_movement_date_wadat_ist
    ) AS actual_delivery_date,
    deliv_header.proof_of_delivery_date_podat,
    deliv_header.actual_goods_movement_date_wadat_ist
  FROM
    delivery_items_dedup AS deliv_item
  INNER JOIN
    delivery_headers_dedup AS deliv_header
    ON deliv_item.client_mandt IS NOT DISTINCT FROM deliv_header.client_mandt
    AND deliv_item.document_number_vbeln = deliv_header.document_number_vbeln
  WHERE
    deliv_item.document_number_vbeln IS NOT NULL
    AND deliv_item.internal_reference_document_number_vgbel IS NOT NULL
    AND (
      deliv_header.sales_document_category_vbtyp IS NULL
      OR deliv_header.sales_document_category_vbtyp IN (${cfg.inboundDeliveryCategoriesVbtypSql})
    )
    AND (
      EXISTS (
        SELECT 1
        FROM po_headers AS h_chk
        WHERE h_chk.purchase_order = deliv_item.internal_reference_document_number_vgbel
      )
      OR deliv_header.sales_document_category_vbtyp IN (${cfg.inboundDeliveryCategoriesVbtypSql})
      OR deliv_item.sd_document_category_vbtyv IN (${cfg.inboundDeliveryCategoriesVbtypSql})
    )
),

-- Normalize 6-digit SAP VGPOS ('000010') to 5-digit BDC PurchaseOrderItem ('00010')
-- via a deterministic 1:1 LEFT JOIN on (purchase_order, LTRIM(..., '0'))
delivery_po_matched AS (
  SELECT
    d.*,
    COALESCE(
      i.purchase_order_item,
      d.purchase_order_item_vgpos
    ) AS resolved_purchase_order_item,
    i.material AS po_material,
    i.plant AS po_plant,
    i.storage_location AS po_storage_location,
    i.order_quantity,
    i.po_quantity_unit,
    i.net_amount,
    i.net_price_amount,
    i.net_price_quantity,
    i.order_price_unit,
    i.is_completely_delivered,
    i.is_returns_item,
    i.goods_receipt_is_expected,
    i.unlimited_overdelivery_allowed,
    i.item_deletion_code,
    i.underdeliv_tol_pct,
    i.overdeliv_tol_pct,
    i.underdelivery_tolerance_limit,
    i.overdelivery_tolerance_limit,
    i.material_group,
    i.material_type,
    i.purchase_order_item_text,
    i.purchasing_group,
    i.item_supplier,
    i.item_supplying_supplier,
    i.item_supplying_plant,
    i.item_company_code,
    i.item_document_currency,
    i.item_purchase_order_date
  FROM
    delivery_items_raw AS d
  LEFT JOIN
    po_items AS i
    ON d.purchase_order = i.purchase_order
   AND LTRIM(d.purchase_order_item_vgpos, '0') = LTRIM(i.purchase_order_item, '0')
),

-- Aggregate deliveries per resolved (purchase_order, purchase_order_item) to compute
-- cumulative delivered quantities and max actual delivery date across split deliveries without fan-out
po_deliveries_summary AS (
  SELECT
    m.purchase_order,
    m.resolved_purchase_order_item,
    SUM(COALESCE(m.delivery_quantity, 0.0)) AS po_cumulative_delivered_quantity,
    LOGICAL_AND(
      m.delivery_base_unit IS NULL
      OR m.po_quantity_unit IS NULL
      OR m.delivery_base_unit = m.po_quantity_unit
    ) AS po_all_delivery_units_compatible,
    COUNT(DISTINCT m.delivery_document) AS po_associated_deliveries_count,
    COUNT(*) AS po_associated_delivery_items_count,
    MAX(m.actual_delivery_date) AS max_po_actual_delivery_date
  FROM
    delivery_po_matched AS m
  WHERE
    m.resolved_purchase_order_item IS NOT NULL
  GROUP BY
    m.purchase_order,
    m.resolved_purchase_order_item
),

enriched_deliveries AS (
  SELECT
    d.*,
    h.supplier AS header_supplier,
    h.header_supplying_supplier,
    h.header_supplying_plant,
    h.manual_supplier_address_id,
    h.purchasing_organization,
    COALESCE(h.company_code, d.item_company_code) AS company_code,
    COALESCE(h.purchase_order_date, d.item_purchase_order_date) AS purchase_order_date,
    COALESCE(h.document_currency, d.item_document_currency) AS document_currency,
    COALESCE(d.incoterms_part1_inco1, h.incoterms_classification) AS resolved_incoterms_classification,
    h.tax_return_country,
    h.vat_registration_country,
    psl.schedule_line_count,
    psl.earliest_schedule_line_delivery_date,
    psl.latest_schedule_line_delivery_date,
    psl.statistical_delivery_date,
    psl.schedule_line_goods_issue_date,
    psl.schedule_line_loading_date,
    COALESCE(d.is_completely_delivered, psl.schedule_line_is_completely_delivered, FALSE) AS effective_is_completely_delivered,
    COALESCE(d.is_returns_item, psl.schedule_line_is_returns_item, FALSE) AS effective_is_returns_item,
    -- Matches VendorPerformance MAX(ItemDeliveryDate_EINDT) per PO item
    COALESCE(psl.latest_schedule_line_delivery_date, d.planned_delivery_date) AS effective_committed_delivery_date,
    COALESCE(psl.statistical_delivery_date, d.planned_delivery_date) AS effective_statistical_delivery_date,
    CASE
      WHEN COALESCE(h.purchase_order_date, d.item_purchase_order_date) IS NOT NULL
       AND DATE_DIFF(d.planned_delivery_date, COALESCE(h.purchase_order_date, d.item_purchase_order_date), DAY) BETWEEN 0 AND 365
        THEN COALESCE(h.purchase_order_date, d.item_purchase_order_date)
      ELSE COALESCE(d.delivery_creation_date, d.planned_goods_movement_date_wadat, d.loading_date_lddat, d.planned_delivery_date)
    END AS effective_order_anchor_date,
    COALESCE(
      d.loading_date_lddat,
      d.planned_goods_movement_date_wadat,
      psl.schedule_line_goods_issue_date,
      psl.schedule_line_loading_date,
      d.delivery_creation_date,
      CASE
        WHEN COALESCE(h.purchase_order_date, d.item_purchase_order_date) IS NOT NULL
         AND DATE_DIFF(d.planned_delivery_date, COALESCE(h.purchase_order_date, d.item_purchase_order_date), DAY) BETWEEN 0 AND 365
          THEN COALESCE(h.purchase_order_date, d.item_purchase_order_date)
        ELSE d.planned_delivery_date
      END
    ) AS effective_dispatch_anchor_date,
    psl.schedule_line_open_quantity,
    psl.open_po_net_amount,
    COALESCE(
      NULLIF(psl.quantity_of_goods_received_wemng, 0.0),
      NULLIF(psl.stock_transfer_delivered_quantity, 0.0)
    ) AS schedule_line_delivered_quantity,
    COALESCE(
      po_deliv.po_all_delivery_units_compatible,
      d.delivery_base_unit IS NULL OR d.po_quantity_unit IS NULL OR d.delivery_base_unit = d.po_quantity_unit
    ) AS po_all_delivery_units_compatible,
    po_deliv.po_associated_delivery_items_count,
    ROUND(
      COALESCE(
        NULLIF(CAST(d.delivery_quantity AS FLOAT64), 0.0),
        CASE
          WHEN (d.delivery_base_unit IS NULL OR d.po_quantity_unit IS NULL OR d.delivery_base_unit = d.po_quantity_unit)
           AND COALESCE(CAST(po_deliv.po_cumulative_delivered_quantity AS FLOAT64), 0.0) = 0.0
            THEN COALESCE(
              SAFE_DIVIDE(
                COALESCE(
                  NULLIF(psl.quantity_of_goods_received_wemng, 0.0),
                  NULLIF(psl.stock_transfer_delivered_quantity, 0.0)
                ),
                CAST(GREATEST(COALESCE(po_deliv.po_associated_delivery_items_count, 1), 1) AS FLOAT64)
              ),
              CASE
                WHEN COALESCE(d.is_completely_delivered, psl.schedule_line_is_completely_delivered, FALSE)
                 AND NOT COALESCE(d.goods_receipt_is_expected, TRUE)
                 AND d.item_deletion_code IS NULL
                 AND COALESCE(CAST(d.order_quantity AS FLOAT64), 0.0) > 0.0
                  THEN SAFE_DIVIDE(
                    CAST(d.order_quantity AS FLOAT64),
                    CAST(GREATEST(COALESCE(po_deliv.po_associated_delivery_items_count, 1), 1) AS FLOAT64)
                  )
                ELSE NULL
              END
            )
          ELSE NULL
        END,
        0.0
      ),
      2
    ) AS effective_delivery_quantity,
    -- Matches VendorPerformance cumulative Goods Receipt quantity adapted for BDC schema
    ROUND(
      COALESCE(
        CASE
          WHEN COALESCE(po_deliv.po_all_delivery_units_compatible, FALSE)
           AND (d.delivery_base_unit IS NULL OR d.po_quantity_unit IS NULL OR d.delivery_base_unit = d.po_quantity_unit)
            THEN NULLIF(CAST(po_deliv.po_cumulative_delivered_quantity AS FLOAT64), 0.0)
          ELSE NULL
        END,
        NULLIF(psl.quantity_of_goods_received_wemng, 0.0),
        NULLIF(psl.stock_transfer_delivered_quantity, 0.0),
        CASE
          WHEN COALESCE(d.is_completely_delivered, psl.schedule_line_is_completely_delivered, FALSE)
           AND NOT COALESCE(d.goods_receipt_is_expected, TRUE)
           AND d.item_deletion_code IS NULL
           AND COALESCE(CAST(d.order_quantity AS FLOAT64), 0.0) > 0.0
            THEN CAST(d.order_quantity AS FLOAT64)
          ELSE NULL
        END,
        0.0
      ),
      2
    ) AS effective_po_cumulative_delivered_quantity,
    po_deliv.po_associated_deliveries_count,
    po_deliv.max_po_actual_delivery_date,

    -- Explicit SAP Origin Entities (Ordering Supplier, Goods Supplier LLIEF, Supplying Plant RESWK)
    COALESCE(h.supplier, d.item_supplier, d.delivery_vendor) AS ordering_supplier,
    COALESCE(d.item_supplying_supplier, h.header_supplying_supplier) AS supplying_supplier,
    COALESCE(d.item_supplying_plant, h.header_supplying_plant, sup_goods.supplier_plant, s.supplier_plant) AS supplying_plant,
    CASE
      WHEN manual_sup_addr.address_id IS NOT NULL THEN '${C.ORIGIN_TYPE.MANUAL_PO_ADDRESS_OVERRIDE}'
      WHEN COALESCE(d.item_supplying_supplier, h.header_supplying_supplier) IS NOT NULL THEN '${C.ORIGIN_TYPE.GOODS_SUPPLIER_PARTNER_LLIEF}'
      WHEN COALESCE(d.item_supplying_plant, h.header_supplying_plant, sup_goods.supplier_plant, s.supplier_plant) IS NOT NULL THEN '${C.ORIGIN_TYPE.INTERNAL_SUPPLYING_PLANT_STO}'
      ELSE '${C.ORIGIN_TYPE.ORDERING_SUPPLIER_MASTER}'
    END AS origin_location_type,
    COALESCE(
      d.item_supplying_supplier,
      h.header_supplying_supplier,
      d.item_supplying_plant,
      h.header_supplying_plant,
      h.supplier,
      d.item_supplier,
      d.delivery_vendor
    ) AS resolved_supplier_id,

    -- 4-Step SAP Physical Origin Waterfall:
    -- 1. Manual PO Supplier Address Override (EKKO.ManualSupplierAddressID / ADRNR)
    -- 2. Goods Supplier / Delivering Partner (EKPO.SupplyingSupplier / EKKO.SupplyingSupplier / LLIEF)
    -- 3. Internal Supplying Plant for STOs (EKPO.SupplyingPlant / EKKO.SupplyingPlant / RESWK / LFA1.WERKS)
    -- 4. Main Ordering / Invoicing Supplier (EKKO.Supplier / EKPO.Supplier / LIKP.LIFNR)
    COALESCE(
      sup_goods.supplier_name,
      pl_sup.plant_name,
      s.supplier_name
    ) AS sap_supplier_name,
    COALESCE(
      manual_sup_addr.country,
      sup_goods.supplier_country,
      pl_sup.plant_country,
      s.supplier_country
    ) AS sap_supplier_country,
    COALESCE(
      manual_sup_addr.region,
      sup_goods.supplier_region,
      pl_sup.plant_region,
      s.supplier_region
    ) AS sap_supplier_region,
    COALESCE(
      manual_sup_addr.city_name,
      sup_goods.supplier_city,
      pl_sup.plant_city,
      s.supplier_city
    ) AS sap_supplier_city,
    COALESCE(
      manual_sup_addr.postal_code,
      sup_goods.supplier_postal_code,
      pl_sup.plant_postal_code,
      s.supplier_postal_code
    ) AS sap_supplier_postal_code,
    COALESCE(sup_goods.deletion_indicator, s.deletion_indicator, FALSE) AS sap_supplier_blocked,
    co.company_code_name,
    co.company_currency,
    COALESCE(d.delivery_plant, d.po_plant) AS resolved_target_location,
    COALESCE(d.delivery_storage_location, d.po_storage_location) AS resolved_storage_location,
    COALESCE(pl_deliv.plant_name, pl_po.plant_name, d.delivery_plant) AS resolved_plant_name,
    UPPER(TRIM(COALESCE(
      pl_deliv.plant_country,
      pl_po.plant_country
    ))) AS resolved_plant_country,
    COALESCE(pl_deliv.plant_city, pl_po.plant_city) AS resolved_plant_city,
    COALESCE(pl_deliv.plant_postal_code, pl_po.plant_postal_code) AS resolved_plant_postal_code,
    COALESCE(pl_deliv.plant_region, pl_po.plant_region) AS resolved_plant_region,
    pr.product_group,
    pr.base_unit AS product_base_unit
  FROM
    delivery_po_matched AS d
  LEFT JOIN
    po_headers AS h
    ON d.purchase_order = h.purchase_order
  LEFT JOIN
    po_schedule_lines AS psl
    ON d.purchase_order = psl.purchase_order
   AND d.resolved_purchase_order_item = psl.purchase_order_item
  LEFT JOIN
    po_deliveries_summary AS po_deliv
    ON d.purchase_order = po_deliv.purchase_order
   AND d.resolved_purchase_order_item = po_deliv.resolved_purchase_order_item
  LEFT JOIN
    organization_addresses AS manual_sup_addr
    ON h.manual_supplier_address_id = manual_sup_addr.address_id
  LEFT JOIN
    suppliers AS sup_goods
    ON COALESCE(d.item_supplying_supplier, h.header_supplying_supplier) = sup_goods.supplier
  LEFT JOIN
    suppliers AS s
    ON COALESCE(h.supplier, d.item_supplier, d.delivery_vendor) = s.supplier
  LEFT JOIN
    plants AS pl_sup
    ON COALESCE(d.item_supplying_plant, h.header_supplying_plant, sup_goods.supplier_plant, s.supplier_plant) = pl_sup.plant
  LEFT JOIN
    companies AS co
    ON COALESCE(h.company_code, d.item_company_code) = co.company_code
  LEFT JOIN
    plants AS pl_deliv
    ON d.delivery_plant = pl_deliv.plant
  LEFT JOIN
    plants AS pl_po
    ON d.po_plant = pl_po.plant
  LEFT JOIN
    products AS pr
    ON COALESCE(d.delivery_material, d.po_material) = pr.product
),

-- Compute SAP-Native Empirical Transit Lead-Time, Reliability & Volatility per Supplier-to-Plant Lane (Zero D&B Dependency)
sap_supplier_lane_benchmarks AS (
  SELECT
    lane.*,
    ROUND(
      SAFE_DIVIDE(
        SUM(lane.lane_avg_lead_time_days * lane.lane_completed_delivery_count) OVER (PARTITION BY lane.supplier),
        NULLIF(SUM(IF(lane.lane_avg_lead_time_days IS NOT NULL, lane.lane_completed_delivery_count, 0)) OVER (PARTITION BY lane.supplier), 0)
      ),
      2
    ) AS supplier_avg_lead_time_days,
    ROUND(
      COALESCE(
        SAFE_DIVIDE(
          SUM(lane.lane_avg_lead_time_days * lane.lane_completed_delivery_count) OVER (PARTITION BY lane.is_cross_border),
          NULLIF(SUM(IF(lane.lane_avg_lead_time_days IS NOT NULL, lane.lane_completed_delivery_count, 0)) OVER (PARTITION BY lane.is_cross_border), 0)
        ),
        SAFE_DIVIDE(
          SUM(lane.lane_avg_lead_time_days * lane.lane_completed_delivery_count) OVER (),
          NULLIF(SUM(IF(lane.lane_avg_lead_time_days IS NOT NULL, lane.lane_completed_delivery_count, 0)) OVER (), 0)
        )
      ),
      2
    ) AS overall_avg_lead_time_days,
    ROUND(
      SAFE_DIVIDE(
        SUM(lane.lane_on_time_reliability_score * lane.lane_otif_delivery_count) OVER (PARTITION BY lane.supplier),
        NULLIF(SUM(IF(lane.lane_on_time_reliability_score IS NOT NULL, lane.lane_otif_delivery_count, 0)) OVER (PARTITION BY lane.supplier), 0)
      ),
      1
    ) AS supplier_on_time_reliability_score,
    ROUND(
      COALESCE(
        SAFE_DIVIDE(
          SUM(lane.lane_on_time_reliability_score * lane.lane_otif_delivery_count) OVER (PARTITION BY lane.is_cross_border),
          NULLIF(SUM(IF(lane.lane_on_time_reliability_score IS NOT NULL, lane.lane_otif_delivery_count, 0)) OVER (PARTITION BY lane.is_cross_border), 0)
        ),
        SAFE_DIVIDE(
          SUM(lane.lane_on_time_reliability_score * lane.lane_otif_delivery_count) OVER (),
          NULLIF(SUM(IF(lane.lane_on_time_reliability_score IS NOT NULL, lane.lane_otif_delivery_count, 0)) OVER (), 0)
        )
      ),
      1
    ) AS overall_on_time_reliability_score,
    ROUND(AVG(lane.lane_lead_time_stddev_days) OVER (PARTITION BY lane.supplier), 2) AS supplier_lead_time_stddev_days,
    ROUND(
      COALESCE(
        AVG(lane.lane_lead_time_stddev_days) OVER (PARTITION BY lane.is_cross_border),
        AVG(lane.lane_lead_time_stddev_days) OVER ()
      ),
      2
    ) AS overall_lead_time_stddev_days
  FROM (
    SELECT
      e.resolved_supplier_id AS supplier,
      e.resolved_target_location AS target_location,
      LOGICAL_OR(
        UPPER(TRIM(COALESCE(e.sap_supplier_country, e.tax_return_country, e.vat_registration_country)))
        IS DISTINCT FROM UPPER(TRIM(e.resolved_plant_country))
      ) AS is_cross_border,
      COUNTIF(
        e.actual_delivery_date IS NOT NULL
        AND DATE_DIFF(e.actual_delivery_date, e.effective_dispatch_anchor_date, DAY) BETWEEN 0 AND 365
      ) AS lane_completed_delivery_count,
      COUNTIF(e.effective_is_completely_delivered) AS lane_otif_delivery_count,
      ROUND(
        AVG(
          CASE
            WHEN e.actual_delivery_date IS NOT NULL
             AND DATE_DIFF(e.actual_delivery_date, e.effective_dispatch_anchor_date, DAY) BETWEEN 0 AND 365
              THEN CAST(GREATEST(DATE_DIFF(e.actual_delivery_date, e.effective_dispatch_anchor_date, DAY), 0) AS FLOAT64)
            ELSE NULL
          END
        ),
        2
      ) AS lane_avg_lead_time_days,
      ROUND(
        STDDEV(
          CASE
            WHEN e.actual_delivery_date IS NOT NULL
             AND DATE_DIFF(e.actual_delivery_date, e.effective_dispatch_anchor_date, DAY) BETWEEN 0 AND 365
              THEN CAST(DATE_DIFF(e.actual_delivery_date, e.effective_dispatch_anchor_date, DAY) AS FLOAT64)
            ELSE NULL
          END
        ),
        2
      ) AS lane_lead_time_stddev_days,
      ROUND(
        AVG(
          CASE
            WHEN e.effective_is_completely_delivered THEN
              CASE WHEN COALESCE(e.max_po_actual_delivery_date, e.actual_delivery_date) <= e.effective_committed_delivery_date THEN 100.0 ELSE 0.0 END
            ELSE NULL
          END
        ),
        1
      ) AS lane_on_time_reliability_score
    FROM
      enriched_deliveries AS e
    GROUP BY
      e.resolved_supplier_id,
      e.resolved_target_location
  ) AS lane
),

enriched_deliveries_scored AS (
  SELECT
    e.*,
    CASE
      WHEN e.effective_is_completely_delivered
        THEN GREATEST(
          COALESCE(
            DATE_DIFF(
              COALESCE(e.max_po_actual_delivery_date, e.actual_delivery_date),
              e.effective_order_anchor_date,
              DAY
            ),
            0
          ),
          0
        )
      ELSE NULL
    END AS _actual_lead_time_days,
    (COALESCE(e.max_po_actual_delivery_date, e.actual_delivery_date) <= e.effective_committed_delivery_date) AS _is_delivered_on_time_flag,
    CASE
      WHEN NOT COALESCE(e.po_all_delivery_units_compatible, FALSE)
       AND e.schedule_line_delivered_quantity IS NULL
        THEN NULL
      WHEN e.underdeliv_tol_pct IS NULL AND e.overdeliv_tol_pct IS NULL
        THEN e.effective_po_cumulative_delivered_quantity >= COALESCE(CAST(e.order_quantity AS FLOAT64), 0.0)
      ELSE e.effective_po_cumulative_delivered_quantity >= (COALESCE(CAST(e.order_quantity AS FLOAT64), 0.0) - COALESCE(e.underdelivery_tolerance_limit, 0.0))
        AND (
          COALESCE(e.unlimited_overdelivery_allowed, FALSE)
          OR e.overdeliv_tol_pct IS NULL
          OR e.effective_po_cumulative_delivered_quantity <= (COALESCE(CAST(e.order_quantity AS FLOAT64), 0.0) + COALESCE(e.overdelivery_tolerance_limit, 0.0))
        )
    END AS _is_delivered_in_full_flag,
    ROUND(
      COALESCE(
        bm.lane_avg_lead_time_days,
        CASE
          WHEN DATE_DIFF(e.effective_committed_delivery_date, e.effective_dispatch_anchor_date, DAY) BETWEEN 0 AND 365
            THEN CAST(GREATEST(DATE_DIFF(e.effective_committed_delivery_date, e.effective_dispatch_anchor_date, DAY), 0) AS FLOAT64)
          ELSE NULL
        END,
        bm.supplier_avg_lead_time_days,
        bm.overall_avg_lead_time_days,
        CASE
          WHEN DATE_DIFF(e.effective_committed_delivery_date, e.effective_order_anchor_date, DAY) BETWEEN 0 AND 365
            THEN CAST(GREATEST(DATE_DIFF(e.effective_committed_delivery_date, e.effective_order_anchor_date, DAY), 0) AS FLOAT64)
          ELSE NULL
        END,
        0.0
      ),
      2
    ) AS _sap_historical_lead_time_days,
    COALESCE(
      bm.lane_on_time_reliability_score,
      bm.supplier_on_time_reliability_score,
      bm.overall_on_time_reliability_score,
      100.0
    ) AS _sap_supplier_reliability_score,
    ROUND(
      LEAST(
        100.0,
        GREATEST(
          5.0,
          COALESCE(
            bm.lane_lead_time_stddev_days * 4.0,
            bm.supplier_lead_time_stddev_days * 4.0,
            bm.overall_lead_time_stddev_days * 4.0,
            5.0
          )
        )
      ),
      1
    ) AS _sap_lead_time_volatility_index
  FROM
    enriched_deliveries AS e
  LEFT JOIN
    sap_supplier_lane_benchmarks AS bm
    ON e.resolved_supplier_id IS NOT DISTINCT FROM bm.supplier
   AND e.resolved_target_location IS NOT DISTINCT FROM bm.target_location
)

SELECT
  -- ===========================================================================
  -- 1. DELIVERY & PURCHASE ORDER GRAIN KEYS
  -- ===========================================================================
  ed.delivery_document AS delivery_document,
  ed.delivery_document_item AS delivery_document_item,
  ed.bill_of_lading_bolnr AS bill_of_lading_bolnr,
  ed.purchase_order AS purchase_order,
  ed.resolved_purchase_order_item AS purchase_order_item,
  ed.purchase_order_date AS purchase_order_date,
  COALESCE(ed.delivery_material, ed.po_material) AS material,
  ed.purchase_order_item_text AS material_description,
  ed.material_group AS material_group,
  ed.material_type AS material_type,
  COALESCE(ed.product_group, ed.material_group) AS product_group,
  COALESCE(ed.product_base_unit, ed.delivery_base_unit) AS base_unit,

  -- ===========================================================================
  -- 2. ORIGIN LOCATION (4-Step SAP Physical Origin Waterfall)
  -- ===========================================================================
  ed.origin_location_type AS origin_location_type,
  ed.ordering_supplier AS ordering_supplier,
  ed.supplying_supplier AS supplying_supplier,
  ed.supplying_plant AS supplying_plant,
  ed.resolved_supplier_id AS supplier,
  ed.sap_supplier_name AS supplier_name,
  UPPER(TRIM(COALESCE(
    ed.sap_supplier_country,
    ed.tax_return_country,
    ed.vat_registration_country
  ))) AS origin_country,
  ed.sap_supplier_region AS origin_region,
  ed.sap_supplier_city AS origin_city,
  ed.sap_supplier_postal_code AS origin_postal_code,
  COALESCE(ed.sap_supplier_blocked, FALSE) AS is_supplier_blocked,

  -- ===========================================================================
  -- 3. TARGET LOCATION (Receiving SAP Plant & Storage Location)
  -- ===========================================================================
  ed.resolved_target_location AS target_location,
  ed.resolved_storage_location AS storage_location,
  ed.resolved_plant_name AS target_location_name,
  ed.resolved_plant_country AS target_location_country,
  ed.resolved_plant_region AS target_location_region,
  ed.resolved_plant_city AS target_location_city,
  ed.resolved_plant_postal_code AS target_location_postal_code,

  -- ===========================================================================
  -- 4. CORRIDOR, TRANSPORT MODE & COMPANY CONTEXT
  -- ===========================================================================
  ed.shipping_point AS shipping_point,
  ed.route_id AS route_id,
  CASE
    WHEN UPPER(COALESCE(ed.means_of_transport_type_traty, '')) LIKE '%AIR%' THEN '${C.TRANSPORT_MODE.AIR}'
    WHEN UPPER(COALESCE(ed.means_of_transport_type_traty, '')) LIKE '%RAIL%' THEN '${C.TRANSPORT_MODE.RAIL}'
    WHEN UPPER(COALESCE(ed.means_of_transport_type_traty, '')) LIKE '%ROAD%'
      OR UPPER(COALESCE(ed.means_of_transport_type_traty, '')) LIKE '%TRUCK%' THEN '${C.TRANSPORT_MODE.ROAD}'
    WHEN ed.resolved_incoterms_classification IN (${cfg.oceanIncotermsSql}) THEN '${C.TRANSPORT_MODE.OCEAN}'
    WHEN UPPER(TRIM(COALESCE(
      ed.sap_supplier_country,
      ed.tax_return_country,
      ed.vat_registration_country
    ))) = ed.resolved_plant_country
      THEN '${C.TRANSPORT_MODE.ROAD}'
    ELSE '${C.TRANSPORT_MODE.INTERMODAL}'
  END AS mode_of_transport,
  ed.resolved_incoterms_classification AS incoterms_classification,
  ed.purchasing_organization AS purchasing_organization,
  ed.company_code AS company_code,
  ed.company_code_name AS company_code_name,
  COALESCE(ed.company_currency, ed.document_currency) AS company_currency,
  ed.document_currency AS document_currency,

  -- ===========================================================================
  -- 5. QUANTITIES, SCHEDULE LINE BACKLOG & FINANCIAL VALUES
  -- ===========================================================================
  ed.effective_delivery_quantity AS delivery_quantity,
  ed.delivery_base_unit AS delivery_base_unit,
  CASE
    WHEN ed.effective_is_returns_item OR ed.item_deletion_code IS NOT NULL THEN 0.0
    ELSE COALESCE(CAST(ed.order_quantity AS FLOAT64), 0.0)
  END AS po_total_ordered_quantity,
  ed.effective_po_cumulative_delivered_quantity AS po_cumulative_delivered_quantity,
  CASE
    WHEN ed.effective_is_returns_item OR ed.item_deletion_code IS NOT NULL THEN 0.0
    -- Custom SAP BDC share target_1 exposes lfimg and meins (without vrkme/lgmng); guard against po_quantity_unit mismatch
    WHEN COALESCE(ed.po_all_delivery_units_compatible, FALSE)
      OR ed.schedule_line_delivered_quantity IS NOT NULL
      THEN GREATEST(0.0, COALESCE(CAST(ed.order_quantity AS FLOAT64), 0.0) - ed.effective_po_cumulative_delivered_quantity)
    ELSE COALESCE(ed.schedule_line_open_quantity, 0.0)
  END AS po_open_quantity,
  COALESCE(ed.po_associated_deliveries_count, 1) AS po_associated_deliveries_count,
  COALESCE(ed.schedule_line_count, 0) AS schedule_line_count,
  COALESCE(ed.schedule_line_open_quantity, 0.0) AS schedule_line_open_quantity,
  ed.effective_is_completely_delivered AS is_po_completely_delivered,
  ROUND(
    CASE
      WHEN ed.effective_is_returns_item OR ed.item_deletion_code IS NOT NULL THEN 0.0
      WHEN COALESCE(ed.po_all_delivery_units_compatible, FALSE)
        OR ed.schedule_line_delivered_quantity IS NOT NULL
        THEN COALESCE(SAFE_DIVIDE(ed.effective_po_cumulative_delivered_quantity, NULLIF(CAST(ed.order_quantity AS FLOAT64), 0.0)) * 100.0, 0.0)
      ELSE NULL
    END,
    2
  ) AS quantity_fill_rate_pct,
  ROUND(CAST(COALESCE(ed.net_price_amount, 0.0) AS NUMERIC), 2) AS net_price_amount,
  ROUND(
    CAST(
      CASE
        WHEN ed.effective_is_returns_item OR ed.item_deletion_code IS NOT NULL THEN 0.0
        ELSE COALESCE(ed.net_amount, 0.0)
      END
      AS NUMERIC
    ),
    2
  ) AS total_po_item_net_amount,
  ROUND(
    CAST(
      CASE
        WHEN ed.effective_is_returns_item OR ed.item_deletion_code IS NOT NULL THEN 0.0
        WHEN ed.delivery_base_unit IS NULL OR ed.po_quantity_unit IS NULL OR ed.delivery_base_unit = ed.po_quantity_unit
          THEN COALESCE(
            SAFE_DIVIDE(ed.effective_delivery_quantity, NULLIF(CAST(ed.order_quantity AS FLOAT64), 0.0)) * NULLIF(CAST(ed.net_amount AS FLOAT64), 0.0),
            IF(
              ed.order_price_unit IS NULL OR ed.delivery_base_unit IS NULL OR ed.delivery_base_unit = ed.order_price_unit,
              ed.effective_delivery_quantity * SAFE_DIVIDE(COALESCE(CAST(ed.net_price_amount AS FLOAT64), 0.0), COALESCE(NULLIF(CAST(ed.net_price_quantity AS FLOAT64), 0.0), 1.0)),
              NULL
            ),
            0.0
          )
        WHEN ed.order_price_unit IS NOT NULL AND ed.delivery_base_unit = ed.order_price_unit
          THEN NULLIF(ed.effective_delivery_quantity, 0.0) * SAFE_DIVIDE(COALESCE(CAST(ed.net_price_amount AS FLOAT64), 0.0), COALESCE(NULLIF(CAST(ed.net_price_quantity AS FLOAT64), 0.0), 1.0))
        ELSE NULL
      END
      AS NUMERIC
    ),
    2
  ) AS delivery_proportional_net_amount,
  ROUND(
    CASE
      WHEN ed.effective_is_returns_item OR ed.item_deletion_code IS NOT NULL THEN CAST(0.0 AS NUMERIC)
      ELSE COALESCE(ed.open_po_net_amount, CAST(0.0 AS NUMERIC))
    END,
    2
  ) AS open_po_net_amount,

  -- ===========================================================================
  -- 6. SAP DELIVERY SCHEDULE, LEAD TIME, BENCHMARKS & OTIF METRICS
  -- ===========================================================================
  ed.planned_delivery_date AS planned_delivery_date,
  ed.effective_committed_delivery_date AS committed_schedule_line_date,
  ed.effective_statistical_delivery_date AS statistical_delivery_date,
  ed.actual_delivery_date AS actual_delivery_date,
  ed.planned_goods_movement_date_wadat AS planned_goods_movement_date_wadat,
  ed.loading_date_lddat AS loading_date_lddat,
  ed.actual_goods_movement_date_wadat_ist AS actual_goods_movement_date_wadat_ist,
  ed.proof_of_delivery_date_podat AS proof_of_delivery_date_podat,
  COALESCE(
    ed.loading_date_lddat,
    ed.planned_goods_movement_date_wadat,
    ed.schedule_line_goods_issue_date,
    ed.schedule_line_loading_date,
    DATE_SUB(
      COALESCE(ed.effective_committed_delivery_date, ed.planned_delivery_date),
      INTERVAL CAST(ROUND(COALESCE(ed._sap_historical_lead_time_days, 0)) AS INT64) DAY
    ),
    ed.purchase_order_date
  ) AS shipment_dispatch_base_date,

  DATE_DIFF(ed.actual_delivery_date, ed.planned_delivery_date, DAY) AS delivery_schedule_variance_days,
  GREATEST(DATE_DIFF(ed.effective_committed_delivery_date, ed.effective_order_anchor_date, DAY), 0) AS planned_lead_time_days,
  ed._actual_lead_time_days AS actual_lead_time_days,
  DATE_DIFF(ed.actual_delivery_date, ed.effective_committed_delivery_date, DAY) AS lead_time_variance_days,
  ROUND(
    AVG(CAST(ed._actual_lead_time_days AS FLOAT64)) OVER (
      PARTITION BY ed.ordering_supplier
    ),
    1
  ) AS vendor_average_lead_time_days,
  ed._sap_historical_lead_time_days AS sap_historical_lead_time_days,
  ed._sap_supplier_reliability_score AS sap_supplier_reliability_score,
  ed._sap_lead_time_volatility_index AS sap_lead_time_volatility_index,

  -- Cortex-Standardized SAP OTIF & Vendor Performance KPIs
  IF(ed.effective_is_completely_delivered, ed._is_delivered_on_time_flag, NULL) AS is_on_time_delivery,
  IF(ed.effective_is_completely_delivered, ed._is_delivered_in_full_flag, NULL) AS is_in_full_delivery,
  IF(ed.effective_is_completely_delivered AND ed._is_delivered_in_full_flag IS NOT NULL, ed._is_delivered_on_time_flag AND ed._is_delivered_in_full_flag, NULL) AS is_otif_delivery,
  IF(NOT ed.effective_is_completely_delivered, '${C.OTIF_STATUS.NOT_APPLICABLE}', IF(ed._is_delivered_on_time_flag, '${C.OTIF_STATUS.NOT_DELAYED}', '${C.OTIF_STATUS.DELAYED}')) AS vendor_on_time_delivery,
  IF(NOT ed.effective_is_completely_delivered OR ed._is_delivered_in_full_flag IS NULL, '${C.OTIF_STATUS.NOT_APPLICABLE}', IF(ed._is_delivered_in_full_flag, '${C.OTIF_STATUS.DELIVERED_IN_FULL}', '${C.OTIF_STATUS.NOT_DELIVERED_IN_FULL}')) AS vendor_in_full_delivery,
  IF(NOT ed.effective_is_completely_delivered OR ed._is_delivered_in_full_flag IS NULL, '${C.OTIF_STATUS.NOT_APPLICABLE}', IF(ed._is_delivered_on_time_flag AND ed._is_delivered_in_full_flag, '${C.OTIF_STATUS.OTIF}', '${C.OTIF_STATUS.NOT_OTIF}')) AS vendor_on_time_in_full_delivery,
  IF(ed.effective_is_completely_delivered, '${C.OTIF_STATUS.NOT_APPLICABLE}', IF(CURRENT_DATE() > ed.effective_committed_delivery_date, '${C.OTIF_STATUS.PAST_DUE}', '${C.OTIF_STATUS.OPEN}')) AS past_due_or_open_items,
  ed.effective_is_returns_item AS is_rejected,
  IF(ed.effective_is_returns_item, ed.effective_po_cumulative_delivered_quantity, 0.0) AS rejected_quantity,

  CASE
    WHEN ed.proof_of_delivery_date_podat IS NOT NULL
      OR ed.actual_goods_movement_date_wadat_ist IS NOT NULL
      THEN '${C.DELIVERY_STATUS.DELIVERED}'
    WHEN ed.effective_committed_delivery_date IS NOT NULL
      AND CURRENT_DATE() > ed.effective_committed_delivery_date
      THEN '${C.DELIVERY_STATUS.DELAYED}'
    ELSE '${C.DELIVERY_STATUS.IN_TRANSIT}'
  END AS delivery_status,

  CASE
    WHEN ed.actual_goods_movement_date_wadat_ist IS NOT NULL
      OR ed.proof_of_delivery_date_podat IS NOT NULL
      THEN '${C.SAP_MILESTONE.GOODS_RECEIPT_POSTED}'
    WHEN ed.loading_date_lddat <= CURRENT_DATE()
      OR ed.planned_goods_movement_date_wadat <= CURRENT_DATE()
      THEN '${C.SAP_MILESTONE.DISPATCHED_IN_TRANSIT}'
    ELSE '${C.SAP_MILESTONE.SCHEDULED_PRE_DISPATCH}'
  END AS sap_execution_milestone_status

FROM
  enriched_deliveries_scored AS ed
`
);
