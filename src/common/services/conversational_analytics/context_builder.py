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

"""Builds Conversational Analytics DataAgent payloads from Cortex configuration and annotations."""

import dataclasses
import re
from collections.abc import Sequence
from typing import Any

from google.cloud import geminidataanalytics as gda

from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.errors import AmbiguousProductReferenceError, CortexConfigError
from common.schemas import annotation_schema, config_schema, workspace_schema
from common.schemas.agent_settings_schema import (
    GOLDEN_QUERY_PLACEHOLDER_RE,
    AgentDataProductConfig,
    AgentSettingsModel,
)
from common.schemas.enums import AgentContextVersion


@dataclasses.dataclass
class _FieldTreeNode:
    """Intermediate tree node merging nested ``FieldAnnotation.fields`` and dotted paths."""

    name: str
    description: str = ""
    children: dict[str, "_FieldTreeNode"] = dataclasses.field(default_factory=dict)


def _insert_field_annotation(
    roots: dict[str, _FieldTreeNode],
    field: annotation_schema.FieldAnnotation,
) -> None:
    """Inserts a ``FieldAnnotation`` (dotted or nested) into ``roots`` preserving order."""
    if not field.name:
        return
    parts = [part for part in field.name.split(".") if part]
    if not parts:
        return

    current_map = roots
    for segment in parts[:-1]:
        node = current_map.get(segment)
        if node is None:
            node = _FieldTreeNode(name=segment)
            current_map[segment] = node
        current_map = node.children

    leaf_name = parts[-1]
    leaf = current_map.get(leaf_name)
    if leaf is None:
        leaf = _FieldTreeNode(name=leaf_name)
        current_map[leaf_name] = leaf
    if field.description:
        leaf.description = field.description

    for child in field.fields:
        _insert_field_annotation(leaf.children, child)


def _field_tree_to_pb(node: _FieldTreeNode) -> gda.Field:
    """Converts a ``_FieldTreeNode`` into a recursive ``gda.Field`` protobuf message."""
    kwargs: dict[str, Any] = {
        "name": node.name,
        "description": node.description,
    }
    if node.children:
        kwargs["subfields"] = [_field_tree_to_pb(child) for child in node.children.values()]
    return gda.Field(**kwargs)


def _build_gda_fields(fields: Sequence[annotation_schema.FieldAnnotation]) -> list[gda.Field]:
    """Builds recursive ``gda.Field`` protobuf messages from table field annotations."""
    roots: dict[str, _FieldTreeNode] = {}
    for field in fields:
        _insert_field_annotation(roots, field)
    return [_field_tree_to_pb(node) for node in roots.values()]


