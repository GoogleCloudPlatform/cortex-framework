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

from unittest import mock

import pytest
from cortex.metadata.sap_metadata_provider import BigQueryMetadataProvider
from google.cloud import bigquery

from common.errors import CortexBuildError
from common.metadata.base import MetadataProvider


def test_fetch_with_sap_namespace_logic():
    # Arrange
    mock_client = mock.MagicMock(spec=bigquery.Client)

    # Setup mock query results to avoid exceptions during fetch
    mock_query_job = mock.MagicMock()
    mock_query_job.result.return_value = []
    mock_client.query.return_value = mock_query_job

    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        tables=["/OPT/Z_TABLE", "MARA"],
        client=mock_client,
    )

    # Act
    provider.fetch()

    # Assert
    # Collect all queries executed
    executed_queries = [call.args[0] for call in mock_client.query.call_args_list]
    assert len(executed_queries) > 0, "Queries should have been executed"

    # We expect schema_query, pk_query, and potentially pk_query_upper to be executed.
    schema_query = next((q for q in executed_queries if "INFORMATION_SCHEMA" in q), None)
    assert schema_query is not None
    assert "UPPER(table_name) IN ('/OPT/Z_TABLE', 'MARA')" in schema_query

    pk_query = next((q for q in executed_queries if "dd03l" in q), None)
    assert pk_query is not None

    # Verify that the replace logic for sap naming is in the query
    expected_replace_logic_table = (
        'REPLACE(  IF(SUBSTR(tabname, 1, 1) = "/", SUBSTR(tabname, 2), tabname),  "/",  "_")'
    )
    expected_replace_logic_field = (
        'REPLACE(  IF(SUBSTR(fieldname, 1, 1) = "/", SUBSTR(fieldname, 2), fieldname),  "/",  "_")'
    )

    assert expected_replace_logic_table in pk_query
    assert expected_replace_logic_field in pk_query

    # Check that table filter uses the transformed bq_table_name
    assert f"UPPER({expected_replace_logic_table}) IN ('/OPT/Z_TABLE', 'MARA')" in pk_query


def test_fetch_populates_results_correctly():
    # Arrange
    mock_client = mock.MagicMock(spec=bigquery.Client)

    # Setup mock query results
    def mock_query_side_effect(query):
        mock_job = mock.MagicMock()
        if "INFORMATION_SCHEMA.COLUMNS" in query:
            mock_job.result.return_value = [
                {"table_name": "OPT_Z_TABLE", "column_name": "mandt", "data_type": "STRING"},
                {"table_name": "OPT_Z_TABLE", "column_name": "opt_field", "data_type": "STRING"},
            ]
        elif "dd03l" in query or "DD03L" in query:
            mock_job.result.return_value = [{"tabname": "OPT_Z_TABLE", "fieldname": "mandt"}]
        return mock_job

    mock_client.query.side_effect = mock_query_side_effect

    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        client=mock_client,
    )

    # Act
    provider.fetch()

    # Assert
    columns, pks, types = provider.get_schema_and_keys(
        "test_project", "test_dataset", "OPT_Z_TABLE"
    )
    assert columns == ["mandt", "opt_field"]
    assert pks == ["mandt"]
    assert types == {"mandt": "STRING", "opt_field": "STRING"}


def test_fetch_raises_cortex_build_error_when_dd03l_missing():
    mock_client = mock.MagicMock(spec=bigquery.Client)
    from google.api_core import exceptions as google_exceptions

    def mock_query_side_effect(query):
        mock_job = mock.MagicMock()
        if "INFORMATION_SCHEMA.COLUMNS" in query:
            mock_job.result.return_value = []
            return mock_job
        elif "dd03l" in query or "DD03L" in query:
            raise google_exceptions.NotFound("Table not found")

    mock_client.query.side_effect = mock_query_side_effect

    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        client=mock_client,
    )

    with pytest.raises(
        CortexBuildError, match="Neither lowercase 'dd03l' nor uppercase 'DD03L' tables"
    ):
        provider.fetch()


def test_get_schema_and_keys_raises_cortex_build_error_when_pks_missing():
    mock_client = mock.MagicMock(spec=bigquery.Client)
    mock_job = mock.MagicMock()
    mock_job.result.return_value = []
    mock_client.query.return_value = mock_job

    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        client=mock_client,
    )
    provider.fetch()

    with pytest.raises(CortexBuildError, match="Could not determine primary keys for table"):
        provider.get_schema_and_keys("test_project", "test_dataset", "MARA")


