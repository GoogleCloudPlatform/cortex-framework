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

"""End-to-end build integration tests for the SFDC Data Foundation."""

from __future__ import annotations

import pathlib
import subprocess
from typing import Any
from unittest import mock

import pytest

from common.schemas.config_schema import GlobalConfig
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.workspace_resolver import WorkspaceResolver


@pytest.fixture
def mock_sfdc_config_dict() -> dict[str, Any]:
    return {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sfdc_raw", "projectId": "test-proj", "datasetId": "sfdc_raw_ds"},
                {
                    "id": "sfdc_foundation",
                    "projectId": "test-proj",
                    "datasetId": "sfdc_cdc_ds",
                },
            ],
            "namespaces": [{"name": "cortex"}],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sfdc_core",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "sfdc_raw",
                        "dataTargetId": "sfdc_foundation",
                        "enabled": True,
                        "inlineTableSettings": [
                            {
                                "source": {"tableName": "Account", "isCdc": True},
                                "target": {"clusterDetails": {"columns": ["Id"]}},
                            },
                            {
                                "source": {"tableName": "RecordType", "isCdc": False},
                            },
                        ],
                    }
                ],
                "product": [],
            },
        },
    }


def test_sfdc_e2e_build_internal_mode(
    tmp_path: pathlib.Path, mock_sfdc_config_dict: dict[str, Any]
) -> None:
    """Verifies end-to-end cortex-build with SFDC Foundation in internal mode."""
    output_dir = tmp_path / "dist"
    global_config = GlobalConfig.model_validate(mock_sfdc_config_dict)
    workspace = WorkspaceResolver.resolve(global_config, config_dir=tmp_path)

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.side_effect = lambda proj, ds, tbl, **kw: (
        ["Id", "Name", "SystemModstamp", "IsDeleted"],
        ["Id"] if kw.get("is_cdc", True) else [],
        {
            "Id": "STRING",
            "Name": "STRING",
            "SystemModstamp": "TIMESTAMP",
            "IsDeleted": "BOOLEAN",
        },
    )
    mock_provider.get_watermark_column.return_value = "SystemModstamp"

    with (
        mock.patch(
            "cortex.metadata.sfdc_metadata_provider.SfdcMetadataProvider",
            return_value=mock_provider,
        ),
        mock.patch("google.cloud.bigquery.Client"),
    ):
        builder = DataformWorkspaceBuilder(
            workspace=workspace,
            output_dir=output_dir,
            write_credentials=False,
        )
        assert builder.build() is True

    # 1. Namespace-level includes staged for active `cortex` namespace + core dataform_includes
    assert (output_dir / "includes" / "sfdc_cdc.js").exists()
    assert (output_dir / "includes" / "date.js").exists()
    assert (output_dir / "includes" / "sql_helper.js").exists()
    assert (output_dir / "includes" / "sap_cdc.js").exists()
    assert (output_dir / "includes" / "currency.js").exists()

    # 2. Definitions generated for configured tables
    definitions_dir = output_dir / "definitions" / "cortex" / "sfdc" / "foundations" / "sfdc_core"
    assert definitions_dir.exists()
    assert (definitions_dir / "account.js").exists()
    assert (definitions_dir / "record_type.js").exists()

    # 3. Verify Account JS contents
    account_js = (definitions_dir / "account.js").read_text(encoding="utf-8")
    assert 'publish(\n  "account"' in account_js
    assert "sfdc_cdc.getPublishConfig" in account_js
    assert "sfdc_cdc.generateFoundationQuery" in account_js
    assert '"Id"' in account_js
    assert "removeIsDeleted" not in account_js
    assert ".postOps" not in account_js
    assert "generatePostOps" not in account_js

    # 4. Sources registered in definitions/sources/
    sources_file = output_dir / "definitions" / "sources" / "test-proj_sfdc_raw_ds_sources.js"
    assert sources_file.exists()
    sources_js = sources_file.read_text(encoding="utf-8")
    assert 'declare({\n  database: "test-proj"' in sources_js
    assert 'schema: "sfdc_raw_ds"' in sources_js
    assert 'name: "Account"' in sources_js

    # 5. Syntax validation via Node if available
    node_res = subprocess.run(
        ["node", "-c", str(definitions_dir / "account.js")],
        capture_output=True,
        text=True,
    )
    assert node_res.returncode == 0, f"Syntax error in account.js: {node_res.stderr}"


def test_sfdc_e2e_build_external_mode(
    tmp_path: pathlib.Path, mock_sfdc_config_dict: dict[str, Any]
) -> None:
    """Verifies end-to-end cortex-build with SFDC Foundation in external mode."""
    output_dir = tmp_path / "dist"
    mock_sfdc_config_dict["data"]["modules"]["foundation"][0]["external"] = True
    mock_sfdc_config_dict["data"]["modules"]["foundation"][0]["dataTargetId"] = None
    global_config = GlobalConfig.model_validate(mock_sfdc_config_dict)
    workspace = WorkspaceResolver.resolve(global_config, config_dir=tmp_path)

    with mock.patch("google.cloud.bigquery.Client"):
        builder = DataformWorkspaceBuilder(
            workspace=workspace,
            output_dir=output_dir,
            write_credentials=False,
        )
        assert builder.build() is True

    # In external mode, no foundation models (.js files) should be generated
    definitions_dir = output_dir / "definitions" / "cortex" / "sfdc" / "foundations" / "sfdc_core"
    assert not definitions_dir.exists() or not list(definitions_dir.glob("*.js"))

    # But sources.js should declare the external source tables
    sources_file = output_dir / "definitions" / "sources" / "test-proj_sfdc_raw_ds_sources.js"
    assert sources_file.exists()
    sources_js = sources_file.read_text(encoding="utf-8")
    assert 'name: "Account"' in sources_js
    assert 'name: "RecordType"' in sources_js


def test_sfdc_and_sap_mixed_build(tmp_path: pathlib.Path) -> None:
    """Verifies that enabling both SAP and SFDC includes both sets of macros."""
    output_dir = tmp_path / "dist"
    mixed_config = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "p", "datasetId": "raw_sap"},
                {"id": "sap_cdc", "projectId": "p", "datasetId": "cdc_sap"},
                {"id": "sfdc_raw", "projectId": "p", "datasetId": "raw_sfdc"},
                {"id": "sfdc_cdc", "projectId": "p", "datasetId": "cdc_sfdc"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_core",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_cdc",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        "inlineTableSettings": {
                            "s4": [{"source": {"tableName": "tcurc"}}],
                        },
                    },
                    {
                        "moduleId": "sfdc_core",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "sfdc_raw",
                        "dataTargetId": "sfdc_cdc",
                        "inlineTableSettings": [
                            {"source": {"tableName": "Account"}},
                        ],
                    },
                ],
                "product": [],
            },
        },
    }

    global_config = GlobalConfig.model_validate(mixed_config)
    workspace = WorkspaceResolver.resolve(global_config, config_dir=tmp_path)
    builder = DataformWorkspaceBuilder(
        workspace=workspace,
        output_dir=output_dir,
        write_credentials=False,
    )
    builder._prepare_workspace_and_stage_includes()

    # Both includes must be present
    assert (output_dir / "includes" / "sap_cdc.js").exists()
    assert (output_dir / "includes" / "sfdc_cdc.js").exists()
    assert (output_dir / "includes" / "date.js").exists()