class AgentContextBuilder:
    """Constructs ``geminidataanalytics.DataAgent`` resources from ``ResolvedWorkspace``."""

    def __init__(
        self,
        workspace: workspace_schema.ResolvedWorkspace,
    ) -> None:
        """Initializes the AgentContextBuilder.

        Args:
            workspace: The offline-resolved workspace semantic IR.
        """
        self._workspace = workspace
        self._global_config = workspace.global_config

    @property
    def build_project_id(self) -> str:
        """Returns the buildProjectId configured in buildEnvironment."""
        proj = self._global_config.build_environment.build_project_id
        if not proj:
            raise CortexConfigError(
                "buildEnvironment.buildProjectId is required when Conversational Analytics "
                "is enabled.",
                hint="Set 'buildEnvironment -> buildProjectId' in config.yaml.",
            )
        return proj

    @property
    def location(self) -> str:
        """Returns the normalized lowercase Conversational Analytics DataAgent location."""
        ca_config = self._global_config.conversational_analytics
        if ca_config and ca_config.location:
            return ca_config.location.strip().lower()
        return self._global_config.data.big_query_location.strip().lower()

    def _resolve_product_module(
        self, product_ref_id: str
    ) -> workspace_schema.ResolvedProductModule:
        """Resolves an enabled product module by ``moduleId`` or unambiguous ``module_name``."""
        return self._workspace.resolve_product_reference(product_ref_id, require_enabled=True)

    def resolve_product_dataset(self, product_ref_id: str) -> config_schema.DatasetConfig:
        """Resolves the target BigQuery ``DatasetConfig`` for a product module."""
        prod = self._resolve_product_module(product_ref_id)
        return prod.target_dataset

    def resolve_product_tables(self, dp_ref: AgentDataProductConfig) -> list[str]:
        """Resolves the sorted list of table/view names exposed by a Data Product reference."""
        if dp_ref.include_tables:
            return sorted(set(dp_ref.include_tables))

        prod = self._resolve_product_module(dp_ref.id)
        enabled_tables = prod.get_enabled_tables(lowercase=False)
        if enabled_tables:
            return sorted(enabled_tables)

        return []

    def _load_table_annotation(
        self,
        prod: workspace_schema.ResolvedProductModule,
        table_name: str,
    ) -> annotation_schema.TableAnnotation | None:
        """Loads table and column descriptions for ``table_name`` via ``ResolvedProductModule``."""
        return prod.load_table_annotation(table_name)

    def _resolve_agent_allowed_module_ids(
        self,
        agent_id: str,
        data_products: Sequence[AgentDataProductConfig] | None,
    ) -> set[str] | None:
        """Resolves the set of allowed product ``module_id``s for an agent's golden queries."""
        if data_products is None:
            for resolved_agent in self._workspace.all_agents:
                if resolved_agent.agent_id == agent_id:
                    data_products = resolved_agent.settings.data_products
                    break

        if data_products is None:
            return None

        allowed_ids: set[str] = set()
        for dp in data_products:
            try:
                prod = self._workspace.resolve_product_reference(dp.id, require_enabled=False)
                allowed_ids.add(prod.module_id)
            except AmbiguousProductReferenceError:
                raise
            except CortexConfigError:
                pass
        return allowed_ids

    def rewrite_golden_query_sql(
        self,
        sql_text: str,
        agent_id: str,
        data_products: Sequence[AgentDataProductConfig] | None = None,
    ) -> str:
        """Rewrites `{<product>.project_id}` and `{<product>.dataset_id}` placeholders in SQL.

        Args:
            sql_text: Raw SQL string with `{<product>.project_id}` / `{<product>.dataset_id}`.
            agent_id: Agent identifier for error reporting.
            data_products: Optional sequence of AgentDataProductConfig entries attached to the
                agent. When provided (or resolved via `agent_id`), placeholders referencing
                data products outside the agent's `dataProducts` raise a `CortexConfigError`.

        Returns:
            Rewritten SQL string with physical project and dataset identifiers.

        Raises:
            CortexConfigError: If placeholders reference unknown, disabled, or unattached
                data products.
        """
        allowed_module_ids = self._resolve_agent_allowed_module_ids(agent_id, data_products)

        def _replace_match(match: re.Match[str]) -> str:
            ref_name = match.group(1)
            field_name = match.group(2)
            try:
                prod = self._resolve_product_module(ref_name)
                ds = prod.target_dataset
            except CortexConfigError as e:
                raise CortexConfigError(
                    f"Golden query in agent '{agent_id}' references unknown or disabled data "
                    f"product placeholder '{{{ref_name}.{field_name}}}': {e}",
                    hint=(
                        f"Ensure '{ref_name}' is an enabled product module in "
                        "'data -> modules -> products' in config.yaml."
                    ),
                ) from e
            if allowed_module_ids is not None and prod.module_id not in allowed_module_ids:
                raise CortexConfigError(
                    f"Golden query in agent '{agent_id}' references data product "
                    f"placeholder '{{{ref_name}.{field_name}}}', which is not listed in the "
                    "agent's 'dataProducts'.",
                    hint=f"Add '{ref_name}' to 'dataProducts' for agent '{agent_id}'.",
                )
            return ds.project_id if field_name in ("project_id", "projectId") else ds.dataset_id

        return GOLDEN_QUERY_PLACEHOLDER_RE.sub(_replace_match, sql_text)

    def _build_table_references(
        self, settings: AgentSettingsModel
    ) -> list[gda.BigQueryTableReference]:
        """Builds deduplicated BigQueryTableReferences enriched with table/column annotations."""
        table_references: list[gda.BigQueryTableReference] = []
        seen_tables: set[tuple[str, str, str]] = set()
        for dp_ref in settings.data_products:
            prod = self._resolve_product_module(dp_ref.id)
            target_ds = prod.target_dataset
            table_names = self.resolve_product_tables(dp_ref)

            for table_name in table_names:
                table_key = (target_ds.project_id, target_ds.dataset_id, table_name)
                if table_key in seen_tables:
                    continue
                seen_tables.add(table_key)

                annotation = self._load_table_annotation(prod, table_name)
                schema_pb: gda.Schema | None = None
                if annotation and (annotation.description or annotation.fields):
                    fields_pb = _build_gda_fields(annotation.fields)
                    schema_pb = gda.Schema(
                        description=annotation.description or "",
                        fields=fields_pb,
                    )

                table_ref_kwargs: dict[str, Any] = {
                    "project_id": target_ds.project_id,
                    "dataset_id": target_ds.dataset_id,
                    "table_id": table_name,
                }
                if schema_pb is not None:
                    table_ref_kwargs["schema"] = schema_pb

                table_references.append(gda.BigQueryTableReference(**table_ref_kwargs))

        return table_references

    def _build_schema_relationships(
        self, settings: AgentSettingsModel
    ) -> list[gda.Context.SchemaRelationship]:
        """Builds protobuf SchemaRelationship messages from agent settings.

        Args:
            settings: Populated AgentSettingsModel for the agent.

        Returns:
            List of `gda.Context.SchemaRelationship` protobuf messages.
        """
        schema_relationships: list[gda.Context.SchemaRelationship] = []
        for rel in settings.schema_relationships:
            left_ds = self.resolve_product_dataset(rel.left_table.data_product)
            right_ds = self.resolve_product_dataset(rel.right_table.data_product)
            left_fqn = (
                f"bigquery.googleapis.com/projects/{left_ds.project_id}"
                f"/datasets/{left_ds.dataset_id}/tables/{rel.left_table.table}"
            )
            right_fqn = (
                f"bigquery.googleapis.com/projects/{right_ds.project_id}"
                f"/datasets/{right_ds.dataset_id}/tables/{rel.right_table.table}"
            )
            schema_relationships.append(
                gda.Context.SchemaRelationship(
                    left_schema_paths=gda.Context.SchemaRelationship.SchemaPaths(
                        table_fqn=left_fqn,
                        paths=list(rel.left_table.columns),
                    ),
                    right_schema_paths=gda.Context.SchemaRelationship.SchemaPaths(
                        table_fqn=right_fqn,
                        paths=list(rel.right_table.columns),
                    ),
                    confidence_score=rel.confidence_score,
                )
            )
        return schema_relationships

    def _build_example_queries(
        self, settings: AgentSettingsModel, agent_id: str
    ) -> list[gda.ExampleQuery]:
        """Builds protobuf ExampleQuery messages with rewritten physical SQL identifiers.

        Args:
            settings: Populated AgentSettingsModel for the agent.
            agent_id: Agent identifier for error reporting.

        Returns:
            List of `gda.ExampleQuery` protobuf messages.
        """
        example_queries: list[gda.ExampleQuery] = []
        for gq in settings.golden_queries:
            rewritten_sql = self.rewrite_golden_query_sql(
                gq.resolved_sql or "",
                agent_id,
                data_products=settings.data_products,
            )
            params_pb = [
                gda.QueryParameter(
                    name=param.name,
                    data_type=param.data_type,
                    description=param.description,
                )
                for param in gq.parameters
            ]
            example_queries.append(
                gda.ExampleQuery(
                    natural_language_question=gq.question,
                    sql_query=rewritten_sql,
                    parameters=params_pb,
                )
            )
        return example_queries

    def build_data_agent(self, agent: workspace_schema.ResolvedAgent) -> gda.DataAgent:
        """Builds the desired ``geminidataanalytics.DataAgent`` protobuf message for an agent."""
        settings = agent.settings
        agent_name = ConversationalAnalyticsClient.format_agent_name(
            self.build_project_id,
            self.location,
            agent.agent_id,
        )

        table_references = self._build_table_references(settings)
        schema_relationships = self._build_schema_relationships(settings)
        example_queries = self._build_example_queries(settings, agent.agent_id)
        glossary_terms = [
            gda.GlossaryTerm(
                display_name=term.display_name,
                description=term.description,
                labels=list(term.labels),
            )
            for term in settings.glossary_terms
        ]

        datasource_options = None
        if settings.options.max_billed_bytes is not None:
            datasource_options = gda.DatasourceOptions(
                big_query_max_billed_bytes=settings.options.max_billed_bytes
            )
        conversation_options = gda.ConversationOptions(
            analysis=gda.AnalysisOptions(
                python=gda.AnalysisOptions.Python(enabled=settings.options.enable_python_analysis)
            ),
            datasource=datasource_options,
        )

        agent_context = gda.Context(
            system_instruction=settings.resolved_system_instruction,
            datasource_references=gda.DatasourceReferences(
                bq=gda.BigQueryTableReferences(table_references=table_references)
            ),
            schema_relationships=schema_relationships,
            example_queries=example_queries,
            glossary_terms=glossary_terms,
            options=conversation_options,
        )

        merged_labels = {**settings.labels, **ConversationalAnalyticsClient.get_managed_labels()}

        if agent.config.context_version == AgentContextVersion.PUBLISHED:
            data_analytics_agent = gda.DataAnalyticsAgent(
                published_context=agent_context,
            )
        else:
            data_analytics_agent = gda.DataAnalyticsAgent(
                staging_context=agent_context,
            )

        return gda.DataAgent(
            name=agent_name,
            display_name=agent.effective_display_name,
            description=settings.description,
            labels=merged_labels,
            data_analytics_agent=data_analytics_agent,
        )