def test_get_schema_and_keys_allows_missing_pks_when_is_cdc_is_false():
    mock_client = mock.MagicMock(spec=bigquery.Client)
    mock_job = mock.MagicMock()
    mock_job.result.return_value = []
    mock_client.query.return_value = mock_job

    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        client=mock_client,
    )
    provider.fetch()

    # Should not raise error when is_cdc=False
    columns, pks, column_types = provider.get_schema_and_keys(
        "test_project", "test_dataset", "MARA", is_cdc=False
    )
    assert pks == []


def test_fetch_with_table_mapping_and_sap_table_name():
    mock_client = mock.MagicMock(spec=bigquery.Client)

    def mock_query_side_effect(query):
        mock_job = mock.MagicMock()
        if "INFORMATION_SCHEMA.COLUMNS" in query:
            assert "'RAW_BKPF'" in query
            assert "'BKPF'" not in query
            mock_job.result.return_value = [
                {"table_name": "RAW_BKPF", "column_name": "mandt", "data_type": "STRING"},
                {"table_name": "RAW_BKPF", "column_name": "bukrs", "data_type": "STRING"},
                {"table_name": "RAW_BKPF", "column_name": "belnr", "data_type": "STRING"},
                {"table_name": "RAW_BKPF", "column_name": "gjahr", "data_type": "STRING"},
            ]
        elif "dd03l" in query or "DD03L" in query:
            assert "'BKPF'" in query
            mock_job.result.return_value = [
                {"tabname": "BKPF", "fieldname": "mandt"},
                {"tabname": "BKPF", "fieldname": "bukrs"},
                {"tabname": "BKPF", "fieldname": "belnr"},
                {"tabname": "BKPF", "fieldname": "gjahr"},
            ]
        return mock_job

    mock_client.query.side_effect = mock_query_side_effect

    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        tables=[("raw_bkpf", "bkpf")],
        client=mock_client,
    )
    provider.fetch()

    columns, pks, column_types = provider.get_schema_and_keys(
        "test_project", "test_dataset", "raw_bkpf"
    )
    assert columns == ["mandt", "bukrs", "belnr", "gjahr"]
    assert pks == ["mandt", "bukrs", "belnr", "gjahr"]
    assert column_types["mandt"] == "STRING"


def test_bigquery_metadata_provider_inherits_from_common_base():
    mock_client = mock.MagicMock(spec=bigquery.Client)
    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        client=mock_client,
    )
    assert isinstance(provider, MetadataProvider)
    assert issubclass(BigQueryMetadataProvider, MetadataProvider)


def _dd03l_schema_rows(columns: list[str]) -> list[dict[str, str]]:
    return [{"table_name": "dd03l", "column_name": c, "data_type": "STRING"} for c in columns]


def _fetch_queries(
    schema_rows: list[dict[str, str]], pk_rows: list[dict[str, object]] | None = None
) -> tuple[list[str], BigQueryMetadataProvider]:
    mock_client = mock.MagicMock(spec=bigquery.Client)

    def mock_query_side_effect(query):
        mock_job = mock.MagicMock()
        mock_job.result.return_value = (
            schema_rows if "INFORMATION_SCHEMA" in query else (pk_rows or [])
        )
        return mock_job

    mock_client.query.side_effect = mock_query_side_effect
    provider = BigQueryMetadataProvider(
        project_id="test_project",
        dataset_id="test_dataset",
        tables=["MARA"],
        client=mock_client,
    )
    provider.fetch()
    return [call.args[0] for call in mock_client.query.call_args_list], provider


def test_fetch_probes_dd03l_columns_in_the_single_schema_query():
    queries, provider = _fetch_queries(
        [{"table_name": "MARA", "column_name": "mandt", "data_type": "STRING"}]
        + _dd03l_schema_rows(["TABNAME", "FIELDNAME", "KEYFLAG", "RECORDSTAMP"])
    )

    schema_queries = [q for q in queries if "INFORMATION_SCHEMA" in q]
    assert len(schema_queries) == 1
    assert "UPPER(table_name) IN ('MARA') OR UPPER(table_name) = 'DD03L'" in schema_queries[0]
    assert provider.dd03l_columns == {"tabname", "fieldname", "keyflag", "recordstamp"}
    # DD03L is only probed, not exposed as a source table.
    assert list(provider.table_columns) == ["MARA"]


