# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for sfdc_cdc.js Dataform macro and publish config generator."""

import json
import pathlib
import subprocess

RESOLVER_PATH = (
    pathlib.Path(__file__).parents[5] / "tests" / "dataform_includes" / "include_test_resolver.js"
)


def _run_node_script(script: str) -> str:
    """Executes a JavaScript snippet using Node and returns stdout."""
    result = subprocess.run(
        ["node", "-r", str(RESOLVER_PATH), "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


JS_PATH = (
    pathlib.Path(__file__).parents[5]
    / "src"
    / "data_modules"
    / "cortex"
    / "includes"
    / "sfdc_cdc.js"
)


def _exec_sfdc_cdc(expression: str) -> str:
    """Helper to require sfdc_cdc.js and evaluate an expression."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const result = {expression};
    console.log(typeof result === 'object' ? JSON.stringify(result) : result);
    """
    return _run_node_script(script)


def test_escape_bigquery_string():
    """Verifies escapeBigQueryString properly escapes triple quotes and backslashes."""
    output = _exec_sfdc_cdc(
        r'sfdc_cdc.escapeBigQueryString("Path C:\\\\Users\\\\ and \"\"\"quotes\"\"\"")'
    )
    assert r"\"\"\"quotes\"\"\"" in output
    assert r"C:\\\\Users\\\\" in output


def test_get_publish_config_cdc_defaults():
    """Verifies getPublishConfig generates incremental settings for CDC tables."""
    config_json = json.dumps(
        {
            "tableName": "account",
            "targetProjectId": "my-project",
            "targetDatasetId": "sfdc_foundation",
            "isCdc": True,
            "keys": ["Id"],
            "description": "Salesforce Account data foundation",
            "tags": ["sfdc", "foundation"],
        }
    )
    output = json.loads(_exec_sfdc_cdc(f"sfdc_cdc.getPublishConfig({config_json})"))

    assert output["type"] == "incremental"
    assert output["name"] == "account"
    assert output["database"] == "my-project"
    assert output["schema"] == "sfdc_foundation"
    assert output["uniqueKey"] == ["Id"]
    assert output["onSchemaChange"] == "EXTEND"
    assert output["tags"] == ["sfdc", "foundation"]
    assert output["description"] == "Salesforce Account data foundation"


def test_get_publish_config_non_cdc():
    """Verifies getPublishConfig generates standard table settings when isCdc is false."""
    config_json = json.dumps(
        {
            "tableName": "record_type",
            "targetProjectId": "my-project",
            "targetDatasetId": "sfdc_foundation",
            "isCdc": False,
            "keys": ["Id"],
        }
    )
    output = json.loads(_exec_sfdc_cdc(f"sfdc_cdc.getPublishConfig({config_json})"))

    assert output["type"] == "table"
    assert output["name"] == "record_type"
    assert "uniqueKey" not in output
    assert "onSchemaChange" not in output


def test_get_publish_config_with_partitioning_and_clustering():
    """Verifies getPublishConfig formats BigQuery partitionBy, clusterBy, and labels."""
    config_json = json.dumps(
        {
            "tableName": "opportunity",
            "targetProjectId": "my-project",
            "targetDatasetId": "sfdc_foundation",
            "isCdc": True,
            "keys": ["Id"],
            "partition": {
                "column": "CloseDate",
                "timeGrain": "MONTH",
                "partitionType": "DATE",
            },
            "cluster": {"columns": ["AccountId", "Id"]},
            "labels": {"domain": "sales", "env": "prod"},
        }
    )
    output = json.loads(_exec_sfdc_cdc(f"sfdc_cdc.getPublishConfig({config_json})"))

    assert "bigquery" in output
    bq = output["bigquery"]
    assert bq["partitionBy"] == "DATE_TRUNC(`CloseDate`, MONTH)"
    assert bq["clusterBy"] == ["AccountId", "Id"]
    assert bq["labels"] == {"domain": "sales", "env": "prod"}


def test_get_partition_expression():
    """Verifies getPartitionExpression handles DATE, TIMESTAMP, and INTEGER types."""
    # Date DAY: without a physical type the declared DATE decides, and BigQuery partitions
    # a DATE column directly.
    res = _exec_sfdc_cdc(
        'sfdc_cdc.getPartitionExpression({ column: "CreatedDate", partitionType: "DATE",'
        ' timeGrain: "DAY" })'
    )
    assert res == "`CreatedDate`"

    # Date MONTH
    res = _exec_sfdc_cdc(
        'sfdc_cdc.getPartitionExpression({ column: "CreatedDate", partitionType: "DATE",'
        ' timeGrain: "MONTH" })'
    )
    assert res == "DATE_TRUNC(`CreatedDate`, MONTH)"

    # Timestamp DAY
    res = _exec_sfdc_cdc(
        'sfdc_cdc.getPartitionExpression({ column: "SystemModstamp", partitionType:'
        ' "TIMESTAMP", timeGrain: "DAY" })'
    )
    assert res == "DATE(`SystemModstamp`)"

    # Timestamp HOUR
    res = _exec_sfdc_cdc(
        'sfdc_cdc.getPartitionExpression({ column: "SystemModstamp", partitionType:'
        ' "TIMESTAMP", timeGrain: "HOUR" })'
    )
    assert res == "TIMESTAMP_TRUNC(`SystemModstamp`, HOUR)"

    # Integer range
    res = _exec_sfdc_cdc(
        'sfdc_cdc.getPartitionExpression({ column: "Seq", partitionType: "INTEGER",'
        " rangeStart: 0, rangeEnd: 100, rangeInterval: 10 })"
    )
    assert res == "RANGE_BUCKET(CAST(`Seq` AS INT64), GENERATE_ARRAY(0, 100, 10))"


def test_get_partition_expression_follows_the_column_data_type():
    """The column's physical ``dataType``, when known, decides the partition expression."""
    cases = [
        # BigQuery rejects DATE(<date column>): a real DATE column is partitioned on directly.
        ('{ column: "CloseDate", partitionType: "DATE", dataType: "DATE" }', "`CloseDate`"),
        (
            '{ column: "CloseDate", partitionType: "DATE", dataType: "DATE", timeGrain: "MONTH" }',
            "DATE_TRUNC(`CloseDate`, MONTH)",
        ),
        # Declared DATE on a timestamp column: the physical type wins.
        (
            '{ column: "CreatedDate", partitionType: "DATE", dataType: "TIMESTAMP" }',
            "DATE(`CreatedDate`)",
        ),
        (
            '{ column: "CreatedDate", partitionType: "DATE", dataType: "DATETIME",'
            ' timeGrain: "HOUR" }',
            "TIMESTAMP_TRUNC(`CreatedDate`, HOUR)",
        ),
        # INFORMATION_SCHEMA and the BigQuery API name the integer type differently.
        (
            '{ column: "Seq", partitionType: "integer", dataType: "INT64",'
            " rangeStart: 0, rangeEnd: 100, rangeInterval: 10 }",
            "RANGE_BUCKET(CAST(`Seq` AS INT64), GENERATE_ARRAY(0, 100, 10))",
        ),
        # Type unknown: the declared type decides, exactly as a physical type would.
        ('{ column: "CreatedDate", partitionType: "DATE" }', "`CreatedDate`"),
        ('{ column: "CreatedDate", partitionType: "TIMESTAMP" }', "DATE(`CreatedDate`)"),
    ]
    for partition, expected in cases:
        assert _exec_sfdc_cdc(f"sfdc_cdc.getPartitionExpression({partition})") == expected


def test_get_partition_expression_accepts_snake_case_partition_details():
    """snake_case partition keys reach the shared core expression like camelCase ones."""
    cases = [
        (
            '{ column: "CreatedDate", partition_type: "DATE", data_type: "DATETIME",'
            ' time_grain: "month" }',
            "TIMESTAMP_TRUNC(`CreatedDate`, MONTH)",
        ),
        ('{ column: "CloseDate", partition_type: "TIMESTAMP" }', "DATE(`CloseDate`)"),
        (
            '{ column: "Seq", partition_type: "integer", range_start: 0, range_end: 100,'
            " range_interval: 10 }",
            "RANGE_BUCKET(CAST(`Seq` AS INT64), GENERATE_ARRAY(0, 100, 10))",
        ),
    ]
    for partition, expected in cases:
        assert _exec_sfdc_cdc(f"sfdc_cdc.getPartitionExpression({partition})") == expected


def test_generate_foundation_query_cold_start():
    """Verifies query generated on cold-start has no watermark filter."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: (ds, tbl) => "`" + ds + "." + tbl + "`",
        self: () => "`my-project.sfdc_foundation.account`",
        incremental: () => false,
        when: (cond, thenClause, elseClause) => cond ? thenClause : (elseClause || ""),
    }};
    const config = {{
        sourceRef: ctx.ref("sfdc_raw", "Account"),
        columns: ["Id", "Name", "SystemModstamp", "IsDeleted"],
        keys: ["Id"],
        watermarkColumn: "SystemModstamp",
        isCdc: true,
    }};
    console.log(sfdc_cdc.generateFoundationQuery(ctx, config));
    """
    query = _run_node_script(script)

    # In-flight deduplication present
    assert "ROW_NUMBER() OVER (" in query
    assert "PARTITION BY `Id`" in query
    assert "ORDER BY `SystemModstamp` DESC" in query
    assert "_dataform_row_number = 1" in query

    # Cold start: incremental filter must NOT be present
    assert "WHERE `SystemModstamp` >=" not in query


def test_generate_foundation_query_incremental():
    """Verifies query generated on incremental run includes watermark lookback."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: (ds, tbl) => "`" + ds + "." + tbl + "`",
        self: () => "`my-project.sfdc_foundation.account`",
        incremental: () => true,
        when: (cond, thenClause, elseClause) => cond ? thenClause : (elseClause || ""),
    }};
    const config = {{
        sourceRef: ctx.ref("sfdc_raw", "Account"),
        columns: ["Id", "Name", "SystemModstamp", "IsDeleted"],
        keys: ["Id"],
        watermarkColumn: "SystemModstamp",
        isCdc: true,
        lookbackMinutes: 10,
    }};
    console.log(sfdc_cdc.generateFoundationQuery(ctx, config));
    """
    query = _run_node_script(script)

    assert "WHERE `SystemModstamp` >=" in query
    assert "IF(" in query
    assert "MAX(`SystemModstamp`) IS NULL," in query
    assert "TIMESTAMP('1980-01-01 00:00:00+00')," in query
    assert "TIMESTAMP_SUB(MAX(`SystemModstamp`), INTERVAL 10 MINUTE)" in query
    assert "FROM `my-project.sfdc_foundation.account`" in query
    assert "_dataform_row_number = 1" in query


def test_generate_foundation_query_custom_watermark_and_lookback():
    """Verifies query generation respects custom watermark column and lookback buffer."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: (ds, tbl) => "`" + ds + "." + tbl + "`",
        self: () => "`my-project.sfdc_foundation.lead`",
        incremental: () => true,
        when: (cond, thenClause, elseClause) => cond ? thenClause : (elseClause || ""),
    }};
    const config = {{
        sourceRef: ctx.ref("sfdc_raw", "Lead"),
        columns: ["Id", "CreatedDate", "Name"],
        keys: ["Id"],
        watermarkColumn: "CreatedDate",
        fallbackTimestamp: "1970-01-01 00:00:00+00",
        lookbackMinutes: 15,
        isCdc: true,
    }};
    console.log(sfdc_cdc.generateFoundationQuery(ctx, config));
    """
    query = _run_node_script(script)

    assert "ORDER BY `CreatedDate` DESC" in query
    assert "WHERE `CreatedDate` >=" in query
    assert "IF(" in query
    assert "MAX(`CreatedDate`) IS NULL," in query
    assert "TIMESTAMP('1970-01-01 00:00:00+00')," in query
    assert "TIMESTAMP_SUB(MAX(`CreatedDate`), INTERVAL 15 MINUTE)" in query


def test_generate_foundation_query_non_cdc():
    """Verifies query generation for non-CDC static table uses QUALIFY."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: (ds, tbl) => "`" + ds + "." + tbl + "`",
    }};
    const config = {{
        sourceRef: ctx.ref("sfdc_raw", "RecordType"),
        columns: ["Id", "Name", "DeveloperName"],
        keys: ["Id"],
        isCdc: false,
    }};
    console.log(sfdc_cdc.generateFoundationQuery(ctx, config));
    """
    query = _run_node_script(script)

    assert "QUALIFY ROW_NUMBER() OVER (" in query
    assert "PARTITION BY `Id`" in query
    assert "_dataform_row_number" not in query
    assert "TIMESTAMP_SUB" not in query


def test_snake_case_options_support():
    """Verifies snake_case options (target_name, is_cdc, source_ref) work identically."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: () => "`source.User`",
        self: () => "`target.User`",
        incremental: () => true,
        when: (cond, thenClause) => cond ? thenClause : "",
    }};
    const pubConfig = sfdc_cdc.getPublishConfig({{
        target_name: "user",
        targetProjectId: "proj",
        targetDatasetId: "ds",
        is_cdc: true,
        keys: ["Id"],
    }});
    const query = sfdc_cdc.generateFoundationQuery(ctx, {{
        source_ref: "`source.User`",
        columns: ["Id", "Username"],
        keys: ["Id"],
        watermark_column: "SystemModstamp",
        lookback_minutes: 5,
        is_cdc: true,
    }});
    const res = {{ pubType: pubConfig.type, hasQuery: query.includes("INTERVAL 5 MINUTE") }};
    console.log(JSON.stringify(res));
    """
    output = json.loads(_run_node_script(script))
    assert output["pubType"] == "incremental"
    assert output["hasQuery"] is True


def test_get_publish_config_empty_keys_falls_back_to_id():
    """Verifies getPublishConfig falls back to ['Id'] when keys is empty and isCdc is true."""
    config_json = json.dumps(
        {
            "tableName": "account",
            "targetProjectId": "my-project",
            "targetDatasetId": "sfdc_foundation",
            "isCdc": True,
            "keys": [],
        }
    )
    output = json.loads(_exec_sfdc_cdc(f"sfdc_cdc.getPublishConfig({config_json})"))
    assert output["type"] == "incremental"
    assert output["uniqueKey"] == ["Id"]


def test_generate_foundation_query_empty_keys_falls_back_to_id():
    """Verifies generateFoundationQuery falls back to ['Id'] when keys is an empty array."""
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: () => "`source.Account`",
        self: () => "`target.account`",
        incremental: () => false,
        when: () => "",
    }};
    const config = {{
        sourceRef: "`source.Account`",
        columns: ["Id", "Name"],
        keys: [],
        watermarkColumn: "SystemModstamp",
        isCdc: true,
    }};
    console.log(sfdc_cdc.generateFoundationQuery(ctx, config));
    """
    res = _run_node_script(script)
    assert "PARTITION BY `Id`" in res


def test_generate_foundation_query_preserves_is_deleted_without_where_filter():
    """Verifies generateFoundationQuery preserves IsDeleted in-place without filtering
    or exposing generatePostOps.
    """
    script = f"""
    const sfdc_cdc = require({json.dumps(str(JS_PATH))});
    const ctx = {{
        ref: () => "`source.Account`",
        self: () => "`target.account`",
        incremental: () => false,
        when: (cond, trueClause, falseClause) => cond ? trueClause : falseClause,
    }};
    const cdcQuery = sfdc_cdc.generateFoundationQuery(ctx, {{
        sourceRef: "`source.Account`",
        columns: ["Id", "Name", "IsDeleted"],
        keys: ["Id"],
        watermarkColumn: "SystemModstamp",
        isCdc: true,
    }});
    const nonCdcQuery = sfdc_cdc.generateFoundationQuery(ctx, {{
        sourceRef: "`source.RecordType`",
        columns: ["Id", "Name", "IsDeleted"],
        keys: ["Id"],
        isCdc: false,
    }});
    console.log(JSON.stringify({{
        cdcQuery,
        nonCdcQuery,
        hasGeneratePostOps: "generatePostOps" in sfdc_cdc,
    }}));
    """
    out = json.loads(_run_node_script(script))
    assert "`IsDeleted`" in out["cdcQuery"]
    assert "IFNULL(`IsDeleted`" not in out["cdcQuery"]
    assert "`IsDeleted`" in out["nonCdcQuery"]
    assert "IFNULL(`IsDeleted`" not in out["nonCdcQuery"]
    assert out["hasGeneratePostOps"] is False


def test_get_publish_config_clamps_and_sanitizes_long_labels():
    """Verifies getPublishConfig sanitizes and clamps >63-char labels with SHA-256 suffix."""
    from common.utils import labels as labels_util

    fqn_supplier = "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights"
    fqn_inbound = "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights"
    config_json = json.dumps(
        {
            "tableName": "account",
            "targetProjectId": "example-proj",
            "targetDatasetId": "sfdc_foundation",
            "isCdc": True,
            "keys": ["Id"],
            "bigquery": {
                "labels": {
                    "custom_bq_label": fqn_inbound,
                }
            },
            "labels": {
                "namespaced_module_type": fqn_supplier,
                "env": "Prod.EU",
            },
        }
    )
    output = json.loads(_exec_sfdc_cdc(f"sfdc_cdc.getPublishConfig({config_json})"))

    bq_labels = output["bigquery"]["labels"]
    assert bq_labels["namespaced_module_type"] == labels_util.sanitize_label_value(fqn_supplier)
    assert len(bq_labels["namespaced_module_type"]) == 63
    assert bq_labels["custom_bq_label"] == labels_util.sanitize_label_value(fqn_inbound)
    assert len(bq_labels["custom_bq_label"]) == 63
    assert bq_labels["env"] == "prod_eu"


def test_get_publish_config_applies_security_column_tags_and_forwards_security():
    """Verifies getPublishConfig enriches columns with bigqueryPolicyTags and forwards security."""
    tag_uri = "projects/p/locations/us/taxonomies/1/policyTags/2"
    config_json = json.dumps(
        {
            "tableName": "account",
            "targetProjectId": "example-proj",
            "targetDatasetId": "sfdc_foundation",
            "isCdc": True,
            "keys": ["Id"],
            "columns": ["Id", "Email", "Phone"],
            "columnDescriptions": {
                "Id": "Primary Key",
                "Email": "Customer Email",
            },
            "security": {
                "columnTags": {"Email": tag_uri},
                "clearedColumnTags": ["Phone"],
                "rowAccessPolicies": [
                    {
                        "name": "sfdc_emea",
                        "grantees": ["group:emea@example.com"],
                        "filterPredicate": "BillingCountry = 'DE'",
                    }
                ],
            },
        }
    )
    output = json.loads(_exec_sfdc_cdc(f"sfdc_cdc.getPublishConfig({config_json})"))
    assert output["columns"]["Id"] == "Primary Key"
    assert output["columns"]["Email"] == {
        "description": "Customer Email",
        "bigqueryPolicyTags": [tag_uri],
    }
    assert output["columns"]["Phone"] == {
        "description": "",
        "bigqueryPolicyTags": [],
    }
    assert output["security"]["rowAccessPolicies"][0]["name"] == "sfdc_emea"
