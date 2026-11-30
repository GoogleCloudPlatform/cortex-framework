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

require("./include_test_resolver.js");

const test = require("node:test");
const assert = require("node:assert/strict");

const wxCommon = require("../../src/data_modules/cortex_samples/includes/weathernext_spatial_common.js");

test("getWeatherAndScheduleConfig returns safe SQL literals and finite defaults", () => {
  const cfg = wxCommon.getWeatherAndScheduleConfig({}, {});
  assert.equal(cfg.forecastHorizonHours, 72);
  assert.equal(cfg.forecastInitLookbackDays, 7);
  assert.equal(cfg.sapClient, "100");
  assert.equal(cfg.spatialRadiusMeters, 25000);
  assert.equal(cfg.inboundDeliveryCategoriesVbtypSql, "'7', 'E', 'V'");
  assert.equal(cfg.oceanIncotermsSql, "'FAS', 'FOB', 'CFR', 'CIF'");
  assert.equal(cfg.criticalMaterialTypesSql, "'ROH', 'RAW', 'HALB'");
  assert.equal(cfg.severeCumulativePrecipCutoff, 60.0);
  assert.equal(cfg.moderateCumulativePrecipCutoff, 25.0);

  const nullLookbackCfg = wxCommon.getWeatherAndScheduleConfig(
    {},
    { filters: { sap_client: null, weather_thresholds: { forecast_init_lookback_days: null } } }
  );
  assert.equal(nullLookbackCfg.forecastInitLookbackDays, null);
  assert.equal(nullLookbackCfg.sapClient, null);

  const zeroLookbackCfg = wxCommon.getWeatherAndScheduleConfig(
    {},
    { filters: { sap_client: "", weather_thresholds: { forecast_init_lookback_days: 0 } } }
  );
  assert.equal(zeroLookbackCfg.forecastInitLookbackDays, null);
  assert.equal(zeroLookbackCfg.sapClient, null);

  const clampedCfg = wxCommon.getWeatherAndScheduleConfig(
    {},
    { filters: { weather_thresholds: { severe_3day_precip_mm: 15.0 } } }
  );
  assert.equal(clampedCfg.severeCumulativePrecipCutoff, 15.0);
  assert.equal(clampedCfg.moderateCumulativePrecipCutoff, 7.5);
  assert.throws(
    () =>
      wxCommon.getWeatherAndScheduleConfig(
        {},
        { filters: { source_tables: { city_directory_table: "bad`table" } } }
      ),
    /Invalid table identifier/
  );
});

test("buildCountryNameIsoCaseSql escapes SQL literals and applies overrides", () => {
  const sql = wxCommon.buildCountryNameIsoCaseSql("dnb_raw.COUNTRY", {
    "COTE D'IVOIRE": "CI",
  });
  assert.match(sql, /WHEN 'COTE D\\'IVOIRE' THEN 'CI'/);
  assert.match(sql, /WHEN 'GERMANY' THEN 'DE'/);
});

test("getCityDirectoryCtes and getPortDirectoryCtes use subquery _rn = 1 instead of QUALIFY", () => {
  const citySql = wxCommon.getCityDirectoryCtes("`proj.ds.world_city_directory`");
  const portSql = wxCommon.getPortDirectoryCtes("`proj.ds.world_port_index_directory`");
  assert.doesNotMatch(citySql, /\bQUALIFY\b/i);
  assert.doesNotMatch(portSql, /\bQUALIFY\b/i);
  assert.match(citySql, /WHERE\s+_rn\s*=\s*1/i);
  assert.match(portSql, /WHERE\s+_rn\s*=\s*1/i);
  assert.match(portSql, /WHEN p\.unlocode IN \([\s\S]*?'IDJKT'[\s\S]*?\) THEN 0/);
  assert.match(portSql, /p\.unlocode IN \('BRTUB', 'ESLPA', 'IDCXP', 'SGJUR'\)[\s\S]*?THEN 2/);
});

test("getWeatherNextNodeForecastCtes avoids scalar LIMIT 1 and QUALIFY", () => {
  const cfg = wxCommon.getWeatherAndScheduleConfig({}, {});
  const wxSql = wxCommon.getWeatherNextNodeForecastCtes(
    "`proj.ds.weathernext_3`",
    "distinct_active_nodes",
    cfg
  );
  assert.doesNotMatch(wxSql, /\bQUALIFY\b/i);
  assert.doesNotMatch(wxSql, /\bLIMIT\s+1\b/i);
  assert.match(wxSql, /WHERE\s+_rn\s*=\s*1/i);
});

test("buildForecastHorizonOverlapSql and evaluateForecastHorizonOverlap handle open, overdue, future, and received date tuples", () => {
  const cfg = wxCommon.getWeatherAndScheduleConfig({}, {});
  const overlapSql = wxCommon.buildForecastHorizonOverlapSql(
    "r.shipment_dispatch_base_date",
    "r.actual_delivery_date",
    "r.weather_forecast_init_time",
    cfg
  );
  assert.match(overlapSql, /r\.weather_forecast_init_time IS NOT NULL/);
  assert.match(overlapSql, /INTERVAL CAST\(CEIL\(72 \/ 24\.0\) AS INT64\) DAY/);
  assert.match(
    overlapSql,
    /\(r\.actual_delivery_date IS NULL OR r\.actual_delivery_date >= DATE\(r\.weather_forecast_init_time\)\)/
  );
  assert.doesNotMatch(overlapSql, /GREATEST\(/);

  // 1. In-window open shipment (dispatched 2026-10-20, open, init 2026-11-01) -> true
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: "2026-10-20",
      actualDeliveryDate: null,
      initDate: "2026-11-01",
      forecastHorizonHours: 72,
    }),
    true
  );

  // 2. Overdue open (DELAYED) shipment (dispatched 2026-10-22, planned arrival 2026-10-25 < init 2026-11-01, still unreceived) -> true
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: "2026-10-22",
      actualDeliveryDate: null,
      initDate: "2026-11-01",
      forecastHorizonHours: 72,
    }),
    true
  );

  // 3. Historical received shipment (received 2026-10-16 < init 2026-11-01) -> false
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: "2026-09-25",
      actualDeliveryDate: "2026-10-16",
      initDate: "2026-11-01",
      forecastHorizonHours: 72,
    }),
    false
  );

  // 4. Shipment received during the active forecast window (received 2026-11-02 >= init 2026-11-01) -> true
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: "2026-10-20",
      actualDeliveryDate: "2026-11-02",
      initDate: "2026-11-01",
      forecastHorizonHours: 72,
    }),
    true
  );

  // 5. Future pre-dispatch shipment beyond 72-hour horizon (dispatch 2026-11-10 > 2026-11-04) -> false
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: "2026-11-10",
      actualDeliveryDate: null,
      initDate: "2026-11-01",
      forecastHorizonHours: 72,
    }),
    false
  );

  // 6. Null dispatch date or null init date -> false
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: null,
      actualDeliveryDate: null,
      initDate: "2026-11-01",
      forecastHorizonHours: 72,
    }),
    false
  );
  assert.equal(
    wxCommon.evaluateForecastHorizonOverlap({
      dispatchDate: "2026-10-20",
      actualDeliveryDate: null,
      initDate: null,
      forecastHorizonHours: 72,
    }),
    false
  );
});

test("buildFacilityWeatherExposureTierSql and buildPortWeatherExposureTierSql check deliveredExpr then NO_FORECAST_DATA before activeHorizonExpr", () => {
  const cfg = wxCommon.getWeatherAndScheduleConfig({}, {});
  const facilitySql = wxCommon.buildFacilityWeatherExposureTierSql(
    {
      maxWindExpr: "r.supplier_max_wind_speed_mps",
      p90WindExpr: "r.supplier_p90_wind_speed_mps",
      max1hrPrecipExpr: "r.supplier_max_1hr_precip_mm",
      p90Max1hrPrecipExpr: "r.supplier_p90_max_1hr_precip_mm",
      totalPrecipExpr: "r.supplier_total_precip_mm",
      minTempExpr: "r.supplier_min_temp_celsius",
      p10TempExpr: "r.supplier_p10_temp_celsius",
      deliveredExpr: "COALESCE(r.delivery_status, '') = 'DELIVERED'",
      activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql(
        "r.shipment_dispatch_base_date",
        "r.actual_delivery_date",
        "r.weather_forecast_init_time",
        cfg
      ),
    },
    cfg
  );
  const deliveredIdx = facilitySql.indexOf("WHEN COALESCE(r.delivery_status, '') = 'DELIVERED' THEN 'NOMINAL'");
  const noDataIdx = facilitySql.indexOf("THEN 'NO_FORECAST_DATA'");
  const inactiveHorizonIdx = facilitySql.indexOf("WHEN NOT (");
  assert.ok(deliveredIdx > 0);
  assert.ok(noDataIdx > deliveredIdx, "NO_FORECAST_DATA must precede NOT activeHorizonExpr so open rows with NULL forecast return NO_FORECAST_DATA");
  assert.ok(inactiveHorizonIdx > noDataIdx);

  const portSql = wxCommon.buildPortWeatherExposureTierSql(
    {
      maxWindExpr: "r.dep_port_max_wind_mps",
      p90WindExpr: "r.dep_port_p90_wind_mps",
      max1hrPrecipExpr: "r.dep_port_max_1hr_precip_mm",
      p90Max1hrPrecipExpr: "r.dep_port_p90_max_1hr_precip_mm",
      totalPrecipExpr: "r.dep_port_total_precip_mm",
      swellRestrictionExpr: "r.departure_port_swell_restriction",
      shelterAffordedExpr: "r.departure_port_shelter_afforded",
      deliveredExpr: "COALESCE(r.delivery_status, '') = 'DELIVERED'",
      activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql(
        "r.shipment_dispatch_base_date",
        "r.actual_delivery_date",
        "r.weather_forecast_init_time",
        cfg
      ),
    },
    cfg
  );
  const portDeliveredIdx = portSql.indexOf("WHEN COALESCE(r.delivery_status, '') = 'DELIVERED' THEN 'NOMINAL'");
  const portNoDataIdx = portSql.indexOf("THEN 'NO_FORECAST_DATA'");
  const portInactiveIdx = portSql.indexOf("WHEN NOT (");
  assert.ok(portDeliveredIdx > 0);
  assert.ok(portNoDataIdx > portDeliveredIdx);
  assert.ok(portInactiveIdx > portNoDataIdx);
});