def test_fetch_reads_latest_active_non_deleted_dd03l_state_for_cdc_replicas():
    queries, _ = _fetch_queries(
        _dd03l_schema_rows(
            [
                "tabname",
                "fieldname",
                "as4local",
                "as4vers",
                "position",
                "keyflag",
                "operation_flag",
                "is_deleted",
                "recordstamp",
            ]
        )
    )
    pk_query = next(q for q in queries if "dd03l" in q)

    assert "as4local = 'A'" in pk_query
    assert "IFNULL(NULLIF(TRIM(as4vers), ''), '0000') = '0000'" in pk_query
    assert "NOT STARTS_WITH(fieldname, '.')" in pk_query
    assert (
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY tabname, fieldname, as4local,"
        " IFNULL(NULLIF(TRIM(as4vers), ''), '0000'), position"
        " ORDER BY recordstamp DESC, IF(IFNULL(operation_flag, '') = 'D', 0, 1) DESC,"
        " IF(IFNULL(is_deleted, FALSE), 0, 1) DESC,"
        " CASE IFNULL(operation_flag, '') WHEN 'U' THEN 3 WHEN 'I' THEN 2 WHEN 'L' THEN 1"
        " ELSE 0 END DESC) = 1"
    ) in pk_query
    # Key and delete filters run after the dedup (SLT delete records have a blank KEYFLAG).
    outer = pk_query[pk_query.index("QUALIFY") :]
    assert "(keyflag = 'X' OR keyflag = 'TRUE')" in outer
    assert "IFNULL(operation_flag, '') != 'D'" in outer
    assert "NOT IFNULL(is_deleted, FALSE)" in outer
    assert "GROUP BY 1, 2\nORDER BY 1, MIN(SAFE_CAST(position AS INT64)), 2" in pk_query


def test_fetch_does_not_reference_missing_replication_columns_for_snapshot_dd03l():
    queries, _ = _fetch_queries(
        _dd03l_schema_rows(["tabname", "fieldname", "as4local", "as4vers", "position", "keyflag"])
    )
    pk_query = next(q for q in queries if "dd03l" in q)

    assert "as4local = 'A'" in pk_query
    for column in ("recordstamp", "operation_flag", "is_deleted", "QUALIFY"):
        assert column not in pk_query


def test_fetch_without_probed_dd03l_columns_uses_only_mandatory_columns():
    queries, _ = _fetch_queries([])
    pk_query = next(q for q in queries if "dd03l" in q)

    assert pk_query.startswith("SELECT DISTINCT bq_tabname AS tabname, bq_fieldname AS fieldname")
    for column in (
        "as4local",
        "as4vers",
        "position",
        "recordstamp",
        "operation_flag",
        "is_deleted",
    ):
        assert column not in pk_query


_CDC_DD03L_COLUMNS = [
    "tabname",
    "fieldname",
    "as4local",
    "as4vers",
    "position",
    "keyflag",
    "operation_flag",
    "is_deleted",
    "recordstamp",
]


def test_fetch_uses_the_columns_of_the_queried_dd03l_casing_only():
    # BigQuery table names are case-sensitive: a snapshot 'dd03l' and a CDC 'DD03L' can both
    # exist. Their columns must not be merged into one query.
    schema_rows = _dd03l_schema_rows(["tabname", "fieldname", "keyflag", "position"]) + [
        {"table_name": "DD03L", "column_name": c, "data_type": "STRING"} for c in _CDC_DD03L_COLUMNS
    ]
    queries, provider = _fetch_queries(schema_rows)
    pk_queries = [q for q in queries if "INFORMATION_SCHEMA" not in q]

    assert len(pk_queries) == 1
    assert "`test_project.test_dataset.dd03l`" in pk_queries[0]
    for column in ("recordstamp", "operation_flag", "is_deleted", "as4local"):
        assert column not in pk_queries[0]
    assert provider.dd03l_columns == {"tabname", "fieldname", "keyflag", "position"}


