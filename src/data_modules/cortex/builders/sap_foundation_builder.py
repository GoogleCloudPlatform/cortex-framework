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

"""SAP Data Foundation Dataform generator plugin."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar

import jinja2
from cortex.schemas.sap_foundation_schemas import (
    SapFoundationTableItem,
    SapFoundationTableSettings,
    SAPModuleSettings,
)

from common.sdk import (
    BuildContext,
    CortexConfigError,
    FoundationBuilder,
    ManifestConfig,
    MetadataProvider,
    ModuleVariant,
    ResolvedFoundationModule,
    SapVersion,
    TableAnnotation,
)

if TYPE_CHECKING:
    from cortex.metadata import sap_metadata_provider


class SapDataFoundationBuilder(FoundationBuilder):
    """SAP Data Foundation Dataform generator plugin."""

    plugin_id: ClassVar[str | None] = "sap_foundation"
    module_settings_schema_cls: ClassVar[type[Any] | None] = SAPModuleSettings
    table_settings_schema: ClassVar[type[Any] | None] = SapFoundationTableSettings
    variant_domain: ClassVar[str | None] = "sap"
    supports_table_security: ClassVar[bool] = True

    @classmethod
    def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
        if isinstance(module_settings, SAPModuleSettings):
            return ModuleVariant(domain="sap", value=str(module_settings.sap_version).lower())
        if isinstance(module_settings, Mapping):
            raw_ver = module_settings.get("sapVersion") or module_settings.get("sap_version")
            if isinstance(raw_ver, str) and raw_ver.strip():
                norm = raw_ver.strip().lower()
                if norm in {v.value for v in SapVersion}:
                    return ModuleVariant(domain="sap", value=norm)
        return None

    @staticmethod
    def create_metadata_provider(
        *,
        source_project_id: str,
        source_dataset_id: str,
        table_mappings: list[tuple[str, str]],
        build_project_id: str | None = None,
        bq_client: Any = None,
    ) -> sap_metadata_provider.BigQueryMetadataProvider:
        """Lazily instantiates and fetches BigQuery metadata without import-time GCP deps."""
        from cortex.metadata import sap_metadata_provider

        client = bq_client
        if client is None and build_project_id:
            from google.cloud import bigquery

            client = bigquery.Client(project=build_project_id)
        bq_provider = sap_metadata_provider.BigQueryMetadataProvider(
            source_project_id,
            source_dataset_id,
            tables=table_mappings,
            client=client,
        )
        bq_provider.fetch()
        return bq_provider

    def build(
        self,
        node: ResolvedFoundationModule,
        ctx: BuildContext,
        *,
        provider: MetadataProvider | None = None,
    ) -> None:
        """Compiles SAP foundation views with optional offline ``provider`` injection."""
        self.build_foundation(node, ctx, provider=provider)

    def validate_foundation_node(self, node: ResolvedFoundationModule) -> None:
        if not node.active_variant:
            raise CortexConfigError(
                f"SAP version missing for foundation module '{node.module_id}'.",
                hint="Configure 'moduleSettings.sapVersion' ('ecc' or 's4') in config.yaml.",
            )

    def get_typed_table_items(
        self,
        node: ResolvedFoundationModule,
    ) -> list[SapFoundationTableItem]:
        return [
            item
            for item in node.table_settings.get_table_items(version=node.active_variant)
            if isinstance(item, SapFoundationTableItem)
        ]

    def prepare_metadata(
        self,
        node: ResolvedFoundationModule,
        tables_to_process: Sequence[SapFoundationTableItem],
        ctx: BuildContext,
        **kwargs: Any,
    ) -> MetadataProvider:
        provider = kwargs.get("provider")
        if provider is not None:
            return provider
        table_mappings = [
            (t.source.table_name, t.source.sap_table_name or t.source.table_name)
            for t in tables_to_process
            if t.source and t.source.table_name
        ]
        return self.create_metadata_provider(
            source_project_id=node.source_dataset.project_id,
            source_dataset_id=node.source_dataset.dataset_id,
            table_mappings=table_mappings,
            build_project_id=self.get_build_project_id(ctx),
            bq_client=ctx.bq_client,
        )

    def resolve_table_annotation(
        self,
        node: ResolvedFoundationModule,
        table_config: SapFoundationTableItem,
        target_name: str,
    ) -> TableAnnotation:
        del target_name
        if not table_config.source:
            return TableAnnotation()
        sap_table = table_config.source.sap_table_name or table_config.source.table_name
        annotations_dir = node.annotations_dir
        sap_version = node.active_variant or ""
        yaml_path = annotations_dir / sap_version / f"{sap_table.lower()}.yaml"
        if not yaml_path.exists():
            yaml_path = annotations_dir / f"{sap_table.lower()}.yaml"
        return self.load_annotation_file(yaml_path) or TableAnnotation()

    def get_table_columns(
        self,
        *,
        node: ResolvedFoundationModule,
        table_config: SapFoundationTableItem,
        provider: Any,
    ) -> Sequence[str] | None:
        if not table_config.source or not table_config.source.table_name:
            return None
        base_table = table_config.source.table_name
        sap_table = table_config.source.sap_table_name or base_table
        columns, _, _ = provider.get_schema_and_keys(
            node.source_dataset.project_id,
            node.source_dataset.dataset_id,
            base_table,
            is_cdc=table_config.source.is_cdc,
            sap_table=sap_table,
            keys_override=table_config.source.keys,
        )
        return columns

    def render_table_js(
        self,
        *,
        node: ResolvedFoundationModule,
        table_config: SapFoundationTableItem,
        target_name: str,
        provider: Any,
        annotations: TableAnnotation,
        assertions: dict[str, Any] | None,
        cluster_details: dict[str, Any] | None,
        merged_labels: dict[str, str],
        security: dict[str, Any] | None = None,
    ) -> str:
        del target_name
        if not table_config.source or not table_config.source.table_name:
            return ""
        base_table = table_config.source.table_name
        sap_table = table_config.source.sap_table_name or base_table
        columns, keys, column_types = provider.get_schema_and_keys(
            node.source_dataset.project_id,
            node.source_dataset.dataset_id,
            base_table,
            is_cdc=table_config.source.is_cdc,
            sap_table=sap_table,
            keys_override=table_config.source.keys,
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
            assertions=assertions,
            cluster_details=cluster_details,
            merged_labels=merged_labels,
            security=security,
        )


_JS_TEMPLATE = jinja2.Template(
    """const sap_cdc = require("includes/sap_cdc.js");
