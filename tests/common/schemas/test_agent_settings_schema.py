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

"""Unit tests for Conversational Analytics schemas and ConfigLoader integration."""

import pathlib

import pytest
from pydantic import ValidationError

from common.schemas.agent_settings_schema import (
    MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
    AgentDataProductConfig,
    AgentOptionsConfig,
    AgentSettingsModel,
    GoldenQueryConfig,
    QueryParameterConfig,
    SchemaRelationshipConfig,
)
from common.schemas.config_schema import AgentConfig, GlobalConversationalAnalyticsConfig
from common.services.config_loader import ConfigLoader


def test_query_parameter_config_valid() -> None:
    param = QueryParameterConfig.model_validate(
        {
            "name": "start_date",
            "dataType": "date",
            "description": "Start date filter",
        }
    )
    assert param.name == "start_date"
    assert param.data_type == "DATE"
    assert param.description == "Start date filter"


def test_query_parameter_config_invalid_name_or_type() -> None:
    with pytest.raises(ValidationError, match="Invalid query parameter name"):
        QueryParameterConfig.model_validate({"name": "@country", "dataType": "STRING"})

    with pytest.raises(ValidationError, match="Unsupported parameter dataType"):
        QueryParameterConfig.model_validate({"name": "country", "dataType": "VARCHAR"})


def test_golden_query_sql_exclusivity() -> None:
    with pytest.raises(ValidationError, match="Cannot specify both 'sql' and 'inlineSql'"):
        GoldenQueryConfig.model_validate(
            {
                "question": "Top customers?",
                "sql": "queries/top.sql",
                "inlineSql": "SELECT 1",
            }
        )

    with pytest.raises(ValidationError, match="Must specify either 'sql' or 'inlineSql'"):
        GoldenQueryConfig.model_validate({"question": "Top customers?"})


def test_schema_relationship_column_count_mismatch() -> None:
    with pytest.raises(ValidationError, match="same number of columns"):
        SchemaRelationshipConfig.model_validate(
            {
                "leftTable": {
                    "dataProduct": "customers",
                    "table": "customers",
                    "columns": ["client_mandt", "address_adrnr"],
                },
                "rightTable": {
                    "dataProduct": "addresses",
                    "table": "addresses",
                    "columns": ["client_client"],
                },
            }
        )


def test_agent_options_max_billed_bytes_bounds() -> None:
    opts = AgentOptionsConfig.model_validate(
        {
            "enablePythonAnalysis": True,
            "maxBilledBytes": MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
        }
    )
    assert opts.enable_python_analysis is True
    assert opts.max_billed_bytes == MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES

    with pytest.raises(ValidationError):
        AgentOptionsConfig.model_validate(
            {"maxBilledBytes": MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES + 1}
        )


def test_agent_data_product_empty_include_tables() -> None:
    with pytest.raises(ValidationError, match="includeTables cannot be an empty list"):
        AgentDataProductConfig.model_validate({"id": "customers", "includeTables": []})


def test_agent_settings_system_instruction_exclusivity() -> None:
    with pytest.raises(
        ValidationError,
        match="Cannot specify both 'systemInstruction' and 'inlineSystemInstruction'",
    ):
        AgentSettingsModel.model_validate(
            {
                "displayName": "Agent",
                "description": "Desc",
                "dataProducts": [{"id": "customers"}],
                "systemInstruction": "system_instruction.md",
                "inlineSystemInstruction": "Inline prompt",
            }
        )


def test_agent_settings_labels_validation() -> None:
    model = AgentSettingsModel.model_validate(
        {
            "displayName": "Agent",
            "description": "Desc",
            "labels": {"domain": "sap", "cost_center": "cc-100", "empty_val": ""},
            "dataProducts": [{"id": "customers"}],
        }
    )
    assert model.labels == {"domain": "sap", "cost_center": "cc-100", "empty_val": ""}

    with pytest.raises(ValidationError, match="Invalid label key"):
        AgentSettingsModel.model_validate(
            {
                "displayName": "Agent",
                "description": "Desc",
                "labels": {"InvalidKey": "val"},
                "dataProducts": [{"id": "customers"}],
            }
        )

    with pytest.raises(ValidationError, match="Invalid label value"):
        AgentSettingsModel.model_validate(
            {
                "displayName": "Agent",
                "description": "Desc",
                "labels": {"domain": "SAP Uppercase"},
                "dataProducts": [{"id": "customers"}],
            }
        )

    with pytest.raises(ValidationError, match="cannot exceed 63 key-value pairs"):
        AgentSettingsModel.model_validate(
            {
                "displayName": "Agent",
                "description": "Desc",
                "labels": {f"k{i}": "v" for i in range(64)},
                "dataProducts": [{"id": "customers"}],
            }
        )