function compileInboundDeliveryInsights(sapClientValue) {
  const fs = require("node:fs");
  const path = require("node:path");
  const vm = require("node:vm");
  const repoRoot = path.resolve(__dirname, "../..");
  const inboundDefPath = path.join(
    repoRoot,
    "src/data_modules/cortex_samples/sap_bdc/products/supplier_plant_weather_risk_insights/definitions/inbound_delivery_insights.js"
  );
  const inboundCode = fs.readFileSync(inboundDefPath, "utf8");
  let capturedQueryFn = null;
  const moduleId = "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights";
  const sandbox = {
    moduleContext: { moduleId },
    tableConfig: {
      tableName: "inbound_delivery_insights",
      materializationType: "table",
      filters: { sap_client: sapClientValue },
    },
    config: {
      product: {
        [moduleId]: {
          projectId: "test-proj",
          datasetId: "test_ds",
          sources: new Proxy(
            {},
            {
              get: () => ({ projectId: "src-proj", datasetId: "sap_bdc" }),
            }
          ),
        },
      },
    },
    require: (reqPath) => {
      if (reqPath === "includes/publish_config.js") {
        return { getPublishConfig: () => ({ type: "table" }) };
      }
      if (reqPath === "includes/publisher.js") {
        return {
          publish: () => ({
            query: (fn) => {
              capturedQueryFn = fn;
            },
          }),
        };
      }
      if (reqPath === "includes/weathernext_spatial_common.js") {
        return wxCommon;
      }
      throw new Error(`Unexpected require in definition: ${reqPath}`);
    },
  };
  vm.runInNewContext(inboundCode, sandbox, { filename: inboundDefPath });
  assert.equal(typeof capturedQueryFn, "function");
  return capturedQueryFn({
    ref: (...parts) => `\`${parts.join(".")}\``,
  });
}

test("inbound_delivery_insights.js compiles behavioral SQL for null and configured sap_client", () => {

  const sqlNullClient = compileInboundDeliveryInsights(null);
  assert.doesNotMatch(sqlNullClient, /TRIM\(CAST\(dh\.mandt AS STRING\)\) =/);
  assert.doesNotMatch(sqlNullClient, /NULLIF\(TRIM\(CAST\(dh\.mandt AS STRING\)\), ''\),/);
  assert.match(
    sqlNullClient,
    /ON deliv_item\.client_mandt IS NOT DISTINCT FROM deliv_header\.client_mandt/
  );
  assert.match(
    sqlNullClient,
    /deliv_header\.sales_document_category_vbtyp IS NULL\s+OR deliv_header\.sales_document_category_vbtyp IN \('7', 'E', 'V'\)/
  );
  assert.match(sqlNullClient, /AS po_all_delivery_units_compatible/);
  assert.match(
    sqlNullClient,
    /WHEN COALESCE\(po_deliv\.po_all_delivery_units_compatible, FALSE\)/
  );
  assert.doesNotMatch(sqlNullClient, /psl\.schedule_line_issued_quantity/);

  const sqlClient100 = compileInboundDeliveryInsights("100");
  assert.match(sqlClient100, /AND TRIM\(CAST\(dh\.mandt AS STRING\)\) = '100'/);
  assert.match(sqlClient100, /AND TRIM\(CAST\(di\.mandt AS STRING\)\) = '100'/);
  assert.match(sqlClient100, /NULLIF\(TRIM\(CAST\(dh\.mandt AS STRING\)\), ''\),/);

  const modeExprMatch = sqlNullClient.match(
    /(CASE\s+WHEN UPPER\(COALESCE\(ed\.means_of_transport_type_traty, ''\)\) LIKE '%AIR%'[\s\S]*?END)\s+AS\s+mode_of_transport/
  );
  assert.ok(modeExprMatch, "Expected mode_of_transport SQL CASE expression");

  const db = createSqliteTestDb();
  db.exec(`
    CREATE TABLE ed (
      id TEXT PRIMARY KEY,
      means_of_transport_type_traty TEXT,
      resolved_incoterms_classification TEXT,
      sap_supplier_country TEXT,
      tax_return_country TEXT,
      vat_registration_country TEXT,
      resolved_plant_country TEXT
    );
  `);
  const insertEd = db.prepare("INSERT INTO ed VALUES (?, ?, ?, ?, ?, ?, ?)");
  insertEd.run("road_with_fob", "ROAD", "FOB", "DE", null, null, "US");
  insertEd.run("truck_with_cif", "ZTRK_TRUCK", "CIF", "DE", null, null, "US");
  insertEd.run("rail_with_cif", "RAIL", "CIF", "DE", null, null, "US");
  insertEd.run("air_with_fob", "AIR", "FOB", "CN", null, null, "US");
  insertEd.run("blank_traty_fob_ocean", "", "FOB", "DE", null, null, "US");
  insertEd.run("null_traty_cif_ocean", null, "CIF", "DE", null, null, "US");
  insertEd.run("domestic_blank_traty_exw", "", "EXW", "US", null, null, "US");
  insertEd.run("cross_border_blank_traty_dap", "", "DAP", "DE", null, null, "US");
  insertEd.run("cross_border_null_country_dap", null, "DAP", null, null, null, "US");

  const modeRows = db
    .prepare(
      `SELECT id, (${adaptBigQueryExprToSqlite(modeExprMatch[1])}) AS mode_of_transport FROM ed`
    )
    .all();
  for (const row of modeRows) {
    assert.ok(row.mode_of_transport !== null, `mode_of_transport must not be NULL for ${row.id}`);
  }
  assert.deepEqual(
    Object.fromEntries(modeRows.map((row) => [row.id, row.mode_of_transport])),
    {
      road_with_fob: "Road",
      truck_with_cif: "Road",
      rail_with_cif: "Rail",
      air_with_fob: "Air",
      blank_traty_fob_ocean: "Ocean",
      null_traty_cif_ocean: "Ocean",
      domestic_blank_traty_exw: "Road",
      cross_border_blank_traty_dap: "Intermodal",
      cross_border_null_country_dap: "Intermodal",
    }
  );
});

