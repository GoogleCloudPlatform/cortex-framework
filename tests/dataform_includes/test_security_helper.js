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
const security_helper = require("../../src/dataform_includes/security_helper.js");
const sap_cdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");

const TAG_EMAIL = "projects/p/locations/us/taxonomies/1/policyTags/email";
const TAG_REVENUE = "projects/p/locations/us/taxonomies/1/policyTags/revenue";

test("applyColumnPolicyTags merges columnTags, clearedColumnTags, and coarse enabled:false", () => {
  const baseCols = {
    MANDT: "Client",
    SMTP_ADDR: "Email address",
    NETWR: { description: "Net value", bigqueryPolicyTags: ["old_tag"] },
  };

  const tagged = security_helper.applyColumnPolicyTags(baseCols, {
    columnTags: { SMTP_ADDR: TAG_EMAIL, UNLISTED_COL: TAG_REVENUE },
    clearedColumnTags: ["NETWR"],
  });

  assert.deepEqual(tagged, {
    MANDT: "Client",
    SMTP_ADDR: { description: "Email address", bigqueryPolicyTags: [TAG_EMAIL] },
    NETWR: { description: "Net value", bigqueryPolicyTags: [] },
    UNLISTED_COL: { description: "", bigqueryPolicyTags: [TAG_REVENUE] },
  });

  const optedOut = security_helper.applyColumnPolicyTags(baseCols, {
    enabled: false,
    clearedColumnTags: ["UNDESCRIBED_COL"],
  });
  assert.deepEqual(optedOut, {
    MANDT: { description: "Client", bigqueryPolicyTags: [] },
    SMTP_ADDR: { description: "Email address", bigqueryPolicyTags: [] },
    NETWR: { description: "Net value", bigqueryPolicyTags: [] },
    UNDESCRIBED_COL: { description: "", bigqueryPolicyTags: [] },
  });
});

test("buildRowAccessPolicyDdl escapes grantees, resolves ${ref(...)}, and rejects unsafe policy names", () => {
  const ctx = {
    ref: (...args) => `\`${args.join(".")}\``,
  };
  const ddl = security_helper.buildRowAccessPolicyDdl(
    "`proj.ds.sales_orders`",
    {
      name: "emea_sales_policy",
      grantees: ["user:o'hara@example.com", "group:emea@example.com"],
      filterPredicate:
        '(mandt = \'100\') AND (vkorg IN (SELECT vkorg FROM ${ref("sec_proj", "ent_ds", "user_orgs")}))',
    },
    ctx
  );

  assert.equal(
    ddl,
    "CREATE OR REPLACE ROW ACCESS POLICY `emea_sales_policy` ON `proj.ds.sales_orders` " +
      "GRANT TO ('user:o\\'hara@example.com', 'group:emea@example.com') " +
      "FILTER USING ((mandt = '100') AND (vkorg IN (SELECT vkorg FROM `sec_proj.ent_ds.user_orgs`)));"
  );

  assert.throws(
    () =>
      security_helper.buildRowAccessPolicyDdl("`proj.ds.t`", {
        name: "bad-name; DROP TABLE",
        grantees: ["group:a@example.com"],
        filterPredicate: "TRUE",
      }),
    /Invalid BigQuery policy name/
  );
});

test("buildSecurityPostOpsStatements orders active policies before drops and handles last-policy teardown", () => {
  const stmtsWithActive = security_helper.buildSecurityPostOpsStatements(
    "`proj.ds.vbak`",
    {
      rowAccessPolicies: [
        {
          name: "active_pol",
          grantees: ["group:sales@example.com"],
          filterPredicate: "vkorg = '1000'",
        },
      ],
      droppedRowAccessPolicies: ["stale_pol"],
      clearedColumnTags: ["NETWR"],
    },
    ["MANDT", "VKORG", "NETWR"]
  );

  assert.equal(stmtsWithActive.length, 2);
  assert.ok(stmtsWithActive[0].startsWith("CREATE OR REPLACE ROW ACCESS POLICY `active_pol`"));
  assert.ok(stmtsWithActive[1].includes("DROP ROW ACCESS POLICY IF EXISTS `stale_pol`"));
  assert.ok(stmtsWithActive[1].includes("DROP ALL ROW ACCESS POLICIES ON `proj.ds.vbak`;"));
  assert.equal(
    stmtsWithActive.some(s => s.includes("policy_tags")),
    false,
    "Column policy tags must never be emitted via invalid SQL SET OPTIONS"
  );

  // When activePolicies is empty and droppedRowAccessPolicies is non-empty, emit DROP ALL directly
  // so cortex_pipeline_sa_bypass is never dropped individually while a subset policy remains active
  const stmtsAllDropped = security_helper.buildSecurityPostOpsStatements(
    "`proj.ds.vbak`",
    {
      droppedRowAccessPolicies: ["last_user_pol"],
    },
    ["MANDT"]
  );
  assert.equal(stmtsAllDropped.length, 1);
  assert.ok(stmtsAllDropped[0].includes("DROP ALL ROW ACCESS POLICIES ON `proj.ds.vbak`;"));
  assert.equal(stmtsAllDropped[0].includes("cortex_pipeline_sa_bypass"), false);

  // Coarse table-level opt-out (enabled: false) drops all RLS policies without emitting invalid policy_tags DDL
  const stmtsTableOptOut = security_helper.buildSecurityPostOpsStatements(
    "`proj.ds.vbak`",
    { enabled: false, clearedColumnTags: ["CUSTOM_COL"] },
    ["MANDT", "SMTP_ADDR"]
  );
  assert.equal(stmtsTableOptOut.length, 1);
  assert.ok(stmtsTableOptOut[0].includes("DROP ALL ROW ACCESS POLICIES ON `proj.ds.vbak`;"));
  assert.equal(stmtsTableOptOut[0].includes("policy_tags"), false);
});