def test_agent_config_id_and_exclusivity() -> None:
    with pytest.raises(ValidationError, match="Invalid agentId"):
        AgentConfig.model_validate(
            {
                "agentId": "Invalid_Agent_ID",
                "displayName": "Test",
                "agentSettings": "agent_settings.yaml",
            }
        )

    with pytest.raises(
        ValidationError, match="Cannot specify both 'agentSettings' and 'inlineAgentSettings'"
    ):
        AgentConfig.model_validate(
            {
                "agentId": "valid-agent",
                "displayName": "Test",
                "agentSettings": "agent_settings.yaml",
                "inlineAgentSettings": {
                    "description": "Desc",
                    "dataProducts": [{"id": "customers"}],
                },
            }
        )

    with pytest.raises(ValidationError, match="must specify 'displayName'"):
        AgentConfig.model_validate(
            {
                "agentId": "valid-agent",
                "inlineAgentSettings": {
                    "description": "Desc",
                    "dataProducts": [{"id": "customers"}],
                },
            }
        )

    cfg_default = AgentConfig.model_validate(
        {
            "agentId": "valid-agent",
            "agentSettings": "agent_settings.yaml",
        }
    )
    assert cfg_default.context_version.value == "published"

    cfg_staging = AgentConfig.model_validate(
        {
            "agentId": "valid-agent",
            "contextVersion": "staging",
            "agentSettings": "agent_settings.yaml",
        }
    )
    assert cfg_staging.context_version.value == "staging"


def test_global_conversational_analytics_config_location() -> None:
    default_cfg = GlobalConversationalAnalyticsConfig.model_validate({"enabled": True})
    assert default_cfg.location is None

    us_cfg = GlobalConversationalAnalyticsConfig.model_validate({"enabled": True, "location": "US"})
    assert us_cfg.location == "us"

    eu_cfg = GlobalConversationalAnalyticsConfig.model_validate({"enabled": True, "location": "EU"})
    assert eu_cfg.location == "eu"

    regional_cfg = GlobalConversationalAnalyticsConfig.model_validate(
        {"enabled": True, "location": "us-east4"}
    )
    assert regional_cfg.location == "us-east4"

    with pytest.raises(ValidationError, match="Invalid conversationalAnalytics location"):
        GlobalConversationalAnalyticsConfig.model_validate(
            {"enabled": True, "location": "us/central1"}
        )

    with pytest.raises(ValidationError, match="Invalid conversationalAnalytics location"):
        GlobalConversationalAnalyticsConfig.model_validate(
            {"enabled": True, "location": "-invalid-"}
        )


def test_config_loader_with_external_and_inline_agent_settings(tmp_path: pathlib.Path) -> None:
    queries_dir = tmp_path / "queries"
    queries_dir.mkdir()
    (tmp_path / "system_instruction.md").write_text("Always filter by client_mandt = '100'.")
    (queries_dir / "q1.sql").write_text(
        "SELECT customer_number_kunnr FROM "
        "`{sap_s4_customers.project_id}.{sap_s4_customers.dataset_id}.customers`"
    )
    (tmp_path / "agent_settings.yaml").write_text(
        """
displayName: "Template Default Display Name"
description: "Template agent description"
dataProducts:
  - id: sap_s4_customers
    includeTables:
      - customers
systemInstruction: "system_instruction.md"
goldenQueries:
  - question: "List customers"
    sql: "queries/q1.sql"
"""
    )

    raw_config = {
        "buildEnvironment": {"buildProjectId": "test-proj"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw", "projectId": "test-proj", "datasetId": "raw_ds"},
                {"id": "cdc", "projectId": "test-proj", "datasetId": "cdc_ds"},
                {"id": "prod", "projectId": "test-proj", "datasetId": "prod_ds"},
            ],
            "namespaces": [{"name": "cortex"}],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw",
                        "dataTargetId": "cdc",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_s4_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                    }
                ],
            },
        },
        "conversationalAnalytics": {
            "enabled": True,
            "agents": [
                {
                    "agentId": "ext-agent",
                    "agentSettings": "agent_settings.yaml",
                },
                {
                    "agentId": "inline-agent",
                    "displayName": "Inline Override Display Name",
                    "inlineAgentSettings": {
                        "description": "Inline agent description",
                        "dataProducts": [{"id": "sap_s4_customers"}],
                        "inlineSystemInstruction": "Inline prompt text",
                    },
                },
            ],
        },
    }

    workspace, errors = ConfigLoader.load_and_resolve_dict(raw_config, config_dir=tmp_path)
    assert not errors, f"Unexpected validation errors: {errors}"
    assert workspace is not None
    assert len(workspace.agents) == 2

    ext_agent = workspace.agents[0]
    assert ext_agent.effective_display_name == "Template Default Display Name"
    assert (
        ext_agent.settings.resolved_system_instruction == "Always filter by client_mandt = '100'."
    )
    resolved_sql = ext_agent.settings.golden_queries[0].resolved_sql
    assert resolved_sql is not None
    assert "SELECT customer_number_kunnr" in resolved_sql

    inline_agent = workspace.agents[1]
    assert inline_agent.effective_display_name == "Inline Override Display Name"
    assert inline_agent.settings.resolved_system_instruction == "Inline prompt text"


