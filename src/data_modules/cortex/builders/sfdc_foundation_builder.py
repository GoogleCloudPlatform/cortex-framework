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

"""Salesforce DTS Data Foundation Dataform generator plugin."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar

import jinja2
from cortex.schemas.sfdc_schemas import SfdcFoundationTableConfig, SfdcFoundationTableSettings

from common.sdk import (
    BuildContext,
    CortexConfigError,
    FoundationBuilder,
    ManifestConfig,
    ResolvedFoundationModule,
    TableAnnotation,
    pascal_to_snake,
)

if TYPE_CHECKING:
    from cortex.metadata import sfdc_metadata_provider


class SfdcFoundationBuilder(FoundationBuilder):
    """Salesforce Data Foundation Dataform generator plugin."""

    plugin_id: ClassVar[str | None] = "sfdc_foundation"
    legacy_aliases: ClassVar[tuple[str, ...]] = ("sfdc",)
    table_settings_schema: ClassVar[type[Any] | None] = SfdcFoundationTableSettings
    supports_table_security: ClassVar[bool] = True

    @staticmethod
    def create_metadata_provider(
        *,
        source_project_id: str,
        source_dataset_id: str,
        table_names: list[str],
        build_project_id: str | None = None,
        bq_manager: Any = None,
        bq_client: Any = None,
    ) -> sfdc_metadata_provider.SfdcMetadataProvider:
        """Lazily instantiates and fetches SFDC BigQuery metadata without import-time GCP deps."""
        from cortex.metadata import sfdc_metadata_provider

        from common.clients.bq.bigquery import BigQueryManager as _BigQueryManager

        bq_mgr = bq_manager or _BigQueryManager()
        client = bq_client or (bq_mgr.get_client(build_project_id) if build_project_id else None)
        sfdc_provider = sfdc_metadata_provider.SfdcMetadataProvider(
            source_project_id,
            source_dataset_id,
            tables=table_names,
            client=client,
            bq_manager=bq_mgr,
        )
        sfdc_provider.fetch()
        return sfdc_provider

    def build(
        self,
        node: ResolvedFoundationModule,
        ctx: BuildContext,
        *,
        provider: Any = None,
        bq_manager: Any = None,
    ) -> None:
        """Compiles SFDC foundation views with optional offline ``provider`` / ``bq_manager``."""
        self.build_foundation(node, ctx, provider=provider, bq_manager=bq_manager)

    def get_typed_table_items(
        self,
        node: ResolvedFoundationModule,
    ) -> list[SfdcFoundationTableConfig]:
        return [
            item
            for item in node.table_settings.get_table_items()
            if isinstance(item, SfdcFoundationTableConfig)
        ]

    def prepare_metadata(
        self,
        node: ResolvedFoundationModule,
        tables_to_process: Sequence[SfdcFoundationTableConfig],
        ctx: BuildContext,
        **kwargs: Any,
    ) -> sfdc_metadata_provider.SfdcMetadataProvider:
        provider = kwargs.get("provider")
        if provider is not None:
            return provider
        table_names = [
            t.source.table_name for t in tables_to_process if t.source and t.source.table_name
        ]
        return self.create_metadata_provider(
            source_project_id=node.source_dataset.project_id,
            source_dataset_id=node.source_dataset.dataset_id,
            table_names=table_names,
            build_project_id=self.get_build_project_id(ctx),
            bq_manager=kwargs.get("bq_manager"),
            bq_client=ctx.bq_client,
        )

    def resolve_table_annotation(
        self,
        node: ResolvedFoundationModule,
        table_config: SfdcFoundationTableConfig,
        target_name: str,
    ) -> TableAnnotation:
        del target_name
        base_table = table_config.source.table_name
        sfdc_table = table_config.source.sfdc_table_name or base_table
        snake_name = pascal_to_snake(sfdc_table)
        annotations_dir = node.annotations_dir
        yaml_path = annotations_dir / f"{snake_name}.yaml"
        if not yaml_path.exists():
            yaml_path = annotations_dir / f"{sfdc_table.lower()}.yaml"
        if not yaml_path.exists():
            yaml_path = annotations_dir / f"{base_table.lower()}.yaml"
        return self.load_annotation_file(yaml_path) or TableAnnotation()

    def get_table_columns(
        self,
        *,
        node: ResolvedFoundationModule,
        table_config: SfdcFoundationTableConfig,
        provider: Any,
    ) -> Sequence[str] | None:
        base_table = table_config.source.table_name
        if not base_table:
            return None
        columns, _, _ = provider.get_schema_and_keys(
            node.source_dataset.project_id,
            node.source_dataset.dataset_id,
            base_table,
            is_cdc=table_config.source.is_cdc,
            keys_override=table_config.source.keys,
        )
        return columns

    def render_table_js(
        self,
        *,
        node: ResolvedFoundationModule,
        table_config: SfdcFoundationTableConfig,
        target_name: str,
        provider: Any,
        annotations: TableAnnotation,
        assertions: dict[str, Any] | None,
        cluster_details: dict[str, Any] | None,
        merged_labels: dict[str, str],
        security: dict[str, Any] | None = None,
    ) -> str:
        del target_name
        base_table = table_config.source.table_name
        if not base_table:
            return ""
        source_project_id = node.source_dataset.project_id
        source_dataset_id = node.source_dataset.dataset_id
        columns, keys, column_types = provider.get_schema_and_keys(
            source_project_id,
            source_dataset_id,
            base_table,
            is_cdc=table_config.source.is_cdc,
            keys_override=table_config.source.keys,
        )
        watermark_column = None
        if table_config.source.is_cdc:
            watermark_column = provider.get_watermark_column(base_table)
            if not watermark_column:
                raise CortexConfigError(
                    f"Table '{base_table}' has CDC enabled in"
                    f" '{source_project_id}.{source_dataset_id}', but no valid"
                    " watermark column was found.",
                    hint=(
                        "Salesforce CDC requires a timestamp watermark column"
                        " ('SystemModstamp', 'LastModifiedDate', or 'CreatedDate')."
                        f" Ensure table '{base_table}' contains one of these columns"
                        " or set 'isCdc: false' in table settings."
                    ),
                )
        return _render_data_foundation_js(
            module_id=node.module_id,
            table_config=table_config,
            columns=columns,
            keys=keys,
            column_types=column_types,
            annotations=annotations,
            manifest=node.manifest,
            namespaced_type=node.module_path,
            watermark_column=watermark_column,
            assertions=assertions,
            cluster_details=cluster_details,
            merged_labels=merged_labels,
            security=security,
        )


_JS_TEMPLATE = jinja2.Template(
    """const sfdc_cdc = require("includes/sfdc_cdc.js");