def test_fetch_queries_the_probed_uppercase_dd03l_directly():
    schema_rows = [
        {"table_name": "DD03L", "column_name": c, "data_type": "STRING"} for c in _CDC_DD03L_COLUMNS
    ]
    queries, _ = _fetch_queries(schema_rows)
    pk_queries = [q for q in queries if "INFORMATION_SCHEMA" not in q]

    assert len(pk_queries) == 1
    assert "`test_project.test_dataset.DD03L`" in pk_queries[0]
    assert "QUALIFY" in pk_queries[0]


def test_fetch_reads_dd03l_columns_from_table_metadata_when_schema_query_fails(caplog):
    from google.api_core import exceptions as google_exceptions

    mock_client = mock.MagicMock(spec=bigquery.Client)
    queries = []

    def mock_query_side_effect(query):
        queries.append(query)
        if "INFORMATION_SCHEMA" in query:
            raise google_exceptions.Forbidden("denied")
        mock_job = mock.MagicMock()
        mock_job.result.return_value = []
        return mock_job

    def mock_get_table(table_ref):
        if table_ref.endswith(".dd03l"):
            raise google_exceptions.NotFound("dd03l")
        table = mock.MagicMock()
        table.schema = [bigquery.SchemaField(c.upper(), "STRING") for c in _CDC_DD03L_COLUMNS]
        return table

    mock_client.query.side_effect = mock_query_side_effect
    mock_client.get_table.side_effect = mock_get_table
    provider = BigQueryMetadataProvider(
        project_id="test_project", dataset_id="test_dataset", tables=["MARA"], client=mock_client
    )
    provider.fetch()

    pk_queries = [q for q in queries if "INFORMATION_SCHEMA" not in q]
    assert len(pk_queries) == 1
    assert "`test_project.test_dataset.DD03L`" in pk_queries[0]
    assert "QUALIFY" in pk_queries[0]
    assert provider.dd03l_columns == set(_CDC_DD03L_COLUMNS)
    assert "Could not determine the DD03L columns" not in caplog.text


def test_fetch_warns_when_dd03l_columns_cannot_be_determined(caplog):
    from google.api_core import exceptions as google_exceptions

    mock_client = mock.MagicMock(spec=bigquery.Client)

    def mock_query_side_effect(query):
        if "INFORMATION_SCHEMA" in query:
            raise google_exceptions.Forbidden("denied")
        mock_job = mock.MagicMock()
        mock_job.result.return_value = []
        return mock_job

    mock_client.query.side_effect = mock_query_side_effect
    mock_client.get_table.side_effect = google_exceptions.Forbidden("denied")
    provider = BigQueryMetadataProvider(
        project_id="test_project", dataset_id="test_dataset", tables=["MARA"], client=mock_client
    )
    with caplog.at_level("WARNING"):
        provider.fetch()

    assert "Could not determine the DD03L columns in test_project.test_dataset" in caplog.text


def test_fetch_populates_key_field_metadata_and_returns_none_without_datatype():
    # Case 1: DD03L includes datatype and leng -> get_key_field_metadata populates DDIC map.
    schema_with_meta = _dd03l_schema_rows(_CDC_DD03L_COLUMNS + ["datatype", "leng"]) + [
        {"table_name": "T009B", "column_name": "bdatj", "data_type": "STRING"},
    ]
    queries, provider = _fetch_queries(
        schema_with_meta,
        pk_rows=[{"tabname": "T009B", "fieldname": "BDATJ", "datatype": "NUMC", "leng": 4}],
    )
    pk_query = next(q for q in queries if "INFORMATION_SCHEMA" not in q)
    assert "MAX(datatype) AS datatype" in pk_query
    assert "MAX(SAFE_CAST(leng AS INT64)) AS leng" in pk_query
    assert provider.get_key_field_metadata("t009b") == {"bdatj": {"datatype": "NUMC", "length": 4}}

    # Case 2: Stripped DD03L without datatype/leng -> get_key_field_metadata returns None.
    schema_without_meta = _dd03l_schema_rows(_CDC_DD03L_COLUMNS) + [
        {"table_name": "T009B", "column_name": "bdatj", "data_type": "STRING"},
    ]
    _, provider_no_meta = _fetch_queries(
        schema_without_meta,
        pk_rows=[{"tabname": "T009B", "fieldname": "BDATJ"}],
    )
    assert provider_no_meta.get_key_field_metadata("t009b") is None
