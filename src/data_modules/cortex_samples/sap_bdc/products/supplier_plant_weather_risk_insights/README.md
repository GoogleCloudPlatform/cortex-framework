# Supplier & Plant Weather Risk Insights Data Product (Base Product — No D&B Required)

The **Supplier & Plant Weather Risk Insights** data product (`cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights`) is an out-of-the-box consumption-layer analytical suite and foundational base module for **SAP ERP (ECC / S/4HANA)** customers using **SAP Business Data Cloud (BDC)** and **Google WeatherNext 3** on Google Cloud BigQuery — with **zero dependency on Dun & Bradstreet (D&B) Shipping Insights**.

It also serves as the **foundational base product** for the optional **[Supplier Inbound Delivery Weather Risk Insights](../supplier_inbound_delivery_weather_risk_insights/README.md)** (`cortex_samples.sap_bdc.products.supplier_inbound_delivery_weather_risk_insights`) extension product for customers who subscribe to D&B Shipping Insights.

---

## 1. Overview & Business Value

### Supply Chain Challenges Addressed
Standard SAP ERP procurement and inbound logistics reporting tracks Purchase Orders (`EKKO`/`EKPO`), Schedule Lines (`EKET`), and Inbound Deliveries (`LIKP`/`LIPS`), but typically leaves supply chain, procurement, and material planning teams with two critical blind spots:
1. **Split-Delivery & Schedule Line Backlog Fragmentation**: When a single Purchase Order item is fulfilled across multiple inbound deliveries or partial schedule lines, joining deliveries to PO items in standard reports causes measure fan-out (duplicating ordered quantities and net PO values). Planners lack a unified, non-duplicated view that reconciles item-level **On-Time In-Full (OTIF)**, **Lead-Time Variance**, and **Open Schedule Line Financial Backlog**.
2. **Facility-to-Plant Weather Disruption Blind Spots**: Even without external ocean Bill of Lading feeds, severe weather at the **Physical Dispatch Origin Facility** (supplier manufacturing location, drop-ship warehouse, or Stock Transport Order supplying plant) or the **Receiving SAP Plant** disrupts outbound loading, regional road/rail corridors, and receiving dock operations.

### How This Data Product Solves Them
This data product bridges internal SAP ERP inbound execution with a global public-domain city coordinate directory and AI weather ensemble intelligence across three consumption and reference assets:
1. **`inbound_delivery_insights`** *(Materialized Base Table, 81 Columns)*: Links SAP BDC Inbound Deliveries (`LIKP`/`LIPS`) to Purchase Orders (`EKKO`/`EKPO`), Schedule Lines (`EKET`), Suppliers (`LFA1`), Plants (`T001W`), Organization Addresses (`ADRC`), Products (`MARA`), and Companies (`T001`) strictly at the **delivery item grain (`1:1`)**, using a **4-step SAP Physical Origin Waterfall** (`Manual PO Address Override ADRNR` $\rightarrow$ `Goods Supplier LLIEF` $\rightarrow$ `Stock Transport Supplying Plant RESWK` $\rightarrow$ `Main Ordering Supplier LIFNR`). It resolves split-delivery value duplication (`delivery_proportional_net_amount`) and computes Cortex-standardized **OTIF**, **In-Full**, **Supplier Lead-Time Variance**, **Schedule Line Open Backlog**, and **SAP-Native Supplier-to-Plant Reliability & Volatility** benchmarks (`sap_historical_lead_time_days`, `sap_supplier_reliability_score`, `sap_lead_time_volatility_index`).
2. **`supplier_plant_weather_risk_insights`** *(Consumption View, 116 Columns)*: Reads directly from the materialized `inbound_delivery_insights` base table, geocodes both the **Physical Dispatch Origin Facility** and the **Receiving SAP Plant** via `world_city_directory`, overlays **Google WeatherNext 3** high-resolution (`0.1°`) 72-hour hourly ensemble forecasts (`ST_DWITHIN`) on both endpoints, exposes full Cortex-standardized SAP OTIF and backlog KPIs, and projects **dispatch-anchored $P_{50}/P_{90}$ arrival dates** and **open financial Value at Risk** using SAP-native historical dispatch-to-receipt transit durations and planned transit schedules.
3. **`world_city_directory`** *(Materialized Reference Table, 2,704 Cities)*: A reusable, customer-extensible reference directory of **2,704 global and U.S. cities** derived strictly from Public Domain sources (**U.S. Census Bureau TIGER/Line National Places & USGS GNIS** under `17 U.S.C. § 105`, **U.S. NGA GNS & NOAA Global Station Gazetteer** under `17 U.S.C. § 105`, and **Wikidata / Natural Earth Populated Places** under `CC0 1.0`), providing ISO country and region codes, English/local/ASCII city names, WGS84 coordinates, `GEOGRAPHY` points (`city_geom`), and population rankings.