const publisher = require("includes/publisher.js");
{% if security %}
const security_helper = require("includes/security_helper.js");
{% endif %}
{% if has_assertions %}
const assertion_helper = require("includes/assertion_helper.js");

const tableAssertions = {{ assertions | tojson(indent=2) }};
{% endif %}

publisher.operate(
  {{ target_name | tojson }},
  {
    type: "operations",
    hasOutput: true,
    database: config.foundation[{{ module_id | tojson }}].targetProjectId,
    schema: config.foundation[{{ module_id | tojson }}].targetDatasetId,
    {% if security and table_description %}
    description: {{ table_description | tojson }},
    {% endif %}
    {% if security %}
    columns: security_helper.applyColumnPolicyTags(
      {{ column_descriptions | tojson(indent=4) }},
      {{ security | tojson(indent=4) }}
    ),
    {% endif %}
    tags: {{ tags | tojson }},
  }
).queries((ctx) =>
  sap_cdc.generateIncrementalMergeScript(ctx, {
    keys: {{ keys | tojson(indent=4) }},
    columns: {{ columns | tojson(indent=4) }},
    {% if security and column_types %}
    column_types: {{ column_types | tojson(indent=4) }},
    {% endif %}
    is_cdc: {{ is_cdc | tojson }},
    table_description: {{ table_description | tojson }},
    column_descriptions: {{ column_descriptions | tojson(indent=4) }},
    target_ref: ctx.self(),
    source_ref: ctx.ref(
      config.foundation[{{ module_id | tojson }}].sourceDatasetId,
      {{ base_table | tojson }}
    ),
    {% if partition %}
    partition: {{ partition | tojson(indent=4) }},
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
    {% if has_assertions or security %}
    table_name: {{ target_name | tojson }},
    {% endif %}
    {% if has_assertions %}
    module_config: config.foundation[{{ module_id | tojson }}],
    assertions: tableAssertions,
    {% endif %}
  })
);
{% if has_assertions %}

assertion_helper.createTableAssertions(
  {
    tableName: {{ target_name | tojson }},
    tags: {{ tags | tojson }},
    assertions: tableAssertions,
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


def _resolve_partition_details(
    table_config: SapFoundationTableItem,
    column_types: dict[str, str],
    target_name: str,
    log_missing: bool = True,
) -> dict[str, Any] | None:
    """Returns the target's partition details with the column's type resolved from the schema."""
    return FoundationBuilder.resolve_partition_details(
        table_config,
        column_types,
        target_name,
        log_missing=log_missing,
    )


def _render_data_foundation_js(
    module_id: str,
    table_config: SapFoundationTableItem,
    columns: list[str],
    keys: list[str],
    column_types: dict[str, str],
    annotations: TableAnnotation,
    manifest: ManifestConfig | None = None,
    namespaced_type: str | None = None,
    assertions: dict[str, Any] | None = None,
    *,
    cluster_details: dict[str, Any] | None = None,
    merged_labels: dict[str, str] | None = None,
    security: dict[str, Any] | None = None,
) -> str:
    """Pure function to render the JavaScript Dataform definition for a Data Foundation table."""
    if not table_config.source:
        return ""
    base_table = table_config.source.table_name
    if not base_table:
        return ""

    target_obj = table_config.target
    tags = target_obj.dataform_tags or []
    target_name = table_config.resolved_target_table_name
    partition_details = _resolve_partition_details(table_config, column_types, target_name)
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
    has_assertions = bool(assertions and assertions.get("enabled") is not False)

    return _JS_TEMPLATE.render(
        module_id=module_id,
        target_name=target_name,
        tags=tags,
        keys=keys,
        columns=columns,
        column_types=column_types,
        is_cdc=table_config.source.is_cdc if table_config.source else False,
        table_description=annotations.description or "",
        column_descriptions=col_desc_dict,
        base_table=base_table,
        partition=partition_details,
        cluster=resolved_cluster,
        labels=labels,
        assertions=assertions,
        has_assertions=has_assertions,
        security=security,
    )


__all__ = (
    "SapDataFoundationBuilder",
    "_render_data_foundation_js",
    "_resolve_partition_details",
)
