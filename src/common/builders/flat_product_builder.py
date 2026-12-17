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

"""Stateless structural builder for flat (non-sectioned) Data Product plugins."""

from __future__ import annotations

import dataclasses
import inspect
import json
import logging
import pathlib
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar, Final

import pydantic
import yaml

from common.builders.assertion_resolver import (
    collect_assertion_referenced_tables,
    record_blocking_assertions,
    resolve_table_assertions,
)
from common.builders.base import ModuleBuilder
from common.builders.context import (
    AssertionBuildContext,
    BuildContext,
    SecurityBuildContext,
)
from common.builders.security_resolver import (
    extract_definition_table_refs,
    resolve_table_security,
)
from common.errors import CortexConfigError
from common.schemas import (
    annotation_schema,
    manifest_schema,
)
from common.schemas.enums import (
    ConfigModuleCategory,
    MaterializationType,
    PartitionDataType,
)
from common.schemas.partitioning import (
    compile_partition_pruning_filter,
    declared_column_type,
    validate_partition_details,
)
from common.schemas.protocols import ProductTableSettingsProtocol
from common.schemas.table_settings_schema import (
    MAX_LOOKBACK_MINUTES,
    FlatProductTableSettings,
    LookbackMinutesAdapter,
    ProductTableItem,
    merge_product_table_maps,
    validate_partition_pruning_lookback_window,
    validate_unique_key_prune_partition_conflict,
)
from common.schemas.workspace_schema import (
    ResolvedModule,
    ResolvedProductModule,
)
from common.utils import labels as labels_util
from common.utils.dataform_js import DataformVar, serialize_module_settings
from common.utils.deprecation import warn_deprecated

logger = logging.getLogger(__name__)
# Default steady-state lookback window applied by incremental.js when lookbackMinutes is omitted.
_DEFAULT_INCREMENTAL_LOOKBACK_MINUTES: Final[int] = 30