const publisher = require("includes/publisher.js");
{% if assertions and assertions.get("enabled") is not false %}
const assertion_helper = require("includes/assertion_helper.js");
{% endif %}

publisher.publish(
  {{ target_name | tojson }},
  sfdc_cdc.getPublishConfig({
    tableName: {{ target_name | tojson }},
    targetProjectId: config.foundation[{{ module_id | tojson }}].targetProjectId,
    targetDatasetId: config.foundation[{{ module_id | tojson }}].targetDatasetId,
    keys: {{ keys | tojson }},
    isCdc: {{ is_cdc | tojson }},
    tags: {{ tags | tojson }},
    description: {{ table_description | tojson }},
    columnDescriptions: {{ column_descriptions | tojson(indent=4) }},
    {% if partition %}
    partition: {{ partition | tojson(indent=4) }},
    {% endif %}
    {% if update_partition_filter_js %}
    updatePartitionFilter: {{ update_partition_filter_js }},
    {% endif %}
    {% if lookback_minutes is not none %}
    lookbackMinutes: {{ lookback_minutes | tojson }},
    {% endif %}
    {% if cluster %}
    cluster: {{ cluster | tojson(indent=4) }},
    {% endif %}
    {% if labels %}
    labels: {{ labels | tojson(indent=4) }},
    {% endif %}
    {% if security %}
    security: {{ security | tojson(indent=4) }},
    {% endif %}
  })
).query((ctx) =>
  sfdc_cdc.generateFoundationQuery(ctx, {
    sourceRef: ctx.ref(
      config.foundation[{{ module_id | tojson }}].sourceDatasetId,
      {{ base_table | tojson }}
    ),
    columns: {{ columns | tojson(indent=4) }},
    keys: {{ keys | tojson }},
    watermarkColumn: {{ watermark_column | tojson }},
    isCdc: {{ is_cdc | tojson }},
    {% if lookback_minutes is not none %}
    lookbackMinutes: {{ lookback_minutes | tojson }},
    {% endif %}
  })
);
{% if assertions and assertions.get("enabled") is not false %}

