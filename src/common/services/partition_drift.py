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

"""Partition drift detection for BigQuery tables against workspace configuration."""

from __future__ import annotations

import logging
import pathlib
from collections import defaultdict
from typing import Any

from common.builders.assertion_resolver import build_assertion_search_dirs
from common.builders.foundation_builder import FoundationBuilder
from common.clients.bq.bigquery import BigQueryManager
from common.schemas.enums import MaterializationType, PartitionType
from common.schemas.partitioning import effective_product_partition
from common.schemas.protocols import FoundationTableSettingsProtocol, ProductTableSettingsProtocol
from common.schemas.table_settings_schema import PartitionDetails, extract_product_table_map
from common.schemas.workspace_schema import ResolvedWorkspace

logger = logging.getLogger(__name__)


def _describe_configured_partition(details: PartitionDetails | None) -> str:
    if details is None:
        return "unpartitioned"
    if details.partition_type == PartitionType.INTEGER:
        return (
            f"INTEGER RANGE({details.column}: "
            f"{details.range_start}..{details.range_end} step {details.range_interval})"
        )
    grain = (details.time_grain or "DAY").upper()
    return f"TIME({details.column}, {grain})"


def _describe_live_partition(live_table: Any) -> str:
    tp = getattr(live_table, "time_partitioning", None)
    rp = getattr(live_table, "range_partitioning", None)
    if rp is not None and getattr(rp, "field", None):
        rng = getattr(rp, "range_", None)
        start = getattr(rng, "start", None)
        end = getattr(rng, "end", None)
        interval = getattr(rng, "interval", None)
        return f"INTEGER RANGE({rp.field}: {start}..{end} step {interval})"
    if tp is not None:
        col = getattr(tp, "field", None) or "_PARTITIONTIME"
        grain = (getattr(tp, "type_", None) or "DAY").upper()
        return f"TIME({col}, {grain})"
    return "unpartitioned"


def _has_partition_drift(live_table: Any, configured: PartitionDetails | None) -> bool:
    tp = getattr(live_table, "time_partitioning", None)
    rp = getattr(live_table, "range_partitioning", None)
    has_live = (tp is not None) or (rp is not None and getattr(rp, "field", None) is not None)

    if configured is None:
        return has_live
    if not has_live:
        return True

    if configured.partition_type == PartitionType.INTEGER:
        if rp is None or not getattr(rp, "field", None):
            return True
        if str(rp.field).lower() != configured.column.lower():
            return True
        rng = getattr(rp, "range_", None)
        if rng is not None:
            if (
                configured.range_start is not None
                and getattr(rng, "start", None) != configured.range_start
            ):
                return True
            if (
                configured.range_end is not None
                and getattr(rng, "end", None) != configured.range_end
            ):
                return True
            if (
                configured.range_interval is not None
                and getattr(rng, "interval", None) != configured.range_interval
            ):
                return True
        return False

    # PartitionType.TIME
    if tp is None:
        return True
    live_col = str(getattr(tp, "field", None) or "_PARTITIONTIME")
    if live_col.lower() != configured.column.lower():
        return True
    # An omitted or empty time grain is DAY, as in the partition expression.
    live_grain = str(getattr(tp, "type_", None) or "DAY").upper()
    return live_grain != (configured.time_grain or "DAY").upper()