test("sap_cdc.generateIncrementalMergeScript enforces zero-fail-open RLS before metadata ALTER TABLE", () => {
  const ctx = {
    ref: (...args) => `\`${args.join(".")}\``,
  };

  // 1. Non-CDC (is_cdc: false) with active RLS uses transactional DELETE + INSERT and applies RLS BEFORE ALTER TABLE metadata
  const nonCdcRlsSql = sap_cdc.generateIncrementalMergeScript(ctx, {
    target_ref: "`proj.cdc.t001w`",
    source_ref: "`proj.raw.t001w`",
    keys: ["mandt", "werks"],
    columns: ["mandt", "werks", "name1"],
    is_cdc: false,
    column_descriptions: {
      mandt: "Client",
      name1: "Plant Name",
    },
    security: {
      columnTags: { name1: TAG_EMAIL },
      clearedColumnTags: ["werks"],
      rowAccessPolicies: [
        {
          name: "plant_filter",
          grantees: ["group:plant@example.com"],
          filterPredicate: "mandt = '100'",
        },
      ],
    },
  });

  assert.ok(nonCdcRlsSql.includes("BEGIN TRANSACTION;\n  DELETE FROM `proj.cdc.t001w` WHERE TRUE;"));
  assert.equal(nonCdcRlsSql.includes("policy_tags"), false);
  const nonCdcPolicyIdx = nonCdcRlsSql.indexOf(
    "CREATE OR REPLACE ROW ACCESS POLICY `plant_filter` ON `proj.cdc.t001w`"
  );
  const nonCdcAlterIdx = nonCdcRlsSql.indexOf(
    'ALTER COLUMN `name1` SET OPTIONS (description="""Plant Name""")'
  );
  assert.ok(nonCdcPolicyIdx > 0);
  assert.ok(nonCdcAlterIdx > nonCdcPolicyIdx, "RLS DDL must run BEFORE non-security ALTER TABLE");

  // 2. CDC (is_cdc: true) emits RLS DDL immediately after END; and before ALTER TABLE metadata
  const cdcSecuritySql = sap_cdc.generateIncrementalMergeScript(ctx, {
    target_ref: "`proj.cdc.vbak`",
    source_ref: "`proj.raw.vbak`",
    keys: ["mandt", "vbeln"],
    columns: ["mandt", "vbeln", "smtp_addr", "netwr"],
    is_cdc: true,
    column_descriptions: {
      smtp_addr: "Buyer Email",
    },
    security: {
      columnTags: { smtp_addr: TAG_EMAIL },
      clearedColumnTags: ["netwr"],
      rowAccessPolicies: [
        {
          name: "vbak_rls",
          grantees: ["group:sales@example.com"],
          filterPredicate: 'mandt IN (SELECT mandt FROM ${ref("proj", "sec", "orgs")})',
        },
      ],
      droppedRowAccessPolicies: ["deprecated_rls"],
    },
  });

  assert.equal(cdcSecuritySql.includes("policy_tags"), false);
  const mergeIdx = cdcSecuritySql.indexOf("MERGE `proj.cdc.vbak` T");
  const day2CreatePolicyIdx = cdcSecuritySql.indexOf(
    "CREATE OR REPLACE ROW ACCESS POLICY `vbak_rls` ON `proj.cdc.vbak` GRANT TO ('group:sales@example.com') FILTER USING (mandt IN (SELECT mandt FROM `proj.sec.orgs`));"
  );
  const day2DropPolicyIdx = cdcSecuritySql.indexOf(
    "DROP ROW ACCESS POLICY IF EXISTS `deprecated_rls` ON `proj.cdc.vbak`;"
  );
  assert.ok(day2CreatePolicyIdx > 0 && day2CreatePolicyIdx < mergeIdx, "Day-2 RLS must run BEFORE MERGE");
  assert.ok(day2DropPolicyIdx > day2CreatePolicyIdx && day2DropPolicyIdx < mergeIdx);

  const coldCreateIdx = cdcSecuritySql.indexOf("CREATE TABLE `proj.cdc.vbak`");
  const coldPolicyIdx = cdcSecuritySql.lastIndexOf(
    "CREATE OR REPLACE ROW ACCESS POLICY `vbak_rls` ON `proj.cdc.vbak` GRANT TO ('group:sales@example.com') FILTER USING (mandt IN (SELECT mandt FROM `proj.sec.orgs`));"
  );
  const coldInsertIdx = cdcSecuritySql.indexOf("INSERT INTO `proj.cdc.vbak` (`mandt`, `vbeln`, `smtp_addr`, `netwr`)");
  assert.ok(coldCreateIdx > mergeIdx);
  assert.ok(coldPolicyIdx > coldCreateIdx, "Day-0 RLS policy must attach to 0-row table BEFORE initial INSERT");
  assert.ok(coldInsertIdx > coldPolicyIdx);

  const firstAlterIdx = cdcSecuritySql.indexOf(
    'ALTER COLUMN `smtp_addr` SET OPTIONS (description="""Buyer Email""")'
  );
  const alterAfterEndIdx = cdcSecuritySql.lastIndexOf(
    'ALTER COLUMN `smtp_addr` SET OPTIONS (description="""Buyer Email""")'
  );
  assert.ok(firstAlterIdx > coldInsertIdx, "RLS DDL and DML must run BEFORE non-security ALTER TABLE");
  assert.equal(firstAlterIdx, alterAfterEndIdx, "alterTableOptionsSql must run only once after END;");

  // 2b. Default EXTEND schema sync adds new columns via INFORMATION_SCHEMA diff without dropping columns
  const nonCdcSyncedSql = sap_cdc.generateIncrementalMergeScript(ctx, {
    target_ref: "`proj.cdc.t001w`",
    source_ref: "`proj.raw.t001w`",
    keys: ["mandt", "werks"],
    columns: ["mandt", "werks", "z_custom"],
    column_types: { mandt: "STRING", werks: "STRING", z_custom: "STRING" },
    is_cdc: false,
    security: {
      columnTags: { z_custom: TAG_EMAIL },
    },
  });
  assert.ok(nonCdcSyncedSql.includes('ADD COLUMN IF NOT EXISTS `%s` %s'));
  assert.ok(nonCdcSyncedSql.includes("STRUCT('z_custom' AS col_name, 'STRING' AS col_type)"));
  assert.equal(
    nonCdcSyncedSql.includes("DROP COLUMN IF EXISTS"),
    false,
    "Default EXTEND mode must never drop target columns"
  );

  // 2c. Explicit SYNCHRONIZE runs DECLARE at block start and drops removed non-key columns AFTER RLS DDL
  const nonCdcSynchronizeSql = sap_cdc.generateIncrementalMergeScript(ctx, {
    target_ref: "`proj.cdc.t001w`",
    source_ref: "`proj.raw.t001w`",
    keys: ["mandt", "werks"],
    columns: ["mandt", "werks", "z_custom"],
    column_types: { mandt: "STRING", werks: "STRING", z_custom: "STRING" },
    on_schema_change: "SYNCHRONIZE",
    is_cdc: false,
    security: {
      rowAccessPolicies: [
        { name: "mandt_pol", grantees: ["group:a@example.com"], filterPredicate: "mandt = '100'" },
      ],
      droppedRowAccessPolicies: ["zz_old_pol"],
    },
  });
  const syncDeclIdx = nonCdcSynchronizeSql.indexOf("DECLARE _fnd_removed_cols ARRAY<STRING>;");
  const syncAddIdx = nonCdcSynchronizeSql.indexOf('ADD COLUMN IF NOT EXISTS `%s` %s');
  const syncDropPolIdx = nonCdcSynchronizeSql.indexOf("DROP ROW ACCESS POLICY IF EXISTS `zz_old_pol`");
  const syncDropColIdx = nonCdcSynchronizeSql.indexOf('DROP COLUMN IF EXISTS `%s`');
  assert.ok(syncDeclIdx > 0 && syncDeclIdx < syncAddIdx, "DECLARE must precede executable statements");
  assert.ok(syncAddIdx < syncDropPolIdx && syncDropPolIdx < syncDropColIdx);

  // 3. Non-CDC (is_cdc: false) with CLS-only also uses transactional DELETE + INSERT so policy_tags are preserved
  const nonCdcClsOnlySql = sap_cdc.generateIncrementalMergeScript(ctx, {
    target_ref: "`proj.cdc.adr6`",
    source_ref: "`proj.raw.adr6`",
    keys: ["mandt", "addrnumber"],
    columns: ["mandt", "addrnumber", "smtp_addr"],
    is_cdc: false,
    security: {
      columnTags: { smtp_addr: TAG_EMAIL },
    },
  });
  assert.ok(nonCdcClsOnlySql.includes("BEGIN TRANSACTION;\n  DELETE FROM `proj.cdc.adr6` WHERE TRUE;"));

  // 4. buildZeroFailOpenTableRefreshSql falls back to config.partitionDetails via sql_helper.getPartitionExpression
  const refreshSql = security_helper.buildZeroFailOpenTableRefreshSql(
    "`proj.rep.orders`",
    "SELECT * FROM `proj.cdc.vbak`",
    {
      partitionDetails: { column: "erdat", partitionType: "DATE", timeGrain: "MONTH" },
      bigquery: { clusterBy: ["mandt", "vkorg"] },
      security: {
        rowAccessPolicies: [
          {
            name: "emea_only",
            grantees: ["group:emea@example.com"],
            filterPredicate: "vkorg = '1000'",
          },
        ],
      },
    },
    ctx,
    [],
    []
  );
  assert.ok(refreshSql.includes("PARTITION BY DATE_TRUNC(`erdat`, MONTH)"));
  assert.ok(refreshSql.includes("CLUSTER BY `mandt`, `vkorg`"));
});