assertion_helper.createTableAssertions(
  {
    tableName: {{ target_name | tojson }},
    tags: {{ tags | tojson }},
    assertions: {{ assertions | tojson(indent=4) }},
    {% if partition %}
    partitionDetails: {{ partition | tojson(indent=4) }},
    {% endif %}
  },
  config.foundation[{{ module_id | tojson }}],
  {{ keys | tojson }}
);
{% endif %}
""",
    trim_blocks=True,
    lstrip_blocks=True,
)


def _render_data_foundation_js(
    module_id: str,
    table_config: SfdcFoundationTableConfig,
    columns: list[str],
    keys: list[str],
    column_types: dict[str, str],
    annotations: TableAnnotation,
    manifest: ManifestConfig | None = None,
    namespaced_type: str | None = None,
    watermark_column: str | None = None,
    assertions: dict[str, Any] | None = None,
    *,
    cluster_details: dict[str, Any] | None = None,
    merged_labels: dict[str, str] | None = None,
    security: dict[str, Any] | None = None,
) -> str:
    """Pure function to render the Dataform JavaScript content for an SFDC foundation table."""
    if not table_config.source:
        return ""
    base_table = table_config.source.table_name
    if not base_table:
        return ""

    target_obj = table_config.target
    tags = target_obj.dataform_tags or ["sfdc", "foundation"]
    target_name = table_config.resolved_target_table_name
    partition_details = FoundationBuilder.resolve_partition_details(
        table_config,
        column_types,
        target_name,
    )
    update_partition_filter = FoundationBuilder.resolve_partition_pruning(
        table_config,
        target_name,
        column_types=column_types,
        default_lookback_minutes=10,
    )
    lookback_minutes = FoundationBuilder.resolve_lookback_minutes(table_config, target_name)
    # Always resolved from the settings, so that the cluster columns are checked against the
    # source schema even when the caller passes the serialized details.
    checked_cluster = FoundationBuilder.resolve_cluster_details(
        table_config, column_types, target_name
    )
    resolved_cluster = cluster_details if cluster_details is not None else checked_cluster
    col_desc_dict = FoundationBuilder.resolve_column_descriptions(annotations, columns)
    labels = (
        merged_labels
        if merged_labels is not None
        else FoundationBuilder.resolve_merged_labels(
            module_id=module_id,
            table_config=table_config,
            manifest=manifest,
            namespaced_type=namespaced_type,
        )
    )

    return _JS_TEMPLATE.render(
        module_id=module_id,
        target_name=target_name,
        tags=tags,
        keys=keys,
        columns=columns,
        is_cdc=table_config.source.is_cdc if table_config.source else True,
        table_description=annotations.description or "",
        column_descriptions=col_desc_dict,
        base_table=base_table,
        partition=partition_details,
        update_partition_filter_js=(
            json.dumps(update_partition_filter) if update_partition_filter is not None else None
        ),
        lookback_minutes=lookback_minutes,
        cluster=resolved_cluster,
        labels=labels,
        watermark_column=watermark_column,
        assertions=assertions,
        security=security,
    )


__all__ = (
    "SfdcFoundationBuilder",
    "_render_data_foundation_js",
)
