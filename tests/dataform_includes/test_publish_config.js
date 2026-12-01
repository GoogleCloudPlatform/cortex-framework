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

const test = require("node:test");
const assert = require("node:assert/strict");

require("./include_test_resolver.js");
const label_helper = require("../../src/dataform_includes/label_helper.js");
const publish_config = require("../../src/dataform_includes/publish_config.js");
const sap_cdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");

const MODULE_CONFIG = {
  targetProjectId: "example-proj",
  targetDatasetId: "test_dataset",
};

test("clamps >63-char values with SHA-256 suffix and gives top-level labels precedence without mutating tableConfig", () => {
  const fqnSupplier = "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights";
  const fqnInbound =
    "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights";
  const expectedSupplier = label_helper.sanitizeLabelValue(fqnSupplier);
  const expectedInbound = label_helper.sanitizeLabelValue(fqnInbound);

  const tableConfig = {
    tableName: "supplier_plant_weather_risk",
    labels: {
      namespaced_module_type: fqnSupplier,
      shared_key: "from_top_level",
    },
    bigquery: {
      partitionBy: "DATE(created_date)",
      labels: {
        custom_fqn: fqnInbound,
        shared_key: "from_bigquery_override",
      },
    },
  };
  const snapshotBefore = JSON.stringify(tableConfig);

  const out = publish_config.getPublishConfig("incremental", tableConfig, MODULE_CONFIG, ["id"]);

  assert.equal(JSON.stringify(tableConfig), snapshotBefore);
  assert.equal(out.labels.namespaced_module_type, expectedSupplier);
  assert.equal(out.labels.namespaced_module_type.length, 63);
  assert.equal(out.bigquery.labels.namespaced_module_type, expectedSupplier);
  assert.equal(out.bigquery.labels.custom_fqn, expectedInbound);
  assert.equal(out.bigquery.labels.custom_fqn.length, 63);
  assert.equal(out.bigquery.labels.shared_key, "from_top_level");
  assert.deepEqual(out.labels, out.bigquery.labels);
  assert.equal(out.bigquery.partitionBy, "DATE(created_date)");
});

test("clamps bigquery.labels even when top-level tableConfig.labels is omitted", () => {
  const fqnSupplier = "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights";
  const expectedSupplier = label_helper.sanitizeLabelValue(fqnSupplier);
  const tableConfig = {
    tableName: "risk_view",
    bigquery: {
      clusterBy: ["plant"],
      labels: {
        namespaced_module_type: fqnSupplier,
        env: "Prod.EU",
      },
    },
  };

  const outTable = publish_config.getPublishConfig("table", tableConfig, MODULE_CONFIG);
  assert.equal("labels" in outTable, false);
  assert.deepEqual(outTable.bigquery, {
    clusterBy: ["plant"],
    labels: {
      namespaced_module_type: expectedSupplier,
      env: "prod_eu",
    },
  });

  const outView = publish_config.getPublishConfig("view", tableConfig, MODULE_CONFIG);
  assert.deepEqual(outView.bigquery, {
    labels: {
      namespaced_module_type: expectedSupplier,
      env: "prod_eu",
    },
  });
});

test("omits labels and bigquery.labels when labels are empty or contain only null/undefined", () => {
  const tableConfig = {
    tableName: "empty_labels_view",
    labels: {
      skipped_null: null,
      skipped_undef: undefined,
    },
    bigquery: {
      labels: {},
    },
  };

  const outView = publish_config.getPublishConfig("view", tableConfig, MODULE_CONFIG);
  assert.equal("labels" in outView, false);
  assert.equal("bigquery" in outView, false);

  const outTable = publish_config.getPublishConfig("table", tableConfig, MODULE_CONFIG);
  assert.equal("labels" in outTable, false);
  assert.equal("bigquery" in outTable, false);
});