test("applyColumnPolicyTags and buildAlterTableMetadataAndTagsSql handle mixed-case columns and nested structs", () => {
  // Active tag in lowercase must win over clearedColumnTags even when base column is uppercase
  const mixed = security_helper.applyColumnPolicyTags(
    { SMTP_ADDR: "Email address", Email: "Contact email" },
    {
      columnTags: { smtp_addr: TAG_EMAIL },
      clearedColumnTags: ["smtp_addr", "email"],
    }
  );
  assert.deepEqual(mixed, {
    SMTP_ADDR: { description: "Email address", bigqueryPolicyTags: [TAG_EMAIL] },
    Email: { description: "Contact email", bigqueryPolicyTags: [] },
  });

  // Case-insensitive validColumns lookup preserves canonical table column name
  const withValidCols = security_helper.buildAlterTableMetadataAndTagsSql("`proj.ds.adr6`", {
    columns: ["MANDT", "SMTP_ADDR"],
    columnDescriptions: {
      mandt: "Client",
      smtp_addr: { description: "Buyer Email", bigqueryPolicyTags: [TAG_EMAIL] },
      unlisted_col: "Ignored",
    },
  });
  assert.ok(withValidCols.includes('ALTER COLUMN `MANDT` SET OPTIONS (description="""Client""")'));
  assert.ok(
    withValidCols.includes('ALTER COLUMN `SMTP_ADDR` SET OPTIONS (description="""Buyer Email""")')
  );
  assert.equal(withValidCols.includes("unlisted_col"), false);

  // Without opts.columns, duplicate-case columns collapse into one ALTER COLUMN and nested STRUCT subfields are skipped
  const withoutValidCols = security_helper.buildAlterTableMetadataAndTagsSql("`proj.ds.orders`", {
    columnDescriptions: {
      SMTP_ADDR: "First description",
      smtp_addr: "Updated description",
      items: "Line items",
      "items.amount": "Nested line item amount",
    },
  });
  const smtpMatches = withoutValidCols.match(/ALTER COLUMN `SMTP_ADDR`/g) || [];
  assert.equal(smtpMatches.length, 1, "must not emit duplicate ALTER COLUMN for mixed-case keys");
  assert.equal(withoutValidCols.includes("ALTER COLUMN `smtp_addr`"), false);
  assert.ok(withoutValidCols.includes('description="""Updated description"""'));
  assert.ok(withoutValidCols.includes('ALTER COLUMN `items` SET OPTIONS (description="""Line items""")'));
  assert.equal(withoutValidCols.includes("items.amount"), false, "dotted STRUCT subfields must be skipped");
});

