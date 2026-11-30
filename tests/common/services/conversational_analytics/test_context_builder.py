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

"""Unit tests for AgentContextBuilder."""

import pathlib

import pytest

from common.errors import CortexConfigError
from common.schemas.agent_settings_schema import (
    AgentDataProductConfig,
    QueryParameterConfig,
)
from common.schemas.annotation_schema import FieldAnnotation
from common.schemas.config_schema import GlobalConfig
from common.schemas.enums import AgentContextVersion
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.config_loader import ConfigLoader
from common.services.conversational_analytics.context_builder import (
    AgentContextBuilder,
    _build_gda_fields,
)
from common.utils.version import CORTEX_VERSION_LABEL


def load_sample_workspace() -> tuple[ResolvedWorkspace, pathlib.Path]:
    repo_root = pathlib.Path(__file__).resolve().parents[4]
    raw_config = {
        "buildEnvironment": {"buildProjectId": "build-proj"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw", "projectId": "data-proj", "datasetId": "sap_raw"},
                {"id": "cdc", "projectId": "data-proj", "datasetId": "sap_cdc"},
                {"id": "prod", "projectId": "data-proj", "datasetId": "sap_prod"},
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
                    "agentId": "sap-customer-agent",
                    "displayName": "SAP Customer Copilot",
                    "inlineAgentSettings": {
                        "description": "Customer analytics agent",
                        "labels": {
                            "domain": "sap",
                            "environment": "test",
                        },
                        "dataProducts": [
                            {"id": "sap_s4_customers", "includeTables": ["customers"]},
                            {"id": "sap_s4_addresses", "includeTables": ["addresses"]},
                        ],
                        "inlineSystemInstruction": "Always filter by client_mandt = '100'.",
                        "schemaRelationships": [
                            {
                                "leftTable": {
                                    "dataProduct": "sap_s4_customers",
                                    "table": "customers",
                                    "columns": ["client_mandt", "address_adrnr"],
                                },
                                "rightTable": {
                                    "dataProduct": "sap_s4_addresses",
                                    "table": "addresses",
                                    "columns": ["client_client", "address_number_addrnumber"],
                                },
                                "confidenceScore": 1.0,
                            }
                        ],
                        "glossaryTerms": [
                            {
                                "displayName": "KUNNR",
                                "description": "SAP Customer Number",
                                "labels": ["sap", "customer"],
                            }
                        ],
                        "goldenQueries": [
                            {
                                "question": "List customers in {country}",
                                "inlineSql": (
                                    "SELECT customer_number_kunnr FROM "
                                    "`{sap_s4_customers.project_id}."
                                    "{sap_s4_customers.dataset_id}.customers` "
                                    "WHERE country_key_land1 = @country"
                                ),
                                "parameters": [
                                    {
                                        "name": "country",
                                        "dataType": "STRING",
                                        "description": "Country code",
                                    }
                                ],
                            }
                        ],
                        "options": {
                            "enablePythonAnalysis": True,
                            "maxBilledBytes": 5000000000,
                        },
                    },
                }
            ],
        },
    }
    workspace, errors = ConfigLoader.load_and_resolve_dict(raw_config, config_dir=repo_root)
    assert not errors, f"Config load errors: {errors}"
    assert workspace is not None
    return workspace, repo_root


def load_sample_config() -> tuple[GlobalConfig, pathlib.Path]:
    workspace, repo_root = load_sample_workspace()
    return workspace.global_config, repo_root


def test_build_data_agent_maps_all_fields_and_annotations() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    agent = workspace.agents[0]

    data_agent = builder.build_data_agent(agent)

    assert data_agent.name == "projects/build-proj/locations/us/dataAgents/sap-customer-agent"
    assert data_agent.display_name == "SAP Customer Copilot"
    assert data_agent.description == "Customer analytics agent"

    assert dict(data_agent.labels) == {
        "cortex-framework-version": CORTEX_VERSION_LABEL,
        "domain": "sap",
        "environment": "test",
    }

    assert "staging_context" not in data_agent.data_analytics_agent
    assert "published_context" in data_agent.data_analytics_agent

    ctx = data_agent.data_analytics_agent.published_context
    assert ctx.system_instruction == "Always filter by client_mandt = '100'."

    # Table references and annotations
    tbl_refs = list(ctx.datasource_references.bq.table_references)
    assert len(tbl_refs) == 2
    assert tbl_refs[0].project_id == "data-proj"
    assert tbl_refs[0].dataset_id == "sap_prod"
    assert tbl_refs[0].table_id == "customers"
    assert "customer master records" in tbl_refs[0].schema.description
    field_names = {f.name for f in tbl_refs[0].schema.fields}
    assert "customer_number_kunnr" in field_names

    # Schema relationships
    rels = list(ctx.schema_relationships)
    assert len(rels) == 1
    assert rels[0].left_schema_paths.table_fqn == (
        "bigquery.googleapis.com/projects/data-proj/datasets/sap_prod/tables/customers"
    )
    assert list(rels[0].left_schema_paths.paths) == ["client_mandt", "address_adrnr"]
    assert rels[0].confidence_score == 1.0

    # Example queries with rewritten project/dataset IDs (both snake_case and camelCase)
    ex_queries = list(ctx.example_queries)
    assert len(ex_queries) == 1
    assert "`data-proj.sap_prod.customers`" in ex_queries[0].sql_query
    assert ex_queries[0].parameters[0].name == "country"
    assert ex_queries[0].parameters[0].data_type == "STRING"
    assert (
        builder.rewrite_golden_query_sql(
            "SELECT * FROM `{sap_s4_customers.projectId}.{sap_s4_customers.datasetId}.customers`",
            "sap-customer-agent",
        )
        == "SELECT * FROM `data-proj.sap_prod.customers`"
    )

    # Glossary terms & options
    assert ctx.glossary_terms[0].display_name == "KUNNR"
    assert ctx.options.analysis.python.enabled is True
    assert ctx.options.datasource.big_query_max_billed_bytes == 5000000000


