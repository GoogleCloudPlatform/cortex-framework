```python
import logging
import os
import pathlib
import re
from unittest.mock import patch
import pytest

from common.services.config_loader import ConfigLoader
from common.services.ephemeral_workspace import EphemeralDistWorkspace
from common.services.dataform_compiler import DataformCompiler
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder

logger = logging.getLogger(__name__)

# Replace '<target_table_name>' with the expected physical table name (e.g. customers or deliveries)
TARGET_TABLE_NAME = "<target_table_name>"

# Config file path decided with the user (e.g. <config_path> or custom path)
CONFIG_FILE_PATH = "<config_path>"

# Source of the product: "sap", "sfdc", "bdc" or "custom". Drives the source-specific checks below.
SOURCE = "<sap|sfdc|bdc|custom>"

# Expected Dataform action type: "incremental" (default for sap/sfdc/custom), "table", or "view" (BDC).
# When Row- or Column-Level Security (`data.security` in the config) governs the table, Cortex compiles
# the "table" / "incremental" model as a Dataform `operation` (hasOutput) instead; the checks below accept
# that automatically, so keep the logical type here.
EXPECTED_TYPE = "<incremental|table|view>"

# Expected uniqueKeys passed to getPublishConfig, in order (the product grain). Empty for views.
# e.g. ["client_mandt", "customer_number_kunnr"] for SAP, ["account_id"] for Salesforce
EXPECTED_UNIQUE_KEY = ["<key_column_1>", "<key_column_2>"]


class _OfflineMetadataProvider:
    """Stands in for the SAP and Salesforce foundation metadata providers so the build never queries BigQuery."""

    def get_schema_and_keys(self, _project_id, _dataset_id, table, *, is_cdc=True, sap_table=None, keys_override=None):
        del table, is_cdc
        if sap_table is None:  # Only the SAP builder passes sap_table; everything else gets a Salesforce schema.
            types = {"Id": "STRING", "SystemModstamp": "TIMESTAMP", "IsDeleted": "BOOL"}
            return list(types), list(keys_override or ["Id"]), types
        types = {"mandt": "STRING", "test_key": "STRING", "recordstamp": "TIMESTAMP", "operation_flag": "STRING", "is_deleted": "BOOL"}
        return list(types), list(keys_override or ["mandt", "test_key"]), types

    def get_watermark_column(self, _table):
        return "SystemModstamp"


@pytest.fixture(scope="module")
def compiled_manifest_and_query():
    """Compiles the active configuration file in an ephemeral workspace to extract the target query."""
    config_env = os.environ.get("CORTEX_CONFIG")
    config_path = pathlib.Path(config_env if config_env else CONFIG_FILE_PATH)
    if not config_path.exists():
        pytest.skip(f"Configuration file not found at: {config_path}")

    workspace, validation_errors = ConfigLoader.load_and_resolve(config_path)
    if workspace is None:
        pytest.skip(f"Config validation failed for '{config_path}': {validation_errors}")

    # Governed (RLS/CLS) tables compile as Dataform operations instead of table/incremental models.
    config_data = getattr(workspace.global_config, "data", None)
    security_enabled = getattr(config_data, "security", None) is not None

    offline_provider = _OfflineMetadataProvider()
    with (
        patch(
            "cortex.builders.sap_foundation_builder.SapDataFoundationBuilder.create_metadata_provider",
            return_value=offline_provider,
        ),
        patch(
            "cortex.builders.sfdc_foundation_builder.SfdcFoundationBuilder.create_metadata_provider",
            return_value=offline_provider,
        ),
        patch("common.services.dataform_workspace_builder.google.auth.default", return_value=(None, "dummy_project")),
        patch("common.services.telemetry.telemetry_logger.EventLogger"),
        patch("common.clients.lakehouse.BigLakeDeltaSharingClient"),
        patch("common.clients.bq.bigquery.BigQueryManager"),
        patch("common.clients.resource_manager.ResourceManagerClient"),
        EphemeralDistWorkspace(workspace_root=config_path.parent.parent) as temp_dist,
    ):
        builder = DataformWorkspaceBuilder(workspace=workspace, output_dir=temp_dist)
        if not builder.build():
            pytest.fail("Dataform workspace build failed.")

        graph = DataformCompiler.compile(temp_dist)

        target_action = None
        for action in graph.get_all_actions():
            if action.target.name == TARGET_TABLE_NAME or action.name == TARGET_TABLE_NAME:
                target_action = action
                break

        assert target_action is not None, f"Model '{TARGET_TABLE_NAME}' not found in compiled workspace manifest."
        return graph, target_action.query.upper(), target_action.file_name, target_action, security_enabled


def _is_governed_operation(action, security_enabled):
    """True when a table/incremental model was compiled as a security-governed Dataform operation."""
    return security_enabled and action.type == "operation" and action.has_output and EXPECTED_TYPE in ("incremental", "table")


def test_target_model_compiled(compiled_manifest_and_query):
    """1. Verifies that the model compiles with the expected materialization type."""
    graph, query_upper, file_name, action, security_enabled = compiled_manifest_and_query
    assert len(query_upper) > 0, f"Compiled query of {file_name} is empty"
    if _is_governed_operation(action, security_enabled):
        logger.info("%s is governed by data.security and compiled as a Dataform operation (expected %s)", file_name, EXPECTED_TYPE)
    else:
        assert action.type == EXPECTED_TYPE, f"Expected type '{EXPECTED_TYPE}', got '{action.type}' in {file_name}"
    if SOURCE == "bdc":
        assert action.type == "view", "SAP BDC products must be materialized as views"


def test_projected_schema_columns(compiled_manifest_and_query):
    """2. Verifies that all expected business columns and mandatory audit columns exist."""
    graph, query_upper, file_name, action, _ = compiled_manifest_and_query

    # Assert mandatory audit columns exist
    assert "SOURCE_LAST_UPDATED_AT" in query_upper, f"Mandatory audit column 'source_last_updated_at' missing from {file_name}"
    assert "BQ_LOADED_AT" in query_upper, f"Mandatory audit column 'bq_loaded_at' missing from {file_name}"
    
    # Assert key business columns (customize for the specific product)
    # assert "CUSTOMER_NUMBER_KUNNR" in query_upper


def test_unique_key_grain_and_client_isolation(compiled_manifest_and_query):
    """3. Verifies the compiled uniqueKey (entity grain) and client isolation for SAP."""
    graph, query_upper, file_name, action, security_enabled = compiled_manifest_and_query

    if action.type == "incremental":
        assert action.unique_key == EXPECTED_UNIQUE_KEY, (
            f"uniqueKey {action.unique_key} does not match the expected grain {EXPECTED_UNIQUE_KEY} in {file_name}"
        )
        for key in action.unique_key:
            assert re.search(rf"\b{key.upper()}\b", query_upper), (
                f"uniqueKey column '{key}' is not projected in {file_name}"
            )
    elif _is_governed_operation(action, security_enabled) and EXPECTED_TYPE == "incremental":
        # A governed operation carries no uniqueKey metadata; the MERGE script must still use every key column.
        for key in EXPECTED_UNIQUE_KEY:
            assert re.search(rf"\b{key.upper()}\b", query_upper), (
                f"uniqueKey column '{key}' is not projected in the governed operation {file_name}"
            )

    if SOURCE == "sap":
        # Client isolation: the client column (client_mandt / client_rclnt) is part of the key
        expected_keys = action.unique_key if action.type == "incremental" else EXPECTED_UNIQUE_KEY
        assert any(k.startswith("client_") for k in expected_keys) or EXPECTED_TYPE != "incremental", (
            f"SAP client column (client_mandt / client_rclnt) missing from uniqueKey in {file_name}"
        )
        assert "CLIENT_" in query_upper, f"SAP client column not projected in {file_name}"


def test_source_joins_and_filters(compiled_manifest_and_query):
    """4. Verifies source foundation joins and source quirks (_dataaging)."""
    graph, query_upper, file_name, action, _ = compiled_manifest_and_query

    # Assert source foundation tables are read (customize for the specific product)
    # dependency_names = {t.name.lower() for t in action.dependency_targets}
    # assert {"kna1", "adrc"} <= dependency_names

    if SOURCE == "sap":
        assert "_DATAAGING" not in query_upper, f"Quirk column '_dataaging' must be excluded from {file_name}"


def test_documentation_and_erd_diagram_exist(compiled_manifest_and_query):
    """5. Verifies that product documentation README.md and ER diagram exist."""
    graph, query_upper, file_name, action, _ = compiled_manifest_and_query

    # Locate data product directory under src/data_modules/
    matching_dirs = list(pathlib.Path("src/data_modules").glob(f"**/{TARGET_TABLE_NAME}"))
    if not matching_dirs:
        matching_files = list(pathlib.Path("src/data_modules").glob(f"**/{TARGET_TABLE_NAME}.js"))
        if matching_files:
            matching_dirs = [matching_files[0].parent.parent]

    assert len(matching_dirs) > 0, f"Data product directory for '{TARGET_TABLE_NAME}' not found under src/data_modules/"
    p_dir = matching_dirs[0]

    readme = p_dir / "README.md"
    assert readme.exists(), f"Mandatory documentation file '{readme}' is missing."
    assert readme.stat().st_size > 0, f"Documentation file '{readme}' cannot be empty."

    # Verify ER diagram exists (.mmd, _erd.md, or embedded ```mermaid block inside README.md)
    erd_files = list(p_dir.glob("*.mmd")) + list(p_dir.glob("*erd*.md"))
    has_embedded_erd = "```mermaid" in readme.read_text(encoding="utf-8") if readme.exists() else False
    assert len(erd_files) > 0 or has_embedded_erd, (
        f"ER diagram missing in '{p_dir}'. Expected an .mmd file, _erd.md file, or embedded ```mermaid block in README.md."
    )
```

> [!IMPORTANT]
> **Next step:** once these tests pass, read `.agents/skills/validate_data_product/SKILL.md` and its `assets/validation_report_template.md`, and run the full gate before any completion report.