test("applyColumnPolicyTags handles nested 1-level and 2-level records on enabled:false", () => {
  const inputCols = {
    case_id: "Case Identifier",
    case_comments: {
      description: "Case comments",
      columns: {
        comment_body: "Comment body",
        author: {
          description: "Author details",
          bigqueryPolicyTags: [TAG_EMAIL],
          columns: {
            email: { description: "Author email", bigqueryPolicyTags: [TAG_EMAIL] },
          },
        },
      },
    },
  };
  const snapshot = JSON.parse(JSON.stringify(inputCols));

  const optedOut = security_helper.applyColumnPolicyTags(inputCols, {
    enabled: false,
    clearedColumnTags: [
      "CASE_COMMENTS",
      "CASE_COMMENTS.COMMENT_BODY",
      "case_comments.extra_leaf",
      "case_comments.author",
      "case_comments.author.phone",
      "new_parent.new_leaf",
    ],
  });

  assert.deepEqual(inputCols, snapshot, "caller input must not be mutated");
  assert.deepEqual(optedOut, {
    case_id: { description: "Case Identifier", bigqueryPolicyTags: [] },
    case_comments: {
      description: "Case comments",
      columns: {
        comment_body: { description: "Comment body", bigqueryPolicyTags: [] },
        extra_leaf: { description: "", bigqueryPolicyTags: [] },
        author: {
          description: "Author details",
          columns: {
            email: { description: "Author email", bigqueryPolicyTags: [] },
            phone: { description: "", bigqueryPolicyTags: [] },
          },
        },
      },
    },
    new_parent: {
      columns: {
        new_leaf: { description: "", bigqueryPolicyTags: [] },
      },
    },
  });
  assert.equal(Object.hasOwn(optedOut.case_comments, "bigqueryPolicyTags"), false);
  assert.equal(Object.hasOwn(optedOut.case_comments.columns.author, "bigqueryPolicyTags"), false);
});

test("applyColumnPolicyTags skips tagging parent RECORD names while preserving nested columns", () => {
  const inputCols = {
    case_comments: {
      description: "Case comments",
      columns: {
        comment_body: "Comment body",
      },
    },
    line_items: {
      description: "Order line items",
      columns: {
        nested_meta: {
          description: "Nested metadata",
          columns: {
            amount: "Line amount",
          },
        },
      },
    },
  };

  const tagged = security_helper.applyColumnPolicyTags(inputCols, {
    columnTags: {
      CASE_COMMENTS: TAG_EMAIL,
      "line_items.nested_meta": TAG_REVENUE,
    },
    clearedColumnTags: ["case_comments", "line_items", "line_items.nested_meta"],
  });

  assert.deepEqual(tagged, {
    case_comments: {
      description: "Case comments",
      columns: {
        comment_body: "Comment body",
      },
    },
    line_items: {
      description: "Order line items",
      columns: {
        nested_meta: {
          description: "Nested metadata",
          columns: {
            amount: "Line amount",
          },
        },
      },
    },
  });
  assert.equal(Object.hasOwn(tagged.case_comments, "bigqueryPolicyTags"), false);
  assert.equal(Object.hasOwn(tagged.line_items, "bigqueryPolicyTags"), false);
  assert.equal(Object.hasOwn(tagged.line_items.columns.nested_meta, "bigqueryPolicyTags"), false);
});

test("applyColumnPolicyTags walks dotted nested paths, promotes strings, and respects active tag precedence", () => {
  const inputCols = {
    Customer_Record: {
      description: "Customer details",
      columns: {
        Contact_Email: "Contact email",
        Legacy_Phone: { description: "Phone number", bigqueryPolicyTags: [TAG_EMAIL] },
        Nested_Billing: {
          description: "Billing record",
          columns: {
            Account_Revenue: "Account revenue",
          },
        },
      },
    },
    String_Parent: "Parent string description",
  };
  const snapshot = JSON.parse(JSON.stringify(inputCols));

  const updated = security_helper.applyColumnPolicyTags(inputCols, {
    columnTags: {
      "customer_record.contact_email": TAG_EMAIL,
      "CUSTOMER_RECORD.nested_billing.account_revenue": TAG_REVENUE,
      "string_parent.child_email": TAG_EMAIL,
      "missing_a.missing_b.leaf_tag": TAG_REVENUE,
    },
    clearedColumnTags: [
      "Customer_Record.Contact_Email",
      "customer_record.legacy_phone",
      "CUSTOMER_RECORD.NESTED_BILLING.ACCOUNT_REVENUE",
      "string_parent.cleared_leaf",
      "missing_a.missing_b.cleared_leaf",
    ],
  });

  assert.deepEqual(inputCols, snapshot, "caller nested columns must remain unmodified");
  assert.deepEqual(updated, {
    Customer_Record: {
      description: "Customer details",
      columns: {
        Contact_Email: { description: "Contact email", bigqueryPolicyTags: [TAG_EMAIL] },
        Legacy_Phone: { description: "Phone number", bigqueryPolicyTags: [] },
        Nested_Billing: {
          description: "Billing record",
          columns: {
            Account_Revenue: { description: "Account revenue", bigqueryPolicyTags: [TAG_REVENUE] },
          },
        },
      },
    },
    String_Parent: {
      description: "Parent string description",
      columns: {
        child_email: { description: "", bigqueryPolicyTags: [TAG_EMAIL] },
        cleared_leaf: { description: "", bigqueryPolicyTags: [] },
      },
    },
    missing_a: {
      columns: {
        missing_b: {
          columns: {
            leaf_tag: { description: "", bigqueryPolicyTags: [TAG_REVENUE] },
            cleared_leaf: { description: "", bigqueryPolicyTags: [] },
          },
        },
      },
    },
  });
  assert.equal(Object.hasOwn(updated, "customer_record.contact_email"), false);
  assert.throws(
    () =>
      security_helper.applyColumnPolicyTags(inputCols, {
        columnTags: { "parent.bad-seg": TAG_EMAIL },
      }),
    /Invalid BigQuery column name/
  );
});