test("partitions tables and incrementals by the expression for partitionDetails", () => {
  const range = { rangeStart: 1990, rangeEnd: 2100, rangeInterval: 1 };
  const expressions = [
    [{ column: "c", partitionType: "time", dataType: "DATE" }, "`c`"],
    [{ column: "c", partitionType: "time", dataType: "DATE", timeGrain: "MONTH" }, "DATE_TRUNC(`c`, MONTH)"],
    [{ column: "c", partitionType: "time", dataType: "TIMESTAMP" }, "DATE(`c`)"],
    [{ column: "c", partitionType: "time", dataType: "TIMESTAMP", timeGrain: "HOUR" }, "TIMESTAMP_TRUNC(`c`, HOUR)"],
    [{ column: "c", partitionType: "DATE" }, "`c`"],
    [{ column: "c", partitionType: "DATE", timeGrain: "day" }, "`c`"],
    [{ column: "c", partitionType: "DATE", timeGrain: "MONTH" }, "DATE_TRUNC(`c`, MONTH)"],
    [{ column: "c", partitionType: "TIMESTAMP" }, "DATE(`c`)"],
    [{ column: "c", partitionType: "TIMESTAMP", timeGrain: "DAY" }, "DATE(`c`)"],
    [{ column: "c", partitionType: "TIMESTAMP", timeGrain: "hour" }, "TIMESTAMP_TRUNC(`c`, HOUR)"],
    [{ column: "c", partitionType: "DATETIME" }, "DATE(`c`)"],
    [{ column: "c", partitionType: "DATETIME", timeGrain: "MONTH" }, "TIMESTAMP_TRUNC(`c`, MONTH)"],
    [
      { column: "c", partitionType: "integer", ...range },
      "RANGE_BUCKET(CAST(`c` AS INT64), GENERATE_ARRAY(1990, 2100, 1))",
    ],
  ];

  for (const [partitionDetails, expected] of expressions) {
    for (const materializationType of ["table", "incremental"]) {
      const out = publish_config.getPublishConfig(
        materializationType,
        { tableName: "t", partitionDetails },
        MODULE_CONFIG,
        materializationType === "incremental" ? ["id"] : []
      );
      assert.deepEqual(
        out.bigquery,
        { partitionBy: expected },
        `${materializationType} ${JSON.stringify(partitionDetails)}`
      );
    }
  }
});

test("does not partition a view", () => {
  const partitionDetails = { column: "c", partitionType: "DATE", timeGrain: "MONTH" };

  const out = publish_config.getPublishConfig("view", { tableName: "v", partitionDetails }, MODULE_CONFIG);
  assert.equal("bigquery" in out, false);

  const outWithLabels = publish_config.getPublishConfig(
    "view",
    { tableName: "v", partitionDetails, bigquery: { clusterBy: ["c"], labels: { env: "prod" } } },
    MODULE_CONFIG
  );
  assert.deepEqual(outWithLabels.bigquery, { labels: { env: "prod" } });

  // No expression is rendered for a view, so details the helper rejects do not throw.
  const unrenderable = { column: "c", partitionType: "time", dataType: "DATE", timeGrain: "WEEK" };
  const outUnrenderable = publish_config.getPublishConfig(
    "view",
    { tableName: "v", partitionDetails: unrenderable },
    MODULE_CONFIG
  );
  assert.equal("bigquery" in outUnrenderable, false);
  assert.throws(() =>
    publish_config.getPublishConfig("table", { tableName: "t", partitionDetails: unrenderable }, MODULE_CONFIG)
  );
});

test("without partitionDetails adds no partitionBy and passes a raw bigquery.partitionBy through", () => {
  for (const materializationType of ["table", "incremental"]) {
    const out = publish_config.getPublishConfig(
      materializationType,
      { tableName: "t" },
      MODULE_CONFIG,
      materializationType === "incremental" ? ["id"] : []
    );
    assert.equal("bigquery" in out, false);

    const outRaw = publish_config.getPublishConfig(
      materializationType,
      { tableName: "t", bigquery: { partitionBy: "DATE(created_at)" } },
      MODULE_CONFIG,
      materializationType === "incremental" ? ["id"] : []
    );
    assert.deepEqual(outRaw.bigquery, { partitionBy: "DATE(created_at)" });
  }
});

test("partitionDetails overrides a raw bigquery.partitionBy without mutating tableConfig", () => {
  const tableConfig = {
    tableName: "t",
    partitionDetails: { column: "created_date", partitionType: "DATE", timeGrain: "MONTH" },
    bigquery: { partitionBy: "DATE(created_at)" },
  };
  const snapshotBefore = JSON.stringify(tableConfig);

  for (const materializationType of ["table", "incremental"]) {
    const out = publish_config.getPublishConfig(
      materializationType,
      tableConfig,
      MODULE_CONFIG,
      materializationType === "incremental" ? ["id"] : []
    );
    assert.deepEqual(out.bigquery, { partitionBy: "DATE_TRUNC(`created_date`, MONTH)" });
  }
  assert.equal(JSON.stringify(tableConfig), snapshotBefore);
});

test("keeps clusterBy, other bigquery options and labels next to partitionBy", () => {
  const tableConfig = {
    tableName: "t",
    partitionDetails: { column: "created_at", partitionType: "TIMESTAMP" },
    labels: { env: "prod" },
    bigquery: {
      clusterBy: ["contact_id", "country"],
      requirePartitionFilter: true,
      partitionExpirationDays: 90,
      labels: { team: "crm" },
    },
  };

  for (const materializationType of ["table", "incremental"]) {
    const out = publish_config.getPublishConfig(
      materializationType,
      tableConfig,
      MODULE_CONFIG,
      materializationType === "incremental" ? ["id"] : []
    );
    assert.deepEqual(out.labels, { team: "crm", env: "prod" });
    assert.deepEqual(out.bigquery, {
      clusterBy: ["contact_id", "country"],
      requirePartitionFilter: true,
      partitionExpirationDays: 90,
      labels: { team: "crm", env: "prod" },
      partitionBy: "DATE(`created_at`)",
    });
  }
});

