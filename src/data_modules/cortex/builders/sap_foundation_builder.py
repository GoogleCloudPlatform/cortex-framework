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

import json
import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar

import jinja2
from cortex.schemas.sap_foundation_schemas import (
    NullPrimaryKeyHandlingConfig,
    NullPrimaryKeyHandlingMode,
    SapFoundationTableItem,
    SapFoundationTableSettings,
    SAPModuleSettings,
)

from common.sdk import (
    BuildContext,
    CortexBuildError,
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

logger = logging.getLogger(__name__)

# SAP DDIC character-like data types whose initial value is blank string ''.
_SAP_CHAR_FAMILY_DDIC_TYPES = frozenset(
    {"CHAR", "CLNT", "LANG", "CUKY", "UNIT", "STRG", "SSTR", "LCHR"}
)
_MAX_SAP_NUMC_LENGTH = 255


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
        module_policy = _parse_module_null_pk_policy(node.module_settings)
        typed_items = self.get_typed_table_items(node)
        has_table_opt_in = any(
            item.target
            and item.target.null_primary_key_handling
            == NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE
            for item in typed_items
        )
        if node.external and (
            module_policy.mode == NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE or has_table_opt_in
        ):
            raise CortexConfigError(
                f"SAP foundation module '{node.module_id}' cannot enable "
                "'nullPrimaryKeyHandling: sap_initial_value' when 'external: true'.",
                hint=(
                    "Remove 'nullPrimaryKeyHandling: sap_initial_value' (external foundations do "
                    "not run Cortex CDC scripts) or set 'external: false'."
                ),
            )
        known_names = {name for item in typed_items for name in item.match_names}
        for field_label, configured_tables in (
            ("includeTables", module_policy.include_tables),
            ("excludeTables", module_policy.exclude_tables),
        ):
            if configured_tables is None:
                continue
            unknown = [tbl for tbl in configured_tables if str(tbl).lower() not in known_names]
            if unknown:
                raise CortexConfigError(
                    f"Unknown table(s) in SAP foundation '{node.module_id}' "
                    f"nullPrimaryKeyHandling.{field_label}: {', '.join(unknown)}.",
                    hint=(
                        f"Use table names configured in '{node.active_variant}'/'common' "
                        "foundation table settings."
                    ),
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
        key_field_metadata: Mapping[str, Mapping[str, Any]] | None = None
        if isinstance(provider, MetadataProvider):
            raw_meta = provider.get_key_field_metadata(base_table, sap_table=sap_table)
            if isinstance(raw_meta, Mapping):
                key_field_metadata = raw_meta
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
            null_primary_key_handling=_parse_module_null_pk_policy(node.module_settings),
            key_field_metadata=key_field_metadata,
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
    {% if (security or null_primary_key_handling == "sap_initial_value") and column_types %}
    column_types: {{ column_types | tojson(indent=4) }},
    {% endif %}
    {% if null_primary_key_handling == "sap_initial_value" %}
    null_primary_key_handling: "sap_initial_value",
    {% if normalized_key_defaults is not none %}
    normalized_key_defaults: {{ normalized_key_defaults | tojson(indent=4) }},
    {% endif %}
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
    {% if update_partition_filter_js %}
    update_partition_filter: {{ update_partition_filter_js }},
    {% endif %}
    {% if lookback_minutes is not none %}
    lookback_minutes: {{ lookback_minutes | tojson }},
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


def _coerce_null_pk_policy(raw: Any) -> NullPrimaryKeyHandlingConfig:
    """Normalizes string, enum, mapping, or model inputs into ``NullPrimaryKeyHandlingConfig``."""
    if raw is None:
        return NullPrimaryKeyHandlingConfig()
    if isinstance(raw, NullPrimaryKeyHandlingConfig):
        return raw
    if isinstance(raw, NullPrimaryKeyHandlingMode):
        return NullPrimaryKeyHandlingConfig(mode=raw)
    if isinstance(raw, str):
        try:
            return NullPrimaryKeyHandlingConfig(
                mode=NullPrimaryKeyHandlingMode(raw.strip().lower())
            )
        except ValueError as exc:
            raise CortexConfigError(
                f"Invalid 'nullPrimaryKeyHandling' mode: {raw!r}.",
                hint="Use 'preserve' or 'sap_initial_value'.",
            ) from exc
    if isinstance(raw, Mapping):
        try:
            return NullPrimaryKeyHandlingConfig.model_validate(raw)
        except Exception as exc:
            raise CortexConfigError(
                f"Invalid 'nullPrimaryKeyHandling' configuration: {exc}",
                hint="Configure mode ('preserve' | 'sap_initial_value') with optional table list.",
            ) from exc
    raise CortexConfigError(
        f"Invalid 'nullPrimaryKeyHandling' value of type {type(raw).__name__}.",
        hint="Use 'preserve', 'sap_initial_value', or a structured policy object.",
    )


def _parse_module_null_pk_policy(module_settings: Any) -> NullPrimaryKeyHandlingConfig:
    """Extracts the module-level SAP null primary-key policy from model or mapping settings."""
    if isinstance(module_settings, SAPModuleSettings):
        return _coerce_null_pk_policy(module_settings.null_primary_key_handling)
    if isinstance(module_settings, Mapping):
        raw = module_settings.get("nullPrimaryKeyHandling")
        if raw is None:
            raw = module_settings.get("null_primary_key_handling")
        return _coerce_null_pk_policy(raw)
    return NullPrimaryKeyHandlingConfig()


def _resolve_table_null_pk_mode(
    table_config: SapFoundationTableItem,
    module_policy: NullPrimaryKeyHandlingConfig,
) -> tuple[NullPrimaryKeyHandlingMode, bool]:
    """Resolves effective mode and whether stripped-DD03L per-table opt-in fallback applies."""
    if table_config.target and table_config.target.null_primary_key_handling is not None:
        mode = table_config.target.null_primary_key_handling
        return mode, mode == NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE
    table_names = table_config.match_names
    if module_policy.include_tables is not None:
        if any(str(t).lower() in table_names for t in module_policy.include_tables):
            return NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE, False
        return NullPrimaryKeyHandlingMode.PRESERVE, False
    if module_policy.exclude_tables is not None and any(
        str(t).lower() in table_names for t in module_policy.exclude_tables
    ):
        return NullPrimaryKeyHandlingMode.PRESERVE, False
    return module_policy.mode, False


def _resolve_key_normalization_defaults(
    *,
    keys: Sequence[str],
    column_types: Mapping[str, str],
    key_field_metadata: Mapping[str, Mapping[str, Any]] | None,
    target_name: str,
) -> dict[str, str] | None:
    """Computes DDIC-aware NULL replacement defaults per BigQuery ``STRING`` primary key.

    Args:
        keys: Primary key column list for the SAP table.
        column_types: Physical BigQuery column type mapping.
        key_field_metadata: Optional DDIC metadata map (``datatype`` and ``length``) per key.
        target_name: Target table name used for diagnostic warnings.

    Returns:
        Mapping ``{key_name: default_literal}`` when DDIC metadata is present, or ``None``
        when DDIC metadata is unavailable (caller fails closed to ``{}`` for module-level
        settings and allows legacy ``STRING -> ''`` fallback only on explicit per-table
        ``target.null_primary_key_handling=sap_initial_value``).
    """
    bq_base_types = {
        str(col).lower(): str(dtype or "").split("<", 1)[0].split("(", 1)[0].strip().upper()
        for col, dtype in column_types.items()
    }
    missing_key_types = [k for k in keys if not bq_base_types.get(str(k).lower())]
    if missing_key_types:
        raise CortexBuildError(
            f"Cannot apply 'sap_initial_value' null primary key handling for SAP table "
            f"'{target_name}': missing physical BigQuery column type(s) for primary key(s) "
            f"{', '.join(missing_key_types)}.",
            hint=(
                "Ensure INFORMATION_SCHEMA.COLUMNS metadata is available during build so DDIC "
                "CHAR/NUMC primary keys are not silently skipped."
            ),
        )

    if key_field_metadata is None:
        return None
    ddic_by_lower = {
        str(col).lower(): meta
        for col, meta in key_field_metadata.items()
        if isinstance(meta, Mapping)
    }

    defaults: dict[str, str] = {}
    seen_lower: set[str] = set()
    for key in keys:
        lower_k = str(key).lower()
        if lower_k in seen_lower or bq_base_types.get(lower_k) != "STRING":
            continue
        seen_lower.add(lower_k)
        meta = ddic_by_lower.get(lower_k)
        if meta is None:
            logger.warning(
                "Skipping primary key normalization for %s.%s because DD03L metadata is missing.",
                target_name,
                key,
            )
            continue
        dtype = str(meta.get("datatype") or "").strip().upper()
        if dtype in _SAP_CHAR_FAMILY_DDIC_TYPES:
            defaults[key] = ""
        elif dtype == "NUMC":
            raw_len = meta.get("length")
            if (
                isinstance(raw_len, int)
                and not isinstance(raw_len, bool)
                and 1 <= raw_len <= _MAX_SAP_NUMC_LENGTH
            ):
                defaults[key] = "0" * raw_len
            else:
                logger.warning(
                    "Skipping NUMC primary key normalization for %s.%s because DD03L length is "
                    "missing or invalid (%r).",
                    target_name,
                    key,
                    raw_len,
                )
    return defaults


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
    null_primary_key_handling: NullPrimaryKeyHandlingMode
    | NullPrimaryKeyHandlingConfig
    | str
    | None = None,
    key_field_metadata: Mapping[str, Mapping[str, Any]] | None = None,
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
    update_partition_filter = FoundationBuilder.resolve_partition_pruning(
        table_config,
        target_name,
        column_types=column_types,
        default_lookback_minutes=0,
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
    has_assertions = bool(assertions and assertions.get("enabled") is not False)
    module_policy = _coerce_null_pk_policy(null_primary_key_handling)
    resolved_mode, explicit_target_opt_in = _resolve_table_null_pk_mode(table_config, module_policy)
    normalized_key_defaults: dict[str, str] | None = None
    if resolved_mode == NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE:
        normalized_key_defaults = _resolve_key_normalization_defaults(
            keys=keys,
            column_types=column_types,
            key_field_metadata=key_field_metadata,
            target_name=target_name,
        )
        if normalized_key_defaults is None:
            if explicit_target_opt_in:
                logger.warning(
                    "DD03L datatype metadata unavailable for SAP Foundation table '%s'; "
                    "applying explicit target.nullPrimaryKeyHandling empty-string fallback "
                    "for BigQuery STRING primary keys.",
                    target_name,
                )
            else:
                normalized_key_defaults = {}
                logger.warning(
                    "DD03L datatype metadata unavailable for SAP Foundation table '%s'; "
                    "skipping module-level sap_initial_value normalization to avoid coercing NUMC "
                    "keys to ''. Replicate DD03L.DATATYPE/LENG or set "
                    "target.nullPrimaryKeyHandling: sap_initial_value on verified CHAR-key tables.",
                    target_name,
                )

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
        update_partition_filter_js=(
            json.dumps(update_partition_filter) if update_partition_filter is not None else None
        ),
        lookback_minutes=lookback_minutes,
        cluster=resolved_cluster,
        labels=labels,
        assertions=assertions,
        has_assertions=has_assertions,
        security=security,
        null_primary_key_handling=resolved_mode.value,
        normalized_key_defaults=normalized_key_defaults,
    )


__all__ = (
    "SapDataFoundationBuilder",
    "_render_data_foundation_js",
    "_resolve_partition_details",
)