test("GATEWAY_PORT_UNLOCODES and 6-tier regional and country port ranking resolve commercial seaports across NGA WPI seed", () => {
  const wpiSeed = require("../../src/data_modules/cortex_samples/includes/world_port_index_seed.js");
  const citySeed = require("../../src/data_modules/cortex_samples/includes/world_city_directory_seed.js");

  // Parse NGA WPI seed records line by line
  const rawPortsSql = wpiSeed.getRawPortsSql();
  const portLineRegex =
    /^STRUCT\((?:CAST\()?'([^']+)'(?:\s+AS\s+STRING\))?(?:\s+AS\s+unlocode)?,\s*(?:CAST\()?(\d+)(?:\s+AS\s+INT64\))?(?:\s+AS\s+wpi_number)?,\s*(?:CAST\()?'((?:\\'|[^'])*)'(?:\s+AS\s+STRING\))?(?:\s+AS\s+port_name)?,\s*(?:CAST\()?'([^']+)'(?:\s+AS\s+STRING\))?(?:\s+AS\s+country_iso)?,\s*(?:CAST\()?([-0-9.]+)(?:\s+AS\s+NUMERIC\))?(?:\s+AS\s+latitude)?,\s*(?:CAST\()?([-0-9.]+)(?:\s+AS\s+NUMERIC\))?(?:\s+AS\s+longitude)?,\s*(?:CAST\()?(?:'([^']*)'|NULL)(?:\s+AS\s+STRING\))?(?:\s+AS\s+harbor_size)?,\s*(?:CAST\()?(?:'([^']*)'|NULL)(?:\s+AS\s+STRING\))?(?:\s+AS\s+harbor_type)?,.*?(?:CAST\()?([-0-9.]+|NULL)(?:\s+AS\s+NUMERIC\))?(?:\s+AS\s+channel_depth_m)?,\s*(?:CAST\()?([-0-9.]+|NULL)(?:\s+AS\s+NUMERIC\))?(?:\s+AS\s+cargo_pier_depth_m)?,\s*(?:CAST\()?([-0-9.]+|NULL)(?:\s+AS\s+NUMERIC\))?(?:\s+AS\s+tidal_range_m)?\)/;

  const portsByUnlocode = new Map();
  for (const rawLine of rawPortsSql.split("\n")) {
    const line = rawLine.trim();
    const match = portLineRegex.exec(line);
    if (!match) continue;
    const port = {
      unlocode: match[1],
      wpi_number: Number(match[2]),
      port_city: match[3].replace(/\\'/g, "'"),
      country_iso: match[4],
      lat: Number(match[5]),
      lon: Number(match[6]),
      harbor_size: match[7] ?? null,
      harbor_type: match[8] ?? null,
      channel_depth_m: match[9] === "NULL" ? null : Number(match[9]),
      cargo_pier_depth_m: match[10] === "NULL" ? null : Number(match[10]),
    };
    if (!portsByUnlocode.has(port.unlocode)) {
      portsByUnlocode.set(port.unlocode, port);
    }
  }
  assert.ok(portsByUnlocode.size > 3000, "Should parse > 3,000 deduplicated UN/LOCODE ports");

  const gatewaySet = new Set(wxCommon.CONSTANTS.GATEWAY_PORT_UNLOCODES);
  const excludedPortSet = new Set(["BRTUB", "ESLPA", "IDCXP", "SGJUR"]);
  for (const code of gatewaySet) {
    const p = portsByUnlocode.get(code);
    assert.ok(p, `Gateway UN/LOCODE ${code} must exist in world_port_index_seed`);
    assert.ok((p.cargo_pier_depth_m ?? 0) > 0, `Gateway UN/LOCODE ${code} must have cargo_pier_depth_m > 0`);
  }

  // Parse city directory seed to compute city_region_hub (highest-population city per (country_iso, region_code))
  const rawCitiesSql = citySeed.getRawCitiesSql();
  const cityLineRegex =
    /^STRUCT\('([^']+)'(?:\s+AS\s+city_id)?,\s*'[^']*'(?:\s+AS\s+wikidata_id)?,\s*'([^']+)'(?:\s+AS\s+country_iso)?,\s*'([^']+)'(?:\s+AS\s+region_code)?,\s*'((?:\\'|[^'])*)'(?:\s+AS\s+city_name)?,\s*'((?:\\'|[^'])*)'(?:\s+AS\s+city_name_local)?,\s*'((?:\\'|[^'])*)'(?:\s+AS\s+city_name_ascii)?,\s*([-0-9.]+)(?:\s+AS\s+latitude)?,\s*([-0-9.]+)(?:\s+AS\s+longitude)?,\s*(\d+)(?:\s+AS\s+population)?/;
  const regionHubs = new Map();
  for (const rawLine of rawCitiesSql.split("\n")) {
    const line = rawLine.trim();
    const match = cityLineRegex.exec(line);
    if (!match) continue;
    const key = `${match[2]}-${match[3]}`;
    const pop = Number(match[9]);
    const existing = regionHubs.get(key);
    if (!existing || pop > existing.population) {
      regionHubs.set(key, {
        country_iso: match[2],
        region_code: match[3],
        hub_lat: Number(match[7]),
        hub_lon: Number(match[8]),
        population: pop,
      });
    }
  }

  function haversineMeters(lat1, lon1, lat2, lon2) {
    const R = 6371008.8;
    const toRad = (deg) => (deg * Math.PI) / 180;
    const dLat = toRad(lat2 - lat1);
    const dLon = toRad(lon2 - lon1);
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(a));
  }

  const commercialPorts = [...portsByUnlocode.values()].filter(
    (p) => (p.cargo_pier_depth_m ?? 0) > 0 && p.lat != null && p.lon != null
  );

  function resolveRegionNearestPort(countryIso, regionCode) {
    const rh = regionHubs.get(`${countryIso}-${regionCode}`);
    assert.ok(rh, `Missing region hub for ${countryIso}-${regionCode}`);
    const candidates = commercialPorts
      .filter((p) => p.country_iso === countryIso)
      .map((p) => {
        const dist = haversineMeters(rh.hub_lat, rh.hub_lon, p.lat, p.lon);
        const isExcluded =
          !gatewaySet.has(p.unlocode) &&
          (p.harbor_type === "Open Roadstead" ||
            excludedPortSet.has(p.unlocode) ||
            /terminal|offshore|oil\b|lng\b|lpg\b|mooring|canaport|hound point|valdez|tubarao|jurong/i.test(
              p.port_city
            ));
        let tier;
        if (gatewaySet.has(p.unlocode) && dist <= 300000) {
          tier = 0;
        } else if (isExcluded) {
          tier = 5;
        } else if ((p.harbor_size === "Large" || p.harbor_size === "Medium") && dist <= 300000) {
          tier = 1;
        } else if (dist <= 75000) {
          tier = 2;
        } else if (gatewaySet.has(p.unlocode)) {
          tier = 3;
        } else {
          tier = 4;
        }
        return { port: p, tier, dist };
      })
      .sort(
        (a, b) =>
          a.tier - b.tier ||
          a.dist - b.dist ||
          a.port.unlocode.localeCompare(b.port.unlocode)
      );
    return candidates[0].port.unlocode;
  }

  assert.equal(resolveRegionNearestPort("CN", "GD"), "CNGGZ");
  assert.equal(resolveRegionNearestPort("CN", "TJ"), "CNTXG");
  assert.equal(resolveRegionNearestPort("US", "LA"), "USMSY");
  assert.equal(resolveRegionNearestPort("US", "MD"), "USBAL");
  assert.equal(resolveRegionNearestPort("US", "FL"), "USJAX");
  assert.equal(resolveRegionNearestPort("DE", "HE"), "DEBRE");
  assert.equal(resolveRegionNearestPort("CA", "AB"), "CAVAN");
  assert.equal(resolveRegionNearestPort("IN", "DL"), "INNSA");
  assert.equal(resolveRegionNearestPort("IN", "GJ"), "INNSA");
  assert.equal(resolveRegionNearestPort("BR", "AM"), "BRMAO");
  assert.equal(resolveRegionNearestPort("US", "AK"), "USANC");
});

function createSqliteTestDb() {
  const { DatabaseSync } = require("node:sqlite");
  const db = new DatabaseSync(":memory:");
  db.function("GREATEST", { varargs: true }, (...args) =>
    args.some((v) => v === null || v === undefined) ? null : Math.max(...args)
  );
  db.function("LEAST", { varargs: true }, (...args) =>
    args.some((v) => v === null || v === undefined) ? null : Math.min(...args)
  );
  db.function("CEIL", (x) => (x === null || x === undefined ? null : Math.ceil(x)));
  return db;
}

function adaptBigQueryExprToSqlite(expr, currentDateIso = "2026-11-17") {
  return expr
    .replace(/\brtw\.(wx_\w+)\.(\w+)/g, "$1.$2")
    .replace(
      /DATE_ADD\(\s*DATE\(([\s\S]*?)\)\s*,\s*INTERVAL\s+CAST\(CEIL\(([^)]+)\)\s+AS\s+INT64\)\s+DAY\s*\)/gi,
      "DATE($1, '+' || CAST(CEIL($2) AS INTEGER) || ' days')"
    )
    .replace(/\bIF\s*\(/g, "IIF(")
    .replace(/\bIS\s+DISTINCT\s+FROM\b/gi, "IS NOT")
    .replace(/\bCURRENT_DATE\(\)/gi, `'${currentDateIso}'`);
}

function compileWeatherRiskViewDefinition(relDefPath, moduleId, tableName, overrides = {}) {
  const fs = require("node:fs");
  const path = require("node:path");
  const vm = require("node:vm");
  const repoRoot = path.resolve(__dirname, "../..");
  const defPath = path.join(repoRoot, relDefPath);
  const code = fs.readFileSync(defPath, "utf8");
  let capturedQueryFn = null;

  const sandbox = {
    moduleContext: { moduleId },
    tableConfig: {
      tableName,
      materializationType: "view",
      filters: overrides.filters || {},
    },
    config: {
      product: {
        [moduleId]: {
          projectId: "test-proj",
          datasetId: "test_ds",
          targetDatasetId: "test_ds",
          sources: new Proxy(
            {},
            {
              get: (_target, prop) => {
                if (prop === "supplierPlantWeatherRiskInsights") {
                  return { projectId: "base-proj", datasetId: "base_ds" };
                }
                return { projectId: "src-proj", datasetId: "src_ds" };
              },
            }
          ),
        },
      },
    },
    require: (reqPath) => {
      if (reqPath === "includes/publish_config.js") {
        return { getPublishConfig: () => ({ type: "view" }) };
      }
      if (reqPath === "includes/publisher.js") {
        return {
          publish: () => ({
            query: (fn) => {
              capturedQueryFn = fn;
            },
          }),
        };
      }
      if (reqPath === "includes/weathernext_spatial_common.js") {
        return wxCommon;
      }
      throw new Error(`Unexpected require in definition: ${reqPath}`);
    },
  };

  vm.runInNewContext(code, sandbox, { filename: defPath });
  assert.equal(typeof capturedQueryFn, "function");
  return capturedQueryFn({
    ref: (...parts) => `\`${parts.join(".")}\``,
  });
}

test("supplier_inbound_delivery_weather_risk_insights.js compiles terrestrial origin fallback, carrier label, milestone guard, and sap_execution_milestone_status", () => {
  const sql = compileWeatherRiskViewDefinition(
    "src/data_modules/cortex_samples/sap_bdc/products/supplier_inbound_delivery_weather_risk_insights/definitions/supplier_inbound_delivery_weather_risk_insights.js",
    "cortex_samples_sap_bdc_products_supplier_inbound_delivery_weather_risk_insights",
    "supplier_inbound_delivery_weather_risk_insights"
  );

  // Pass-through of sap_execution_milestone_status right after delivery_status (131 outer columns).
  assert.match(sql, /idi\.delivery_status,\s+idi\.sap_execution_milestone_status,/);
  assert.match(sql, /g\.delivery_status,\s+g\.sap_execution_milestone_status,/);
  assert.match(sql, /s\.delivery_status AS delivery_status,\s+s\.sap_execution_milestone_status AS sap_execution_milestone_status,/);

  // Carrier fallback uses Standard Freight Carrier only when no BOL is matched for Road/Rail/Air.
  const carrierMatch = sql.match(
    /COALESCE\(\s*dnb_bol\.carrier_name,\s*dnb_shipper\.carrier_name,\s*dnb_lane\.carrier_name,\s*CASE([\s\S]*?)END\s*\)\s+AS\s+logistics_carrier_name/
  );
  assert.ok(carrierMatch, "Expected logistics_carrier_name CASE fallback block");
  assert.match(
    carrierMatch[1],
    /WHEN dnb_bol\.bill_of_lading_nbr IS NULL\s+AND idi\.mode_of_transport IN \(\s*'Road',\s*'Rail',\s*'Air'\s*\)\s+THEN 'Standard Freight Carrier'\s+ELSE 'Standard Ocean Carrier'/
  );

  // Milestone fallback requires bill_of_lading_nbr IS NULL and SAP DISPATCHED_IN_TRANSIT before falling back to IN_TRANSIT_AT_SEA.
  const milestoneMatch = sql.match(
    /WHEN dnb_bol\.vessel_departure_time IS NOT NULL([\s\S]*?)ELSE 'BOOKED_PRE_DEPARTURE'\s+END AS dnb_observed_milestone_status/
  );
  assert.ok(milestoneMatch, "Expected dnb_observed_milestone_status CASE block");
  assert.match(
    milestoneMatch[1],
    /OR \(\s*dnb_bol\.bill_of_lading_nbr IS NULL\s+AND idi\.sap_execution_milestone_status = 'DISPATCHED_IN_TRANSIT'\s*\)\s+THEN 'IN_TRANSIT_AT_SEA'/
  );

  // Terrestrial supplier origin geocoding and wx_sup -> wx_orig fallback gated on NULL departure port coords.
  assert.match(sql, /city_coordinate_directory_by_region AS sup_city_reg/);
  assert.match(
    sql,
    /city_coordinate_directory_by_country AS sup_city_cnt\s+ON sup_city_reg\.city_lat IS NULL/
  );
  assert.match(
    sql,
    /IF\(\s*COALESCE\(dep_port\.lat, dep_wpi_country\.wpi_port_lat\) IS NULL,[\s\S]*?AS _supplier_latitude/
  );
  assert.match(sql, /STRUCT\('SUP' AS role, t\._supplier_latitude AS node_lat, t\._supplier_longitude AS node_lon\)/);
  assert.match(
    sql,
    /ANY_VALUE\(IF\(pt\.role = 'SUP' AND wx\.node_lat IS NOT NULL, wx, NULL\)\) AS wx_sup/
  );
  assert.match(
    sql,
    /IF\(\s*t\.departure_port_latitude IS NOT NULL,\s*ANY_VALUE\(IF\(pt\.role = 'DEP' AND wx\.node_lat IS NOT NULL, wx, NULL\)\),\s*ANY_VALUE\(IF\(pt\.role = 'SUP' AND wx\.node_lat IS NOT NULL, wx, NULL\)\)\s*\)\s+AS wx_orig/
  );
  assert.match(sql, /AND g\._supplier_latitude IS NOT DISTINCT FROM rtw\._supplier_latitude/);
  assert.match(sql, /rtw\.wx_dep\.max_forecast_wind_speed_mps AS dep_port_max_wind_mps/);
  assert.match(sql, /rtw\.wx_orig\.max_forecast_wind_speed_mps/);
  assert.match(
    sql,
    /WHEN rtw\.wx_orig\.weather_forecast_init_time IS NULL[\s\S]*?AND rtw\.wx_dest\.weather_forecast_init_time IS NULL[\s\S]*?AND rtw\.wx_plant\.weather_forecast_init_time IS NULL\s+THEN 'NO_ACTIVE_FORECAST_COVERAGE'/
  );
  assert.match(
    sql,
    /WHEN g\.departure_port_latitude IS NULL\s+AND GREATEST\(\s*COALESCE\(rtw\.wx_sup\.max_forecast_wind_speed_mps, 0\),[\s\S]*?COALESCE\(rtw\.wx_plant\.p90_forecast_wind_speed_mps, 0\)\s*\) >= 18\s+THEN 'FACILITY_GALE_OPERATIONS_SHUTDOWN'/
  );
  assert.match(sql, /THEN 'SUPPLIER_HIGH_SUSTAINED_WIND_RISK'/);
  assert.match(
    sql,
    /WHEN g\.departure_port_latitude IS NULL\s+AND GREATEST\(\s*COALESCE\(rtw\.wx_sup\.max_forecast_wind_speed_mps, 0\),[\s\S]*?COALESCE\(rtw\.wx_plant\.p90_forecast_wind_speed_mps, 0\)\s*\) >= 10\.5\s+THEN 'MODERATE_FACILITY_WIND_ADVISORY'/
  );
  assert.match(
    sql,
    /EXCEPT\(\s*_sup_max_wind_mps,/
  );
  assert.doesNotMatch(
    sql,
    /EXCEPT\([^)]*_supplier_latitude/
  );
  assert.match(
    sql,
    /AND s\.departure_port_latitude IS NULL[\s\S]*?AND s\.sap_execution_milestone_status = 'SCHEDULED_PRE_DISPATCH'\s+THEN 'MONITOR_SUPPLIER_DISPATCH_CONDITIONS'/
  );
  assert.doesNotMatch(sql, /\bQUALIFY\b/i);

  // Verify no internal _sup_* or _supplier_* columns leak into the outer SELECT column aliases and count == 131.
  const outerSelect = sql.slice(sql.lastIndexOf("\nSELECT\n"));
  const projectedAliases = [...outerSelect.matchAll(/\bAS\s+([a-z0-9_]+)(?:,|\s*\nFROM\b)/gi)].map(
    (m) => m[1]
  );
  assert.equal(projectedAliases.length, 131);
  assert.equal(
    projectedAliases.filter((c) => c.startsWith("_")).length,
    0,
    "Internal helper columns must not be projected in outer SELECT"
  );
  assert.equal(
    projectedAliases[projectedAliases.indexOf("delivery_status") + 1],
    "sap_execution_milestone_status"
  );

  // Execute the compiled SQL CASE expressions directly in in-memory SQLite against multi-row truth tables.
  const db = createSqliteTestDb();

  // 1. Carrier fallback compiled SQL expression.
  const carrierExprMatch = sql.match(
    /(COALESCE\(\s*dnb_bol\.carrier_name,[\s\S]*?END\s*\))\s+AS\s+logistics_carrier_name/
  );
  assert.ok(carrierExprMatch, "Expected logistics_carrier_name SQL expression");
  db.exec(`
    CREATE TABLE carrier_cases (
      id TEXT PRIMARY KEY,
      bol_nbr TEXT,
      bol_carrier TEXT,
      shipper_carrier TEXT,
      lane_carrier TEXT,
      mode_of_transport TEXT
    );
  `);
  const insertCarrier = db.prepare(
    "INSERT INTO carrier_cases VALUES (?, ?, ?, ?, ?, ?)"
  );
  insertCarrier.run("road_fallback", null, null, null, null, "Road");
  insertCarrier.run("rail_fallback", null, null, null, null, "Rail");
  insertCarrier.run("air_fallback", null, null, null, null, "Air");
  insertCarrier.run("ocean_fallback", null, null, null, null, "Ocean");
  insertCarrier.run("intermodal_fallback", null, null, null, null, "Ocean/Intermodal");
  insertCarrier.run("road_dnb_carrier", null, "Maersk", null, null, "Road");
  insertCarrier.run("bol_unmatched_ocean", "BOL-1", null, null, null, "Ocean");

  const carrierRows = db
    .prepare(
      `SELECT idi.id, (${carrierExprMatch[1]}) AS result
       FROM carrier_cases AS idi
       JOIN (SELECT id, bol_nbr AS bill_of_lading_nbr, bol_carrier AS carrier_name FROM carrier_cases) AS dnb_bol ON dnb_bol.id = idi.id
       JOIN (SELECT id, shipper_carrier AS carrier_name FROM carrier_cases) AS dnb_shipper ON dnb_shipper.id = idi.id
       JOIN (SELECT id, lane_carrier AS carrier_name FROM carrier_cases) AS dnb_lane ON dnb_lane.id = idi.id`
    )
    .all();
  assert.deepEqual(
    Object.fromEntries(carrierRows.map((r) => [r.id, r.result])),
    {
      road_fallback: "Standard Freight Carrier",
      rail_fallback: "Standard Freight Carrier",
      air_fallback: "Standard Freight Carrier",
      ocean_fallback: "Standard Ocean Carrier",
      intermodal_fallback: "Standard Ocean Carrier",
      road_dnb_carrier: "Maersk",
      bol_unmatched_ocean: "Standard Ocean Carrier",
    }
  );

  // 2. Milestone status compiled SQL expression.
  const milestoneExprMatch = sql.match(
    /\b(CASE\s+WHEN dnb_bol\.container_gated_out_time IS NOT NULL[\s\S]*?ELSE 'BOOKED_PRE_DEPARTURE'\s+END)\s+AS\s+dnb_observed_milestone_status/
  );
  assert.ok(milestoneExprMatch, "Expected dnb_observed_milestone_status SQL CASE expression");
  db.exec(`
    CREATE TABLE milestone_cases (
      id TEXT PRIMARY KEY,
      bol_nbr TEXT,
      vessel_departure_time TEXT,
      vessel_arrival_time TEXT,
      vessel_unload_time TEXT,
      container_gated_out_time TEXT,
      actual_goods_movement_date_wadat_ist TEXT,
      proof_of_delivery_date_podat TEXT,
      delivery_status TEXT,
      sap_execution_milestone_status TEXT
    );
  `);
  const insertMilestone = db.prepare(
    "INSERT INTO milestone_cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  );
  insertMilestone.run("road_dispatched", null, null, null, null, null, null, null, "DELAYED", "DISPATCHED_IN_TRANSIT");
  insertMilestone.run("road_pre_dispatch", null, null, null, null, null, null, null, "IN_TRANSIT", "SCHEDULED_PRE_DISPATCH");
  insertMilestone.run("bol_vessel_held", "BOL-HELD-001", null, null, null, null, null, null, "IN_TRANSIT", "DISPATCHED_IN_TRANSIT");
  insertMilestone.run("bol_at_sea", "BOL-SEA-001", "2026-11-05T10:00:00Z", null, null, null, null, null, "IN_TRANSIT", "SCHEDULED_PRE_DISPATCH");
  insertMilestone.run("delivered_gated", null, null, null, null, null, "2026-11-06", null, "DELIVERED", "GOODS_RECEIPT_POSTED");

  const milestoneRows = db
    .prepare(
      `SELECT idi.id, (${milestoneExprMatch[1]}) AS result
       FROM milestone_cases AS idi
       JOIN (
         SELECT id, bol_nbr AS bill_of_lading_nbr, vessel_departure_time, vessel_arrival_time, vessel_unload_time, container_gated_out_time
         FROM milestone_cases
       ) AS dnb_bol ON dnb_bol.id = idi.id`
    )
    .all();
  assert.deepEqual(
    Object.fromEntries(milestoneRows.map((r) => [r.id, r.result])),
    {
      road_dispatched: "IN_TRANSIT_AT_SEA",
      road_pre_dispatch: "BOOKED_PRE_DEPARTURE",
      bol_vessel_held: "BOOKED_PRE_DEPARTURE",
      bol_at_sea: "IN_TRANSIT_AT_SEA",
      delivered_gated: "CONTAINER_GATED_OUT",
    }
  );

  // 3. primary_weather_disruption_driver compiled SQL expression.
  const driverExprMatch = sql.match(
    /\b(CASE\s+WHEN COALESCE\(g\.delivery_status,\s*''\)\s*=\s*'DELIVERED'[\s\S]*?ELSE 'FAVORABLE_CALM_WEATHER_CONDITIONS'\s+END)\s+AS\s+primary_weather_disruption_driver/
  );
  assert.ok(driverExprMatch, "Expected primary_weather_disruption_driver SQL CASE expression");
  const driverSqliteExpr = adaptBigQueryExprToSqlite(driverExprMatch[1]);
  db.exec(`
    CREATE TABLE driver_g (
      id TEXT PRIMARY KEY,
      delivery_status TEXT,
      shipment_dispatch_base_date TEXT,
      actual_delivery_date TEXT,
      departure_port_latitude REAL,
      departure_port_swell_restriction INTEGER,
      departure_port_shelter_afforded TEXT,
      destination_port_swell_restriction INTEGER,
      destination_port_shelter_afforded TEXT
    );
    CREATE TABLE driver_wx (
      id TEXT,
      role TEXT,
      weather_forecast_init_time TEXT,
      max_forecast_wind_speed_mps REAL,
      p90_forecast_wind_speed_mps REAL,
      max_1hr_precipitation_mm REAL,
      max_1hr_p90_precipitation_mm REAL,
      total_forecast_precipitation_mm REAL,
      min_forecast_temperature_celsius REAL,
      p10_forecast_temperature_celsius REAL,
      PRIMARY KEY (id, role)
    );
  `);
  const insertDriverG = db.prepare(
    "INSERT INTO driver_g VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
  );
  const insertDriverWx = db.prepare(
    "INSERT INTO driver_wx VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  );
  const putWx = (id, role, overrides = {}) => {
    const w = {
      init: "2026-11-05T00:00:00Z",
      maxWind: 4.0,
      p90Wind: 5.0,
      max1hr: 0.0,
      p90Max1hr: 0.0,
      totalPrecip: 0.0,
      minTemp: 15.0,
      p10Temp: 14.0,
      ...overrides,
    };
    insertDriverWx.run(
      id,
      role,
      w.init,
      w.maxWind,
      w.p90Wind,
      w.max1hr,
      w.p90Max1hr,
      w.totalPrecip,
      w.minTemp,
      w.p10Temp
    );
  };

  // Terrestrial freezing supplier origin (Chicago freezing precip vs calm Savannah plant).
  insertDriverG.run("terrestrial_freezing", "DELAYED", "2026-10-28", null, null, null, null, null, null);
  putWx("terrestrial_freezing", "SUP", { minTemp: -3.0, p10Temp: -4.0, totalPrecip: 7.2 });
  putWx("terrestrial_freezing", "ORIG", { minTemp: -3.0, p10Temp: -4.0, totalPrecip: 7.2 });
  putWx("terrestrial_freezing", "PLANT");

  // Terrestrial route: wx_sup=15.5 m/s high wind, wx_plant=26.0 m/s gale -> FACILITY_GALE_OPERATIONS_SHUTDOWN.
  insertDriverG.run("terrestrial_plant_gale", "IN_TRANSIT", "2026-11-05", null, null, null, null, null, null);
  putWx("terrestrial_plant_gale", "SUP", { maxWind: 15.5, p90Wind: 16.0 });
  putWx("terrestrial_plant_gale", "ORIG", { maxWind: 15.5, p90Wind: 16.0 });
  putWx("terrestrial_plant_gale", "PLANT", { maxWind: 26.0, p90Wind: 27.0 });

  // Terrestrial route: wx_plant moderate wind 11.0 m/s -> MODERATE_FACILITY_WIND_ADVISORY.
  insertDriverG.run("terrestrial_plant_mod_wind", "IN_TRANSIT", "2026-11-05", null, null, null, null, null, null);
  putWx("terrestrial_plant_mod_wind", "SUP");
  putWx("terrestrial_plant_mod_wind", "ORIG");
  putWx("terrestrial_plant_mod_wind", "PLANT", { maxWind: 11.0, p90Wind: 11.5 });

  // Maritime route: departure_port_latitude non-NULL, calm ports, wx_plant=12.0 m/s -> stays MODERATE_BREEZE_WITHIN_OPERATING_LIMITS (not MODERATE_FACILITY_WIND_ADVISORY).
  insertDriverG.run("maritime_plant_mod_wind", "IN_TRANSIT", "2026-11-05", null, 53.54, 0, "Good", 0, "Good");
  putWx("maritime_plant_mod_wind", "DEP", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_plant_mod_wind", "ORIG", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_plant_mod_wind", "DEST", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_plant_mod_wind", "PLANT", { maxWind: 12.0, p90Wind: 12.5 });

  // Maritime route: departure_port_latitude non-NULL, calm ports, wx_plant gale 20.0 m/s -> PLANT_HIGH_SUSTAINED_WIND_RISK (not FACILITY_GALE_OPERATIONS_SHUTDOWN).
  insertDriverG.run("maritime_plant_gale", "IN_TRANSIT", "2026-11-05", null, 53.54, 0, "Good", 0, "Good");
  putWx("maritime_plant_gale", "DEP", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_plant_gale", "ORIG", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_plant_gale", "DEST", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_plant_gale", "PLANT", { maxWind: 20.0, p90Wind: 22.0 });

  // Maritime calm route: all nodes <= 4.5 m/s (< 5.5 moderateBreezeCutoff) -> FAVORABLE_CALM_WEATHER_CONDITIONS.
  insertDriverG.run("maritime_calm", "IN_TRANSIT", "2026-11-05", null, 53.54, 0, "Good", 0, "Good");
  putWx("maritime_calm", "DEP", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_calm", "ORIG", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_calm", "DEST", { maxWind: 4.5, p90Wind: 5.0 });
  putWx("maritime_calm", "PLANT", { maxWind: 4.5, p90Wind: 5.0 });

  // Active route with NULL init_time across all nodes -> NO_ACTIVE_FORECAST_COVERAGE.
  insertDriverG.run("no_forecast", "IN_TRANSIT", "2026-11-05", null, null, null, null, null, null);

  const driverRows = db
    .prepare(
      `SELECT g.id, (${driverSqliteExpr}) AS result
       FROM driver_g AS g
       LEFT JOIN driver_wx AS wx_dep ON wx_dep.id = g.id AND wx_dep.role = 'DEP'
       LEFT JOIN driver_wx AS wx_sup ON wx_sup.id = g.id AND wx_sup.role = 'SUP'
       LEFT JOIN driver_wx AS wx_orig ON wx_orig.id = g.id AND wx_orig.role = 'ORIG'
       LEFT JOIN driver_wx AS wx_dest ON wx_dest.id = g.id AND wx_dest.role = 'DEST'
       LEFT JOIN driver_wx AS wx_plant ON wx_plant.id = g.id AND wx_plant.role = 'PLANT'`
    )
    .all();
  assert.deepEqual(
    Object.fromEntries(driverRows.map((r) => [r.id, r.result])),
    {
      terrestrial_freezing: "FREEZING_PRECIPITATION_ICING_ADVISORY",
      terrestrial_plant_gale: "FACILITY_GALE_OPERATIONS_SHUTDOWN",
      terrestrial_plant_mod_wind: "MODERATE_FACILITY_WIND_ADVISORY",
      maritime_plant_mod_wind: "MODERATE_BREEZE_WITHIN_OPERATING_LIMITS",
      maritime_plant_gale: "PLANT_HIGH_SUSTAINED_WIND_RISK",
      maritime_calm: "FAVORABLE_CALM_WEATHER_CONDITIONS",
      no_forecast: "NO_ACTIVE_FORECAST_COVERAGE",
    }
  );

  // 4. suggested_review_action compiled SQL expression (inbound delivery view).
  const inboundActionExprMatch = outerSelect.match(
    /\b(CASE\s+WHEN COALESCE\(s\.is_po_completely_delivered,[\s\S]*?END)\s+AS\s+suggested_review_action/
  );
  assert.ok(inboundActionExprMatch, "Expected inbound suggested_review_action SQL CASE expression");
  db.exec(`
    CREATE TABLE inbound_action_cases (
      id TEXT PRIMARY KEY,
      is_po_completely_delivered INTEGER,
      delivery_status TEXT,
      dnb_observed_milestone_status TEXT,
      _is_within_forecast_horizon INTEGER,
      destination_port_weather_exposure_tier TEXT,
      departure_port_weather_exposure_tier TEXT,
      departure_port_latitude REAL,
      _supplier_weather_exposure_tier TEXT,
      sap_execution_milestone_status TEXT,
      dnb_port_dwell_time_days REAL,
      plant_weather_exposure_tier TEXT,
      material_type TEXT,
      route_delay_variance_days_p90 INTEGER
    );
  `);
  const insertInboundAction = db.prepare(
    "INSERT INTO inbound_action_cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  );
  insertInboundAction.run(
    "pre_dispatch_terrestrial_freeze",
    0,
    "IN_TRANSIT",
    "BOOKED_PRE_DEPARTURE",
    1,
    "NO_FORECAST_DATA",
    "NO_FORECAST_DATA",
    null,
    "FREEZING_SURFACE_ADVISORY",
    "SCHEDULED_PRE_DISPATCH",
    0.0,
    "NOMINAL",
    "ROH",
    0
  );
  insertInboundAction.run(
    "road_sto_delayed_roh",
    0,
    "DELAYED",
    "IN_TRANSIT_AT_SEA",
    1,
    "NO_FORECAST_DATA",
    "NO_FORECAST_DATA",
    null,
    "FREEZING_SURFACE_ADVISORY",
    "DISPATCHED_IN_TRANSIT",
    0.0,
    "NOMINAL",
    "ROH",
    11
  );
  const inboundActionRows = db
    .prepare(`SELECT s.id, (${inboundActionExprMatch[1]}) AS result FROM inbound_action_cases AS s`)
    .all();
  assert.deepEqual(
    Object.fromEntries(inboundActionRows.map((r) => [r.id, r.result])),
    {
      pre_dispatch_terrestrial_freeze: "MONITOR_SUPPLIER_DISPATCH_CONDITIONS",
      road_sto_delayed_roh: "REVIEW_CRITICAL_MATERIAL_SCHEDULE",
    }
  );
});

test("supplier_plant_weather_risk_insights.js prioritizes REVIEW_CRITICAL_MATERIAL_SCHEDULE before MONITOR_SUPPLIER_CORRIDOR_WEATHER", () => {
  const sql = compileWeatherRiskViewDefinition(
    "src/data_modules/cortex_samples/sap_bdc/products/supplier_plant_weather_risk_insights/definitions/supplier_plant_weather_risk_insights.js",
    "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights",
    "supplier_plant_weather_risk_insights"
  );

  const assessPlantIdx = sql.indexOf("THEN 'ASSESS_PLANT_RECEIVING_CONDITIONS'");
  const criticalMatIdx = sql.indexOf("THEN 'REVIEW_CRITICAL_MATERIAL_SCHEDULE'");
  const corridorIdx = sql.indexOf("THEN 'MONITOR_SUPPLIER_CORRIDOR_WEATHER'");

  assert.ok(assessPlantIdx > 0, "Expected ASSESS_PLANT_RECEIVING_CONDITIONS branch");
  assert.ok(criticalMatIdx > assessPlantIdx, "Expected REVIEW_CRITICAL_MATERIAL_SCHEDULE after ASSESS_PLANT_RECEIVING_CONDITIONS");
  assert.ok(corridorIdx > criticalMatIdx, "Expected MONITOR_SUPPLIER_CORRIDOR_WEATHER after REVIEW_CRITICAL_MATERIAL_SCHEDULE");

  // Execute the compiled suggested_review_action SQL CASE directly in in-memory SQLite.
  const { DatabaseSync } = require("node:sqlite");
  const plantOuter = sql.slice(sql.lastIndexOf("\nSELECT\n"));
  const plantActionExprMatch = plantOuter.match(
    /\b(CASE\s+WHEN COALESCE\(s\.is_po_completely_delivered,[\s\S]*?END)\s+AS\s+suggested_review_action/
  );
  assert.ok(plantActionExprMatch, "Expected supplier_plant suggested_review_action SQL CASE expression");

  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE plant_action_cases (
      id TEXT PRIMARY KEY,
      is_po_completely_delivered INTEGER,
      sap_execution_milestone_status TEXT,
      _is_within_forecast_horizon INTEGER,
      supplier_weather_exposure_tier TEXT,
      plant_weather_exposure_tier TEXT,
      material_type TEXT,
      route_delay_variance_days_p90 INTEGER
    );
  `);
  const insertPlantAction = db.prepare(
    "INSERT INTO plant_action_cases VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
  );
  insertPlantAction.run("roh_gale_delayed", 0, "DISPATCHED_IN_TRANSIT", 1, "FACILITY_GALE_SHUTDOWN_EXPOSURE", "NOMINAL", "ROH", 4);
  insertPlantAction.run("fert_gale_delayed", 0, "DISPATCHED_IN_TRANSIT", 1, "FACILITY_GALE_SHUTDOWN_EXPOSURE", "NOMINAL", "FERT", 4);
  insertPlantAction.run("pre_dispatch_gale", 0, "SCHEDULED_PRE_DISPATCH", 1, "FACILITY_GALE_SHUTDOWN_EXPOSURE", "NOMINAL", "ROH", 4);

  const plantActionRows = db
    .prepare(`SELECT s.id, (${plantActionExprMatch[1]}) AS result FROM plant_action_cases AS s`)
    .all();
  assert.deepEqual(
    Object.fromEntries(plantActionRows.map((r) => [r.id, r.result])),
    {
      roh_gale_delayed: "REVIEW_CRITICAL_MATERIAL_SCHEDULE",
      fert_gale_delayed: "MONITOR_SUPPLIER_CORRIDOR_WEATHER",
      pre_dispatch_gale: "MONITOR_SUPPLIER_DISPATCH_CONDITIONS",
    }
  );
});

test("supplier_inbound_delivery_weather_risk_insights.js plant_weather_exposure_tier evaluates all eight facility exposure tiers", () => {
  const sql = compileWeatherRiskViewDefinition(
    "src/data_modules/cortex_samples/sap_bdc/products/supplier_inbound_delivery_weather_risk_insights/definitions/supplier_inbound_delivery_weather_risk_insights.js",
    "cortex_samples_sap_bdc_products_supplier_inbound_delivery_weather_risk_insights",
    "supplier_inbound_delivery_weather_risk_insights"
  );

  const plantTierExprMatch = sql.match(
    /--\s*Plant Receiving Yard Weather Exposure[^\n]*\n\s*(CASE[\s\S]*?ELSE 'NOMINAL'\s+END)\s+AS\s+plant_weather_exposure_tier/
  );
  assert.ok(plantTierExprMatch, "Expected plant_weather_exposure_tier SQL CASE expression");
  const plantTierSqliteExpr = adaptBigQueryExprToSqlite(plantTierExprMatch[1]);

  const db = createSqliteTestDb();
  db.exec(`
    CREATE TABLE plant_tier_cases (
      id TEXT PRIMARY KEY,
      delivery_status TEXT,
      plant_max_wind_mps REAL,
      plant_p90_wind_mps REAL,
      plant_min_temp_c REAL,
      plant_p10_temp_c REAL,
      plant_total_precip_mm REAL,
      plant_max_1hr_precip_mm REAL,
      plant_p90_max_1hr_precip_mm REAL,
      weather_forecast_init_time TEXT,
      shipment_dispatch_base_date TEXT,
      actual_delivery_date TEXT
    );
  `);
  const insertCase = db.prepare(
    "INSERT INTO plant_tier_cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  );
  const putCase = (id, overrides = {}) => {
    const c = {
      status: "IN_TRANSIT",
      maxWind: 3.0,
      p90Wind: 4.0,
      minTemp: 15.0,
      p10Temp: 14.0,
      totalPrecip: 0.0,
      max1hr: 0.0,
      p90Max1hr: 0.0,
      init: "2026-11-05T00:00:00Z",
      dispatch: "2026-11-05",
      actual: null,
      ...overrides,
    };
    insertCase.run(
      id,
      c.status,
      c.maxWind,
      c.p90Wind,
      c.minTemp,
      c.p10Temp,
      c.totalPrecip,
      c.max1hr,
      c.p90Max1hr,
      c.init,
      c.dispatch,
      c.actual
    );
  };

  putCase("delivered_gale", { status: "DELIVERED", maxWind: 20.0, p90Wind: 22.0 });
  putCase("no_forecast_data", {
    maxWind: null,
    p90Wind: null,
    minTemp: null,
    p10Temp: null,
    totalPrecip: null,
    max1hr: null,
    p90Max1hr: null,
    init: null,
  });
  putCase("out_of_horizon_gale", { dispatch: "2026-11-20", maxWind: 20.0, p90Wind: 22.0 });
  putCase("facility_gale", { maxWind: 20.0, p90Wind: 22.0 });
  putCase("high_wind", { maxWind: 15.0, p90Wind: 15.5 });
  putCase("heavy_precip", { max1hr: 6.0, p90Max1hr: 6.5, totalPrecip: 20.0 });
  putCase("freezing_surface", { minTemp: -2.0, p10Temp: -3.5, totalPrecip: 3.0 });
  putCase("moderate_wind", { maxWind: 11.0, p90Wind: 11.5 });
  putCase("moderate_precip", { max1hr: 1.0, p90Max1hr: 1.2, totalPrecip: 30.0 });
  putCase("calm_nominal");

  const rows = db
    .prepare(`SELECT r.id, (${plantTierSqliteExpr}) AS result FROM plant_tier_cases AS r`)
    .all();
  assert.deepEqual(
    Object.fromEntries(rows.map((r) => [r.id, r.result])),
    {
      delivered_gale: "NOMINAL",
      no_forecast_data: "NO_FORECAST_DATA",
      out_of_horizon_gale: "NOMINAL",
      facility_gale: "FACILITY_GALE_SHUTDOWN_EXPOSURE",
      high_wind: "HIGH_SUSTAINED_WIND_ADVISORY",
      heavy_precip: "HEAVY_PRECIPITATION_ADVISORY",
      freezing_surface: "FREEZING_SURFACE_ADVISORY",
      moderate_wind: "MODERATE_WIND_ADVISORY",
      moderate_precip: "MODERATE_PRECIPITATION_ADVISORY",
      calm_nominal: "NOMINAL",
    }
  );
});

test("supplier_inbound_delivery_weather_risk_insights.js gates dnb_overall and shipper/lane joins by maritime scope and unifies transit waterfall", () => {
  const sql = compileWeatherRiskViewDefinition(
    "src/data_modules/cortex_samples/sap_bdc/products/supplier_inbound_delivery_weather_risk_insights/definitions/supplier_inbound_delivery_weather_risk_insights.js",
    "cortex_samples_sap_bdc_products_supplier_inbound_delivery_weather_risk_insights",
    "supplier_inbound_delivery_weather_risk_insights"
  );

  const carrierExprMatch = sql.match(
    /(COALESCE\(\s*dnb_bol\.carrier_name,[\s\S]*?END\s*\))\s+AS\s+logistics_carrier_name/
  );
  const transitExprMatch = sql.match(
    /(COALESCE\(\s*dnb_bol\.dnb_historical_transit_days,[\s\S]*?\))\s+AS\s+dnb_historical_transit_days/
  );
  const dispatchTransitExprMatch = sql.match(
    /DATE_SUB\(\s*COALESCE\(idi\.committed_schedule_line_date, idi\.planned_delivery_date\),\s*INTERVAL CAST\(ROUND\(\s*(COALESCE\(\s*COALESCE\(\s*dnb_bol\.dnb_historical_transit_days,[\s\S]*?idi\.sap_historical_lead_time_days\s*\),\s*0\.0\s*\))\s*\+/
  );
  const dwellExprMatch = sql.match(
    /(COALESCE\(\s*dnb_bol\.dnb_port_dwell_time_days,[\s\S]*?\))\s+AS\s+dnb_port_dwell_time_days/
  );
  const reliabilityExprMatch = sql.match(
    /(COALESCE\(\s*dnb_bol\.carrier_reliability_score,[\s\S]*?\))\s+AS\s+carrier_reliability_score/
  );
  const riskExprMatch = sql.match(
    /(COALESCE\(\s*dnb_bol\.trade_lane_risk_index,[\s\S]*?\))\s+AS\s+trade_lane_risk_index/
  );
  const joinMethodExprMatch = sql.match(
    /(CASE\s+WHEN dnb_bol\.bill_of_lading_nbr IS NOT NULL THEN 'BOL_DIRECT_MATCH'[\s\S]*?END)\s+AS\s+dnb_join_method/
  );
  const bolJoinMatch = sql.match(
    /LEFT JOIN\s+dnb_by_bol AS dnb_bol\s+ON\s+([\s\S]*?)\s+LEFT JOIN\s+dnb_by_shipper/
  );
  const shipperJoinMatch = sql.match(
    /LEFT JOIN\s+dnb_by_shipper AS dnb_shipper\s+ON\s+([\s\S]*?)\s+LEFT JOIN\s+dnb_by_dest_country/
  );
  const laneJoinMatch = sql.match(
    /LEFT JOIN\s+dnb_by_dest_country AS dnb_lane\s+ON\s+([\s\S]*?)\s*\),/
  );

  assert.ok(carrierExprMatch, "Expected logistics_carrier_name SQL expression");
  assert.ok(transitExprMatch, "Expected dnb_historical_transit_days SQL expression");
  assert.ok(dispatchTransitExprMatch, "Expected shipment_dispatch_base_date transit SQL expression");
  assert.ok(dwellExprMatch, "Expected dnb_port_dwell_time_days SQL expression");
  assert.ok(reliabilityExprMatch, "Expected carrier_reliability_score SQL expression");
  assert.ok(riskExprMatch, "Expected trade_lane_risk_index SQL expression");
  assert.ok(joinMethodExprMatch, "Expected dnb_join_method SQL expression");
  assert.ok(bolJoinMatch, "Expected dnb_by_bol LEFT JOIN predicate");
  assert.ok(shipperJoinMatch, "Expected dnb_by_shipper LEFT JOIN predicate");
  assert.ok(laneJoinMatch, "Expected dnb_by_dest_country LEFT JOIN predicate");

  const db = createSqliteTestDb();
  db.exec(`
    CREATE TABLE dnb_gating_idi (
      id TEXT PRIMARY KEY,
      bill_of_lading_bolnr TEXT,
      supplier_name TEXT,
      origin_country TEXT,
      target_location_country TEXT,
      mode_of_transport TEXT,
      incoterms_classification TEXT,
      vendor_average_lead_time_days REAL,
      sap_historical_lead_time_days REAL,
      sap_supplier_reliability_score REAL,
      sap_lead_time_volatility_index REAL
    );
    CREATE TABLE dnb_by_bol (
      bill_of_lading_nbr TEXT PRIMARY KEY,
      carrier_name TEXT,
      dnb_historical_transit_days REAL,
      dnb_port_dwell_time_days REAL,
      carrier_reliability_score REAL,
      trade_lane_risk_index REAL
    );
    CREATE TABLE dnb_by_shipper (
      shipper_name_key TEXT,
      dest_country_iso TEXT,
      carrier_name TEXT,
      dnb_historical_transit_days REAL,
      dnb_port_dwell_time_days REAL,
      carrier_reliability_score REAL,
      trade_lane_risk_index REAL
    );
    CREATE TABLE dnb_by_dest_country (
      dep_country_iso TEXT,
      dest_country_iso TEXT,
      carrier_name TEXT,
      dnb_historical_transit_days REAL,
      dnb_port_dwell_time_days REAL,
      carrier_reliability_score REAL,
      trade_lane_risk_index REAL
    );
    CREATE TABLE dnb_overall_benchmarks (
      overall_dnb_transit_days REAL,
      overall_dnb_port_dwell_days REAL,
      overall_dnb_reliability_score REAL,
      overall_dnb_risk_index REAL
    );
  `);

  db.prepare("INSERT INTO dnb_overall_benchmarks VALUES (?, ?, ?, ?)").run(15.0, 2.25, 50.0, 10.8);
  const insertBol = db.prepare("INSERT INTO dnb_by_bol VALUES (?, ?, ?, ?, ?, ?)");
  insertBol.run("BOL-NULL-TRANSIT", "Maersk", null, null, null, null);
  insertBol.run("BOL-HAM-SAV-001", "Hapag-Lloyd AG", 14.0, null, null, 15.0);

  db.prepare("INSERT INTO dnb_by_shipper VALUES (?, ?, ?, ?, ?, ?, ?)").run(
    "shanghai precision components co",
    "US",
    "COSCO Shipping Lines",
    15.5,
    2.25,
    50.0,
    8.5
  );
  db.prepare("INSERT INTO dnb_by_dest_country VALUES (?, ?, ?, ?, ?, ?, ?)").run(
    "DE",
    "US",
    "Hapag-Lloyd AG",
    14.0,
    2.0,
    75.0,
    12.0
  );

  const insertIdi = db.prepare(
    "INSERT INTO dnb_gating_idi VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  );
  insertIdi.run("domestic_road_sto", null, "Chicago Hub", "US", "US", "Road", "EXW", null, 3.0, 100.0, 5.0);
  insertIdi.run("cross_border_road_fob", null, "Shanghai Precision Components Co", "DE", "US", "Road", "FOB", null, 4.0, 92.0, 6.5);
  insertIdi.run("cross_border_rail_cif", null, "Bavaria Sensorik AG", "DE", "US", "Rail", "CIF", null, 6.0, 95.0, 7.0);
  insertIdi.run("cross_border_air_cif", null, "Shanghai Precision Components Co", "CN", "US", "Air", "CIF", null, 2.0, 98.0, 5.5);
  insertIdi.run("cross_border_ocean_unmatched", null, "Unmatched Ocean Co", "FR", "US", "Ocean", "CIF", null, 12.0, 90.0, 8.0);
  insertIdi.run("cross_border_ocean_vendor_lead_time", null, "Unmatched Ocean Co", "FR", "US", "Ocean", "CIF", 7.0, 7.0, 90.0, 8.0);
  insertIdi.run("direct_bol_on_road_mode", "BOL-NULL-TRANSIT", "Hanseatic", "DE", "US", "Road", "FOB", null, 5.0, 90.0, 8.0);
  insertIdi.run("domestic_vendor_direct_bol", "BOL-NULL-TRANSIT", "Chicago Hub", "US", "US", "Ocean", "FOB", null, 3.0, 100.0, 5.0);
  insertIdi.run("cross_border_intermodal_dap_lane", null, "Unmatched Intermodal Co", "DE", "US", "Intermodal", "DAP", null, 9.0, 88.0, 9.0);
  insertIdi.run("cross_border_intermodal_dap_unmatched", null, "Unmatched Intermodal Co", "FR", "US", "Intermodal", "DAP", null, 11.0, 88.0, 9.0);

  const querySql = `
    SELECT
      idi.id,
      (${adaptBigQueryExprToSqlite(joinMethodExprMatch[1])}) AS join_method,
      (${adaptBigQueryExprToSqlite(carrierExprMatch[1])}) AS carrier,
      (${adaptBigQueryExprToSqlite(transitExprMatch[1])}) AS transit_days,
      (${adaptBigQueryExprToSqlite(dispatchTransitExprMatch[1])}) AS dispatch_transit_days,
      (${adaptBigQueryExprToSqlite(dwellExprMatch[1])}) AS port_dwell_days,
      (${adaptBigQueryExprToSqlite(reliabilityExprMatch[1])}) AS reliability_score,
      (${adaptBigQueryExprToSqlite(riskExprMatch[1])}) AS risk_index
    FROM dnb_gating_idi AS idi
    CROSS JOIN dnb_overall_benchmarks AS dnb_overall
    LEFT JOIN dnb_by_bol AS dnb_bol
      ON ${adaptBigQueryExprToSqlite(bolJoinMatch[1])}
    LEFT JOIN dnb_by_shipper AS dnb_shipper
      ON ${adaptBigQueryExprToSqlite(shipperJoinMatch[1])}
    LEFT JOIN dnb_by_dest_country AS dnb_lane
      ON ${adaptBigQueryExprToSqlite(laneJoinMatch[1])}
  `;
  const rows = db.prepare(querySql).all();
  for (const row of rows) {
    assert.equal(
      row.dispatch_transit_days,
      row.transit_days,
      `Expected shipment_dispatch_base_date transit waterfall to match dnb_historical_transit_days for ${row.id}`
    );
  }
  assert.deepEqual(
    Object.fromEntries(
      rows.map(({ id, ...rest }) => [id, rest])
    ),
    {
      domestic_road_sto: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Freight Carrier",
        transit_days: 3.0,
        dispatch_transit_days: 3.0,
        port_dwell_days: 0.0,
        reliability_score: 100.0,
        risk_index: 5.0,
      },
      cross_border_road_fob: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Freight Carrier",
        transit_days: 4.0,
        dispatch_transit_days: 4.0,
        port_dwell_days: 0.0,
        reliability_score: 92.0,
        risk_index: 6.5,
      },
      cross_border_rail_cif: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Freight Carrier",
        transit_days: 6.0,
        dispatch_transit_days: 6.0,
        port_dwell_days: 0.0,
        reliability_score: 95.0,
        risk_index: 7.0,
      },
      cross_border_air_cif: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Freight Carrier",
        transit_days: 2.0,
        dispatch_transit_days: 2.0,
        port_dwell_days: 0.0,
        reliability_score: 98.0,
        risk_index: 5.5,
      },
      cross_border_ocean_unmatched: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Ocean Carrier",
        transit_days: 15.0,
        dispatch_transit_days: 15.0,
        port_dwell_days: 2.25,
        reliability_score: 50.0,
        risk_index: 10.8,
      },
      cross_border_ocean_vendor_lead_time: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Ocean Carrier",
        transit_days: 7.0,
        dispatch_transit_days: 7.0,
        port_dwell_days: 2.25,
        reliability_score: 90.0,
        risk_index: 8.0,
      },
      direct_bol_on_road_mode: {
        join_method: "BOL_DIRECT_MATCH",
        carrier: "Maersk",
        transit_days: 15.0,
        dispatch_transit_days: 15.0,
        port_dwell_days: 2.25,
        reliability_score: 50.0,
        risk_index: 10.8,
      },
      domestic_vendor_direct_bol: {
        join_method: "BOL_DIRECT_MATCH",
        carrier: "Maersk",
        transit_days: 15.0,
        dispatch_transit_days: 15.0,
        port_dwell_days: 2.25,
        reliability_score: 50.0,
        risk_index: 10.8,
      },
      cross_border_intermodal_dap_lane: {
        join_method: "TRADE_LANE_CORRIDOR_BENCHMARK",
        carrier: "Hapag-Lloyd AG",
        transit_days: 14.0,
        dispatch_transit_days: 14.0,
        port_dwell_days: 2.0,
        reliability_score: 75.0,
        risk_index: 12.0,
      },
      cross_border_intermodal_dap_unmatched: {
        join_method: "SAP_HISTORICAL_FALLBACK",
        carrier: "Standard Ocean Carrier",
        transit_days: 15.0,
        dispatch_transit_days: 15.0,
        port_dwell_days: 2.25,
        reliability_score: 50.0,
        risk_index: 10.8,
      },
    }
  );
});

test("inbound_delivery_insights.js sap_execution_milestone_status classifies future loading_date_lddat as SCHEDULED_PRE_DISPATCH", () => {
  const sql = compileInboundDeliveryInsights(null);
  const milestoneExprMatch = sql.match(
    /(CASE\s+WHEN ed\.actual_goods_movement_date_wadat_ist IS NOT NULL[\s\S]*?END)\s+AS\s+sap_execution_milestone_status/
  );
  assert.ok(milestoneExprMatch, "Expected sap_execution_milestone_status SQL CASE expression");
  const milestoneSqliteExpr = adaptBigQueryExprToSqlite(milestoneExprMatch[1], "2026-11-17");

  const db = createSqliteTestDb();
  db.exec(`
    CREATE TABLE sap_milestone_cases (
      id TEXT PRIMARY KEY,
      loading_date_lddat TEXT,
      planned_goods_movement_date_wadat TEXT,
      actual_goods_movement_date_wadat_ist TEXT,
      proof_of_delivery_date_podat TEXT
    );
  `);
  const insertCase = db.prepare("INSERT INTO sap_milestone_cases VALUES (?, ?, ?, ?, ?)");
  insertCase.run("future_lddat_future_wadat", "2026-11-22", "2026-11-24", null, null);
  insertCase.run("future_lddat_null_wadat", "2026-11-22", null, null, null);
  insertCase.run("past_lddat_future_wadat", "2026-11-12", "2026-11-20", null, null);
  insertCase.run("today_lddat_future_wadat", "2026-11-17", "2026-11-20", null, null);
  insertCase.run("null_lddat_past_wadat", null, "2026-11-07", null, null);
  insertCase.run("goods_receipt_posted", "2026-11-01", "2026-11-01", "2026-11-10", null);
  insertCase.run("pod_posted_future_lddat", "2026-11-22", "2026-11-24", null, "2026-11-16");

  const rows = db
    .prepare(`SELECT ed.id, (${milestoneSqliteExpr}) AS result FROM sap_milestone_cases AS ed`)
    .all();
  assert.deepEqual(
    Object.fromEntries(rows.map((r) => [r.id, r.result])),
    {
      future_lddat_future_wadat: "SCHEDULED_PRE_DISPATCH",
      future_lddat_null_wadat: "SCHEDULED_PRE_DISPATCH",
      past_lddat_future_wadat: "DISPATCHED_IN_TRANSIT",
      today_lddat_future_wadat: "DISPATCHED_IN_TRANSIT",
      null_lddat_past_wadat: "DISPATCHED_IN_TRANSIT",
      goods_receipt_posted: "GOODS_RECEIPT_POSTED",
      pod_posted_future_lddat: "GOODS_RECEIPT_POSTED",
    }
  );
});