test("applyColumnPolicyTags deduplicates case-variant parent RECORD entries with last-wins nested merge", () => {
  const inputCols = {
    case_comments: {
      description: "First parent description",
      columns: {
        Comment_Id: "First comment ID",
        body: "First comment body",
        first_only: "Only in first",
        author: {
          description: "First author record",
          columns: {
            User_Id: "First user ID",
            first_nested: "First nested leaf",
          },
        },
      },
    },
    CASE_COMMENTS: {
      description: "Updated parent description",
      columns: {
        comment_id: "Updated comment ID",
        body: "Updated comment body",
        second_only: "Only in second",
        AUTHOR: {
          description: "Updated author record",
          columns: {
            user_id: "Updated user ID",
            second_nested: "Second nested leaf",
          },
        },
      },
    },
  };
  const snapshot = JSON.parse(JSON.stringify(inputCols));

  const tagged = security_helper.applyColumnPolicyTags(inputCols, {
    columnTags: { "case_comments.author.user_id": TAG_EMAIL },
  });
  assert.deepEqual(inputCols, snapshot, "caller input must remain untouched under enabled:true");
  assert.deepEqual(tagged, {
    case_comments: {
      description: "Updated parent description",
      columns: {
        Comment_Id: "Updated comment ID",
        body: "Updated comment body",
        first_only: "Only in first",
        second_only: "Only in second",
        author: {
          description: "Updated author record",
          columns: {
            User_Id: { description: "Updated user ID", bigqueryPolicyTags: [TAG_EMAIL] },
            first_nested: "First nested leaf",
            second_nested: "Second nested leaf",
          },
        },
      },
    },
  });

  const optedOut = security_helper.applyColumnPolicyTags(inputCols, { enabled: false });
  assert.deepEqual(inputCols, snapshot, "caller input must remain untouched under enabled:false");
  assert.deepEqual(optedOut, {
    case_comments: {
      description: "Updated parent description",
      columns: {
        Comment_Id: { description: "Updated comment ID", bigqueryPolicyTags: [] },
        body: { description: "Updated comment body", bigqueryPolicyTags: [] },
        first_only: { description: "Only in first", bigqueryPolicyTags: [] },
        second_only: { description: "Only in second", bigqueryPolicyTags: [] },
        author: {
          description: "Updated author record",
          columns: {
            User_Id: { description: "Updated user ID", bigqueryPolicyTags: [] },
            first_nested: { description: "First nested leaf", bigqueryPolicyTags: [] },
            second_nested: { description: "Second nested leaf", bigqueryPolicyTags: [] },
          },
        },
      },
    },
  });
});

test("table metadata options merge into one ALTER TABLE and cold-start omits wasted RLS drops", () => {
  const mergedMeta = security_helper.buildAlterTableMetadataAndTagsSql("`proj.ds.ledgers`", {
    tableDescription: "Universal Journal Ledgers",
    labels: { line_of_business: "finance", sap_module: "sap_fi" },
    bigquery: { requirePartitionFilter: false, partitionExpirationDays: 90 },
    columnDescriptions: { client_mandt: "Client" },
  });
  const setTableOptsMatches = mergedMeta.match(/ALTER TABLE `proj\.ds\.ledgers` SET OPTIONS/g) || [];
  assert.equal(
    setTableOptsMatches.length,
    1,
    "description, partition options, and labels must merge into one ALTER TABLE SET OPTIONS statement"
  );
  assert.ok(mergedMeta.includes('description="""Universal Journal Ledgers"""'));
  assert.ok(mergedMeta.includes("require_partition_filter = FALSE"));
  assert.ok(mergedMeta.includes("partition_expiration_days = 90"));
  assert.ok(mergedMeta.includes('("""line_of_business""", """finance""")'));

  const ctx = { ref: (...args) => `\`${args.join(".")}\`` };
  const tableScript = security_helper.buildZeroFailOpenTableRefreshSql(
    "`proj.ds.ledgers`",
    "SELECT client_mandt, ledger_rldnr FROM `proj.fnd.finsc_ledger`",
    {
      description: "Ledgers",
      labels: { sap_module: "sap_fi" },
      security: {
        rowAccessPolicies: [
          {
            name: "ledgers_leading_only",
            grantees: ["serviceAccount:fg@proj.iam.gserviceaccount.com"],
            filterPredicate: "ledger_rldnr = '0L'",
          },
        ],
        droppedRowAccessPolicies: [
          "sap_fnd_rclnt_lock",
          "sap_prod_rclnt_lock",
          "sap_fnd_rclnt_lock_and_sap_prod_rclnt_lock",
        ],
      },
    },
    ctx,
    [],
    []
  );

  const elseIdx = tableScript.indexOf("\n  ELSE\n");
  assert.ok(elseIdx > 0, "Expected cold-start IF / Day-2 ELSE split");
  const coldBranch = tableScript.slice(0, elseIdx);
  const day2Branch = tableScript.slice(elseIdx);
  assert.equal(
    coldBranch.includes("DROP ROW ACCESS POLICY"),
    false,
    "Cold-start branch must never emit wasted DROP ROW ACCESS POLICY statements"
  );
  assert.ok(coldBranch.includes("CREATE OR REPLACE ROW ACCESS POLICY `ledgers_leading_only`"));
  assert.ok(
    day2Branch.includes("FROM `proj.ds.INFORMATION_SCHEMA.ROW_ACCESS_POLICIES`"),
    "Day-2 branch must gate dropped policies via INFORMATION_SCHEMA.ROW_ACCESS_POLICIES"
  );
  assert.ok(day2Branch.includes("IF 'sap_fnd_rclnt_lock' IN UNNEST(_cortex_live_rls) THEN"));

  // Gated DROP ALL when security.enabled === false or activePolicies === []
  const gatedDisabled = security_helper
    .buildSecurityPostOpsStatements("`proj.ds.contacts`", { enabled: false }, [], ctx, {
      gateDropsWithInfoSchema: true,
    })
    .join("\n");
  assert.ok(gatedDisabled.includes("IF ARRAY_LENGTH(_cortex_live_rls) > 0 THEN"));
  assert.ok(gatedDisabled.includes("DROP ALL ROW ACCESS POLICIES ON `proj.ds.contacts`;"));

  const gatedSoleDrop = security_helper
    .buildSecurityPostOpsStatements(
      "`proj.ds.ledgers`",
      { rowAccessPolicies: [], droppedRowAccessPolicies: ["ledgers_leading_only"] },
      [],
      ctx,
      { gateDropsWithInfoSchema: true }
    )
    .join("\n");
  assert.ok(gatedSoleDrop.includes("IF ARRAY_LENGTH(_cortex_live_rls) > 0 THEN"));
  assert.ok(gatedSoleDrop.includes("DROP ALL ROW ACCESS POLICIES ON `proj.ds.ledgers`;"));

  // sap_cdc.js non-CDC CREATE OR REPLACE TABLE omits redundant DROP ALL on freshly replaced table
  require("./include_test_resolver.js");
  const sap_cdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");
  const nonCdcReplaced = sap_cdc.generateIncrementalMergeScript(ctx, {
    target_ref: "`proj.sap_fnd.t001`",
    source_ref: "`proj.raw.t001`",
    columns: ["mandt", "bukrs"],
    keys: ["mandt", "bukrs"],
    is_cdc: false,
    security: { enabled: false, droppedRowAccessPolicies: ["old_pol"] },
  });
  assert.ok(nonCdcReplaced.includes("CREATE OR REPLACE TABLE `proj.sap_fnd.t001`"));
  assert.equal(
    nonCdcReplaced.includes("DROP ALL ROW ACCESS POLICIES"),
    false,
    "CREATE OR REPLACE TABLE already drops all policies; trailing DROP ALL must be omitted"
  );
});