def test_build_data_agent_staging_only_when_context_version_staging() -> None:
    workspace, _ = load_sample_workspace()
    global_config = workspace.global_config
    assert global_config.conversational_analytics is not None
    agent = workspace.agents[0]
    agent.config.context_version = AgentContextVersion.STAGING
    global_config.data.big_query_location = "us-central1"

    builder = AgentContextBuilder(workspace=workspace)
    assert builder.location == "us-central1"
    data_agent = builder.build_data_agent(agent)
    assert (
        data_agent.name == "projects/build-proj/locations/us-central1/dataAgents/sap-customer-agent"
    )

    assert "staging_context" in data_agent.data_analytics_agent
    assert "published_context" not in data_agent.data_analytics_agent
    assert (
        data_agent.data_analytics_agent.staging_context.system_instruction
        == "Always filter by client_mandt = '100'."
    )

    global_config.conversational_analytics.location = "us"
    assert builder.location == "us"
    overridden_agent = builder.build_data_agent(agent)
    assert overridden_agent.name == "projects/build-proj/locations/us/dataAgents/sap-customer-agent"


def test_rewrite_golden_query_unknown_or_unattached_placeholder_raises() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)

    with pytest.raises(CortexConfigError, match="unknown or disabled data product placeholder"):
        builder.rewrite_golden_query_sql(
            "SELECT * FROM `{unknown_prod.project_id}.{unknown_prod.dataset_id}.tbl`",
            agent_id="sap-customer-agent",
        )

    # Referencing an enabled product that is NOT in the agent's dataProducts raises error
    with pytest.raises(CortexConfigError, match="not listed in the agent's 'dataProducts'"):
        builder.rewrite_golden_query_sql(
            "SELECT * FROM `{sap_s4_addresses.project_id}.{sap_s4_addresses.dataset_id}.addresses`",
            agent_id="sap-customer-agent",
            data_products=[AgentDataProductConfig(id="sap_s4_customers")],
        )


def test_resolve_product_tables_without_include_tables_uses_configured_settings() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)

    dp_ref = AgentDataProductConfig.model_validate({"id": "sap_s4_customers"})
    resolved_tables = builder.resolve_product_tables(dp_ref)
    assert "customers" in resolved_tables

    # Duplicate includeTables are deduplicated and sorted while preserving exact table casing
    dp_ref_mixed = AgentDataProductConfig.model_validate(
        {
            "id": "sap_s4_customers",
            "includeTables": ["customers", "Customer_Hierarchies", "Customer_Hierarchies"],
        }
    )
    assert builder.resolve_product_tables(dp_ref_mixed) == [
        "Customer_Hierarchies",
        "customers",
    ]


def test_context_builder_error_edge_cases() -> None:
    workspace, repo_root = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)

    # Missing agentSettings file surfaces during offline resolution
    bad_raw = workspace.global_config.model_dump(by_alias=True, exclude_none=True)
    bad_raw["conversationalAnalytics"]["agents"] = [
        {"agentId": "unpopulated", "agentSettings": "nonexistent_agent_settings.yaml"}
    ]
    _, errors = ConfigLoader.load_and_resolve_dict(bad_raw, config_dir=repo_root)
    assert any("nonexistent_agent_settings.yaml" in err for err in errors)

    # Missing build_project_id raises CortexConfigError
    agent = workspace.agents[0]
    workspace.global_config.build_environment.build_project_id = ""
    with pytest.raises(CortexConfigError, match="buildEnvironment.buildProjectId is required"):
        builder.build_data_agent(agent)


def test_build_gda_fields_supports_nested_and_dotted_subfields() -> None:
    fields = [
        FieldAnnotation(
            name="address",
            description="Primary address struct",
            fields=[
                FieldAnnotation(name="city", description="City name"),
                FieldAnnotation(
                    name="geo",
                    description="Coordinates",
                    fields=[FieldAnnotation(name="lat", description="Latitude")],
                ),
            ],
        ),
        FieldAnnotation(name="address.postal_code", description="Postal or ZIP code"),
        FieldAnnotation(name="audit.updated_at", description="Record update timestamp"),
    ]
    pb_fields = _build_gda_fields(fields)
    assert [f.name for f in pb_fields] == ["address", "audit"]

    addr_pb = pb_fields[0]
    assert addr_pb.description == "Primary address struct"
    assert [sf.name for sf in addr_pb.subfields] == ["city", "geo", "postal_code"]
    assert addr_pb.subfields[0].description == "City name"
    assert addr_pb.subfields[1].subfields[0].name == "lat"
    assert addr_pb.subfields[1].subfields[0].description == "Latitude"
    assert addr_pb.subfields[2].description == "Postal or ZIP code"

    audit_pb = pb_fields[1]
    assert [sf.name for sf in audit_pb.subfields] == ["updated_at"]
    assert audit_pb.subfields[0].description == "Record update timestamp"


def test_query_parameter_config_canonicalizes_type_aliases() -> None:
    assert QueryParameterConfig(name="p1", data_type="integer").data_type == "INT64"
    assert QueryParameterConfig(name="p2", data_type="float").data_type == "FLOAT64"
    assert QueryParameterConfig(name="p3", data_type="boolean").data_type == "BOOL"
    assert QueryParameterConfig(name="p4", data_type="string").data_type == "STRING"