test("sap_cdc.generateIncrementalMergeScript sanitizes labels and escapes backslashes at runtime", () => {
  const fqnSupplier = "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights";
  const expectedSupplier = label_helper.sanitizeLabelValue(fqnSupplier);
  const sql = sap_cdc.generateIncrementalMergeScript(
    {},
    {
      target_ref: "`proj.ds.mara`",
      source_ref: "`proj.raw.mara`",
      keys: ["mandt", "matnr"],
      columns: ["mandt", "matnr"],
      is_cdc: false,
      table_description: 'Path C:\\SAP\\ and """quotes"""',
      labels: {
        namespaced_module_type: fqnSupplier,
        env: "Prod.EU/2026",
      },
    }
  );

  assert.ok(
    sql.includes(
      `ALTER TABLE \`proj.ds.mara\` SET OPTIONS (labels=[("""namespaced_module_type""", """${expectedSupplier}"""), ("""env""", """prod_eu_2026""")]);`
    )
  );
  assert.ok(sql.includes('description="""Path C:\\\\SAP\\\\ and \\"\\"\\"quotes\\"\\"\\""""'));
});

test("publish_config.getPublishConfig merges columnTags and clearedColumnTags on materialized tables and skips views", () => {
  const tagUri = "projects/p/locations/us/taxonomies/1/policyTags/2";
  const tableConfig = {
    tableName: "sales_orders",
    description: "Sales Orders",
    columns: {
      MANDT: "Client",
      SMTP_ADDR: "Email address",
      NETWR: "Net value",
    },
    security: {
      columnTags: {
        SMTP_ADDR: tagUri,
      },
      clearedColumnTags: ["NETWR"],
      rowAccessPolicies: [
        {
          name: "emea_filter",
          grantees: ["group:emea@example.com"],
          filterPredicate: "vkorg = '1000'",
        },
      ],
    },
  };

  const outTable = publish_config.getPublishConfig("table", tableConfig, MODULE_CONFIG);
  assert.deepEqual(outTable.columns, {
    MANDT: "Client",
    SMTP_ADDR: {
      description: "Email address",
      bigqueryPolicyTags: [tagUri],
    },
    NETWR: {
      description: "Net value",
      bigqueryPolicyTags: [],
    },
  });
  assert.deepEqual(outTable.security, tableConfig.security);

  const outView = publish_config.getPublishConfig("view", tableConfig, MODULE_CONFIG);
  assert.deepEqual(outView.columns, {
    MANDT: "Client",
    SMTP_ADDR: "Email address",
    NETWR: "Net value",
  });
  assert.equal("security" in outView, false);
});

test("publish_config.getPublishConfig fails closed when incremental has missing or empty uniqueKeys", () => {
  assert.throws(
    () => publish_config.getPublishConfig("incremental", { tableName: "my_tbl" }, MODULE_CONFIG),
    (err) => err instanceof Error && err.message.includes("my_tbl") && err.message.includes("uniqueKeys")
  );
  assert.throws(
    () => publish_config.getPublishConfig("incremental", {}, MODULE_CONFIG, []),
    (err) =>
      err instanceof Error && err.message.includes("<unknown>") && err.message.includes("uniqueKeys")
  );

  for (const badKeys of [[], null, undefined, "id", [""], ["  "], ["id", ""]]) {
    assert.throws(
      () =>
        publish_config.getPublishConfig(
          "incremental",
          { tableName: "sales_document_flow" },
          MODULE_CONFIG,
          badKeys
        ),
      (err) =>
        err instanceof Error &&
        err.message.includes("sales_document_flow") &&
        err.message.includes("uniqueKeys"),
      `expected throw for uniqueKeys=${JSON.stringify(badKeys)}`
    );
  }

  for (const materializationType of ["table", "view"]) {
    const outOmitted = publish_config.getPublishConfig(
      materializationType,
      { tableName: "non_inc_tbl" },
      MODULE_CONFIG
    );
    const outEmpty = publish_config.getPublishConfig(
      materializationType,
      { tableName: "non_inc_tbl" },
      MODULE_CONFIG,
      []
    );
    assert.equal(outOmitted.type, materializationType);
    assert.equal("uniqueKey" in outOmitted, false);
    assert.equal(outEmpty.type, materializationType);
    assert.equal("uniqueKey" in outEmpty, false);
  }

  const outInc = publish_config.getPublishConfig(
    "incremental",
    { tableName: "valid_inc_tbl" },
    MODULE_CONFIG,
    ["id"]
  );
  assert.equal(outInc.type, "incremental");
  assert.equal(outInc.onSchemaChange, "EXTEND");
  assert.deepEqual(outInc.uniqueKey, ["id"]);
});