test("ensureSqlStatementTerminator and normalizeEmbeddedSelectSql handle trailing line comments", () => {
  const incremental = require("../../src/dataform_includes/incremental.js");

  assert.equal(security_helper.ensureSqlStatementTerminator("SELECT 1"), "SELECT 1;");
  assert.equal(security_helper.ensureSqlStatementTerminator("SELECT 1;"), "SELECT 1;");
  assert.equal(
    security_helper.ensureSqlStatementTerminator("SET x = 1 -- inline comment"),
    "SET x = 1 -- inline comment\n;"
  );
  assert.equal(
    security_helper.ensureSqlStatementTerminator("SET x = 1 -- comment ending in ;"),
    "SET x = 1 -- comment ending in ;\n;"
  );
  assert.equal(
    security_helper.ensureSqlStatementTerminator("SET x = 1; -- comment after semicolon"),
    "SET x = 1; -- comment after semicolon\n"
  );
  assert.equal(
    security_helper.ensureSqlStatementTerminator("SELECT 'a -- b' AS col"),
    "SELECT 'a -- b' AS col;"
  );
  assert.equal(
    security_helper.ensureSqlStatementTerminator("-- standalone comment"),
    "-- standalone comment\n"
  );

  // Full-run incremental.getWhere() emits a trailing `-- Deprecation Warning...` line
  const fullCtx = {
    incremental: () => false,
    when: (cond, t, f = "") => (cond ? t : f),
    self: () => "`proj.ds.orders`",
  };
  const queryWithGetWhere = `SELECT id, updated_at FROM \`proj.raw.orders\`\n${incremental.getWhere(
    fullCtx,
    ["updated_at"],
    { targetColumn: "updated_at", timestampColumn: "updated_at" }
  )}`;
  const normalized = security_helper.normalizeEmbeddedSelectSql(queryWithGetWhere);
  assert.ok(normalized.endsWith("\n"), "Query ending in -- comment must end with newline");

  const tableScript = security_helper.buildZeroFailOpenTableRefreshSql(
    "`proj.ds.orders`",
    queryWithGetWhere,
    {
      security: {
        rowAccessPolicies: [
          { name: "p1", grantees: ["group:g@example.com"], filterPredicate: "TRUE" },
        ],
      },
    },
    fullCtx,
    [security_helper.ensureSqlStatementTerminator("SET @@query_label = 'x:y' -- pre comment")],
    [security_helper.ensureSqlStatementTerminator("SELECT 1 # post hash comment")]
  );
  // No `-- ...;` swallowed semicolons anywhere in the generated script
  assert.equal(/--[^\n]*;$/m.test(tableScript), false);
  assert.ok(tableScript.includes("SET @@query_label = 'x:y' -- pre comment\n;"));
  assert.ok(tableScript.includes("SELECT 1 # post hash comment\n;"));
});