def test_config_loader_detects_unknown_or_disabled_data_product(tmp_path: pathlib.Path) -> None:
    raw_config = {
        "buildEnvironment": {"buildProjectId": "test-proj"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw", "projectId": "test-proj", "datasetId": "raw_ds"},
                {"id": "cdc", "projectId": "test-proj", "datasetId": "cdc_ds"},
                {"id": "prod", "projectId": "test-proj", "datasetId": "prod_ds"},
            ],
            "namespaces": [{"name": "cortex"}],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw",
                        "dataTargetId": "cdc",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_s4_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "enabled": False,
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                    }
                ],
            },
        },
        "conversationalAnalytics": {
            "enabled": True,
            "agents": [
                {
                    "agentId": "bad-agent",
                    "displayName": "Bad Agent",
                    "inlineAgentSettings": {
                        "description": "Test",
                        "dataProducts": [
                            {"id": "sap_s4_customers"},
                            {"id": "non_existent_product"},
                        ],
                    },
                }
            ],
        },
    }

    workspace, errors = ConfigLoader.load_and_resolve_dict(raw_config, config_dir=tmp_path)
    assert workspace is None
    assert any("disabled" in err and "sap_s4_customers" in err for err in errors)
    assert any("unknown data product 'non_existent_product'" in err for err in errors)


def test_config_loader_detects_schema_relationship_unexposed_product_or_table(
    tmp_path: pathlib.Path,
) -> None:
    raw_config = {
        "buildEnvironment": {"buildProjectId": "test-proj"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw", "projectId": "test-proj", "datasetId": "raw_ds"},
                {"id": "cdc", "projectId": "test-proj", "datasetId": "cdc_ds"},
                {"id": "prod", "projectId": "test-proj", "datasetId": "prod_ds"},
            ],
            "namespaces": [{"name": "cortex"}],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw",
                        "dataTargetId": "cdc",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_s4_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                    },
                    {
                        "moduleId": "sap_s4_addresses",
                        "modulePath": "cortex.sap.products.addresses",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                    },
                ],
            },
        },
        "conversationalAnalytics": {
            "enabled": True,
            "agents": [
                {
                    "agentId": "rel-mismatch-agent",
                    "displayName": "Rel Mismatch Agent",
                    "inlineAgentSettings": {
                        "description": "Test",
                        "dataProducts": [
                            {
                                "id": "sap_s4_customers",
                                "includeTables": ["customer_hierarchies"],
                            }
                        ],
                        "schemaRelationships": [
                            {
                                "leftTable": {
                                    "dataProduct": "sap_s4_customers",
                                    "table": "customers",
                                    "columns": ["client_mandt"],
                                },
                                "rightTable": {
                                    "dataProduct": "sap_s4_addresses",
                                    "table": "addresses",
                                    "columns": ["client_client"],
                                },
                            }
                        ],
                    },
                }
            ],
        },
    }

    workspace, errors = ConfigLoader.load_and_resolve_dict(raw_config, config_dir=tmp_path)
    assert workspace is None
    assert any(
        "not included in the agent's 'includeTables'" in err and "customers" in err
        for err in errors
    )
    assert any(
        "not listed in the agent's 'dataProducts'" in err and "sap_s4_addresses" in err
        for err in errors
    )


def test_config_loader_detects_missing_build_project_id_and_unattached_golden_query_product(
    tmp_path: pathlib.Path,
) -> None:
    raw_config = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw", "projectId": "test-proj", "datasetId": "raw_ds"},
                {"id": "cdc", "projectId": "test-proj", "datasetId": "cdc_ds"},
                {"id": "prod", "projectId": "test-proj", "datasetId": "prod_ds"},
            ],
            "namespaces": [{"name": "cortex"}],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw",
                        "dataTargetId": "cdc",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_s4_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                    },
                    {
                        "moduleId": "sap_s4_addresses",
                        "modulePath": "cortex.sap.products.addresses",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                    },
                ],
            },
        },
        "conversationalAnalytics": {
            "enabled": True,
            "agents": [
                {
                    "agentId": "gq-mismatch-agent",
                    "displayName": "GQ Mismatch Agent",
                    "inlineAgentSettings": {
                        "description": "Test",
                        "dataProducts": [{"id": "sap_s4_customers"}],
                        "goldenQueries": [
                            {
                                "question": "Query unattached product",
                                "inlineSql": (
                                    "SELECT * FROM `{sap_s4_addresses.project_id}."
                                    "{sap_s4_addresses.dataset_id}.addresses`"
                                ),
                            },
                            {
                                "question": "Query unknown product",
                                "inlineSql": (
                                    "SELECT * FROM `{unknown_prod.project_id}."
                                    "{unknown_prod.dataset_id}.tbl`"
                                ),
                            },
                        ],
                    },
                }
            ],
        },
    }

    workspace, errors = ConfigLoader.load_and_resolve_dict(raw_config, config_dir=tmp_path)
    assert workspace is None
    assert any("buildEnvironment.buildProjectId" in err for err in errors)
    assert any(
        "goldenQueries: 'Query unattached product'" in err
        and "not listed in the agent's 'dataProducts'" in err
        for err in errors
    )
    assert any(
        "goldenQueries: 'Query unknown product'" in err
        and "unknown data product 'unknown_prod'" in err
        for err in errors
    )
