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

"""Tests for src/dataform_includes/incremental.js (Node unit suite + live BigQuery semantics)."""

import json
import os
import pathlib
import subprocess

import pytest


def test_dataform_incremental_node_suite():
    """Executes the Node.js test suite for incremental.js."""
    current_file = pathlib.Path(__file__).resolve()
    js_test_path = current_file.parent / "test_incremental.js"

    assert js_test_path.exists(), f"Could not find {js_test_path}"

    result = subprocess.run(
        ["node", str(js_test_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        error_output = f"{result.stdout}\n{result.stderr}"
        pytest.fail(f"Node.js incremental test suite failed:\n{error_output}")


def _compile_incremental_sql(
    *,
    columns: list[str],
    options: dict[str, object] | None = None,
    project_vars: dict[str, str] | None = None,
    publish_config: dict[str, object] | None = None,
) -> str:
    """Compiles an incremental.js filter predicate (optionally via publisher.js) using Node."""
    core_dir = pathlib.Path(__file__).resolve().parents[2]
    inc_path = core_dir / "src" / "dataform_includes" / "incremental.js"
    pub_path = core_dir / "src" / "dataform_includes" / "publisher.js"
    node_script = r"""
const incremental = require(process.argv[1]);
const publisher = require(process.argv[2]);
const cfg = JSON.parse(process.argv[3]);

if (cfg.projectVars) {
  global.dataform = { projectConfig: { vars: cfg.projectVars } };
}

const fakeCtx = {
  self: () => "target_tbl",
  incremental: () => true,
  when: (c, a, b = "") => (c ? a : b),
  ref: (...args) => args.join("."),
  dependencies: () => "",
};

let storedQuery = null;
global.publish = () => ({
  query(fn) { storedQuery = fn; return this; },
  preOps() { return this; },
  postOps() { return this; },
});

publisher
  .publish("target_tbl", Object.assign({ type: "incremental" }, cfg.publishConfig || {}))
  .query((c) => incremental.getFilter(c, cfg.columns, cfg.options || {}));

process.stdout.write(JSON.stringify({ filterSql: storedQuery(fakeCtx) }));
"""
    payload = json.dumps(
        {
            "columns": columns,
            "options": options or {},
            "projectVars": project_vars,
            "publishConfig": publish_config or {},
        }
    )
    proc = subprocess.run(
        ["node", "-e", node_script, str(inc_path), str(pub_path), payload],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(proc.stdout)
    assert isinstance(result["filterSql"], str)
    return result["filterSql"]


def test_watermark_override_and_lookback_live_bigquery():
    """Executes compiled BigQuery LEAST clamping, empty-target IF, and NULL parity on BigQuery."""
    bq_project = os.environ.get("CORTEX_BQ_LIVE_TEST_PROJECT", "").strip()
    if not bq_project:
        pytest.skip("Set CORTEX_BQ_LIVE_TEST_PROJECT to execute live BigQuery semantics.")

    from google.cloud import bigquery

    client = bigquery.Client(project=bq_project)
    job_cfg = bigquery.QueryJobConfig(use_query_cache=False)

    def _run_bq_script(
        target_ddl: str,
        filter_sql: str,
        select_body: str,
    ) -> list[dict[str, object]]:
        script = f"BEGIN\n  {target_ddl}\n  {select_body.format(filter_sql=filter_sql)};\nEND;"
        return [dict(row) for row in client.query(script, job_config=job_cfg).result()]

    src_cte = (
        "WITH src_hdr AS ("
        "SELECT 'NULL_DOC' AS doc_id, CAST(NULL AS TIMESTAMP) AS recordstamp "
        "UNION ALL SELECT 'OLD_DOC', TIMESTAMP('2024-06-01 00:00:00+00') "
        "UNION ALL SELECT 'LATE_DOC', TIMESTAMP('2025-11-13 23:50:00+00') "
        "UNION ALL SELECT 'NEW_DOC', TIMESTAMP('2025-11-14 00:40:00+00')"
        ") "
    )

    # (a) Empty target with override or large lookback (e.g., > 1 year) succeeds via IF(MAX IS NULL)
    # and loads all non-NULL rows without underflowing past the NULL sentinel.
    empty_ddl = (
        "CREATE TEMP TABLE target_tbl AS "
        "SELECT ts AS source_last_updated_at FROM UNNEST(ARRAY<TIMESTAMP>[]) AS ts;"
    )
    for empty_wm in ("2025-01-01T00:00:00Z", "1900-01-02T00:00:00Z"):
        empty_rows = _run_bq_script(
            empty_ddl,
            _compile_incremental_sql(
                columns=["h"],
                project_vars={"cortex_watermark_override": empty_wm},
            ),
            f"{src_cte}SELECT h.doc_id FROM src_hdr AS h WHERE {{filter_sql}} ORDER BY h.doc_id",
        )
        assert [r["doc_id"] for r in empty_rows] == ["LATE_DOC", "NEW_DOC", "OLD_DOC"]

    large_lb_rows = _run_bq_script(
        empty_ddl,
        _compile_incremental_sql(columns=["h"], options={"lookbackMinutes": 600000}),
        f"{src_cte}SELECT h.doc_id FROM src_hdr AS h WHERE {{filter_sql}} ORDER BY h.doc_id",
    )
    assert [r["doc_id"] for r in large_lb_rows] == ["LATE_DOC", "NEW_DOC", "OLD_DOC"]

    seeded_ddl = (
        "CREATE TEMP TABLE target_tbl AS "
        "SELECT TIMESTAMP('2025-11-14 00:10:00+00') AS source_last_updated_at;"
    )

    # (b) Quiet/lagging target override ahead of MAX (still in the past) clamps to MAX - 30m.
    quiet_rows = _run_bq_script(
        seeded_ddl,
        _compile_incremental_sql(
            columns=["h"],
            project_vars={"cortex_watermark_override": "2025-11-14T00:20:00Z"},
        ),
        f"{src_cte}SELECT h.doc_id FROM src_hdr AS h WHERE {{filter_sql}} ORDER BY h.doc_id",
    )
    assert [r["doc_id"] for r in quiet_rows] == ["LATE_DOC", "NEW_DOC"]

    # (c) Override inside lookback window (MAX - 30m < wm <= MAX) clamps to MAX - 30m.
    inside_rows = _run_bq_script(
        seeded_ddl,
        _compile_incremental_sql(
            columns=["h"],
            project_vars={"cortex_watermark_override": "2025-11-14T00:00:00Z"},
        ),
        f"{src_cte}SELECT h.doc_id FROM src_hdr AS h WHERE {{filter_sql}} ORDER BY h.doc_id",
    )
    assert [r["doc_id"] for r in inside_rows] == ["LATE_DOC", "NEW_DOC"]

    # (d) Historical override preserves single-column (unwrapped) and multi-column (GREATEST/IFNULL)
    # NULL parity, including when one side of a multi-column join has a NULL timestamp.
    src_itm_cte = (
        f"{src_cte[:-1]}, src_itm AS ("
        "SELECT 'NULL_DOC' AS doc_id, CAST(NULL AS TIMESTAMP) AS recordstamp "
        "UNION ALL SELECT 'OLD_DOC', TIMESTAMP('2024-06-01 00:00:00+00') "
        "UNION ALL SELECT 'LATE_DOC', CAST(NULL AS TIMESTAMP) "
        "UNION ALL SELECT 'NEW_DOC', TIMESTAMP('2025-11-14 00:40:00+00')"
        ") "
    )
    rows = _run_bq_script(
        seeded_ddl,
        _compile_incremental_sql(
            columns=["h"],
            project_vars={"cortex_watermark_override": "1900-01-01 00:00:01+00"},
        ),
        f"{src_cte}SELECT h.doc_id FROM src_hdr AS h WHERE {{filter_sql}} ORDER BY h.doc_id",
    )
    multi_rows = _run_bq_script(
        seeded_ddl,
        _compile_incremental_sql(
            columns=["i", "h"],
            project_vars={"cortex_watermark_override": "1900-01-01 00:00:01+00"},
        ),
        f"{src_itm_cte}SELECT i.doc_id FROM src_itm AS i JOIN src_hdr AS h USING (doc_id) "
        "WHERE {filter_sql} ORDER BY i.doc_id",
    )
    assert [r["doc_id"] for r in rows] == ["LATE_DOC", "NEW_DOC", "OLD_DOC"]
    assert multi_rows == rows

    # (e) Partitioned target with requirePartitionFilter predicate executes cleanly.
    part_ddl = (
        "CREATE TEMP TABLE target_tbl "
        "PARTITION BY DATE(event_ts) AS "
        "SELECT TIMESTAMP('2025-11-14 00:10:00+00') AS event_ts, "
        "TIMESTAMP('2025-11-14 00:10:00+00') AS source_last_updated_at;"
    )
    rpf_filter = _compile_incremental_sql(
        columns=["h"],
        publish_config={
            "bigquery": {"partitionBy": "DATE(event_ts)", "requirePartitionFilter": True}
        },
    )
    assert "WHERE (`event_ts` IS NOT NULL OR `event_ts` IS NULL)" in rpf_filter
    rpf_rows = _run_bq_script(
        part_ddl,
        rpf_filter,
        f"{src_cte}SELECT h.doc_id FROM src_hdr AS h WHERE {{filter_sql}} ORDER BY h.doc_id",
    )
    assert [r["doc_id"] for r in rpf_rows] == ["LATE_DOC", "NEW_DOC"]
