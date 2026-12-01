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

"""Base builder class for Data Foundation compilation plugins."""

from __future__ import annotations

import inspect
import logging
import pathlib
from collections.abc import Collection, Mapping, Sequence
from typing import Any, ClassVar, cast

import pydantic

from common.builders.assertion_resolver import (
    extract_assertion_table_references,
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
    resolve_table_security,
)
from common.errors import CortexConfigError
from common.schemas.annotation_schema import TableAnnotation
from common.schemas.clustering import validate_cluster_column_type
from common.schemas.enums import ConfigModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.partitioning import declared_column_type, validate_partition_details
from common.schemas.protocols import FoundationTableItemProtocol
from common.schemas.workspace_schema import ResolvedFoundationModule
from common.utils.dataform_js import DataformVar
from common.utils.labels import get_module_labels, sanitize_labels

logger = logging.getLogger(__name__)


class _TrackedSecurityDict(dict[str, Any]):
    """Dict wrapper recording top-level keys accessed during ``render_table_js``."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        super().__init__(data)
        self.read_keys: set[str] = set()

    def __getitem__(self, key: str) -> Any:
        self.read_keys.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            self.read_keys.add(key)
        return super().get(key, default)

    def items(self) -> Any:
        self.read_keys.update(self.keys())
        return super().items()

    def values(self) -> Any:
        self.read_keys.update(self.keys())
        return super().values()

    def __iter__(self) -> Any:
        self.read_keys.update(self.keys())
        return super().__iter__()


class FoundationBuilder(ModuleBuilder[ResolvedFoundationModule]):
    """Concrete template-method base builder class for Data Foundation plugins."""

    supports_table_security: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        _validate_foundation_table_settings_schema(cls)
        _validate_foundation_security_signature(cls)

    @staticmethod
    def register_foundation_config(
        node: ResolvedFoundationModule,
        ctx: BuildContext,
    ) -> None:
        """Registers ``config.foundation[<module_id>]`` when non-external with a target dataset."""
        source_config = node.source_dataset
        if not node.external and node.target_dataset is not None and source_config is not None:
            target = node.target_dataset
            ctx.add_config_entry(
                ConfigModuleCategory.FOUNDATION.value,
                node.module_id,
                {
                    "targetProjectId": DataformVar(
                        target.project_id, [f"cortex_datasets_{target.id}_projectId"]
                    ),
                    "targetDatasetId": DataformVar(
                        target.dataset_id, [f"cortex_datasets_{target.id}_datasetId"]
                    ),
                    "sourceProjectId": DataformVar(
                        source_config.project_id,
                        [f"cortex_datasets_{source_config.id}_projectId"],
                    ),
                    "sourceDatasetId": DataformVar(
                        source_config.dataset_id,
                        [f"cortex_datasets_{source_config.id}_datasetId"],
                    ),
                },
            )

    def validate_foundation_node(self, node: ResolvedFoundationModule) -> None:
        """Pre-flight validation hook executed before table filtering and source registration."""
        del node

    def get_typed_table_items(
        self,
        node: ResolvedFoundationModule,
    ) -> Sequence[FoundationTableItemProtocol]:
        """Returns candidate foundation table items active for ``node``."""
        return list(node.table_settings.get_table_items(version=node.active_variant))

    def register_table_sources(
        self,
        node: ResolvedFoundationModule,
        tables_to_process: Sequence[Any],
        ctx: BuildContext,
        *,
        provider: Any = None,
    ) -> None:
        """Registers raw BigQuery source declarations for ``tables_to_process`` in ``ctx``.

        ``provider`` is the metadata provider :meth:`prepare_metadata` returned, for builders
        whose source table names depend on metadata (for example the exact case of a table
        in the source dataset). It is ``None`` for an ``external: true`` foundation, for
        which no metadata is read. The default declares each table's configured source name.
        """
        del provider
        source_config = node.source_dataset
        if source_config is None:
            return
        for table in tables_to_process:
            base_table = table.resolved_source_table_name
            if base_table:
                ctx.add_source(source_config.project_id, source_config.dataset_id, base_table)

    @staticmethod
    def get_build_project_id(ctx: BuildContext) -> str | None:
        """Returns ``buildEnvironment.buildProjectId`` from workspace global configuration."""
        global_config = ctx.workspace.global_config
        return (
            global_config.build_environment.build_project_id
            if global_config.build_environment
            else None
        )

    def prepare_metadata(
        self,
        node: ResolvedFoundationModule,
        tables_to_process: Sequence[Any],
        ctx: BuildContext,
        **kwargs: Any,
    ) -> Any:
        """Returns the metadata provider that ``render_table_js`` receives for each table.

        ``kwargs`` are the keyword arguments given to :meth:`build_foundation`. ``provider``
        is always among them and is ``None`` unless the caller injected one; an override
        should return an injected provider as is and create its own otherwise.
        """
        del node, tables_to_process, ctx
        return kwargs.get("provider")

    def get_target_table_name(self, table_config: Any) -> str:
        """Resolves the published target table name for ``table_config``."""
        return str(table_config.resolved_target_table_name)

    def resolve_table_annotation(
        self,
        node: ResolvedFoundationModule,
        table_config: Any,
        target_name: str,
    ) -> TableAnnotation:
        """Loads the ``TableAnnotation`` for ``table_config`` (falling back to empty)."""
        del table_config
        return (
            node.load_table_annotation(target_name, loader=self.load_annotation_file)
            or TableAnnotation()
        )

    def get_table_columns(
        self,
        *,
        node: ResolvedFoundationModule,
        table_config: Any,
        provider: Any,
    ) -> Sequence[str] | None:
        """Returns physical column names for ``table_config``, or ``None`` if unavailable."""
        del node
        if isinstance(provider, Mapping) and getattr(
            table_config, "resolved_source_table_name", None
        ):
            cols = provider.get(table_config.resolved_source_table_name)
            if isinstance(cols, Sequence) and not isinstance(cols, (str, bytes)):
                return list(cols)
        return None

    def render_table_js(
        self,
        *,
        node: ResolvedFoundationModule,
        table_config: Any,
        target_name: str,
        provider: Any,
        annotations: TableAnnotation,
        assertions: dict[str, Any] | None,
        cluster_details: dict[str, Any] | None,
        merged_labels: dict[str, str],
    ) -> str:
        """Resolves per-table schema/keys via ``provider`` and renders the Dataform ``.js`` body."""
        del (
            node,
            table_config,
            target_name,
            provider,
            annotations,
            assertions,
            cluster_details,
            merged_labels,
        )
        return ""

    def build(
        self,
        node: ResolvedFoundationModule,
        ctx: BuildContext,
    ) -> None:
        """Template-method lifecycle compiling ``node`` into Dataform foundation artifacts.

        This is the framework's entry point. The metadata provider is whatever
        :meth:`prepare_metadata` creates, typically by reading the source schema from
        BigQuery; use :meth:`build_foundation` to compile against a provider of your own.
        """
        self.build_foundation(node, ctx)

    def build_foundation(
        self,
        node: ResolvedFoundationModule,
        ctx: BuildContext,
        *,
        provider: Any = None,
        **metadata_kwargs: Any,
    ) -> None:
        """Runs the foundation lifecycle, optionally against an injected metadata provider.

        ``build(node, ctx)`` is ``build_foundation(node, ctx)``. Offline builds and tests
        call this method directly, or through a ``build`` override that adds keyword
        arguments and forwards them here.

        Args:
            node: The resolved foundation module to compile.
            ctx: The build context.
            provider: A ready metadata provider to compile against, instead of the one
                :meth:`prepare_metadata` would create. It is passed to
                :meth:`prepare_metadata` as ``provider``.
            **metadata_kwargs: Further keyword arguments passed unchanged to
                :meth:`prepare_metadata`, for builders whose override accepts more than
                ``provider``.
        """
        module_id = node.module_id
        self.register_foundation_config(node, ctx)
        self.validate_foundation_node(node)

        assertion_context = self.build_assertion_context(node, ctx)
        security_context = self.build_security_context(node, ctx)
        raw_items = self.get_typed_table_items(node)
        tables_to_process = self.filter_required_tables(
            raw_items,
            node.required_tables,
            search_dirs=assertion_context.search_dirs,
        )
        if not tables_to_process:
            logger.info(
                "No tables to process for %s based on required_tables filtering.",
                module_id,
            )
            return

        if node.external:
            self.register_table_sources(node, tables_to_process, ctx)
            logger.info(
                "Skipping metadata fetch and JS generation for external data foundation %s.",
                module_id,
            )
            return

        provider = self.prepare_metadata(
            node, tables_to_process, ctx, provider=provider, **metadata_kwargs
        )
        # After the metadata, so that a builder can declare sources under names it resolved.
        self.register_table_sources(node, tables_to_process, ctx, provider=provider)
        output_dir = ctx.module_output_dir(node)
        output_dir.mkdir(parents=True, exist_ok=True)

        emitted_count = 0
        for table_config in tables_to_process:
            if not table_config.resolved_source_table_name:
                continue
            target_name = self.get_target_table_name(table_config)
            columns = self.get_table_columns(
                node=node,
                table_config=table_config,
                provider=provider,
            )
            resolved_security = self.resolve_table_security_for_item(
                table_config,
                target_name,
                columns,
                security_context,
            )
            target_security = table_config.target.security if table_config.target else None
            has_explicit_target_security = target_security is not None and (
                getattr(target_security, "enabled", True) is False
                or bool(getattr(target_security, "column_tags", None))
                or bool(getattr(target_security, "row_access_policies", None))
            )
            has_day1_security = (
                resolved_security is not None
                and resolved_security.get("enabled") is not False
                and bool(
                    resolved_security.get("columnTags")
                    or resolved_security.get("rowAccessPolicies")
                )
            )
            requires_builder_security = has_day1_security or (
                resolved_security is not None and has_explicit_target_security
            )
            if requires_builder_security and not self.supports_table_security:
                raise CortexConfigError(
                    f"Foundation module '{module_id}' (builder '{type(self).__name__}') resolved "
                    f"row- or column-level security for table '{target_name}', but "
                    f"'{type(self).__name__}' does not declare 'supports_table_security = True'.",
                    hint=(
                        f"Set 'supports_table_security = True' on '{type(self).__name__}' and "
                        "accept/serialize 'security' in 'render_table_js(...)', or remove/narrow "
                        "the security configuration targeting this foundation."
                    ),
                )
            annotations = self.resolve_table_annotation(node, table_config, target_name)
            resolved_assertions = self.resolve_table_assertions_for_item(
                table_config,
                target_name,
                assertion_context,
            )
            cluster_details = self.resolve_cluster_details(table_config)
            merged_labels = self.resolve_merged_labels(
                module_id=module_id,
                table_config=table_config,
                manifest=node.manifest,
                namespaced_type=node.module_path,
            )
            tracked_security = (
                _TrackedSecurityDict(resolved_security)
                if self.supports_table_security and resolved_security is not None
                else None
            )
            if self.supports_table_security:
                js_content = cast(Any, self.render_table_js)(
                    node=node,
                    table_config=table_config,
                    target_name=target_name,
                    provider=provider,
                    annotations=annotations,
                    assertions=resolved_assertions,
                    cluster_details=cluster_details,
                    merged_labels=merged_labels,
                    security=tracked_security,
                )
            else:
                js_content = self.render_table_js(
                    node=node,
                    table_config=table_config,
                    target_name=target_name,
                    provider=provider,
                    annotations=annotations,
                    assertions=resolved_assertions,
                    cluster_details=cluster_details,
                    merged_labels=merged_labels,
                )
            if (
                js_content
                and tracked_security is not None
                and not (tracked_security.read_keys >= set(tracked_security.keys()))
            ):
                raise CortexConfigError(
                    f"Foundation builder '{type(self).__name__}' did not serialize resolved "
                    f"security for table '{target_name}' in module '{module_id}'.",
                    hint=(
                        f"Ensure '{type(self).__name__}.render_table_js(...)' embeds 'security' "
                        "into the emitted Dataform table configuration."
                    ),
                )
            if js_content:
                out_file = output_dir / f"{target_name}.js"
                out_file.write_text(js_content, encoding="utf-8")
                emitted_count += 1
                self.record_foundation_blocking_assertions(
                    assertion_context,
                    target_name,
                    resolved_assertions,
                )

        logger.info(
            "Successfully built %d data foundation tables for %s.",
            emitted_count,
            module_id,
        )

    def resolve_table_security_for_item(
        self,
        table_config: FoundationTableItemProtocol,
        target_name: str,
        columns: Sequence[str] | None,
        security_context: SecurityBuildContext | None,
    ) -> dict[str, Any] | None:
        """Resolves and validates 3-tier security rules for a foundation table item."""
        if security_context is None:
            return None
        target_security = table_config.target.security if table_config.target else None
        resolved = resolve_table_security(
            module_id=security_context.module_id,
            module_config=security_context.module_config,
            global_config=security_context.global_config,
            workspace=security_context.workspace,
            table_name=target_name,
            columns=columns,
            table_security=target_security,
            sources_registry=security_context.sources_registry,
            tracker=security_context.tracker,
            catalog_service=security_context.catalog_service,
        )
        if (
            resolved is not None
            and resolved.enabled
            and (resolved.column_tags or resolved.row_access_policies)
            and security_context.tracker is not None
        ):
            alias_names = set(self._extract_item_match_names(table_config))
            source_name = getattr(table_config, "resolved_source_table_name", None)
            if source_name:
                alias_names.add(str(source_name))
            alias_names.discard(target_name.lower())
            if alias_names:
                security_context.tracker.record_governed_table(
                    security_context.module_id,
                    *sorted(alias_names),
                    has_cls=bool(resolved.column_tags),
                    has_rls=bool(resolved.row_access_policies),
                )
        return resolved.to_table_config_dict() if resolved is not None else None

    def resolve_table_assertions_for_item(
        self,
        table_config: FoundationTableItemProtocol,
        target_name: str,
        assertion_context: AssertionBuildContext,
    ) -> dict[str, Any] | None:
        """Resolves and validates table assertions for a foundation table item."""
        target_assertions = (
            table_config.target.assertions if table_config.target else None
        ) or table_config.assertions
        return resolve_table_assertions(
            target_assertions,
            assertion_context.module_id,
            target_name,
            list(assertion_context.search_dirs),
            assertion_context.severity_policy,
            assertions_enabled=assertion_context.assertions_enabled,
        )

    @staticmethod
    def _extract_item_match_names(item: Any) -> set[str]:
        """Returns lowercase match aliases for a foundation table item."""
        m_names = getattr(item, "match_names", None)
        if m_names is not None:
            return {str(n).lower() for n in m_names if str(n)}
        if isinstance(item, Mapping):
            src = item.get("source")
            tgt = item.get("target")
            src_n = src.get("tableName") if isinstance(src, Mapping) else None
            tgt_n = tgt.get("tableName") if isinstance(tgt, Mapping) else None
            return {str(n).lower() for n in (tgt_n, src_n) if isinstance(n, str) and n}
        tgt_obj = getattr(item, "target", None)
        tgt_n = getattr(item, "resolved_target_table_name", None) or getattr(
            tgt_obj, "table_name", None
        )
        src_n = getattr(item, "resolved_source_table_name", None)
        return {str(n).lower() for n in (tgt_n, src_n) if isinstance(n, str) and n}

    @classmethod
    def filter_required_tables[TItem: FoundationTableItemProtocol](
        cls,
        raw_tables: Sequence[TItem],
        required_tables: Collection[str] | None,
        *,
        search_dirs: Sequence[pathlib.Path] = (),
    ) -> list[TItem]:
        """Filters foundation tables to those required by downstream products and assertions."""
        if required_tables is None:
            return list(raw_tables)

        needed_names = {t.lower() for t in required_tables}
        item_names = [cls._extract_item_match_names(item) for item in raw_tables]
        kept_indices: set[int] = {
            idx
            for idx, item in enumerate(raw_tables)
            if (
                bool(item.get("deployAlways", False))
                if isinstance(item, Mapping)
                else bool(getattr(item, "deploy_always", False))
            )
            or bool(item_names[idx] & needed_names)
        }

        changed = True
        while changed:
            changed = False
            parent_names: set[str] = set()
            for idx in kept_indices:
                item = raw_tables[idx]
                if isinstance(item, Mapping):
                    target = item.get("target")
                    assertions = (
                        target.get("assertions") if isinstance(target, Mapping) else None
                    ) or item.get("assertions")
                else:
                    target = getattr(item, "target", None)
                    assertions = (
                        getattr(target, "assertions", None) if target is not None else None
                    ) or getattr(item, "assertions", None)
                for ref_name in extract_assertion_table_references(
                    assertions,
                    search_dirs=search_dirs,
                    unqualified_only=True,
                ):
                    parent_names.add(ref_name.lower())

            new_names = parent_names - needed_names
            if new_names:
                needed_names.update(new_names)
                for idx, names in enumerate(item_names):
                    if idx not in kept_indices and (names & needed_names):
                        kept_indices.add(idx)
                        changed = True

        return [item for idx, item in enumerate(raw_tables) if idx in kept_indices]

    @staticmethod
    def _extract_item_target_name(item: Any) -> str | None:
        """Returns the lowercase target table name for a foundation table item."""
        if isinstance(item, Mapping):
            src = item.get("source")
            tgt = item.get("target")
            src_n = src.get("tableName") if isinstance(src, Mapping) else None
            tgt_n = tgt.get("tableName") if isinstance(tgt, Mapping) else None
            chosen = tgt_n or src_n
            return str(chosen).lower() if isinstance(chosen, str) and chosen else None
        src_n = getattr(item, "resolved_source_table_name", None)
        if src_n is not None and not src_n:
            return None
        tgt_obj = getattr(item, "target", None)
        chosen = (
            getattr(item, "resolved_target_table_name", None)
            or getattr(tgt_obj, "table_name", None)
            or src_n
        )
        return str(chosen).lower() if isinstance(chosen, str) and chosen else None

    @classmethod
    def expand_required_table_names(
        cls,
        raw_tables: Sequence[Any],
        required_tables: Collection[str],
        *,
        search_dirs: Sequence[pathlib.Path] = (),
    ) -> set[str]:
        """Expands ``required_tables`` with ``deploy_always``, aliases, and assertion parents."""
        expanded = {t.lower() for t in required_tables}
        for item in cls.filter_required_tables(
            raw_tables,
            expanded,
            search_dirs=search_dirs,
        ):
            target_name = cls._extract_item_target_name(item)
            if target_name:
                expanded.add(target_name)
        return expanded

    def record_foundation_blocking_assertions(
        self,
        assertion_context: AssertionBuildContext,
        target_name: str,
        resolved_assertions: Mapping[str, Any] | None,
    ) -> None:
        """Appends a foundation table's blocking assertion names to the build context."""
        record_blocking_assertions(
            assertion_context.blocking_assertions,
            ConfigModuleCategory.FOUNDATION,
            assertion_context.module_id,
            target_name,
            resolved_assertions,
        )

    @staticmethod
    def resolve_column_descriptions(
        annotations: TableAnnotation,
        columns: Sequence[str],
    ) -> dict[str, str]:
        """Maps annotation field descriptions onto physical schema columns (case-insensitive)."""
        lower_to_original = {c.lower(): c for c in columns}
        return {
            lower_to_original[f.name.lower()]: f.description
            for f in (annotations.fields or [])
            for _ in (0,)
            if f.name and f.description and f.name.lower() in lower_to_original
        }

    @staticmethod
    def resolve_cluster_details(
        table_config: FoundationTableItemProtocol,
        column_types: Mapping[str, str] | None = None,
        target_name: str | None = None,
    ) -> dict[str, Any] | None:
        """Serializes target ``clusterDetails``, or returns ``None`` for an unclustered table.

        An empty column list means no clustering, as it does for a product.

        Nothing is checked unless ``column_types`` (the table's columns and their BigQuery
        types) is given. With it, a cluster column of a type BigQuery cannot cluster by
        raises ``CortexConfigError``, and cluster columns the schema lacks are reported in
        one warning: a source table that does not exist yet is not a configuration error.
        Column names are matched without regard to case.
        """
        cluster_model = table_config.cluster_details
        if cluster_model is None or not cluster_model.columns:
            return None
        if column_types is not None:
            name = target_name or table_config.resolved_target_table_name
            types_by_lower_name = {col.lower(): col_type for col, col_type in column_types.items()}
            missing: list[str] = []
            for column in cluster_model.columns:
                column_type = types_by_lower_name.get(column.lower())
                if column_type:
                    validate_cluster_column_type(column, column_type, name)
                else:
                    missing.append(column)
            if missing:
                logger.warning(
                    "Cluster column(s) %s defined for target '%s', but not found in schema.",
                    ", ".join(f"'{column}'" for column in missing),
                    name,
                )
        return cluster_model.model_dump(by_alias=True, exclude_none=True)

    @staticmethod
    def resolve_merged_labels(
        *,
        module_id: str,
        table_config: FoundationTableItemProtocol,
        manifest: ManifestConfig | None = None,
        namespaced_type: str | None = None,
    ) -> dict[str, str]:
        """Merges table BigQuery labels with module-level Cortex labels and sanitizes them."""
        labels: dict[str, str] = {}
        for label in table_config.labels:
            labels[label.key] = label.value

        safe_ns_type = namespaced_type if isinstance(namespaced_type, str) else None
        raw_type = safe_ns_type.rsplit(".", 1)[-1] if safe_ns_type else None
        module_labels = get_module_labels(
            module_id=module_id,
            namespaced_type=safe_ns_type,
            module_category=manifest.category.value if manifest and manifest.category else None,
            module_type=raw_type,
        )
        labels.update(module_labels)
        return sanitize_labels(labels)

    @staticmethod
    def resolve_partition_details(
        table_config: FoundationTableItemProtocol,
        column_types: Mapping[str, str] | None,
        target_name: str,
        *,
        log_missing: bool = True,
    ) -> dict[str, Any] | None:
        """Returns target partition details plus the column's ``dataType`` from the schema.

        ``partitionType`` stays as declared in table settings. ``dataType`` is set to the
        column's physical BigQuery type when the source schema has the column, falling back
        to ``PartitionDetails.data_type`` when the source table does not exist yet.

        When the schema has the column, the partition settings are checked against its type
        and a ``CortexConfigError`` is raised for settings BigQuery would reject; a stated
        ``dataType`` that differs from the column's type is reported with a warning. When
        the schema lacks the column, the settings are checked against the type they state
        (``INT64`` for ``integer``, otherwise the ``dataType`` fallback) and a warning is
        logged (unless ``log_missing`` is false). ``partitionType: time`` without a
        ``dataType`` fallback states no type: the details are returned without ``dataType``
        and ``sql_helper.getPartitionExpression`` assumes one, because a source table that
        does not exist yet is not a configuration error.
        """
        part_model = table_config.partition_details
        partition_details = (
            part_model.model_dump(by_alias=True, exclude_none=True)
            if part_model is not None
            else None
        )
        if part_model is not None and partition_details and "column" in partition_details:
            col_name = partition_details["column"]
            safe_column_types = column_types or {}

            col_type = safe_column_types.get(col_name)
            if not col_type:
                col_type = next(
                    (v for k, v in safe_column_types.items() if k.lower() == col_name.lower()),
                    None,
                )

            if col_type:
                validate_partition_details(part_model, col_type, target_name)
                if (
                    part_model.data_type is not None
                    and col_type.upper() != part_model.data_type.value
                ):
                    logger.warning(
                        "Partition column '%s' of target '%s' is %s in the source table, but "
                        "'dataType' states %s. The source table's type is used.",
                        col_name,
                        target_name,
                        col_type,
                        part_model.data_type.value,
                    )
                partition_details["dataType"] = col_type
            elif (declared_type := declared_column_type(part_model)) is not None:
                validate_partition_details(part_model, declared_type, target_name)
                if log_missing:
                    logger.warning(
                        "Partition column '%s' defined for target '%s', but not found in schema.",
                        col_name,
                        target_name,
                    )
            elif log_missing:
                # The settings are valid; only the type is unknown until the source table
                # has the column. The partition expression then assumes one, and BigQuery
                # rejects it at table creation if the column turns out to be another type.
                logger.warning(
                    "Partition column '%s' defined for target '%s', but not found in schema. "
                    "'partitionType: time' states no 'dataType', so the partition expression "
                    "assumes a DATE column (TIMESTAMP for 'timeGrain: hour') until a build "
                    "finds the column in the source table. Set 'dataType' if it is another "
                    "type.",
                    col_name,
                    target_name,
                )
        return partition_details


def _validate_foundation_table_settings_schema(cls: type[Any]) -> None:
    """Validates ``cls.table_settings_schema`` against ``FoundationTableSettingsProtocol``."""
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
        or not callable(getattr(schema_cls, "get_table_items", None))
        or not callable(getattr(schema_cls, "get_enabled_tables", None))
    ):
        raise TypeError(
            f"{cls.__name__} sets table_settings_schema ({schema_cls.__name__}) "
            "that does not implement FoundationTableSettingsProtocol."
        )


def _validate_foundation_security_signature(cls: type[Any]) -> None:
    """Validates ``cls.render_table_js`` accepts ``security`` when ``supports_table_security``."""
    if not getattr(cls, "supports_table_security", False):
        return
    params = inspect.signature(cls.render_table_js).parameters
    accepts_security = "security" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if not accepts_security:
        raise TypeError(
            f"{cls.__name__} sets supports_table_security = True, but "
            f"{cls.__name__}.render_table_js does not accept a 'security' keyword argument."
        )


__all__ = (
    "FoundationBuilder",
    "_validate_foundation_table_settings_schema",
)