class FlatProductBuilder(ModuleBuilder[ResolvedProductModule]):
    """Stateless structural builder for flat (non-sectioned) Data Product plugins."""

    plugin_id: ClassVar[str | None] = "flat_product"
    legacy_aliases: ClassVar[tuple[str, ...]] = ("sap_bdc_product",)
    table_settings_schema: ClassVar[type[pydantic.BaseModel] | None] = FlatProductTableSettings
    default_materialization_type: ClassVar[MaterializationType | None] = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        _validate_product_table_settings_schema(cls)

    @staticmethod
    def _resolve_partition_details(
        table_config: ProductTableItem,
        table_name: str,
    ) -> dict[str, Any] | None:
        """Returns the partition details a product table is published with, or ``None``.

        A product has no source table to read a time column's type from, so ``dataType``
        supplies the column's type for ``partitionType: time``. The settings are checked
        against it and a ``CortexConfigError`` is raised for settings BigQuery would reject.
        The partition expression is rendered from these details by ``publish_config.js``.

        Omitting ``dataType`` with ``partitionType: time`` on a product is deprecated and
        leaves the table unpartitioned, preserving Cortex 7.0 behavior until 8.0.
        """
        details = table_config.partition_details
        if details is None:
            return None
        column_type = declared_column_type(details)
        if column_type is None:
            message = (
                f"Omitting 'dataType' with 'partitionType: time' on product table "
                f"'{table_name}' is deprecated and leaves the table unpartitioned. Set "
                f"'dataType' to '{PartitionDataType.DATE.value}', "
                f"'{PartitionDataType.DATETIME.value}' or "
                f"'{PartitionDataType.TIMESTAMP.value}' for column '{details.column}'."
            )
            logger.warning(message)
            warn_deprecated(message, removal_version="8.0")
            return None
        validate_partition_details(details, column_type, table_name)
        return details.model_dump(by_alias=True, exclude_none=True, mode="json")

    @staticmethod
    def _get_cluster_config(
        table_config: ProductTableItem,
    ) -> dict[str, Any]:
        """Returns the BigQuery ``clusterBy`` configuration for a product table."""
        config: dict[str, Any] = {}
        cluster_details = table_config.cluster_details
        if cluster_details and cluster_details.columns:
            config["clusterBy"] = cluster_details.columns
        return config

    def _load_validated_default_table_settings(
        self,
        resolved_module: ResolvedProductModule,
        *,
        version: str | None,
    ) -> dict[str, ProductTableItem]:
        """Loads and validates ``table_settings.default.yaml`` against ``table_settings_schema``."""
        if self.table_settings_schema is None:
            return {}
        default_settings_file = resolved_module.module_dir / "table_settings.default.yaml"
        if not default_settings_file.is_file():
            return {}
        try:
            with open(default_settings_file, encoding="utf-8") as f:
                raw = yaml.safe_load(f)
            raw_payload: Any = {} if raw is None else raw
            parsed = self.table_settings_schema.model_validate(raw_payload)
        except (OSError, yaml.YAMLError, pydantic.ValidationError) as exc:
            raise CortexConfigError(
                f"Invalid default table settings in '{default_settings_file}' "
                f"for module '{resolved_module.module_id}': {exc}"
            ) from exc
        if not isinstance(parsed, ProductTableSettingsProtocol):
            raise CortexConfigError(
                f"Table settings schema '{self.table_settings_schema.__name__}' "
                f"for module '{resolved_module.module_id}' does not implement "
                "ProductTableSettingsProtocol."
            )
        return dict(parsed.get_table_map(version=version))

    def _resolve_settings_variant(
        self,
        resolved_module: ResolvedProductModule,
    ) -> str | None:
        """Resolves the active variant used when reading table settings for ``resolved_module``."""
        return resolved_module.active_variant

    def get_effective_table_settings(
        self,
        resolved_module: ResolvedProductModule,
    ) -> Mapping[str, ProductTableItem]:
        """Returns the active ``table_name -> ProductTableItem`` mapping for ``resolved_module``."""
        if self.table_settings_schema is None:
            return {}
        active_variant = self._resolve_settings_variant(resolved_module)
        eff = resolved_module.effective_table_settings
        if isinstance(eff, Mapping) and resolved_module.is_table_settings_configured:
            return eff

        default_settings_file = resolved_module.module_dir / "table_settings.default.yaml"
        has_default_file = default_settings_file.is_file()
        ts = resolved_module.table_settings
        if not resolved_module.is_table_settings_configured or ts is None:
            if not has_default_file:
                raise CortexConfigError(
                    f"No table settings found for module '{resolved_module.module_id}'."
                )
            return self.load_default_table_settings(resolved_module)

        default_map = self.load_default_table_settings(resolved_module) if has_default_file else {}
        override_map = ts.get_table_map(version=active_variant)
        known_stems = {
            fp.stem
            for fp in self.discover_definition_files(
                resolved_module.module_dir,
                active_variant=active_variant,
            ).values()
        }
        return merge_product_table_maps(default_map, override_map, known_stems=known_stems)

    def load_default_table_settings(
        self,
        resolved_module: ResolvedProductModule,
    ) -> Mapping[str, ProductTableItem]:
        """Loads default table settings from ``table_settings.default.yaml`` if present."""
        return self._load_validated_default_table_settings(
            resolved_module,
            version=resolved_module.active_variant,
        )

    @classmethod
    def discover_definition_files(
        cls,
        module_dir: pathlib.Path,
        active_variant: str | None = None,
        *,
        warn_overrides: bool = False,
    ) -> dict[str, pathlib.Path]:
        """Discovers sorted ``.js`` and ``.sqlx`` files in ``module_dir / 'definitions'``."""
        del active_variant, warn_overrides
        definitions_dir = module_dir / "definitions"
        files_to_process: dict[str, pathlib.Path] = {}
        if definitions_dir.exists():
            for ext in ("*.js", "*.sqlx"):
                for source_file in sorted(definitions_dir.glob(ext)):
                    if source_file.is_file():
                        files_to_process[source_file.name] = source_file
        return files_to_process

    def discover_definitions(
        self,
        resolved_module: ResolvedProductModule,
    ) -> dict[str, pathlib.Path]:
        """Discovers sorted ``.js`` and ``.sqlx`` files in ``definitions/``."""
        return self.discover_definition_files(
            resolved_module.module_dir,
            active_variant=resolved_module.active_variant,
        )

    def load_annotations(
        self,
        resolved_module: ResolvedProductModule,
        table_name: str,
    ) -> annotation_schema.TableAnnotation | None:
        """Loads table annotations using ``resolved_module``'s variant-aware search dirs."""
        if isinstance(resolved_module, ResolvedModule):
            return resolved_module.load_table_annotation(
                table_name,
                loader=self.load_annotation_file,
            )
        candidate_names = [f"{table_name}.yaml"]
        lower_name = f"{table_name.lower()}.yaml"
        if lower_name not in candidate_names:
            candidate_names.append(lower_name)
        for search_dir in resolved_module._annotation_search_dirs():
            if not search_dir.is_dir():
                continue
            try:
                existing_names = {entry.name for entry in search_dir.iterdir()}
            except OSError:
                existing_names = set()
            for candidate_name in candidate_names:
                if candidate_name in existing_names and (search_dir / candidate_name).is_file():
                    return self.load_annotation_file(search_dir / candidate_name)
        return None

    def build_table_config(
        self,
        *,
        table_name: str,
        t_config: ProductTableItem | None,
        module_id: str,
        module_path: str,
        manifest: manifest_schema.ManifestConfig,
        annotations: annotation_schema.TableAnnotation | None = None,
        assertion_context: AssertionBuildContext | None = None,
        security_context: SecurityBuildContext | None = None,
        resolved_materialization_type: str | None = None,
        definition_stem: str | None = None,
    ) -> dict[str, Any]:
        """Builds the ``tableConfig`` object injected into Dataform definitions."""
        table_config: dict[str, Any] = {"tableName": table_name}

        raw_category = (
            manifest.category.value
            if getattr(manifest, "category", None) and hasattr(manifest.category, "value")
            else None
        )
        raw_type = module_path.rsplit(".", 1)[-1] if module_path else None

        module_labels = labels_util.get_module_labels(
            module_id=module_id,
            namespaced_type=module_path or None,
            module_category=raw_category if isinstance(raw_category, str) else None,
            module_type=raw_type,
        )
        labels: dict[str, str] = {}

        bigquery_config: dict[str, Any] = {}
        user_bq_labels: dict[str, str] = {}
        if t_config:
            if t_config.dataform_tags:
                table_config["tags"] = t_config.dataform_tags
            explicit_mt = "materialization_type" in t_config.model_fields_set
            if explicit_mt or self.default_materialization_type is None:
                table_config["materializationType"] = t_config.materialization_type.value
            else:
                table_config["materializationType"] = self.default_materialization_type.value

            if t_config.bigquery is not None:
                bigquery_config = dict(t_config.bigquery)
                raw_bq_labels = bigquery_config.get("labels")
                if isinstance(raw_bq_labels, dict):
                    user_bq_labels = {str(k): str(v) for k, v in raw_bq_labels.items()}
            if t_config.filters is not None:
                table_config["filters"] = t_config.filters
            if t_config.model_extra:
                for k_extra, v_extra in t_config.model_extra.items():
                    table_config[k_extra] = v_extra

            bigquery_config.update(self._get_cluster_config(t_config))
            if table_config["materializationType"] != MaterializationType.VIEW.value:
                partition_details = self._resolve_partition_details(t_config, table_name)
                if partition_details:
                    table_config["partitionDetails"] = partition_details

            effective_mt = resolved_materialization_type or table_config.get("materializationType")
            validated_lookback: int | None = None
            if t_config.lookback_minutes is not None:
                if effective_mt != MaterializationType.INCREMENTAL.value:
                    raise CortexConfigError(
                        f"'lookbackMinutes' on table '{table_name}' is only supported for "
                        f"'incremental' materialization, not '{effective_mt}'.",
                        hint=(
                            f"Set 'materializationType: incremental' on '{table_name}' or remove "
                            "'lookbackMinutes'."
                        ),
                    )
                try:
                    validated_lookback = LookbackMinutesAdapter.validate_python(
                        t_config.lookback_minutes
                    )
                except pydantic.ValidationError as exc:
                    raise CortexConfigError(
                        f"Invalid 'lookbackMinutes' for table '{table_name}': {exc}",
                        hint=f"Provide an integer between 0 and {MAX_LOOKBACK_MINUTES}.",
                    ) from exc
                table_config["lookbackMinutes"] = validated_lookback

            legacy_bq_upf = bigquery_config.get("updatePartitionFilter")
            has_legacy_bq_upf = legacy_bq_upf is not None
            if not has_legacy_bq_upf:
                bigquery_config.pop("updatePartitionFilter", None)

            if t_config.partition_pruning is not None and has_legacy_bq_upf:
                raise CortexConfigError(
                    f"Table '{table_name}': cannot combine 'partitionPruning' with legacy "
                    "'bigquery.updatePartitionFilter'.",
                    hint=(
                        f"Remove 'bigquery.updatePartitionFilter' on '{table_name}' and keep "
                        "declarative 'partitionPruning'."
                    ),
                )

            if t_config.partition_pruning is not None:
                if effective_mt != MaterializationType.INCREMENTAL.value:
                    raise CortexConfigError(
                        f"'partitionPruning' on table '{table_name}' is only supported for "
                        f"'incremental' materialization, not '{effective_mt}'.",
                        hint=(
                            f"Set 'materializationType: incremental' on '{table_name}' or remove "
                            "'partitionPruning'."
                        ),
                    )
                compiled_upf = compile_partition_pruning_filter(
                    t_config.partition_pruning,
                    t_config.partition_details,
                    table_name,
                )
                effective_lookback = (
                    validated_lookback
                    if validated_lookback is not None
                    else _DEFAULT_INCREMENTAL_LOOKBACK_MINUTES
                )
                try:
                    validate_partition_pruning_lookback_window(
                        t_config.partition_pruning,
                        effective_lookback,
                        table_label=table_name,
                    )
                except ValueError as exc:
                    raise CortexConfigError(
                        str(exc),
                        hint=(
                            f"Increase 'partitionPruning' on '{table_name}' so its rolling window "
                            f"strictly exceeds effective steady-state 'lookbackMinutes' "
                            f"({effective_lookback} minutes), or reduce 'lookbackMinutes'."
                        ),
                    ) from exc
                try:
                    validate_unique_key_prune_partition_conflict(
                        t_config.assertions,
                        table_label=table_name,
                    )
                except ValueError as exc:
                    raise CortexConfigError(
                        str(exc),
                        hint=(
                            f"Set 'prunePartition: false' on unique_key assertions for "
                            f"'{table_name}' so duplicates across partitions are detected, or "
                            "remove 'partitionPruning'."
                        ),
                    ) from exc
                is_rolling_tz_default = (
                    (
                        t_config.partition_pruning.lookback_days is not None
                        or t_config.partition_pruning.lookback_hours is not None
                    )
                    and t_config.partition_pruning.time_zone is None
                    and t_config.partition_details is not None
                    and declared_column_type(t_config.partition_details) in {"DATE", "DATETIME"}
                )
                tz_note = (
                    " Rolling DATE/DATETIME bounds default to timeZone='UTC'; set "
                    "'partitionPruning.timeZone' if your source system operates in another time "
                    "zone."
                    if is_rolling_tz_default
                    else ""
                )
                logger.warning(
                    "Product table '%s' enables opt-in 'partitionPruning' (compiled filter: %r; "
                    "rolling bounds snap down to the configured timeGrain boundary). Ensure the "
                    "partition column stays immutable for each row's lifetime (never a change "
                    "date or reschedulable date) and the rolling window exceeds the business "
                    "update horizon plus effective steady-state 'lookbackMinutes' (%d minutes) "
                    "(BigQuery's __NULL__ partition does not match range predicates); use "
                    "'--vars=cortex_partition_filter_mode=disabled' (or automatic suppression "
                    "under '--vars=cortex_watermark_override=2025-01-01T00:00:00Z' or "
                    "'--vars=cortex_lookback_minutes=<N>' with N > 0) during backfills.%s",
                    table_name,
                    compiled_upf,
                    effective_lookback,
                    tz_note,
                )
                bigquery_config["updatePartitionFilter"] = compiled_upf
            elif (
                has_legacy_bq_upf
                and effective_mt == MaterializationType.INCREMENTAL.value
                and (not isinstance(legacy_bq_upf, str) or legacy_bq_upf.strip())
            ):
                try:
                    validate_unique_key_prune_partition_conflict(
                        t_config.assertions,
                        table_label=table_name,
                        setting_name="bigquery.updatePartitionFilter",
                    )
                except ValueError as exc:
                    raise CortexConfigError(
                        str(exc),
                        hint=(
                            f"Set 'prunePartition: false' on unique_key assertions for "
                            f"'{table_name}' so duplicates across partitions are detected, or "
                            "migrate to 'partitionPruning'."
                        ),
                    ) from exc
            if user_bq_labels:
                labels.update(user_bq_labels)
            if t_config.big_query_labels:
                labels_dict = {label.key: label.value for label in t_config.big_query_labels}
                labels.update(labels_dict)

            if t_config.assertions and assertion_context is not None:
                resolved_assertions = resolve_table_assertions(
                    t_config.assertions,
                    assertion_context.module_id,
                    table_name,
                    list(assertion_context.search_dirs),
                    assertion_context.severity_policy,
                    assertions_enabled=assertion_context.assertions_enabled,
                )
                if resolved_assertions:
                    table_config["assertions"] = resolved_assertions
                    record_blocking_assertions(
                        assertion_context.blocking_assertions,
                        ConfigModuleCategory.PRODUCT,
                        assertion_context.module_id,
                        table_name,
                        resolved_assertions,
                    )
        elif self.default_materialization_type is not None:
            table_config["materializationType"] = self.default_materialization_type.value

        labels.update(module_labels)

        if labels:
            sanitized_labels = labels_util.sanitize_labels(labels)
            table_config["labels"] = sanitized_labels
            bigquery_config["labels"] = sanitized_labels

        if bigquery_config:
            table_config["bigquery"] = bigquery_config

        if annotations:
            if annotations.description:
                table_config["description"] = annotations.description
            if annotations.fields:
                columns_dict = annotation_schema.build_dataform_columns(annotations.fields)
                if columns_dict:
                    table_config["columns"] = columns_dict

        if security_context is not None:
            annotated_columns = (
                [field.name for field in annotations.fields if field.name and not field.fields]
                if annotations is not None and annotations.fields is not None
                else None
            )
            known_mt = resolved_materialization_type
            if known_mt is None:
                if t_config is not None and "materialization_type" in t_config.model_fields_set:
                    known_mt = t_config.materialization_type.value
                elif self.default_materialization_type is not None:
                    known_mt = self.default_materialization_type.value
            resolved_security = resolve_table_security(
                module_id=security_context.module_id,
                module_config=security_context.module_config,
                global_config=security_context.global_config,
                workspace=security_context.workspace,
                table_name=table_name,
                definition_stem=definition_stem,
                columns=annotated_columns,
                materialization_type=known_mt,
                table_security=t_config.security if t_config else None,
                sources_registry=security_context.sources_registry,
                tracker=security_context.tracker,
                catalog_service=security_context.catalog_service,
            )
            if resolved_security is not None:
                table_config["security"] = resolved_security.to_table_config_dict()

        return table_config

    def build_module_context(
        self,
        resolved_module: ResolvedProductModule,
    ) -> dict[str, Any]:
        """Builds the ``moduleContext`` object injected into Dataform definitions."""
        return {"moduleId": resolved_module.module_id}

    def process_definition_file(
        self,
        file_path: pathlib.Path,
        table_config: dict[str, Any],
        module_context: dict[str, Any],
    ) -> str:
        """Reads a definition file and replaces context/config placeholders."""
        content = file_path.read_text(encoding="utf-8")
        context_str = f"const moduleContext = {json.dumps(module_context, indent=2)};"
        config_str = f"const tableConfig = {json.dumps(table_config, indent=2)};"
        content = content.replace("// ___MODULE_CONTEXT___", context_str)
        content = content.replace("// ___TABLE_CONFIG___", config_str)
        return content

    def _collect_assertion_upstream_tables(
        self,
        resolved_module: ResolvedProductModule,
        assertion_context: AssertionBuildContext,
    ) -> list[str]:
        """Collects upstream table names referenced by enabled assertions on this product."""
        if not assertion_context.assertions_enabled:
            return []

        seen: set[str] = set()
        referenced: list[str] = []
        for stem_name, item in self.get_effective_table_settings(resolved_module).items():
            if not item.enabled or item.assertions is None:
                continue
            pub_name = item.table_name or str(stem_name)
            resolved = resolve_table_assertions(
                item.assertions,
                resolved_module.module_id,
                pub_name,
                list(assertion_context.search_dirs),
                assertion_context.severity_policy,
                assertions_enabled=True,
            )
            for ref_table in collect_assertion_referenced_tables(resolved):
                if ref_table not in seen:
                    seen.add(ref_table)
                    referenced.append(ref_table)
        return referenced

    @staticmethod
    def _serialize_module_settings(
        module_settings: pydantic.BaseModel | Mapping[str, Any] | None,
        *,
        module_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Converts validated ``moduleSettings`` into a plain JSON-serializable ``dict``."""
        return serialize_module_settings(module_settings, module_id=module_id)

    def _register_product_config_entry(
        self,
        resolved_module: ResolvedProductModule,
        ctx: BuildContext,
        assertion_context: AssertionBuildContext,
    ) -> None:
        """Registers ``config.product[module_id]`` in ``ctx``."""
        assertion_upstream_tables = self._collect_assertion_upstream_tables(
            resolved_module, assertion_context
        )
        active_ver = resolved_module.active_variant
        sources: dict[str, Any] = {}

        for dep_key, dep_info in resolved_module.manifest.dependencies.items():
            upstream = resolved_module.resolved_dependencies.get(dep_key)
            if upstream is None:
                if not dep_info.is_active_for_version(active_ver):
                    continue
                raise CortexConfigError(
                    f"Module '{resolved_module.module_id}' is missing required dependency "
                    f"'{dep_key}' defined in manifest.",
                    hint=(
                        "Provide a mapping in dependencyBindings under your product configuration."
                    ),
                )
            sec_upstream = resolved_module.security_upstream_refs.get(dep_key, ())
            extra_upstream = [*assertion_upstream_tables, *sec_upstream]
            sources[dep_key] = upstream.build_source_config(
                dep_key=dep_key,
                dep_info=dep_info,
                consumer_variant=resolved_module.variant,
                dependency_domain=self.variant_domain,
                assertion_upstream_tables=extra_upstream,
                catalog_service=ctx.catalog_service,
            )
        ds = resolved_module.target_dataset
        config_entry: dict[str, Any] = {
            "targetProjectId": DataformVar(ds.project_id, [f"cortex_datasets_{ds.id}_projectId"]),
            "targetDatasetId": DataformVar(ds.dataset_id, [f"cortex_datasets_{ds.id}_datasetId"]),
            "sources": sources,
        }
        serialized_settings = self._serialize_module_settings(
            resolved_module.module_settings,
            module_id=resolved_module.module_id,
        )
        if serialized_settings is not None:
            # Wrap with empty DataformVar fallbacks so dict_to_js_with_vars emits literal JSON
            # into includes/config.js without generating colliding or non-string vars in
            # workflow_settings.yaml (which would also break falsy values like 0, false, or null).
            config_entry["moduleSettings"] = DataformVar(serialized_settings, [])

        ctx.add_config_entry(
            ConfigModuleCategory.PRODUCT.value,
            resolved_module.module_id,
            config_entry,
        )

    def build(self, node: ResolvedProductModule, ctx: BuildContext) -> None:
        """Compiles a Data Product module into rendered Dataform ``.js``/``.sqlx`` definitions."""
        resolved_module = node
        module_id = resolved_module.module_id
        logger.info("Generating data product %s...", module_id)

        assertion_context = self.build_assertion_context(resolved_module, ctx)
        security_context = self.build_security_context(resolved_module, ctx)
        self._register_product_config_entry(resolved_module, ctx, assertion_context)

        table_configs = self.get_effective_table_settings(resolved_module)
        logger.info(
            "Loaded %d table configurations for data product %s",
            len(table_configs),
            module_id,
        )

        files_to_process = self.discover_definitions(resolved_module)
        output_dir = ctx.module_output_dir(resolved_module)
        output_dir.mkdir(parents=True, exist_ok=True)

        if not files_to_process:
            logger.error(
                "No definition files found in %s",
                resolved_module.module_dir / "definitions",
            )
            return

        discovered_stems = frozenset(fp.stem for fp in files_to_process.values())
        resolved_tables, matched_config_keys = resolve_product_definition_tables(
            files_to_process,
            table_configs,
        )

        seen_published_names: dict[str, pathlib.Path] = {}
        for file_path, (published_name, tc) in resolved_tables.items():
            if tc is not None and not tc.enabled:
                continue
            if published_name in seen_published_names:
                prev_file = seen_published_names[published_name]
                raise CortexConfigError(
                    f"Duplicate published table name '{published_name}' in module '{module_id}': "
                    f"both '{prev_file.name}' and '{file_path.name}' resolve to '{published_name}'."
                )
            seen_published_names[published_name] = file_path

        unmatched_keys = sorted(
            config_table_name
            for config_table_name in table_configs
            if config_table_name not in matched_config_keys
        )
        if unmatched_keys:
            logger.warning(
                "Table settings for module '%s' contain entries with no matching definition "
                "file: %s",
                module_id,
                ", ".join(unmatched_keys),
            )

        annotation_module = resolved_module
        if isinstance(resolved_module, ResolvedProductModule) and (
            not resolved_module.published_to_stem or not resolved_module.all_definition_stems
        ):
            local_pub_to_stem: dict[str, str] = dict(resolved_module.published_to_stem)
            if not local_pub_to_stem:
                for fp, (pub_name, tc) in resolved_tables.items():
                    if tc is None or tc.enabled:
                        local_pub_to_stem[pub_name] = fp.stem
                for fp, (pub_name, tc) in resolved_tables.items():
                    if tc is not None and not tc.enabled:
                        local_pub_to_stem.setdefault(pub_name, fp.stem)
            annotation_module = dataclasses.replace(
                resolved_module,
                published_to_stem=MappingProxyType(local_pub_to_stem),
                all_definition_stems=resolved_module.all_definition_stems or discovered_stems,
            )

        for file_path, (published_name, t_config) in resolved_tables.items():
            if t_config and not t_config.enabled:
                logger.info("Table %s is disabled in settings. Skipping.", published_name)
                continue

            annotations = self.load_annotations(annotation_module, published_name)

            resolved_mt = (
                resolved_module.table_materializations.get(published_name)
                if isinstance(resolved_module, ResolvedProductModule)
                else None
            )
            table_config = self.build_table_config(
                table_name=published_name,
                t_config=t_config,
                module_id=module_id,
                module_path=resolved_module.module_path,
                manifest=resolved_module.manifest,
                annotations=annotations,
                assertion_context=assertion_context,
                security_context=security_context,
                resolved_materialization_type=resolved_mt,
                definition_stem=file_path.stem,
            )
            module_context = self.build_module_context(resolved_module)

            raw_def_text = file_path.read_text(encoding="utf-8")
            if security_context is not None and security_context.tracker is not None:
                tgt_ds = getattr(resolved_module, "target_dataset", None)
                tgt_ds_id = (
                    str(tgt_ds.dataset_id)
                    if tgt_ds is not None and getattr(tgt_ds, "dataset_id", None)
                    else None
                )
                def_refs = extract_definition_table_refs(raw_def_text, target_dataset_id=tgt_ds_id)
                if def_refs:
                    security_context.tracker.record_table_refs(
                        module_id,
                        published_name,
                        def_refs,
                        definition_stem=file_path.stem,
                    )

            content = self.process_definition_file(file_path, table_config, module_context)
            out_file = output_dir / file_path.name
            out_file.write_text(content, encoding="utf-8")
            logger.info("Processed and copied %s to %s", file_path.name, output_dir)

        logger.info("Successfully built data product %s.", module_id)


def _validate_product_table_settings_schema(cls: type[Any]) -> None:
    """Validates that ``cls.table_settings_schema`` satisfies ``ProductTableSettingsProtocol``."""
    schema_cls = getattr(cls, "table_settings_schema", None)
    if schema_cls is None:
        return
    if not (isinstance(schema_cls, type) and issubclass(schema_cls, pydantic.BaseModel)):
        raise TypeError(
            f"{cls.__name__}.table_settings_schema must be None or a pydantic.BaseModel "
            f"subclass, got {schema_cls!r}."
        )
    if (
        inspect.isabstract(schema_cls)
        or not callable(getattr(schema_cls, "get_table_map", None))
        or not callable(getattr(schema_cls, "iter_enabled_table_items", None))
        or not callable(getattr(schema_cls, "get_enabled_tables", None))
    ):
        raise TypeError(
            f"{cls.__name__} sets table_settings_schema ({schema_cls.__name__}) "
            "that does not implement ProductTableSettingsProtocol; subclass "
            "FlatProductTableSettings, VersionedProductTableSettings, or "
            "ProductTableSettingsBase."
        )


def resolve_product_definition_tables(
    files_to_process: Mapping[str, pathlib.Path],
    table_configs: Mapping[str, ProductTableItem],
) -> tuple[dict[pathlib.Path, tuple[str, ProductTableItem | None]], set[str]]:
    """Matches discovered definition files against effective ``table_configs``."""
    resolved_tables: dict[pathlib.Path, tuple[str, ProductTableItem | None]] = {}
    matched_config_keys: set[str] = set()
    exact_stems = {fp.stem for fp in files_to_process.values()}

    for file_path in files_to_process.values():
        stem_name = file_path.stem
        stem_lower = stem_name.lower()
        t_config: ProductTableItem | None = None
        if stem_name in table_configs:
            t_config = table_configs[stem_name]
            matched_config_keys.add(stem_name)
        else:
            for cfg_key, cfg_item in table_configs.items():
                if cfg_key not in exact_stems and cfg_key.lower() == stem_lower:
                    t_config = cfg_item
                    matched_config_keys.add(cfg_key)
                    break

        published_name = (
            t_config.table_name if (t_config is not None and t_config.table_name) else stem_name
        )
        resolved_tables[file_path] = (published_name, t_config)

    return resolved_tables, matched_config_keys


ProductBuilder = FlatProductBuilder

__all__ = (
    "FlatProductBuilder",
    "ProductBuilder",
    "_validate_product_table_settings_schema",
    "resolve_product_definition_tables",
)