---

## 2. Data Assets Catalog

| Data Asset | Grain / Primary Keys | Target Persona | Primary Business Focus |
| :--- | :--- | :--- | :--- |
| **`inbound_delivery_insights`** | `delivery_document`, `delivery_document_item` | Operational Buyers, Logistics Specialists, Expeditors | **Pure-SAP Inbound Delivery, OTIF, Backlog & Lead-Time Tracking (81 Columns, Table)**: Reconciles SAP inbound deliveries (`LIKP`/`LIPS`) with Purchase Orders, Schedule Lines, and 4-step physical origin locations (`ADRNR`/`LLIEF`/`RESWK`/`LIFNR`) at a 1:1 delivery-item grain. Exposes prorated delivery value, schedule line backlog (`open_po_net_amount`), OTIF flags, and SAP-native supplier-to-plant lead-time reliability and volatility benchmarks. |
| **`supplier_plant_weather_risk_insights`** | `delivery_document`, `delivery_document_item` | Procurement Managers, Plant Material Planners | **SAP + WeatherNext 3 Facility-to-Plant Risk & Dynamic ETA (116 Columns, View)**: Geocodes both the physical dispatch origin (`ADRNR`/`LLIEF`/`RESWK`/`LIFNR`) and the receiving SAP plant (`WERKS`) via `world_city_directory`, overlays Google WeatherNext 3 ensemble forecasts on both endpoints, and projects $P_{50}/P_{90}$ arrival dates and open financial Value at Risk using SAP-native historical dispatch-to-receipt transit durations. |
| **`world_city_directory`** | `city_id` | Supply Chain Risk Managers, Data Engineers | **Global & U.S. Public Domain City Coordinate Directory (Table)**: Provides 2,704 cities with ISO country/region codes, English/local/ASCII city names, WGS84 coordinates, `GEOGRAPHY` points (`city_geom`), and population rankings. Materialized as a table so customers can `INSERT`/`MERGE` custom plant or supplier locations. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    delivery_item {
        string mandt PK
        string vbeln PK
        string posnr PK
        string vgbel FK
        string vgpos FK
    }
    delivery_header {
        string mandt PK
        string vbeln PK
        string lifnr FK
        string bolnr
    }
    purchaseorderitem {
        string PurchaseOrder PK
        string PurchaseOrderItem PK
        string Material FK
        string Plant FK
        string SupplyingSupplier FK
        string SupplyingPlant FK
    }
    purchaseorder {
        string PurchaseOrder PK
        string Supplier FK
        string SupplyingSupplier FK
        string SupplyingPlant FK
        string ManualSupplierAddressID FK
        string CompanyCode FK
    }
    purchaseorderscheduleline {
        string PurchaseOrder PK
        string PurchaseOrderItem PK
        string PurchaseOrderScheduleLine PK
    }
    supplier {
        string Supplier PK
        string AddressID FK
        string SupplierPlant FK
    }
    plant {
        string Plant PK
        string AddressID FK
    }
    organizationaddress {
        string AddressID PK
        string CityName
        string PostalCode
        string Region
    }
    product {
        string Product PK
    }
    company {
        string Company PK
    }
    weathernext_3_0_0 {
        timestamp init_time PK
        geography grid_point PK
    }
    world_city_directory {
        string city_id PK
        string country_iso
        string region_code
        string city_name
        geography city_geom
    }
    inbound_delivery_insights {
        string delivery_document PK
        string delivery_document_item PK
        string purchase_order FK
        string purchase_order_item FK
        string origin_location_type
        string supplier FK
        string target_location FK
    }
    supplier_plant_weather_risk_insights {
        string delivery_document PK
        string delivery_document_item PK
        string origin_location_type
        string supplier FK
        string target_location FK
    }

    delivery_item ||--|| inbound_delivery_insights : "1:1 delivery item spine"
    delivery_header ||--o{ inbound_delivery_insights : "joins via mandt, vbeln"
    purchaseorderitem ||--o{ inbound_delivery_insights : "joins via PurchaseOrder, PurchaseOrderItem"
    purchaseorder ||--o{ inbound_delivery_insights : "joins via PurchaseOrder"
    purchaseorderscheduleline ||--o{ inbound_delivery_insights : "aggregates via PurchaseOrder, PurchaseOrderItem"
    supplier ||--o{ inbound_delivery_insights : "4-step SAP Origin Waterfall (LLIEF or LIFNR)"
    plant ||--o{ inbound_delivery_insights : "receiving WERKS and STO supplying RESWK"
    organizationaddress ||--o{ plant : "joins via AddressID"
    organizationaddress ||--o{ supplier : "joins via AddressID and ADRNR"
    product ||--o{ inbound_delivery_insights : "joins via Product"
    company ||--o{ inbound_delivery_insights : "joins via CompanyCode"
    inbound_delivery_insights ||--|| supplier_plant_weather_risk_insights : "chained 1:1 base spine"
    world_city_directory ||--o{ supplier_plant_weather_risk_insights : "geocodes supplier origin and receiving plant"
    weathernext_3_0_0 ||--o{ supplier_plant_weather_risk_insights : "spatial ST_DWITHIN (25 km) on origin and plant"
```
<!-- ERD_END -->

---

## 3. Data Foundation & Source Tables

| Source Category | Data Source / Data Product | Underlying SAP Tables / External Dataset | Role in Data Product |
| :--- | :--- | :--- | :--- |
| **Standard SAP BDC Data Products** | **Purchase Order** (`sap_bdc.purchaseorder`) | `EKKO`, `EKPO`, `EKET` (`purchaseorder`, `purchaseorderitem`, `purchaseorderscheduleline`) | PO header dates, ordered quantities, net prices, tolerances (`UNTTO`/`UEBTO`), completion flags (`ELIKZ`), and schedule line committed dates/open backlog (`EINDT`, `WEMNG`). |
| **Standard SAP BDC Data Products** | **Supplier, Plant, Address, Product, Company** (`sap_bdc.*`) | `LFA1`, `T001W`, `ADRC`, `MARA`/`MAKT`, `T001` (`supplier`, `plant`, `organizationaddress`, `product`, `company`) | Supplier origin country/city, receiving plant physical address (`CityName`, `PostalCode`, `Region` via `plant.AddressID = organizationaddress.AddressID`), material group/type (`MTART`), and company currency (`WAERS`). |
| **Custom SAP BDC Data Products** | **Delivery Header & Delivery Items** (`sap_bdc.delivery_header`, `sap_bdc.delivery_item`) | SAP Tables **`LIKP`** (Delivery Header) & **`LIPS`** (Delivery Items) | Inbound delivery spine (`VBELN`, `POSNR`), delivered quantities (`LFIMG`), reference PO/item (`VGBEL`, `VGPOS`), Bill of Lading (`BOLNR`), transport mode (`TRATY`), and goods movement dates (`WADAT_IST`). |
| **External AI Weather Dataset** | **Google WeatherNext 3** (`cortex.external.weathernext`) | BigQuery Analytics Hub (`weathernext_3_0_0`) | High-resolution (`0.1°`, ~11 km) hourly surface ensemble forecasts (mean, $P_{10}/P_{50}/P_{90}$ percentiles, and uncertainty spreads) for wind, temperature, and precipitation. |
| **External Public Reference** | **Global & U.S. City Gazetteer (`world_city_directory`)** | Public Domain (`17 U.S.C. § 105` U.S. Census TIGER/Line & NGA/NOAA + `CC0` Wikidata) | Customer-extensible reference table of 2,704 global and U.S. cities with ISO country/region codes, English/local/ASCII city names, WGS84 coordinates, `GEOGRAPHY` points, and population rankings. |

---

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys
* `inbound_delivery_insights` and `supplier_plant_weather_risk_insights` operate at a strict `1:1` delivery item grain (`delivery_document`, `delivery_document_item`).
* `world_city_directory` operates at a strict `1:1` `city_id` grain (2,704 global and U.S. cities).

### B. Joins & Relationship Logic
* **4-Step SAP Physical Origin Waterfall (`ADRNR` $\rightarrow$ `LLIEF` $\rightarrow$ `RESWK` $\rightarrow$ `LIFNR`)**: Resolves physical dispatch origin coordinates in `inbound_delivery_insights` across Manual PO Address Override (`ADRNR`), Goods Supplier Partner (`LLIEF`), Stock Transport Order Supplying Plant (`RESWK`), and Main Ordering Supplier (`LIFNR`).
* **Shared Geospatial & WeatherNext 3 Include (`includes/weathernext_spatial_common.js`)**: Both `supplier_plant_weather_risk_insights` and the optional D&B extension `supplier_inbound_delivery_weather_risk_insights` share city directory lookup CTEs, frozen string constants (`CONSTANTS`), unified weather `CASE` builders, and partition-pruned `ST_DWITHIN(..., 25000)` WeatherNext 3 ensemble unnesting logic from `src/data_modules/cortex_samples/includes/weathernext_spatial_common.js`.

### C. Incremental Load Strategy
* `inbound_delivery_insights` and `world_city_directory` are materialized as native BigQuery `table` objects so federated SAP BDC BigLake Delta Share tables are scanned only once per pipeline run.
* `supplier_plant_weather_risk_insights` is deployed as a lightweight BigQuery `view` reading directly from `inbound_delivery_insights`, `world_city_directory`, and `weatherNext`.

### D. ERP Source System Differences (ECC vs. S/4HANA)
* Standard SAP BDC data products expose harmonized S/4HANA CDS / VDM entity schemas (`PurchaseOrder`, `PurchaseOrderItem`, `PurchaseOrderScheduleLine`), while custom SAP BDC delivery data products (`LIKP` and `LIPS`) support both SAP ECC and SAP S/4HANA technical field names with automatic ALPHA leading-zero normalization (`vbeln`, `posnr`, `vgbel`, `vgpos`, `lifnr`) and configurable inbound delivery categories (`filters.inbound_delivery_categories_vbtyp` in `table_settings.default.yaml`, default `['7', 'E', 'V']`).

### E. Field Conversions & Calculations

#### 1. `inbound_delivery_insights` Calculations & `CASE` Hierarchies
* **Origin Location Type (`origin_location_type`)**:
  1. `MANUAL_PO_ADDRESS_OVERRIDE`: `EKKO.ManualSupplierAddressID` (`ADRNR`) is present and resolves to `organizationaddress`.
  2. `GOODS_SUPPLIER_PARTNER_LLIEF`: `EKPO.SupplyingSupplier` or `EKKO.SupplyingSupplier` (`LLIEF`) is populated.
  3. `INTERNAL_SUPPLYING_PLANT_STO`: `EKPO.SupplyingPlant`, `EKKO.SupplyingPlant` (`RESWK`), or `LFA1.SupplierPlant` is populated.
  4. `ORDERING_SUPPLIER_MASTER`: Default fallback to the main ordering/invoicing vendor (`EKKO.Supplier` / `EKPO.Supplier` / `LIKP.LIFNR`).
* **Transport Mode (`mode_of_transport`)**:
  1. `'Air'`, `'Rail'`, or `'Road'` when `LIKP.TRATY` (`means_of_transport_type_traty`) matches `%AIR%`, `%RAIL%`, or `%ROAD%`/`%TRUCK%`.
  2. `'Ocean'` when `incoterms_classification` is in `filters.ocean_incoterms` (default `['FAS', 'FOB', 'CFR', 'CIF']`).
  3. `'Road'` when origin and receiving plant share the same ISO country code (`origin_country = target_location_country`).
  4. `'Intermodal'` for all other cross-border or multimodal shipments.
* **Effective Delivered Quantity (`effective_delivery_quantity`) & Cumulative PO Delivered Quantity (`effective_po_cumulative_delivered_quantity`)**:
  * Resolves `LIPS.LFIMG` (`delivery_quantity`) first; when `0` or `NULL` and `delivery_base_unit` matches `po_quantity_unit` (or either is `NULL`), falls back to schedule line goods receipt quantity (`EKET.WEMNG` / `RoughGoodsReceiptQty` = `ScheduleLineOrderQuantity - ScheduleLineOpenQuantity`), stock transfer delivered quantity, or schedule line issued quantity divided across `po_associated_delivery_items_count` (`COUNT(*)` of delivery items linked to the PO item).
  * **Custom SAP BDC Share UoM Prerequisite (`LIPS.LFIMG` vs `LIPS.MEINS`)**: Because the custom SAP BDC share `target_1` (`delivery_item`) exposes `lfimg` and `meins` without `vrkme` or `lgmng`, direct comparison against `EKPO.MEINS` (`po_quantity_unit`) requires that the custom share's delivery unit equals the base unit (`VRKME = MEINS`, or that custom `LIPS` shares expose `lgmng` / `vrkme`). When `delivery_base_unit != po_quantity_unit`, cumulative fulfillment falls back to schedule-line quantities in `EKPO.MEINS`, while delivery value proration uses `order_price_unit` pricing or returns `NULL` rather than coercing to `0.0`.
* **Prorated Delivery Net Amount (`delivery_proportional_net_amount`) & Fill Rate (`quantity_fill_rate_pct`)**:
  * `delivery_proportional_net_amount` = `(effective_delivery_quantity / order_quantity) * net_amount` when `delivery_base_unit = po_quantity_unit` (or `effective_delivery_quantity * (net_price_amount / net_price_quantity)` when `delivery_base_unit = order_price_unit`, and `NULL` on unconvertible cross-UoM mismatches), preventing PO value duplication across split deliveries. All monetary fields (`total_po_item_net_amount`, `delivery_proportional_net_amount`, `open_po_net_amount`, and `open_delivery_spend_past_scheduled_date`) are denominated in `document_currency` (`EKKO.WAERS`) and must be grouped by `document_currency` when aggregating across multi-currency POs.
  * `quantity_fill_rate_pct` = `ROUND((effective_po_cumulative_delivered_quantity / order_quantity) * 100.0, 2)` when units are compatible or schedule-line GR quantities in `po_quantity_unit` are present, else `NULL` (uncapped so overdeliveries above `100.0%` remain visible alongside contractual `overdeliv_tol_pct`).
* **Cortex-Standardized OTIF & Vendor Performance Flags**:
  * `is_on_time_delivery`: `TRUE` if `COALESCE(max_po_actual_delivery_date, actual_delivery_date) <= effective_committed_delivery_date` when `is_po_completely_delivered = TRUE` (`NULL` when open).
  * `is_in_full_delivery`: `TRUE` if `effective_po_cumulative_delivered_quantity >= order_quantity - underdelivery_tolerance_limit` and (when overdelivery tolerance is active and `unlimited_overdelivery_allowed = FALSE`) `<= order_quantity + overdelivery_tolerance_limit` (`NULL` when open).
  * `delivery_status`: `'DELIVERED'` when POD (`PODAT`) or actual goods movement (`WADAT_IST`) is posted on the delivery header; `'DELAYED'` when an open/unreceived delivery item is past `effective_committed_delivery_date` (`CURRENT_DATE() > effective_committed_delivery_date`); otherwise `'IN_TRANSIT'`.
  * `sap_execution_milestone_status`: `'GOODS_RECEIPT_POSTED'` when goods receipt (`WADAT_IST`) or POD (`PODAT`) is recorded on the delivery header; `'DISPATCHED_IN_TRANSIT'` when loading date (`LDDAT <= CURRENT_DATE()`) or planned goods movement (`WADAT <= CURRENT_DATE()`) has passed; otherwise `'SCHEDULED_PRE_DISPATCH'`.
* **SAP-Native Supplier-to-Plant Benchmarks (`sap_supplier_lane_benchmarks`)**:
  * `sap_historical_lead_time_days`: Average received dispatch-to-receipt transit duration in days (`DATE_DIFF(actual_delivery_date, effective_dispatch_anchor_date, DAY)` where `actual_delivery_date IS NOT NULL`) on the `(supplier, target_location)` lane, falling back to the item's planned transit duration (`effective_committed_delivery_date - effective_dispatch_anchor_date`), the supplier-wide received transit average (`supplier_avg_lead_time_days`), and the overall SAP dataset received transit average (`overall_avg_lead_time_days`).
  * `sap_supplier_reliability_score`: Percentage (`0.0`–`100.0`) of completed deliveries on the `(supplier, target_location)` lane arriving on or before the committed schedule line date, falling back to the supplier-wide average (`supplier_on_time_reliability_score`) and overall SAP dataset empirical average (`overall_on_time_reliability_score`).
  * `sap_lead_time_volatility_index`: Clamped `[5.0, 100.0]` heuristic index (`STDDEV(DATE_DIFF(actual_delivery_date, effective_dispatch_anchor_date, DAY)) * 4.0`, falling back across the `(supplier, target_location)` lane, supplier-wide average, overall SAP dataset empirical average, and `5.0` minimum floor).

#### 2. `supplier_plant_weather_risk_insights` Calculations & `CASE` Hierarchies
* **Facility Geocoding Waterfall (`supplier_latitude`/`longitude` & `plant_latitude`/`longitude`)**:
  * Matches `(country_iso, region_code, city_name)` in `world_city_directory`, falling back to `(country_iso, city_name)` ordered by highest official city population, `city_region_hub` (the highest-population city per `(country_iso, region_code)`), then `city_country_primary_hub` (the highest-population city per `country_iso` in `world_city_directory`), or `NULL` if unresolvable. Coordinates are rounded to 4 decimal places (~11 m precision, ~1,000x finer than the `0.1°` / ~11 km WeatherNext 3 grid).
* **Primary Weather Disruption Driver (`primary_weather_disruption_driver`)**:
  Evaluated across the 72-hour (`filters.weather_thresholds.forecast_horizon_hours`) WeatherNext 3 ensemble at both Supplier Facility (`wx_sup`) and Receiving Plant (`wx_plant`):
  1. `NO_ACTIVE_FORECAST_COVERAGE`: Neither facility matched a WeatherNext 3 grid point within `spatial_radius_meters` (`25000` m).
  2. `FACILITY_GALE_OPERATIONS_SHUTDOWN`: Max or $P_{90}$ 10 m wind speed $\ge$ `gale_shutdown_wind_mps` (`18.0` m/s, Beaufort 8 gale).
  3. `SUPPLIER_HIGH_SUSTAINED_WIND_RISK`: Supplier facility max or $P_{90}$ wind speed $\ge$ `high_wind_cutoff_mps` (`14.0` m/s, Beaufort 7 near gale).
  4. `PLANT_HIGH_SUSTAINED_WIND_RISK`: Receiving plant max or $P_{90}$ wind speed $\ge$ `high_wind_cutoff_mps` (`14.0` m/s).
  5. `HEAVY_CONVECTIVE_STORM_FLOOD_RISK`: Max or $P_{90}$ 1-hour precipitation $\ge$ `severe_1hr_precip_mm` (`5.0` mm) or 72-hour cumulative precipitation $\ge$ `severe_3day_precip_mm` (`60.0` mm).
  6. `MODERATE_FACILITY_WIND_ADVISORY`: Max or $P_{90}$ wind speed $\ge$ `moderate_wind_cutoff_mps` (`10.5` m/s).
  7. `FREEZING_PRECIPITATION_ICING_ADVISORY`: Min or $P_{10}$ 2 m temperature $\le$ `freezing_temp_c` (`0.0` °C) with cumulative precipitation $\ge$ `freezing_precip_min_mm` (`2.0` mm).
  8. `MODERATE_HEAVY_RAIN_ADVISORY`: 1-hour precipitation $\ge$ `moderate_1hr_precip_mm` (`2.0` mm) or 72-hour cumulative precipitation $\ge$ `moderate_3day_precip_mm` (`25.0` mm).
  9. `COLD_DRY_WINTER_CONDITIONS_NORMAL` / `SEASONAL_RAIN_WITHIN_OPERATING_LIMITS` / `MODERATE_BREEZE_WITHIN_OPERATING_LIMITS` / `FAVORABLE_CALM_WEATHER_CONDITIONS`: Nominal operating conditions below advisory cutoffs.
* **Unified Node & Composite Weather Exposure Tiers (`buildFacilityWeatherExposureTierSql` & `buildCompositeWeatherExposureTierSql`)**:
  * `supplier_weather_exposure_tier` and `plant_weather_exposure_tier` classify each land facility into `NO_FORECAST_DATA`, `FACILITY_GALE_SHUTDOWN_EXPOSURE`, `HIGH_SUSTAINED_WIND_ADVISORY`, `HEAVY_PRECIPITATION_ADVISORY`, `FREEZING_SURFACE_ADVISORY`, `MODERATE_WIND_ADVISORY`, `MODERATE_PRECIPITATION_ADVISORY`, or `NOMINAL`.
  * `composite_weather_exposure_tier` maps elevated shutdown/storm drivers to `POTENTIAL_ELEVATED_EXPOSURE` (+`elevated_weather_p90_buffer_days`, default `4.0` days), moderate advisories to `MODERATE_WEATHER_ADVISORY` (+`moderate_weather_p90_buffer_days`, default `2.0` days), and nominal drivers to `LOW_EXPOSURE` (`0.0` buffer days).
* **Ensemble Uncertainty Confidence (`weather_forecast_confidence_level`)**:
  * `HIGH_VOLATILITY` when ensemble spread exceeds `high_wind_spread_mps` (`3.0` m/s), `high_temp_spread_c` (`3.0` °C), or peak 1-hour precipitation spread (`P90 - mean`) `high_precip_spread_mm` (`5.0` mm); `MODERATE_UNCERTAINTY` when above `moderate_wind_spread_mps` (`2.0` m/s), `moderate_temp_spread_c` (`2.2` °C), or `moderate_precip_spread_mm` (`2.0` mm); otherwise `HIGH_CONFIDENCE`.
* **Dynamic $P_{50}/P_{90}$ ETA, Delay Tier & Suggested Review Action**:
  * `dynamic_transit_days_p50` and `dynamic_transit_days_p90` report realized dispatch-to-receipt transit duration (`DATE_DIFF(actual_delivery_date, shipment_dispatch_base_date, DAY)`) for completed deliveries (`delivery_status = 'DELIVERED'` or `actual_delivery_date IS NOT NULL`), and `sap_historical_lead_time_days` (plus the WeatherNext 3 $P_{90}$ weather buffer when overlapping the active 72-hour forecast horizon) for open/in-transit shipments.
  * `route_delay_variance_days_p90` compares `dynamic_arrival_conservative_p90` (anchored to `actual_delivery_date` for completed deliveries, or `GREATEST(shipment_dispatch_base_date + dynamic_transit_days_p90, CURRENT_DATE())` for active shipments) against `COALESCE(committed_schedule_line_date, planned_delivery_date)`.
  * `inbound_delivery_delay_tier`: `CRITICAL_VARIANCE` ($\ge$ `7` days), `MODERATE_VARIANCE` ($\ge$ `3` days), `MINOR_VARIANCE` ($\ge$ `1` day), or `ON_TIME`.
  * `open_delivery_spend_past_scheduled_date`: Equal to `delivery_proportional_net_amount` when the PO item is open (`is_po_completely_delivered = FALSE`), goods receipt is not yet posted, and `route_delay_variance_days_p90 > 0` (`NULL` when cross-UoM value cannot be prorated); otherwise `0.00`.
  * `suggested_review_action`: Prioritizes `STANDARD_MONITORING` (completed deliveries), `MONITOR_SUPPLIER_DISPATCH_CONDITIONS` (pre-dispatch with severe supplier weather), `ASSESS_PLANT_RECEIVING_CONDITIONS` (severe receiving plant weather), `REVIEW_CRITICAL_MATERIAL_SCHEDULE` (critical material types in `filters.critical_material_types` with $P_{90}$ delay $\ge$ `moderate_variance_days`), and `MONITOR_SUPPLIER_CORRIDOR_WEATHER` (in-transit with severe supplier corridor weather).

---

## 5. Change Log

| Version | Type of change | Change details |
| :--- | :--- | :--- |
| 7.3.2 | Enhancement | Ordered `REVIEW_CRITICAL_MATERIAL_SCHEDULE` ahead of `MONITOR_SUPPLIER_CORRIDOR_WEATHER` in `suggested_review_action` for delayed critical materials under supplier corridor weather exposure, and gated `sap_execution_milestone_status` on `loading_date_lddat <= CURRENT_DATE()` so future-scheduled loading dates remain `'SCHEDULED_PRE_DISPATCH'`. |
| 7.3.1 | Enhancement | Moved `world_port_index_directory` to the `supplier_inbound_delivery_weather_risk_insights` extension product, grounded all lead-time/reliability/volatility and country-hub fallbacks in empirical SAP data and `world_city_directory` (`city_country_primary_hub`), unified weather risk and confidence `CASE` builders and frozen string constants in `includes/weathernext_spatial_common.js`, moved default table-level filters and thresholds to `table_settings.default.yaml` (`filters`), and documented all calculations and `CASE` hierarchies. |
| 7.3.0 | Architecture | Extracted `supplier_plant_weather_risk_insights` as a standalone Base Data Product (`inbound_delivery_insights`, `supplier_plant_weather_risk_insights`, `world_city_directory`) with zero D&B dependency and shared geospatial/WeatherNext 3 logic in `src/data_modules/cortex_samples/includes/weathernext_spatial_common.js`. |