test("buildZeroFailOpenIncrementalRefreshSql routes empty targets through schema sync and named INSERT", () => {
  const ctx = { ref: (...args) => `\`${args.join(".")}\`` };
  const sql = security_helper.buildZeroFailOpenIncrementalRefreshSql(
    "`proj.ds.orders`",
    "SELECT id, new_col FROM `proj.raw.orders`; -- full load comment",
    "SELECT id, new_col FROM `proj.raw.orders` WHERE updated_at >= TIMESTAMP('2026-01-01')",
    {
      uniqueKey: ["id"],
      onSchemaChange: "EXTEND",
      where: "id IS NOT NULL -- where comment",
      security: {
        rowAccessPolicies: [
          { name: "orders_rls", grantees: ["group:sales@example.com"], filterPredicate: "TRUE" },
        ],
      },
    },
    ctx,
    { full: ["SET x = 'full';"], inc: ["SET x = 'inc';"] },
    { full: ["SET y = 'full_done';"], inc: ["SET y = 'inc_done';"] }
  );

  assert.equal(
    sql.includes("ELSEIF _cortex_target_empty"),
    false,
    "Empty target must share the Day-2 staged schema-probe + onSchemaChange branch"
  );
  assert.ok(
    /IF _cortex_target_empty THEN\s+CREATE TEMP TABLE _cortex_refresh_staging AS\s+SELECT id, new_col FROM `proj\.raw\.orders`/.test(
      sql
    ),
    "Empty target must stage cleanFullSelect into _cortex_refresh_staging"
  );
  assert.ok(
    /IF _cortex_target_empty THEN\s+EXECUTE IMMEDIATE FORMAT\(\s+"INSERT INTO `proj\.ds\.orders` \(%s\) SELECT %s FROM _cortex_refresh_staging"/.test(
      sql
    ),
    "Empty target must execute named-column INSERT after schema sync and RLS attachment"
  );
  assert.ok(sql.includes("IF _cortex_target_empty THEN\n        SET x = 'full';"));
  assert.ok(sql.includes("IF _cortex_target_empty THEN\n        SET y = 'full_done';"));
  assert.equal(
    /-- full load comment;/.test(sql),
    false,
    "Trailing -- comment on fullSelectQuery must never swallow ;"
  );
  assert.equal(
    /-- where comment\n;/.test(sql),
    true,
    "Trailing -- comment on config.where must terminate cleanly before ;"
  );

  // Differing DECLARE preOps split into BEGIN-scoped ELSEIF _cortex_target_empty / ELSE blocks
  // so DECLARE never appears directly after THEN/ELSE and stays in scope for query + postOps
  const declareBranchSql = security_helper.buildZeroFailOpenIncrementalRefreshSql(
    "`proj.ds.orders`",
    "SELECT id, wm FROM `proj.raw.orders`",
    "SELECT id, wm FROM `proj.raw.orders` WHERE id > wm",
    {
      uniqueKey: ["id"],
      onSchemaChange: "EXTEND",
      security: {
        rowAccessPolicies: [
          { name: "orders_rls", grantees: ["group:sales@example.com"], filterPredicate: "TRUE" },
        ],
      },
    },
    ctx,
    { full: ["DECLARE wm INT64 DEFAULT 0;"], inc: ["DECLARE wm INT64 DEFAULT 10;"] },
    { full: ["DECLARE p INT64 DEFAULT wm;"], inc: ["DECLARE p INT64 DEFAULT wm;"] }
  );
  assert.equal(
    /\b(?:THEN|ELSE)\s+DECLARE\b/i.test(declareBranchSql),
    false,
    "DECLARE must always sit at the start of a BEGIN block"
  );
  assert.ok(declareBranchSql.includes("ELSEIF _cortex_target_empty THEN\n    BEGIN\n      DECLARE wm INT64 DEFAULT 0;"));
  assert.ok(declareBranchSql.includes("ELSE\n    BEGIN\n      DECLARE wm INT64 DEFAULT 10;"));
  assert.ok(declareBranchSql.includes('"INSERT INTO `proj.ds.orders` (%s) SELECT %s FROM _cortex_refresh_staging"'));
});

test("buildZeroFailOpenIncrementalRefreshSql evolves STRUCT and ARRAY<STRUCT> subfields without destructive replace", () => {
  const ctx = { ref: (...args) => `\`${args.join(".")}\`` };
  const extendSql = security_helper.buildZeroFailOpenIncrementalRefreshSql(
    "`proj.ds.case_management`",
    "SELECT case_id, email_messages, header_info FROM `proj.raw.cases`",
    "SELECT case_id, email_messages, header_info FROM `proj.raw.cases` WHERE is_recent",
    {
      uniqueKey: ["case_id"],
      onSchemaChange: "EXTEND",
      partitionDetails: {
        column: "case_created_date",
        partitionType: "time",
        dataType: "DATE",
        requirePartitionFilter: true,
      },
      security: {
        columnTags: { sensitive_note: TAG_EMAIL },
        rowAccessPolicies: [
          {
            name: "case_rls",
            grantees: ["group:support@example.com"],
            filterPredicate: "case_id IS NOT NULL",
          },
        ],
      },
    },
    ctx,
    [],
    []
  );

  // Queries INFORMATION_SCHEMA.COLUMN_FIELD_PATHS while _cortex_probe_name is still alive
  const day2Sql = extendSql.slice(extendSql.indexOf("\n  ELSE\n"));
  const fieldPathsIdx = day2Sql.indexOf("FROM `proj.ds.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS`");
  const dropProbeIdx = day2Sql.indexOf('DROP TABLE IF EXISTS `proj.ds.%s`');
  const rlsIdx = day2Sql.indexOf("CREATE OR REPLACE ROW ACCESS POLICY `case_rls` ON `proj.ds.case_management`");
  const structSwapIdx = day2Sql.indexOf(
    "SET _cortex_tmp_evol_col = CONCAT('_cortex_evol_', REPLACE(GENERATE_UUID(), '-', ''));"
  );
  const mergeIdx = day2Sql.indexOf("MERGE `proj.ds.case_management` T USING _cortex_refresh_staging S");

  assert.ok(fieldPathsIdx > 0 && fieldPathsIdx < dropProbeIdx, "COLUMN_FIELD_PATHS diff must run before dropping probe table");
  assert.ok(dropProbeIdx < rlsIdx, "Probe cleanup runs before RLS DDL");
  assert.ok(rlsIdx < structSwapIdx && structSwapIdx < mergeIdx, "Post-RLS STRUCT backfill swap runs after RLS update and before MERGE");
  assert.ok(
    extendSql.includes("STRUCT subfield removals are not allowed when onSchemaChange = 'EXTEND'"),
    "EXTEND mode must reject removed STRUCT subfields"
  );
  assert.ok(
    extendSql.includes(
      "ARRAY(SELECT AS STRUCT %s FROM UNNEST(T.`%s`) AS _cortex_el WITH OFFSET AS _cortex_off ORDER BY _cortex_off)"
    ),
    "ARRAY<STRUCT> evolution must preserve existing array element ordering via WITH OFFSET ORDER BY"
  );
  assert.ok(
    extendSql.includes("WHILE REGEXP_CONTAINS(_cortex_masked_struct_body, r'<[^<>]*>') DO") &&
      extendSql.includes("REGEXP_REPLACE(_cortex_masked_struct_body, r'<[^<>]*>', '')"),
    "Iterative WHILE REGEXP_CONTAINS masking must strip nested <...> across arbitrary depths"
  );
  // Verify 3-level nested STRUCT<meta STRUCT<a STRUCT<b INT64>>, d STRING, a STRING> field-order peeling
  let maskedBody = "meta STRUCT<a STRUCT<b INT64>>, d STRING, a STRING";
  while (/<[^<>]*>/.test(maskedBody)) {
    maskedBody = maskedBody.replace(/<[^<>]*>/g, "");
  }
  maskedBody = `<${maskedBody}`;
  const fieldPositions = ["a", "d", "meta"]
    .map(f => ({
      field: f,
      pos: maskedBody.search(new RegExp(`(?:<|, )\`?${f}\`? `, "i")),
    }))
    .sort((x, y) => x.pos - y.pos)
    .map(x => x.field);
  assert.deepEqual(
    fieldPositions,
    ["meta", "d", "a"],
    "3-level nested inner subfield `a` must not sort ahead of outer `, d `"
  );
  assert.ok(
    extendSql.includes(
      "In-place STRUCT subfield evolution at nesting depth >= 3 is not supported on column"
    ) &&
      extendSql.includes(
        "LOWER(t_p.field_path) = LOWER(CONCAT(SPLIT(p_f.field_path, '.')[OFFSET(0)], '.', SPLIT(p_f.field_path, '.')[OFFSET(1)]))"
      ),
    "Depth >= 3 STRUCT guard must scope to existing level-2 parents so new level-2 STRUCT subfields still evolve"
  );
  assert.ok(
    extendSql.includes("FOR _cortex_rec IN (") &&
      extendSql.includes("CONCAT('cortex_evol_backup_of:', _cortex_se.column_name)") &&
      extendSql.includes("Unrecovered STRUCT evolution backup column"),
    "Day-2 incremental refresh must tag and recover stranded _cortex_evol_% backup columns before diffing schema"
  );
  assert.ok(
    extendSql.includes("AND NOT STARTS_WITH(LOWER(column_name), '_cortex_evol_')"),
    "_cortex_target_schema must ignore _cortex_evol_% columns"
  );
  assert.ok(
    extendSql.includes("WHERE T.`case_created_date` IS NOT NULL OR T.`case_created_date` IS NULL"),
    "STRUCT backfill UPDATE must satisfy requirePartitionFilter"
  );
  const nonEmptySwapSql = extendSql.slice(
    extendSql.indexOf("SET _cortex_tmp_evol_col = CONCAT('_cortex_evol_'")
  );
  const origDroppedFlagIdx = nonEmptySwapSql.indexOf("SET _cortex_orig_col_dropped = TRUE;");
  const dropOrigColIdx = nonEmptySwapSql.indexOf(
    '"ALTER TABLE `proj.ds.case_management` DROP COLUMN IF EXISTS `%s`"'
  );
  assert.ok(
    dropOrigColIdx > 0 && dropOrigColIdx < origDroppedFlagIdx,
    "_cortex_orig_col_dropped must flip TRUE immediately after dropping original column"
  );
  assert.ok(
    extendSql.includes("IF _cortex_tmp_evol_col IS NOT NULL THEN\n            IF NOT _cortex_orig_col_dropped THEN") ||
      extendSql.includes("IF _cortex_tmp_evol_col IS NOT NULL THEN\n          IF NOT _cortex_orig_col_dropped THEN"),
    "Exception handler must check NOT _cortex_orig_col_dropped before dropping _cortex_tmp_evol_col"
  );
  assert.ok(
    extendSql.includes("recovery backup column `"),
    "Exception handler must report preserved _cortex_tmp_evol_col once original column has been dropped"
  );

  // SYNCHRONIZE mode omits the EXTEND subfield-removal guard so dropped subfields are pruned
  const syncSql = security_helper.buildZeroFailOpenIncrementalRefreshSql(
    "`proj.ds.case_management`",
    "SELECT case_id, header_info FROM `proj.raw.cases`",
    "SELECT case_id, header_info FROM `proj.raw.cases`",
    {
      uniqueKey: ["case_id"],
      onSchemaChange: "SYNCHRONIZE",
      security: {
        rowAccessPolicies: [
          { name: "case_rls", grantees: ["group:support@example.com"], filterPredicate: "TRUE" },
        ],
      },
    },
    ctx,
    [],
    []
  );
  assert.equal(
    syncSql.includes("STRUCT subfield removals are not allowed when onSchemaChange = 'EXTEND'"),
    false
  );
  assert.ok(syncSql.includes("FROM `proj.ds.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS`"));

  // Integer-range partition RANGE_BUCKET(CAST(`col` AS INT64), ...) extracts `col` (never `CAST`)
  const intPartDeleteSql = security_helper.buildDeleteAllRowsSql(
    "`proj.ds.int_tbl`",
    {
      partitionBy: "RANGE_BUCKET(CAST(`customer_id` AS INT64), GENERATE_ARRAY(0, 1000, 100))",
      requirePartitionFilter: true,
    },
    null
  );
  assert.equal(
    intPartDeleteSql,
    "DELETE FROM `proj.ds.int_tbl` WHERE `customer_id` IS NOT NULL OR `customer_id` IS NULL;"
  );

  // Ingestion-time _PARTITIONTIME qualifies with target alias T in MERGE/UPDATE and stays unqualified in DELETE
  const ingestionMergeSql = security_helper.buildZeroFailOpenIncrementalRefreshSql(
    "`proj.ds.ingested_tbl`",
    "SELECT id FROM `proj.raw.src`",
    "SELECT id FROM `proj.raw.src`",
    {
      uniqueKey: ["id"],
      bigquery: {
        partitionBy: "_PARTITIONTIME",
        requirePartitionFilter: true,
      },
      security: {
        rowAccessPolicies: [
          { name: "ing_rls", grantees: ["group:readers@example.com"], filterPredicate: "TRUE" },
        ],
      },
    },
    ctx,
    [],
    []
  );
  assert.ok(
    ingestionMergeSql.includes("AND (T._PARTITIONTIME IS NOT NULL OR T._PARTITIONTIME IS NULL)"),
    "governed MERGE ON must qualify _PARTITIONTIME with T. to avoid ambiguity"
  );
  assert.equal(
    security_helper.buildDeleteAllRowsSql(
      "`proj.ds.ingested_tbl`",
      { partitionBy: "_PARTITIONTIME", requirePartitionFilter: true },
      null
    ),
    "DELETE FROM `proj.ds.ingested_tbl` WHERE _PARTITIONTIME IS NOT NULL OR _PARTITIONTIME IS NULL;"
  );

  // Governed table / cortex_full_refresh path wraps DECLARE-bearing postOps in BEGIN ... END;
  const tableDeclarePostSql = security_helper.buildZeroFailOpenTableRefreshSql(
    "`proj.ds.tbl_post`",
    "SELECT id FROM `proj.raw.src`",
    {
      security: {
        rowAccessPolicies: [
          { name: "tbl_rls", grantees: ["group:readers@example.com"], filterPredicate: "TRUE" },
        ],
      },
    },
    ctx,
    [],
    ["DECLARE audit_ok BOOL DEFAULT TRUE"]
  );
  assert.ok(
    tableDeclarePostSql.endsWith("BEGIN\n  DECLARE audit_ok BOOL DEFAULT TRUE;\nEND;"),
    "buildZeroFailOpenTableRefreshSql must wrap DECLARE in postOps inside BEGIN ... END;"
  );
});
