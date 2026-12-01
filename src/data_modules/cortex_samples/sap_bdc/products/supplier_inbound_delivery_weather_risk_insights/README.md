# Supplier Inbound Delivery Weather Risk Insights Data Product (D&B Extension Product)

The **Supplier Inbound Delivery Weather Risk Insights** data product (`cortex_samples.sap_bdc.products.supplier_inbound_delivery_weather_risk_insights`) is the **Dun & Bradstreet (D&B) Shipping Insights extension module** for **SAP ERP (ECC / S/4HANA)** customers using **SAP Business Data Cloud (BDC)** and **Google WeatherNext 3** on Google Cloud BigQuery.

It stacks directly on top of the **[Supplier & Plant Weather Risk Insights](../supplier_plant_weather_risk_insights/README.md)** base data product (`cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights`), reusing its materialized pure-SAP **`inbound_delivery_insights`** base table and **`world_city_directory`** without re-querying federated SAP BDC BigLake Delta Share tables, while materializing the global **3,320-port U.S. NGA World Port Index (Publication 150)** directory (**`world_port_index_directory`**).

---

## 1. Overview & Business Value

### Supply Chain Challenges Addressed
While the base **[Supplier & Plant Weather Risk Insights](../supplier_plant_weather_risk_insights/README.md)** product reconciles SAP BDC Purchase Orders (`EKKO`/`EKPO`), Schedule Lines (`EKET`), Inbound Deliveries (`LIKP`/`LIPS`), 4-step physical supplier origin locations (`ADRNR` $\rightarrow$ `LLIEF` $\rightarrow$ `RESWK` $\rightarrow$ `LIFNR`), and facility-to-plant weather exposure, global maritime and intermodal importers also face:
1. **External Ocean & Intermodal In-Transit Blind Spots**: Once goods depart a supplier facility, SAP ERP lacks native visibility into ocean carrier Bill of Lading (`BOL_NBR`) vessel departure, port arrival, discharge, container gate-out timestamps, empirical carrier transit duration, and terminal port dwell congestion.
2. **Seaport Physical Harbor Restrictions & Maritime Weather Disruption**: High sustained winds, swell restrictions, and convective storms at the **Departure Port (`UN/LOCODE`)** or **Destination Port (`UN/LOCODE`)** trigger crane shutdowns, berth gale tie-downs, and pilotage suspensions before goods ever reach the receiving SAP plant.

### How the 2-Product Stacked Architecture Solves Them

Cortex Samples for SAP BDC splits the architecture into **two composable data products** sharing a common geospatial/WeatherNext 3 library (`src/data_modules/cortex_samples/includes/weathernext_spatial_common.js`):

1. **Base Product (No D&B Subscription Required)** — **[`supplier_plant_weather_risk_insights`](../supplier_plant_weather_risk_insights/README.md)**:
   * **`inbound_delivery_insights`** *(Materialized Table, 81 Columns)*: Pure SAP BDC delivery item spine (`1:1`), 4-step physical origin waterfall, split-delivery value disambiguation (`delivery_proportional_net_amount`), Cortex-standardized OTIF, schedule line backlog, and SAP-native supplier cycle-time reliability/volatility benchmarks.
   * **`supplier_plant_weather_risk_insights`** *(View, 116 Columns)*: Facility-to-plant WeatherNext 3 ensemble risk and SAP-anchored $P_{50}/P_{90}$ dynamic ETA requiring **only SAP BDC and Google WeatherNext 3**.
   * **`world_city_directory`** *(Materialized Table, 2,704 Cities)*.
2. **Extension Product (With D&B Subscription)** — **`supplier_inbound_delivery_weather_risk_insights`** *(This Module)*:
   * **`supplier_inbound_delivery_weather_risk_insights`** *(View, 131 Columns)*: Reads `inbound_delivery_insights` and `world_city_directory` from the base product and joins the local `world_port_index_directory`, performs a zero-fan-out 4-tier join against **Dun & Bradstreet (D&B) Shipping Insights** (`shipping_insights_sample_shrd`), maps the **4-point maritime/intermodal route journey** (**Supplier Origin** — falling back to `world_city_directory` geocoding for WeatherNext 3 spatial alignment when no departure seaport coordinates resolve — plus **Departure Port $\rightarrow$ Destination Port $\rightarrow$ Receiving Plant**), evaluates **U.S. NGA World Port Index harbor restrictions** and **Google WeatherNext 3** (`0.1°`) 3-day hourly ensemble forecasts (`ST_DWITHIN`), and computes **dispatch-anchored $P_{50}/P_{90}$ arrival projections** and **open financial Value at Risk**.
   * **`world_port_index_directory`** *(Materialized Reference Table, 3,320 Seaports)*: Global maritime reference directory derived from U.S. NGA World Port Index Publication 150 (`17 U.S.C. § 105` Public Domain) at a strict `1:1` `UN/LOCODE` grain, providing WGS84 coordinates, BigQuery `GEOGRAPHY` points (`port_geom`), harbor size, shelter afforded, entrance restrictions (tide, swell, ice), and channel/cargo pier depths.