def warn_partition_drift(
    workspace: ResolvedWorkspace,
    bq_manager: BigQueryManager | None = None,
) -> list[str]:
    """Performs a read-only BigQuery check warning when live table partitioning drifts."""
    expected_by_dataset: dict[tuple[str, str], dict[str, tuple[str, PartitionDetails | None]]] = (
        defaultdict(dict)
    )

    warned_legacy_assertion_dirs: set[pathlib.Path] = set()
    for f_mod in workspace.foundations:
        if f_mod.external or f_mod.target_dataset is None or f_mod.has_table_settings_error:
            continue
        if not isinstance(f_mod.table_settings, FoundationTableSettingsProtocol):
            continue
        ds_key = (f_mod.target_dataset.project_id, f_mod.target_dataset.dataset_id)
        try:
            shared_dirs = f_mod.builder_cls.get_shared_assertion_dirs()
        except Exception:  # noqa: BLE001
            shared_dirs = ()
        ns_roots = workspace.namespace_root_tiers.get(f_mod.namespace) or (f_mod.namespace_root,)
        search_dirs = build_assertion_search_dirs(
            f_mod.annotations_dir,
            table_settings_file=f_mod.table_settings_file,
            base_dir=workspace.workspace_root,
            config_dir=workspace.config_dir,
            shared_assertion_dirs=shared_dirs,
            namespace_root=f_mod.namespace_root,
            namespace_roots=ns_roots,
            warned_legacy_dirs=warned_legacy_assertion_dirs,
        )
        try:
            raw_items = f_mod.table_settings.get_table_items(version=f_mod.active_variant)
            filtered_items = FoundationBuilder.filter_required_tables(
                raw_items,
                f_mod.required_tables,
                search_dirs=search_dirs,
            )
            for item in filtered_items:
                if not item.resolved_source_table_name or not item.resolved_target_table_name:
                    continue
                expected_by_dataset[ds_key][item.resolved_target_table_name] = (
                    f_mod.module_id,
                    item.partition_details,
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Skipping partition drift inspection for foundation '%s': %s",
                f_mod.module_id,
                exc,
            )
            continue

    for p_mod in workspace.products:
        if p_mod.has_table_settings_error:
            continue
        if p_mod.effective_table_settings is None and not isinstance(
            p_mod.table_settings, ProductTableSettingsProtocol
        ):
            continue
        p_variant = p_mod.active_variant
        ds_key = (p_mod.target_dataset.project_id, p_mod.target_dataset.dataset_id)
        try:
            eff_map = (
                p_mod.effective_table_settings
                if p_mod.effective_table_settings is not None
                else extract_product_table_map(p_mod.table_settings, version=p_variant)
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Skipping partition drift inspection for product '%s': %s",
                p_mod.module_id,
                exc,
            )
            continue
        for stem, p_item in eff_map.items():
            if not p_item.enabled:
                continue
            default_mat = getattr(p_mod.builder_cls, "default_materialization_type", None)
            effective_mat = (
                p_item.materialization_type
                if "materialization_type" in p_item.model_fields_set
                else (default_mat or p_item.materialization_type)
            )
            if effective_mat == MaterializationType.VIEW:
                continue
            target_table = p_item.table_name or stem
            expected_by_dataset[ds_key][target_table] = (
                p_mod.module_id,
                effective_product_partition(p_item.partition_details),
            )

    if not expected_by_dataset:
        return []

    try:
        mgr = bq_manager if bq_manager is not None else BigQueryManager()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Skipping partition drift check (BigQuery unavailable): %s", exc)
        return []

    warnings: list[str] = []
    for (project_id, dataset_id), table_specs in sorted(expected_by_dataset.items()):
        dataset_fqn = f"{project_id}.{dataset_id}"
        try:
            client = mgr.get_client(project_id)
            existing_ids = {t.table_id for t in client.list_tables(dataset_fqn)}
        except Exception as exc:  # noqa: BLE001
            logger.debug("Skipping partition drift check for '%s': %s", dataset_fqn, exc)
            continue

        for table_name, (module_id, configured_part) in sorted(table_specs.items()):
            if table_name not in existing_ids:
                continue
            table_fqn = f"{dataset_fqn}.{table_name}"
            try:
                live_table = client.get_table(table_fqn)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not inspect live table '%s': %s", table_fqn, exc)
                continue

            if getattr(live_table, "table_type", "TABLE") == "VIEW":
                continue

            if _has_partition_drift(live_table, configured_part):
                cfg_desc = _describe_configured_partition(configured_part)
                msg = (
                    f"Partition drift detected on '{table_fqn}' (module '{module_id}'): "
                    f"live BigQuery table is {_describe_live_partition(live_table)}, "
                    f"but configuration specifies {cfg_desc}. "
                    "BigQuery cannot alter partitioning in place; drop or recreate the table "
                    "if you intend to apply the new partitioning."
                )
                logger.warning(msg)
                warnings.append(msg)

    return warnings