---

## 2. Data Assets Catalog

| Data Asset | Product Module | Grain / Primary Keys | Target Persona | Primary Business Focus |
| :--- | :--- | :--- | :--- | :--- |
| **`supplier_inbound_delivery_weather_risk_insights`** | `supplier_inbound_delivery_weather_risk_insights` *(Extension — With D&B)* | `delivery_document`, `delivery_document_item` | Supply Chain Risk Managers, Global Logistics & Network Planners | **Port-to-Port + Plant WeatherNext 3 Ensemble Risk, D&B Carrier Telemetry, NGA Harbor Vulnerability & Dynamic ETA (131 Columns, View)**: Enriches the base `inbound_delivery_insights` table with 4-tier D&B Shipping Insights carrier/port telemetry, maps departure port (with terrestrial supplier origin fallback when no departure seaport resolves), destination port, and receiving plant geocoordinates and NGA harbor restrictions, spatially joins Google WeatherNext 3 forecasts per active route node, and projects $P_{50}/P_{90}$ arrival dates and open financial Value at Risk. |
| **`world_port_index_directory`** | `supplier_inbound_delivery_weather_risk_insights` *(Extension — With D&B)* | `unlocode` | Supply Chain Risk Managers, Data Engineers | **Global UN/LOCODE Seaport Reference Directory (NGA Pub 150, Table)**: Provides 3,320 global seaports with WGS84 coordinates, `GEOGRAPHY` points (`port_geom`), harbor size, shelter afforded, swell/ice/tide restrictions, and channel/pier depths. |
| **`inbound_delivery_insights`** | `supplier_plant_weather_risk_insights` *(Base — No D&B)* | `delivery_document`, `delivery_document_item` | Operational Buyers, Logistics Specialists, Expeditors | **Pure-SAP Inbound Delivery, OTIF, Backlog & Lead-Time Tracking (81 Columns, Table)**: Reconciles SAP inbound deliveries (`LIKP`/`LIPS`) with Purchase Orders, Schedule Lines, and 4-step physical origin locations (`ADRNR`/`LLIEF`/`RESWK`/`LIFNR`) at a 1:1 grain. |
| **`supplier_plant_weather_risk_insights`** | `supplier_plant_weather_risk_insights` *(Base — No D&B)* | `delivery_document`, `delivery_document_item` | Procurement Managers, Plant Material Planners | **SAP + WeatherNext 3 Facility-to-Plant Risk & Dynamic ETA (116 Columns, View)**: Geocodes both the physical dispatch origin and receiving SAP plant via `world_city_directory`, overlays Google WeatherNext 3 ensemble forecasts on both endpoints, and projects $P_{50}/P_{90}$ arrival dates using SAP-native historical dispatch-to-receipt transit durations. |
| **`world_city_directory`** | `supplier_plant_weather_risk_insights` *(Base — No D&B)* | `city_id` | Supply Chain Risk Managers, Data Engineers | **Global & U.S. Public Domain City Coordinate Directory (Table)**: Provides 2,704 cities with ISO country/region codes, city names, WGS84 coordinates, `GEOGRAPHY` points (`city_geom`), and population rankings. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    inbound_delivery_insights {
        string delivery_document PK
        string delivery_document_item PK
        string purchase_order FK
        string purchase_order_item FK
        string bill_of_lading_bolnr FK
        string supplier FK
        string target_location FK
    }
    world_city_directory {
        string city_id PK
        string country_iso
        string region_code
        string city_name
        geography city_geom
    }
    world_port_index_directory {
        string unlocode PK
        int64 wpi_number
        geography port_geom
    }
    shipping_insights {
        string BOL_NBR PK
        string DEPARTURE_PORT_UNLOCODE FK
        string DESTINATION_PORT_UNLOCODE FK
    }
    weathernext_3_0_0 {
        timestamp init_time PK
        geography grid_point PK
    }
    supplier_inbound_delivery_weather_risk_insights {
        string delivery_document PK
        string delivery_document_item PK
        string departure_port_unlocode FK
        string destination_port_unlocode FK
    }

    inbound_delivery_insights ||--|| supplier_inbound_delivery_weather_risk_insights : "1:1 materialized SAP delivery spine"
    shipping_insights ||--o{ supplier_inbound_delivery_weather_risk_insights : "4-tier 1:1 join (BOL, Shipper, Country)"
    world_port_index_directory ||--o{ supplier_inbound_delivery_weather_risk_insights : "resolves UN/LOCODE port coordinates, country ISO and NGA harbor attributes"
    world_city_directory ||--o{ supplier_inbound_delivery_weather_risk_insights : "resolves SAP plant city coordinates (country, region, city)"
    weathernext_3_0_0 ||--o{ supplier_inbound_delivery_weather_risk_insights : "spatial ST_DWITHIN (25 km) per route node"
```
<!-- ERD_END -->

---

## 3. Data Foundation & Source Tables

| Source Category | Data Source / Data Product | Underlying Tables / Assets | Role in Data Product |
| :--- | :--- | :--- | :--- |
| **Base Data Product (`supplier_plant_weather_risk_insights`)** | `supplierPlantWeatherRiskInsights` | `inbound_delivery_insights`, `world_city_directory` | Provides the materialized `1:1` pure-SAP delivery item base table (`inbound_delivery_insights`) plus the Public Domain World City Directory (`world_city_directory`). |
| **External Public Reference (Local Materialized Table)** | **U.S. NGA World Port Index (Pub 150)** | `world_port_index_directory` (`17 U.S.C. § 105` Public Domain) | Authoritative `UN/LOCODE` seaport coordinates, ISO country codes, `GEOGRAPHY` points, harbor shelter, swell/ice/tide restrictions, and pier/channel depths across 3,320 global ports. |
| **External Partner Dataset** | **D&B Shipping Insights** (`dnbShipping`) | BigQuery Analytics Hub (`shipping_insights`) | Empirical ocean Bill of Lading (`BOL_NBR`) vessel departure/arrival/unload/gate-out timestamps, transit & port dwell days, carrier reliability, and port `UN/LOCODE` pairs. |
| **External AI Weather Dataset** | **Google WeatherNext 3** (`weatherNext`) | BigQuery Analytics Hub (`weathernext_3_0_0`) | High-resolution (`0.1°`, ~11 km) hourly surface ensemble forecasts (mean, $P_{10}/P_{50}/P_{90}$ percentiles, and uncertainty spreads) for wind, temperature, and precipitation. |

---

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys
* `supplier_inbound_delivery_weather_risk_insights` reads directly from the materialized `inbound_delivery_insights` table in `supplier_plant_weather_risk_insights` at a strict `1:1` delivery item grain (`delivery_document`, `delivery_document_item`), eliminating duplicate scans against federated SAP BDC BigLake Delta Share tables.
* `world_port_index_directory` operates at a strict `1:1` `unlocode` grain (3,320 global seaports).

### B. Joins & Relationship Logic
* **Zero-Fan-Out 4-Tier D&B Carrier Join (`1:1` Guaranteed)**: Matches `bill_of_lading_bolnr` (`LIKP-BOLNR` gated on maritime mode or ocean Incoterms), normalized supplier name plus destination country (`dnb_by_shipper`), and origin-to-destination country corridor (`dnb_by_dest_country`) against pre-aggregated D&B Shipping Insights CTEs using paired single-voyage `ARRAY_AGG(STRUCT(...) ORDER BY ... LIMIT 1)[SAFE_OFFSET(0)]` modal port-pair resolution joined to the 1:1 `dnb_port_metadata` lookup CTE, with dataset-wide empirical D&B and SAP historical lane benchmarks (`dnb_overall_benchmarks`, `sap_historical_lead_time_days`) as fallbacks.
* **Authoritative Country Resolution via `world_port_index_directory`**: `dnb_base` joins `unlocode_port_directory` (`world_port_index_directory`) on `DEPARTURE_PORT_UNLOCODE` and `DESTINATION_PORT_UNLOCODE` first to resolve `dep_country_iso` and `dest_country_iso`, falling back to `SUBSTR(UNLOCODE, 1, 2)` and `wxCommon.buildCountryNameIsoCaseSql(...)` (configurable via `filters.country_name_iso_overrides`) only when `UNLOCODE` is absent.
* **Shared Geospatial & WeatherNext 3 Include (`includes/weathernext_spatial_common.js`)**: Reuses the shared port/city directory lookup CTEs, frozen string constants (`CONSTANTS`), unified weather `CASE` builders, and partition-pruned `ST_DWITHIN(..., 25000)` WeatherNext 3 spatial ensemble join across the active route nodes (`departure_port` or terrestrial `supplier_origin` fallback, `destination_port`, `receiving_plant`).

### C. Incremental Load Strategy
* **Choosing Between Without D&B vs. With D&B in `config.yaml`**:
  * **Without Dun & Bradstreet (D&B)**: Enable `supplier_plant_weather_risk_insights` (`enabled: true`) and leave `supplier_inbound_delivery_weather_risk_insights` disabled (`enabled: false`).
  * **With Dun & Bradstreet (D&B)**: Enable **both** `supplier_plant_weather_risk_insights` (`enabled: true`) and `supplier_inbound_delivery_weather_risk_insights` (`enabled: true`).

### D. ERP Source System Differences (ECC vs. S/4HANA)
* All SAP ECC vs. S/4HANA key normalization (`ALPHA` conversion on `vbeln`, `posnr`, `vgbel`, `vgpos`, `lifnr`) and 4-step physical origin resolution (`ADRNR` $\rightarrow$ `LLIEF` $\rightarrow$ `RESWK` $\rightarrow$ `LIFNR`) are handled upstream in the base product's `inbound_delivery_insights` table and inherited 1:1.

### E. Field Conversions & Calculations

#### 1. D&B Empirical Transit, Port Dwell & Carrier Benchmark Calculations (`dnb_base`, `dnb_by_bol`, `dnb_by_shipper`, `dnb_by_dest_country`, `dnb_overall_benchmarks`)
* **Empirical Ocean Transit Duration (`empirical_transit_days`)**:
  * Computed as `ROUND(TIMESTAMP_DIFF(COALESCE(VESSEL_ARRIVAL_TME, EST_ARRIVAL_TME), COALESCE(VESSEL_DEPARTURE_TME, EST_DEPARTURE_TME), HOUR) / 24.0, 2)` when the duration is between `12` and `2880` hours (0.5 to 120 days), else `NULL`. Resolved via 4-tier empirical waterfall (`dnb_bol` $\rightarrow$ `dnb_shipper` $\rightarrow$ `dnb_lane` $\rightarrow$ vendor-verified `sap_historical_lead_time_days` $\rightarrow$ `overall_dnb_transit_days` gated on maritime/cross-border scope $\rightarrow$ `sap_historical_lead_time_days`).
* **Empirical Port Dwell Duration (`empirical_port_dwell_days`)**:
  * Computed as `ROUND(TIMESTAMP_DIFF(CONTAINER_GATED_OUT_TME, VESSEL_UNLOAD_TME, HOUR) / 24.0, 2)` when between `1` and `720` hours (up to 30 days), else `NULL`. Resolved via empirical waterfall (`dnb_bol` $\rightarrow$ `dnb_shipper` $\rightarrow$ `dnb_lane` $\rightarrow$ `overall_dnb_port_dwell_days` gated on maritime/cross-border scope $\rightarrow$ `0.0`).
* **Carrier On-Time Reliability Score (`carrier_reliability_score`)**:
  * Per D&B shipment, `is_on_time_arrival_score` is `100.0` if `TIMESTAMP_DIFF(VESSEL_ARRIVAL_TME, EST_ARRIVAL_TME, HOUR) <= 24`, else `0.0`. Aggregated via `AVG(...)` across the BOL, shipper, or destination country lane, falling back to vendor-verified `sap_supplier_reliability_score`, `overall_dnb_reliability_score` gated on maritime/cross-border scope, and `sap_supplier_reliability_score`.
* **Trade Lane Risk Index (`trade_lane_risk_index`)**:
  * Heuristic composite index clamped to `[5.0, 100.0]`:
    * At the BOL level (`dnb_by_bol`): `LEAST(100.0, GREATEST(5.0, COALESCE(AVG(empirical_port_dwell_days), 0.0) * 4.0 + COALESCE(AVG(transshipment_count), 0.0) * 10.0))`.
    * At the Shipper (`dnb_by_shipper`), Corridor (`dnb_by_dest_country`), and Overall (`dnb_overall_benchmarks`) levels: `LEAST(100.0, GREATEST(5.0, COALESCE(STDDEV(empirical_transit_days), 0.0) * 2.5 + COALESCE(AVG(empirical_port_dwell_days), 0.0) * 3.0))`, falling back to vendor-verified `sap_lead_time_volatility_index`, `overall_dnb_risk_index` gated on maritime/cross-border scope, and `sap_lead_time_volatility_index`.
* **D&B Join Method (`dnb_join_method`), Carrier Fallback (`logistics_carrier_name`), Maritime Scope Gating & Observed Milestone (`dnb_observed_milestone_status`)**:
  * `dnb_join_method`: `'BOL_DIRECT_MATCH'` $\rightarrow$ `'SUPPLIER_HISTORICAL_FALLBACK'` $\rightarrow$ `'TRADE_LANE_CORRIDOR_BENCHMARK'` (grouped by `(dep_country_iso, dest_country_iso)` origin-to-destination country corridor) $\rightarrow$ `'SAP_HISTORICAL_FALLBACK'`. Both `dnb_by_shipper` and `dnb_by_dest_country` are gated on `mode_of_transport IN ('Ocean', 'Intermodal', 'Ocean/Intermodal')` AND `origin_country IS DISTINCT FROM target_location_country`, while dataset-wide `overall_dnb_*` benchmarks apply when `dnb_bol.bill_of_lading_nbr IS NOT NULL` or that same cross-border maritime/intermodal scope holds—so domestic deliveries and non-BOL explicit `'Road'`, `'Rail'`, and `'Air'` deliveries (even when carrying legacy `'FOB'`/`'CIF'` Incoterms) evaluate to `'SAP_HISTORICAL_FALLBACK'` with SAP-native transit and reliability benchmarks, whereas cross-border `'Intermodal'` remains eligible. Separately, country-level default seaport fallback `wpi_country_primary_port` joins only when output `mode_of_transport IN ('Ocean', 'Intermodal', 'Ocean/Intermodal')` (or a D&B port UN/LOCODE is already resolved) alongside `supplier_country IS DISTINCT FROM plant_country`.
  * `logistics_carrier_name`: Resolves the 4-tier D&B carrier name hierarchy (`dnb_bol` $\rightarrow$ `dnb_shipper` $\rightarrow$ `dnb_lane`), defaulting to `'Standard Freight Carrier'` when no BOL matches and `mode_of_transport IN ('Road', 'Rail', 'Air')`, or `'Standard Ocean Carrier'` otherwise.
  * `dnb_observed_milestone_status`: `'CONTAINER_GATED_OUT'` (D&B gate-out timestamp, SAP `WADAT_IST` / `PODAT`, or `delivery_status = 'DELIVERED'`) $\rightarrow$ `'DISCHARGED_AT_PORT'` (`VESSEL_UNLOAD_TME` present) $\rightarrow$ `'VESSEL_ARRIVED'` (`VESSEL_ARRIVAL_TME` present) $\rightarrow$ `'IN_TRANSIT_AT_SEA'` (`VESSEL_DEPARTURE_TME` present, or no direct BOL when `sap_execution_milestone_status = 'DISPATCHED_IN_TRANSIT'`) $\rightarrow$ `'BOOKED_PRE_DEPARTURE'`. Note that `sap_execution_milestone_status` (and downstream non-BOL milestone fallback and pre-dispatch `MONITOR_SUPPLIER_DISPATCH_CONDITIONS` action gating) reflects the materialized `inbound_delivery_insights` snapshot as of its latest Dataform refresh, preserving 1:1 status consistency across all three tables (`inbound_delivery_insights`, `supplier_plant_weather_risk_insights`, and `supplier_inbound_delivery_weather_risk_insights`).

#### 2. 4-Point Route Geocoding & NGA World Port Index Metadata (`delivery_routes_geocoded`)
* **Departure & Destination Ports (`departure_port_*`, `destination_port_*`)**:
  * Resolves D&B `UN/LOCODE` against `world_port_index_directory`, falling back to `region_nearest_commercial_port` (the nearest commercial seaport in the same country to the supplier/plant's regional hub via `ST_DISTANCE`) and then `wpi_country_primary_port` (the primary seaport per `country_iso` in `world_port_index_directory` ranked by major container gateway priority, NGA `harbor_size` `'Large'` $\rightarrow$ `'Medium'` $\rightarrow$ `'Small'`, and `cargo_pier_depth_m` / `channel_depth_m`).
  * Physical harbor attributes (`harbor_size`, `shelter_afforded`, `entrance_restriction_swell`, `entrance_restriction_ice`, `entrance_restriction_tide`, `channel_depth_m`, `cargo_pier_depth_m`) are sourced strictly from `world_port_index_directory` and remain `NULL` if unreported in NGA Publication 150.
* **Terrestrial Supplier Origin Fallback (`_supplier_latitude`, `_supplier_longitude`) & Receiving SAP Plant Coordinates (`plant_latitude`, `plant_longitude`)**:
  * When `departure_port_latitude` resolves to `NULL` (non-seaport Road/Rail/Air routes or unmapped origins), geocodes `(supplier_country, supplier_region, supplier_city)` via `world_city_directory` (region match $\rightarrow$ country match $\rightarrow$ `city_region_hub` $\rightarrow$ `city_country_primary_hub`) as the active WeatherNext 3 origin node (`wx_sup` / `wx_orig`), while leaving `departure_port_*` node columns `NULL` (`'NO_FORECAST_DATA'`).
  * Resolves `(plant_country, plant_region, city)` in `world_city_directory`, falling back to `(plant_country, city)` by highest population, `wpi_city_coordinates`, `city_region_hub`, and `city_country_primary_hub` (highest-population city per country in `world_city_directory`). Coordinates are rounded to 4 decimal places (~11 m precision).

#### 3. 16-Tier Primary Weather Disruption Driver & Unified Exposure Tiers (`delivery_routes_enriched`, `routes_with_spatial_and_cutoffs`)
* **`primary_weather_disruption_driver` Hierarchy**:
  Evaluated across the active origin node (`wx_orig` = `wx_dep` when a departure seaport resolves, else terrestrial supplier fallback `wx_sup`), `wx_dest`, and `wx_plant` using configurable `weather_thresholds`:
  1. `NO_ACTIVE_FORECAST_COVERAGE`: All active route nodes (`wx_orig`, `wx_dest`, `wx_plant`) lack WeatherNext 3 grid coverage within `spatial_radius_meters` (`25000` m).
  2. `PORT_BERTH_TIEDOWN_GALE_SHUTDOWN`: Origin or destination port (`wx_dep`, `wx_dest`) max or $P_{90}$ 10 m wind speed $\ge$ `gale_shutdown_wind_mps` (`18.0` m/s, ~35 kt Beaufort 8 gale).
  3. `FACILITY_GALE_OPERATIONS_SHUTDOWN`: Non-seaport routes (`departure_port_latitude IS NULL`) where terrestrial supplier origin fallback (`wx_sup`) or receiving plant (`wx_plant`) max or $P_{90}$ 10 m wind speed $\ge$ `gale_shutdown_wind_mps` (`18.0` m/s). Intentionally scoped out on seaport routes (`departure_port_latitude IS NOT NULL`) so maritime port wind tiers govern ocean route disruption classification while plant gale exposure remains visible in `plant_weather_exposure_tier` (`FACILITY_GALE_SHUTDOWN_EXPOSURE`) and `PLANT_HIGH_SUSTAINED_WIND_RISK` (whereas `supplier_plant_weather_risk_insights` evaluates facility gale across all routes).
  4. `PORT_CRANE_HIGH_WIND_SHUTDOWN`: Origin or destination port (`wx_dep`, `wx_dest`) max or $P_{90}$ wind speed $\ge$ `high_wind_cutoff_mps` (`14.0` m/s, ~27 kt STS crane cutoff).
  5. `SUPPLIER_HIGH_SUSTAINED_WIND_RISK`: Terrestrial supplier origin fallback (`wx_sup`) max or $P_{90}$ wind speed $\ge$ `high_wind_cutoff_mps` (`14.0` m/s).
  6. `PLANT_HIGH_SUSTAINED_WIND_RISK`: Receiving plant (`wx_plant`) max or $P_{90}$ wind speed $\ge$ `high_wind_cutoff_mps` (`14.0` m/s).
  7. `HEAVY_CONVECTIVE_STORM_FLOOD_RISK`: Any active node (`wx_orig`, `wx_dest`, `wx_plant`) 1-hour precipitation $\ge$ `severe_1hr_precip_mm` (`5.0` mm) or 72-hour cumulative precipitation $\ge$ `severe_3day_precip_mm` (`60.0` mm).
  8. `PORT_HARBOR_SWELL_AND_SHELTER_ADVISORY`: Port (`wx_dep`, `wx_dest`) max or $P_{90}$ wind speed $\ge$ `swell_wind_cutoff_mps` (`8.5` m/s) at a port where NGA Pub 150 reports `entrance_restriction_swell = TRUE` or `shelter_afforded IN ('Poor', 'None')`.
  9. `MODERATE_MARITIME_WIND_ADVISORY`: Origin or destination port (`wx_dep`, `wx_dest`) max or $P_{90}$ wind speed $\ge$ `moderate_wind_cutoff_mps` (`10.5` m/s).
  10. `MODERATE_FACILITY_WIND_ADVISORY`: Non-seaport routes (`departure_port_latitude IS NULL`) where terrestrial supplier origin fallback (`wx_sup`) or receiving plant (`wx_plant`) max or $P_{90}$ wind speed $\ge$ `moderate_wind_cutoff_mps` (`10.5` m/s); intentionally excluded on seaport routes in favor of maritime port wind tiers (diverging by design from `supplier_plant_weather_risk_insights` on ocean shipments).
  11. `FREEZING_PRECIPITATION_ICING_ADVISORY`: Receiving plant, destination port, or origin node (`wx_plant`, `wx_dest`, `wx_orig`) min/$P_{10}$ temperature $\le$ `freezing_temp_c` (`0.0` °C) with cumulative precipitation $\ge$ `freezing_precip_min_mm` (`2.0` mm).
  12. `MODERATE_HEAVY_RAIN_ADVISORY`: Any active node (`wx_orig`, `wx_dest`, `wx_plant`) 1-hour precipitation $\ge$ `moderate_1hr_precip_mm` (`2.0` mm) or 72-hour cumulative precipitation $\ge$ `moderate_3day_precip_mm` (`25.0` mm).
  13. `COLD_DRY_WINTER_CONDITIONS_NORMAL` / `SEASONAL_RAIN_WITHIN_OPERATING_LIMITS` / `MODERATE_BREEZE_WITHIN_OPERATING_LIMITS` / `FAVORABLE_CALM_WEATHER_CONDITIONS`: Nominal operating conditions (`wx_orig`, `wx_dest`, `wx_plant`).
* **Unified Port, Facility & Composite Exposure Tiers (`buildPortWeatherExposureTierSql`, `buildFacilityWeatherExposureTierSql`, `buildCompositeWeatherExposureTierSql`)**:
  * `departure_port_weather_exposure_tier` & `destination_port_weather_exposure_tier`: `NO_FORECAST_DATA`, `PORT_TIEDOWN_SHUTDOWN_EXPOSURE`, `HIGH_WIND_EXPOSURE`, `HEAVY_STORM_EXPOSURE`, `HARBOR_SWELL_ADVISORY`, `MODERATE_WIND_ADVISORY`, `MODERATE_RAIN_ADVISORY`, or `NOMINAL`.
  * `plant_weather_exposure_tier`: Uses the exact same `buildFacilityWeatherExposureTierSql` helper as `supplier_plant_weather_risk_insights` (`NO_FORECAST_DATA`, `FACILITY_GALE_SHUTDOWN_EXPOSURE`, `HIGH_SUSTAINED_WIND_ADVISORY`, `HEAVY_PRECIPITATION_ADVISORY`, `FREEZING_SURFACE_ADVISORY`, `MODERATE_WIND_ADVISORY`, `MODERATE_PRECIPITATION_ADVISORY`, `NOMINAL`).
  * `composite_weather_exposure_tier`: Maps shutdown/severe storm drivers to `POTENTIAL_ELEVATED_EXPOSURE`, moderate port/plant advisories to `MODERATE_WEATHER_ADVISORY`, and nominal conditions to `LOW_EXPOSURE`.
* **Dispatch-Anchored $P_{50}/P_{90}$ ETA, Open Spend at Risk & Suggested Review Action**:
  * `dynamic_transit_days_p50` = realized dispatch-to-receipt transit duration (`DATE_DIFF(actual_delivery_date, shipment_dispatch_base_date, DAY)`) for completed deliveries (`delivery_status = 'DELIVERED'` or `actual_delivery_date IS NOT NULL`), or `ROUND(dnb_historical_transit_days + dnb_port_dwell_time_days, 2)` for open/in-transit shipments.
  * `dynamic_transit_days_p90` = realized dispatch-to-receipt transit duration for completed deliveries, or `dynamic_transit_days_p50` + `elevated_weather_p90_buffer_days` (`4.0` days for `POTENTIAL_ELEVATED_EXPOSURE`) or `moderate_weather_p90_buffer_days` (`2.0` days for `MODERATE_WEATHER_ADVISORY`) when overlapping the active 72-hour forecast horizon.
  * `open_delivery_spend_past_scheduled_date`: Equal to `delivery_proportional_net_amount` (denominated in `document_currency`, `EKKO.WAERS`—group by `document_currency` when aggregating across multi-currency POs) when `is_po_completely_delivered = FALSE`, `delivery_status != 'DELIVERED'`, `dnb_observed_milestone_status != 'CONTAINER_GATED_OUT'`, and `route_delay_variance_days_p90 > 0` (`NULL` when cross-UoM value cannot be prorated); otherwise `0.00`.
  * `suggested_review_action`: Evaluates active shipments in priority order: `STANDARD_MONITORING` (completed/gated-out), `MONITOR_DESTINATION_PORT` (severe destination port weather while booked/at sea/arrived), `MONITOR_ORIGIN_PORT_LOADING` (severe origin port weather while pre-departure), `MONITOR_SUPPLIER_DISPATCH_CONDITIONS` (pre-dispatch non-seaport deliveries with severe terrestrial supplier origin weather exposure), `ASSESS_EXTENDED_PORT_DWELL` (`dnb_port_dwell_time_days > extended_port_dwell_threshold_days` = `4.0` days while at sea or discharged at port), `ASSESS_PLANT_RECEIVING_CONDITIONS` (severe plant weather), and `REVIEW_CRITICAL_MATERIAL_SCHEDULE` (critical material types with $P_{90}$ variance $\ge$ `moderate_variance_days`).

---

## 5. Change Log

| Version | Type of change | Change details |
| :--- | :--- | :--- |
| 7.3.2 | Enhancement | Added terrestrial supplier-origin WeatherNext 3 fallback (`wx_sup` / `wx_orig`) when no departure seaport coordinates resolve, non-seaport facility wind disruption drivers and `MONITOR_SUPPLIER_DISPATCH_CONDITIONS` review action, non-ocean `'Standard Freight Carrier'` and `sap_execution_milestone_status`-aligned milestone fallbacks, cross-border maritime/intermodal gating on `dnb_by_shipper` and `dnb_by_dest_country`, direct-BOL and cross-border maritime/intermodal gating on `overall_dnb_*` benchmarks, unified `dnb_historical_transit_days` / `shipment_dispatch_base_date` transit waterfall, null-safe route weather struct aggregation, aligned `plant_weather_exposure_tier` enum annotations (`FACILITY_GALE_SHUTDOWN_EXPOSURE`, `MODERATE_WIND_ADVISORY`), and `sap_execution_milestone_status` projection (131 columns). |
| 7.3.1 | Enhancement | Renamed extension product and view to `supplier_inbound_delivery_weather_risk_insights`, co-located `world_port_index_directory` in this extension product, grounded all D&B and port/city fallbacks in empirical SAP and D&B data (`dnb_overall_benchmarks`, `wpi_country_primary_port`, `city_country_primary_hub`), resolved D&B country ISO codes via `world_port_index_directory` with configurable fallback in `includes/weathernext_spatial_common.js`, replaced `SPLIT(APPROX_TOP_COUNT(CONCAT(...)))` with scalar `APPROX_TOP_COUNT` + 1:1 `dnb_port_metadata` lookup, removed hardcoded NGA harbor fallbacks, unified weather exposure `CASE` builders and frozen string constants, and documented all calculations and `CASE` hierarchies. |
| 7.3.0 | Architecture | Refactored into a 2-Product Stacked Architecture (`supplier_plant_weather_risk_insights` Base Product + D&B Extension Product) with a pure-SAP `inbound_delivery_insights` base table and shared geospatial/WeatherNext 3 include (`includes/weathernext_spatial_common.js`). |
| 7.2.1 | Enhancement | Aligned `supplier_inbound_delivery_weather_risk_insights` (130 columns) with `inbound_delivery_insights` and `supplier_plant_weather_risk_insights`. |
| 7.2.0 | Enhancement | Added `supplier_plant_weather_risk_insights` and 4-step SAP Physical Origin Waterfall (`ADRNR` $\rightarrow$ `LLIEF` $\rightarrow$ `RESWK` $\rightarrow$ `LIFNR`). |
| 7.1.0 | Enhancement | Added SAP BDC Address (`organizationaddress`) integration and Public Domain World City Directory (`world_city_directory`, 2,704 global and U.S. cities). |
| 7.0.0 | Release | Initial release of the SAP BDC Inbound Delivery & Route Risk Insights consumption data product. |
