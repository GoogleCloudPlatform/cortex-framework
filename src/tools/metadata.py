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

"""CLI tool for extracting, compiling, and managing Cortex BigQuery schema metadata."""

import argparse
import concurrent.futures
import json
import logging
import os
import pathlib
import sys
from collections.abc import Sequence
from typing import Any

import yaml

from common.errors import CortexBuildError, CortexConfigError, CortexError
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.config_loader import ConfigLoader
from common.services.dataform_compiler import (
    DataformCompilationGraph,
    DataformCompiler,
)
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.ephemeral_workspace import EphemeralDistWorkspace
from common.services.erd_service import ErdResult, ErdService
from common.services.lineage_service import ColumnLineageResult, LineageService
from common.services.metadata_extractors.bigquery_extractor import BigQueryMetadataExtractor
from common.services.metadata_extractors.catalog_extractor import (
    extract_catalog_metadata,
    extract_direct_bigquery_metadata,
)
from common.services.metadata_extractors.foundation_extractor import extract_foundation_metadata
from common.services.metadata_extractors.product_extractor import (
    _build_foundation_target_info,
    _build_product_target_info,
    extract_product_metadata,
)
from common.services.metadata_extractors.sap_ddic_extractor import (
    SapDdicReport,
    resolve_sap_ddic_context,
)
from common.services.metadata_manager import MetadataManager, collect_foundation_queries
from common.utils.logging import setup_logging

logger = logging.getLogger(__name__)


def get_optimal_worker_count(task_count: int, max_cap: int = 16) -> int:
    """Calculates optimal thread pool worker count based on machine CPU cores and task count.

    Args:
        task_count: Number of tasks to execute.
        max_cap: Maximum upper limit for concurrency (default 16).

    Returns:
        Number of worker threads to allocate.
    """
    if task_count <= 1:
        return 1
    cpu_count = os.cpu_count() or 4
    desired = min(max_cap, max(4, cpu_count * 2))
    return max(1, min(desired, task_count))


def load_resolved_workspace(
    config_path: pathlib.Path,
    *,
    workspace_root: pathlib.Path | None = None,
) -> ResolvedWorkspace:
    """Loads, resolves, and validates ``config.yaml`` into a ``ResolvedWorkspace``."""
    if not config_path.exists():
        raise CortexConfigError(
            f"Config file not found at {config_path}",
            hint="Please check that the file path is correct and that the file exists.",
        )

    workspace, validation_errors = ConfigLoader.load_and_resolve(
        config_path,
        workspace_root=workspace_root,
    )
    if workspace is None:
        errors_str = "\n".join(f"  - {err}" for err in validation_errors)
        raise CortexConfigError(
            f"Configuration validation failed with the following errors:\n{errors_str}",
            hint="Correct the issues in config.yaml according to the validation rules.",
        )

    return workspace


def resolve_target_config(
    workspace: ResolvedWorkspace,
    target_id: str,
    config_dir: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Resolves target category (foundations, products, catalogs, raw) and coordinates."""
    del config_dir
    clean_id = target_id.lower().strip()
    default_project = workspace.global_config.build_environment.build_project_id

    for f_mod in workspace.all_foundations:
        if f_mod.module_id.lower() == clean_id:
            info = _build_foundation_target_info(f_mod, workspace)
            info["module_id"] = clean_id
            return info

    for p_mod in workspace.all_products:
        if p_mod.module_id.lower() == clean_id:
            info = _build_product_target_info(p_mod, workspace)
            info["module_id"] = clean_id
            return info

    for c in workspace.all_catalogs:
        if c.id.lower() == clean_id:
            conn = c.config.connection_settings
            shares_cfg = getattr(conn, "shares", None)
            share_ids = [s.share_id for s in shares_cfg] if shares_cfg else []
            ds_id = getattr(conn, "dataset_id", None) or clean_id
            return {
                "category": "catalogs",
                "catalog_id": clean_id,
                "module_id": clean_id,
                "project_id": conn.project_id or default_project,
                "dataset_id": ds_id,
                "shares": share_ids,
            }

    ds = workspace.datasets.get(clean_id)
    if ds is None:
        for ds_key, ds_val in workspace.datasets.items():
            if ds_key.lower() == clean_id:
                ds = ds_val
                break
    if ds is not None:
        return {
            "category": "raw",
            "entry_type": "raw_table",
            "data_source_id": ds.id,
            "project_id": ds.project_id,
            "dataset_id": ds.dataset_id,
        }

    raise CortexConfigError(
        f"Target identifier '{target_id}' not found in configuration.",
        hint="Verify that the module ID or dataset ID is declared in config.yaml.",
    )


def compile_and_extract_manifest(
    workspace: ResolvedWorkspace,
    workspace_root: pathlib.Path,
    keep_temp: bool = False,
) -> DataformCompilationGraph:
    """Builds the Dataform project into an ephemeral workspace and compiles it into a graph."""
    with EphemeralDistWorkspace(workspace_root=workspace_root, keep_temp=keep_temp) as temp_dist:
        logger.info("Building Dataform project for metadata extraction at %s...", temp_dist)
        builder = DataformWorkspaceBuilder(workspace=workspace, output_dir=temp_dist)
        if not builder.build():
            raise CortexBuildError("Failed to generate Dataform workspace for metadata extraction.")
        return DataformCompiler.compile(temp_dist)


def resolve_cli_module_and_table(
    args: argparse.Namespace,
    manager: MetadataManager | None = None,
    workspace: ResolvedWorkspace | None = None,
) -> tuple[str | None, str | None]:
    """Resolves (module_id, table_name) harmonizing named flags and positional arguments.

    Precedence and smart resolution logic:
      1. Named options (-m/--module-id, -t/--table) take explicit precedence.
      2. If positional arguments are passed:
         - 2 positionals (pos_module_id, pos_table_name):
           assigned as (module_id=pos_module_id, table_name=pos_table_name).
         - 1 positional (pos_module_id):
           * If -m/--module-id was already provided explicitly via flag, the positional
             is assigned as table_name.
           * If pos_module_id matches a known module ID or dataSourceId (in workspace or cache),
             assigned as module_id.
           * If pos_module_id does NOT match a known module ID, but matches a known cached table,
             assigned as table_name (module_id=None).
           * Otherwise, treated as module_id.

    Args:
        args: Parsed command-line arguments namespace.
        manager: Optional MetadataManager instance for cache-aware resolution.
        workspace: Optional ResolvedWorkspace instance for configuration-aware resolution.

    Returns:
        Tuple of (module_id, table_name).
    """
    explicit_mod = getattr(args, "module_id", None)
    explicit_tbl = getattr(args, "table_name", None)
    pos_mod = getattr(args, "pos_module_id", None)
    pos_tbl = getattr(args, "pos_table_name", None)

    mod_id = explicit_mod
    tbl_name = explicit_tbl

    if pos_mod and pos_tbl:
        if not mod_id:
            mod_id = pos_mod
        if not tbl_name:
            tbl_name = pos_tbl
    elif pos_mod:
        if mod_id and not tbl_name:
            tbl_name = pos_mod
        elif not mod_id and not tbl_name:
            is_module = False
            if workspace is not None:
                all_mods = (
                    [f.module_id.lower() for f in workspace.all_foundations]
                    + [p.module_id.lower() for p in workspace.all_products]
                    + [c.id.lower() for c in workspace.all_catalogs]
                    + [ds_id.lower() for ds_id in workspace.datasets]
                )
                if pos_mod.lower() in all_mods:
                    is_module = True

            if manager and not is_module:
                cached_mods = {t["identifier"].lower() for t in manager.list_cached_tables()}
                if pos_mod.lower() in cached_mods:
                    is_module = True

            if not is_module and manager:
                cached_tbls = {t["table_name"].lower() for t in manager.list_cached_tables()}
                if pos_mod.lower() in cached_tbls:
                    tbl_name = pos_mod
                    mod_id = None
                else:
                    mod_id = pos_mod
            else:
                mod_id = pos_mod

    return mod_id, tbl_name


def _report_dry_run_failures(failures: list[tuple[str, str, str]], strict: bool) -> int:
    """Prints product dry-run failures and returns the exit code for 'fetch'.

    Failures are always printed so they are never silently replaced by fallback columns.
    With ``strict`` any failure results in a non-zero exit code.
    """
    for module_id, table_name, reason in sorted(failures):
        print(f"[WARN] BigQuery dry run failed for {module_id}.{table_name}: {reason}")
    if failures and strict:
        print(
            f"[ERROR] {len(failures)} product model(s) failed the BigQuery dry run "
            "(--strict). Fix the SQL or its upstream dependencies and re-run fetch."
        )
        return 1
    return 0


def _report_ddic(report: SapDdicReport) -> None:
    """Prints SAP DDIC problems collected during a fetch (once, at the end)."""
    for line in report.lines():
        print(line)


def handle_fetch(
    args: argparse.Namespace,
    manager: MetadataManager,
    workspace: ResolvedWorkspace,
    config_file: pathlib.Path,
    workspace_root: pathlib.Path,
) -> int:
    """Handles the 'cortex-metadata fetch' subcommand."""
    discover_only = getattr(args, "discover_only", False)
    keep_temp = getattr(args, "keep_temp", False)
    strict = getattr(args, "strict", False) is True
    dry_run_failures: list[tuple[str, str, str]] = []
    use_ddic = getattr(args, "no_ddic", False) is not True
    ddic_report = SapDdicReport()
    global_config = workspace.global_config
    target_id, table_filter = resolve_cli_module_and_table(
        args, manager=manager, workspace=workspace
    )

    # If table_filter is given without target_id, search which module contains table_filter
    if not target_id and table_filter:
        clean_tbl = table_filter.lower().strip()
        cached_tbls = manager.list_cached_tables(table_name=clean_tbl)
        if cached_tbls:
            target_id = cached_tbls[0]["identifier"]
        elif workspace.foundations:
            target_id = workspace.foundations[0].module_id

    # 1. Full workspace fetch if no module_id or 'all' is specified and no table_filter
    if (not target_id or target_id.lower().strip() in ("all", "--all", "*")) and not table_filter:
        logger.info("Fetching metadata for all configured workspace modules...")
        total_saved = 0

        categories_count: dict[str, int] = {
            "catalogs": 0,
            "foundations": 0,
            "raw": 0,
            "products": 0,
        }
        for cat in workspace.catalogs:
            c_info = {"category": "catalogs", "catalog_id": cat.id, "module_id": cat.id}
            c_saved = extract_catalog_metadata(
                target_info=c_info,
                manager=manager,
                workspace=workspace,
            )
            categories_count["catalogs"] += c_saved
            if c_saved > 0:
                logger.info("Cached %d tables for catalog '%s'", c_saved, cat.id)

        foundations_list = list(workspace.foundations)
        product_waves = [list(wave) for wave in workspace.product_topological_strata]

        if (foundations_list or product_waves) and not discover_only:
            logger.info("Building and compiling Dataform project for workspace models...")
            graph = compile_and_extract_manifest(
                workspace=workspace,
                workspace_root=workspace_root,
                keep_temp=keep_temp,
            )

            for f_item in foundations_list:
                if f_item.external:
                    continue
                f_info = resolve_target_config(
                    workspace=workspace,
                    target_id=f_item.module_id,
                    config_dir=config_file.parent,
                )
                f_counts = extract_foundation_metadata(
                    target_info=f_info,
                    graph=graph,
                    manager=manager,
                    workspace=workspace,
                    ddic_report=ddic_report,
                    use_ddic=use_ddic,
                )
                for k, v in f_counts.items():
                    categories_count[k] = categories_count.get(k, 0) + v
                f_total = sum(f_counts.values())
                if f_total > 0:
                    logger.info(
                        "Cached %d models and %d raw tables for foundation '%s'",
                        f_counts.get("foundations", 0),
                        f_counts.get("raw", 0),
                        f_item.module_id,
                    )

            shared_bq_client = None
            try:
                prod_proj = global_config.build_environment.build_project_id
                if prod_proj:
                    loc = getattr(global_config.data, "big_query_location", None) or getattr(
                        global_config.build_environment, "location", None
                    )
                    bq_extractor = BigQueryMetadataExtractor(
                        module_id="shared",
                        project_id=prod_proj,
                        dataset_id="default",
                        location=loc,
                    )
                    shared_bq_client = bq_extractor.client
            except Exception as e:
                logger.debug("Could not initialize shared BigQuery client: %s", e)

            for wave in product_waves:
                shared_foundation_queries = collect_foundation_queries(
                    manager,
                    include_products=True,
                )

                def _fetch_product_worker(
                    p_conf: Any,
                    _queries: dict[Any, str] = shared_foundation_queries,
                ) -> tuple[str, dict[str, int], list[tuple[str, str, str]]]:
                    p_id = p_conf.module_id
                    p_info = resolve_target_config(
                        workspace=workspace,
                        target_id=p_id,
                        config_dir=config_file.parent,
                    )
                    worker_failures: list[tuple[str, str, str]] = []
                    p_counts = extract_product_metadata(
                        target_info=p_info,
                        graph=graph,
                        manager=manager,
                        workspace=workspace,
                        skip_upstream_extraction=True,
                        bq_client=shared_bq_client,
                        upstream_foundation_queries=_queries,
                        dry_run_failures=worker_failures,
                    )
                    return (p_id, p_counts, worker_failures)

                p_workers = get_optimal_worker_count(len(wave), max_cap=8)
                if p_workers <= 1:
                    for p_conf in wave:
                        p_id, p_counts, worker_failures = _fetch_product_worker(p_conf)
                        dry_run_failures.extend(worker_failures)
                        for k, v in p_counts.items():
                            categories_count[k] = categories_count.get(k, 0) + v
                        p_saved = p_counts.get("products", 0)
                        if p_saved > 0:
                            logger.info("Cached %d marts for product '%s'", p_saved, p_id)
                else:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=p_workers) as executor:
                        futures = [
                            executor.submit(_fetch_product_worker, p_conf) for p_conf in wave
                        ]
                        for future in concurrent.futures.as_completed(futures):
                            p_id, p_counts, worker_failures = future.result()
                            dry_run_failures.extend(worker_failures)
                            for k, v in p_counts.items():
                                categories_count[k] = categories_count.get(k, 0) + v
                            p_saved = p_counts.get("products", 0)
                            if p_saved > 0:
                                logger.info("Cached %d marts for product '%s'", p_saved, p_id)

        clean_categories = {k: v for k, v in categories_count.items() if v > 0}
        total_saved = sum(clean_categories.values())

        manager.log_sync_event(
            action="fetch",
            scope="full",
            config_path=str(config_file.resolve()),
            total_tables_count=total_saved,
            categories_count=clean_categories,
        )
        breakdown_str = ", ".join(f"{k}: {v}" for k, v in clean_categories.items())
        logger.info(
            "Successfully fetched all configured workspace metadata (%d tables cached: %s)",
            total_saved,
            breakdown_str,
        )
        _report_ddic(ddic_report)
        return _report_dry_run_failures(dry_run_failures, strict)

    if not target_id:
        print("❌ Could not resolve module ID for fetch.")
        return 1

    # 2. Targeted module or table fetch
    target_info = resolve_target_config(
        workspace=workspace,
        target_id=target_id,
        config_dir=config_file.parent,
    )

    category = target_info["category"]
    scope = "table" if table_filter else "module"

    if category == "catalogs":
        saved_count = extract_catalog_metadata(
            target_info=target_info,
            manager=manager,
            workspace=workspace,
            table_filter=table_filter,
        )
        manager.log_sync_event(
            action="fetch",
            scope=scope,
            module_id=target_id,
            table_name=table_filter,
            category=category,
            config_path=str(config_file.resolve()),
            total_tables_count=saved_count,
            categories_count={"catalogs": saved_count} if saved_count > 0 else None,
        )
        logger.info(
            "Completed metadata fetch for catalog '%s' (%d tables cached)", target_id, saved_count
        )
        return 0

    if category in ("foundations", "products") and not discover_only:
        logger.info("Building and compiling Dataform project for [%s] '%s'...", category, target_id)
        graph = compile_and_extract_manifest(
            workspace=workspace,
            workspace_root=workspace_root,
            keep_temp=keep_temp,
        )
        if category == "foundations":
            f_counts = extract_foundation_metadata(
                target_info=target_info,
                graph=graph,
                manager=manager,
                workspace=workspace,
                table_filter=table_filter,
                ddic_report=ddic_report,
                use_ddic=use_ddic,
            )
            saved_count = sum(f_counts.values())
            manager.log_sync_event(
                action="fetch",
                scope=scope,
                module_id=target_id,
                table_name=table_filter,
                category=category,
                config_path=str(config_file.resolve()),
                total_tables_count=saved_count,
                categories_count=f_counts if saved_count > 0 else None,
            )
            logger.info(
                "Completed metadata fetch for foundation module '%s' (%d tables cached)",
                target_id,
                saved_count,
            )
            _report_ddic(ddic_report)
            return 0
        else:
            p_counts = extract_product_metadata(
                target_info=target_info,
                graph=graph,
                manager=manager,
                workspace=workspace,
                table_filter=table_filter,
                dry_run_failures=dry_run_failures,
                ddic_report=ddic_report,
                use_ddic=use_ddic,
            )
            saved_count = sum(p_counts.values())
            manager.log_sync_event(
                action="fetch",
                scope=scope,
                module_id=target_id,
                table_name=table_filter,
                category=category,
                config_path=str(config_file.resolve()),
                total_tables_count=saved_count,
                categories_count=p_counts if saved_count > 0 else None,
            )
            logger.info(
                "Completed metadata fetch for product module '%s' (%d tables cached)",
                target_id,
                saved_count,
            )
            _report_ddic(ddic_report)
            if strict and p_counts.get("products", 0) == 0:
                target_desc = f"{target_id}.{table_filter}" if table_filter else target_id
                print(
                    f"[ERROR] No product models were found in the compiled graph for "
                    f"'{target_desc}' (--strict). Check the module registration and file names."
                )
                return 1
            return _report_dry_run_failures(dry_run_failures, strict)

    ddic_context = (
        resolve_sap_ddic_context(workspace, target_info.get("data_source_id"))
        if use_ddic and category == "raw" and not discover_only
        else None
    )
    saved_count = extract_direct_bigquery_metadata(
        target_info=target_info,
        manager=manager,
        table_filter=table_filter,
        discover_only=discover_only,
        ddic_context=ddic_context,
        ddic_report=ddic_report,
    )
    manager.log_sync_event(
        action="fetch",
        scope=scope,
        module_id=target_id,
        table_name=table_filter,
        category=category,
        config_path=str(config_file.resolve()),
        total_tables_count=saved_count,
        categories_count={category: saved_count} if saved_count > 0 else None,
    )
    _report_ddic(ddic_report)
    ddic_incomplete = ddic_report.required_missing or bool(ddic_report.not_found)
    if strict and ddic_context is not None and table_filter and ddic_incomplete:
        print(
            f"[ERROR] SAP DDIC metadata is missing for '{table_filter}' (--strict). "
            "See the messages above."
        )
        return 1
    return 0


def handle_list(args: argparse.Namespace, manager: MetadataManager) -> int:
    """Handles the 'cortex-metadata list' subcommand."""
    category_filter = getattr(args, "category", None)
    target_id, table_filter = resolve_cli_module_and_table(args, manager=manager)

    tables = manager.list_cached_tables(
        category=category_filter,
        identifier=target_id,
        table_name=table_filter,
    )
    if not tables:
        msg = (
            f"No cached schemas found for '{target_id or table_filter}'."
            if (target_id or table_filter)
            else "No cached schemas found in workspace cache."
        )
        print(f"⚠️ {msg}")
        if target_id:
            print(f"💡 Run 'uv run cortex-metadata fetch {target_id}' to fetch and cache it.")
        elif table_filter:
            print(f"💡 Run 'uv run cortex-metadata fetch -t {table_filter}' to fetch and cache it.")
        else:
            print(
                "💡 Run 'uv run cortex-metadata fetch <module_id>' to fetch schemas for a module."
            )
        return 0

    header = (
        f"{'CATEGORY':<12} | {'IDENTIFIER':<22} | {'TABLE NAME':<25} | "
        f"{'COLS':<6} | {'TYPE':<12} | {'SOURCE / ENGINE':<22}"
    )
    print("=" * 110)
    print(header)
    print("=" * 110)

    for cat in ("raw", "foundations", "products", "catalogs"):
        cat_tables = [t for t in tables if t["category"] == cat]
        if not cat_tables:
            continue
        print(f"[{cat.upper()}]")
        for t in cat_tables:
            engine_desc = t.get("source_engine") or t.get("storage_info") or "BigQuery"
            print(
                f"{t['category']:<12} | {t['identifier']:<22} | {t['table_name']:<25} | "
                f"{str(t['column_count']):<6} | {t['table_type']:<12} | {engine_desc:<22}"
            )
        print("-" * 110)

    origin = manager.get_config_origin()
    origin_info = f", Config: {origin}" if origin else ""
    print(f"Total cached tables: {len(tables)} (Cache: {manager.cache_dir}{origin_info})")
    return 0


def _attempt_auto_fetch(
    args: argparse.Namespace,
    manager: MetadataManager,
    target_id: str | None,
    table_name: str | None,
    category: str | None,
    config_file: pathlib.Path | None,
    workspace_root: pathlib.Path | None,
) -> bool:
    """Attempts to auto-fetch metadata for a missing table or module from source."""
    root = (
        workspace_root
        or getattr(args, "workspace_root", None)
        or manager.workspace_root
        or pathlib.Path.cwd()
    )
    cfg = (
        config_file
        or getattr(args, "config_file", None)
        or manager.config_path
        or (root / "config" / "config.yaml")
    )
    if not cfg.is_absolute():
        cfg = root / cfg

    try:
        workspace = load_resolved_workspace(cfg, workspace_root=root)
    except Exception as e:
        logger.error("Failed to load configuration for auto-fetch: %s", e)
        print(f"❌ Failed to auto-fetch: Could not load configuration at '{cfg}': {e}")
        return False

    fetch_args = argparse.Namespace(
        subcommand="fetch",
        pos_module_id=target_id,
        pos_table_name=table_name,
        module_id=target_id,
        table_name=table_name,
        category=category,
        discover_only=False,
        keep_temp=False,
        no_ddic=getattr(args, "no_ddic", False),
        strict=False,
        workspace_root=root,
        config_file=cfg,
        cache_dir=manager.cache_dir,
    )

    try:
        res = handle_fetch(
            args=fetch_args,
            manager=manager,
            workspace=workspace,
            config_file=cfg,
            workspace_root=root,
        )
        return res == 0
    except Exception as e:
        logger.error("Auto-fetch execution failed: %s", e)
        print(f"❌ Auto-fetch failed with error: {e}")
        return False


def handle_show(
    args: argparse.Namespace,
    manager: MetadataManager,
    config_file: pathlib.Path | None = None,
    workspace_root: pathlib.Path | None = None,
) -> int:
    """Handles the 'cortex-metadata show' subcommand with auto-fetch capability."""
    auto_fetch = getattr(args, "auto_fetch", True)
    category = getattr(args, "category", None)
    target_id, table_name = resolve_cli_module_and_table(args, manager=manager)

    if not target_id and not table_name:
        print("❌ Please specify a module ID or table name. Example: cortex-metadata show erp kna1")
        return 1

    # If only table_name is given (e.g. cortex-metadata show -t kna1 or cortex-metadata show kna1)
    if not target_id and table_name:
        cached_tables = manager.list_cached_tables(category=category, table_name=table_name)
        if not cached_tables:
            logger.error("Table '%s' not found in cache.", table_name)
            print(f"❌ Table '{table_name}' is not in local cache.")
            if not auto_fetch:
                print("\n💡 Run the following command to fetch and cache it:")
                print(f"   uv run cortex-metadata fetch -t {table_name}\n")
                return 1

            print(f"🔄 Attempting to fetch metadata from source for table '{table_name}'...")
            success = _attempt_auto_fetch(
                args=args,
                manager=manager,
                target_id=None,
                table_name=table_name,
                category=category,
                config_file=config_file,
                workspace_root=workspace_root,
            )
            cached_tables = manager.list_cached_tables(category=category, table_name=table_name)
            if not success or not cached_tables:
                print(f"❌ Failed to fetch metadata for table '{table_name}' from source.")
                print("\n💡 Run the following command to fetch and cache it manually:")
                print(f"   uv run cortex-metadata fetch -t {table_name}\n")
                return 1

            print(f"✅ Successfully fetched metadata for table '{table_name}' from source.\n")

        if len(cached_tables) == 1:
            target_id = cached_tables[0]["identifier"]
            category = cached_tables[0]["category"]
        else:
            print(
                f"💡 Table '{table_name}' was found in multiple cached modules. "
                "Please specify --module-id / -m:"
            )
            for t in cached_tables:
                print(f"   - cortex-metadata show -m {t['identifier']} -t {table_name}")
            return 0

    # If only target_id is given (e.g. cortex-metadata show erp)
    if target_id and not table_name:
        cached_tables = manager.list_cached_tables(identifier=target_id, category=category)
        if not cached_tables:
            logger.error("No cached tables found for '%s'.", target_id)
            print(f"❌ No cached tables found for '{target_id}'.")
            if not auto_fetch:
                print("\n💡 Run the following command to fetch and cache it:")
                print(f"   uv run cortex-metadata fetch {target_id}\n")
                return 1

            print(f"🔄 Attempting to fetch metadata from source for module '{target_id}'...")
            success = _attempt_auto_fetch(
                args=args,
                manager=manager,
                target_id=target_id,
                table_name=None,
                category=category,
                config_file=config_file,
                workspace_root=workspace_root,
            )
            cached_tables = manager.list_cached_tables(identifier=target_id, category=category)
            if not success or not cached_tables:
                print(f"❌ Failed to fetch metadata for module '{target_id}' from source.")
                print("\n💡 Run the following command to fetch and cache it manually:")
                print(f"   uv run cortex-metadata fetch {target_id}\n")
                return 1

            print(f"✅ Successfully fetched metadata for module '{target_id}' from source.\n")

        if len(cached_tables) == 1:
            table_name = cached_tables[0]["table_name"]
            category = cached_tables[0]["category"]
        else:
            handle_list(args, manager)
            print(
                f"\n💡 Module '{target_id}' contains {len(cached_tables)} tables. "
                "To view a specific schema, run:"
            )
            print(f"   uv run cortex-metadata show -m {target_id} -t <table_name>\n")
            return 0

    if not target_id or not table_name:
        print("❌ Please specify a module ID or table name. Example: cortex-metadata show erp kna1")
        return 1

    meta = manager.get_table_metadata(
        identifier=target_id, table_name=table_name, category=category
    )
    if not meta:
        logger.error("Table '%s' not found in cache for '%s'.", table_name, target_id)
        print(f"❌ Table '{table_name}' is not in local cache for '{target_id}'.")
        if not auto_fetch:
            print("\n💡 Run the following command to fetch and cache it:")
            print(f"   uv run cortex-metadata fetch -m {target_id} -t {table_name}\n")
            return 1

        print(f"🔄 Attempting to fetch metadata from source for '{target_id}.{table_name}'...")
        success = _attempt_auto_fetch(
            args=args,
            manager=manager,
            target_id=target_id,
            table_name=table_name,
            category=category,
            config_file=config_file,
            workspace_root=workspace_root,
        )
        meta = manager.get_table_metadata(
            identifier=target_id, table_name=table_name, category=category
        )
        if not success or not meta:
            print(
                f"❌ Failed to fetch metadata for table '{table_name}' "
                f"in module '{target_id}' from source."
            )
            print("\n💡 Run the following command to fetch and cache it manually:")
            print(f"   uv run cortex-metadata fetch -m {target_id} -t {table_name}\n")
            return 1

        print(f"✅ Successfully fetched metadata for '{target_id}.{table_name}' from source.\n")

    fmt = (getattr(args, "format", None) or "yaml").lower()
    if fmt == "yaml":
        print(meta.to_yaml())
    elif fmt in ("summary", "markdown", "md"):
        print(meta.to_markdown())
    elif fmt == "json":
        print(meta.to_json())
    else:
        print(f"❌ Unknown output format: '{args.format}'. Use 'yaml', 'summary', or 'json'.")
        return 1
    return 0


def handle_search(args: argparse.Namespace, manager: MetadataManager) -> int:
    """Handles the 'cortex-metadata search' subcommand."""
    query = getattr(args, "query", "")
    category = getattr(args, "category", None)
    module_id = getattr(args, "module_id", None)
    table_name = getattr(args, "table_name", None)
    columns_only = getattr(args, "columns_only", False)
    tables_only = getattr(args, "tables_only", False)
    limit = getattr(args, "limit", 50)
    fmt = (getattr(args, "format", None) or "yaml").lower()

    matches = manager.search_metadata(
        query=query,
        category=category,
        identifier=module_id,
        table_name=table_name,
        columns_only=columns_only,
        tables_only=tables_only,
        limit=limit,
    )

    if not matches:
        print(f"⚠️ No matches found in cached metadata for query: '{query}'.")
        return 0

    if fmt == "yaml":
        payload = {
            "query": query,
            "totalMatches": len(matches),
            "matches": [m.to_dict() for m in matches],
        }
        print(
            yaml.dump(
                payload,
                sort_keys=False,
                default_flow_style=False,
                allow_unicode=True,
            )
        )
    elif fmt == "json":
        payload = {
            "query": query,
            "totalMatches": len(matches),
            "matches": [m.to_dict() for m in matches],
        }
        print(json.dumps(payload, indent=2))
    elif fmt in ("summary", "markdown", "md"):
        lines = [
            f"### 🔍 Metadata Search Results for: `{query}` ({len(matches)} table(s) matched)\n"
        ]
        for m in matches:
            desc_str = f" — *{m.description}*" if m.description else ""
            hdr = (
                f"#### 📊 `{m.module_id}.{m.table_name}` "
                f"({m.category.capitalize()}: `{m.table_type}`)"
            )
            lines.append(f"{hdr}{desc_str}")
            if m.matched_in:
                lines.append(f"* **Matched in:** {', '.join(m.matched_in)}")
            if m.matching_columns:
                lines.append(f"* **Matching Columns ({len(m.matching_columns)}):**")
                lines.append("")
                lines.append("| Column | Type | Key | Description | Matched In |")
                lines.append("|---|---|---|---|---|")
                for col in m.matching_columns:
                    if col.is_primary_key and col.is_unique_key:
                        pk_str = "🔑 Yes (PK, Unique)"
                    elif col.is_primary_key:
                        pk_str = "🔑 Yes"
                    elif col.is_unique_key:
                        pk_str = "🔑 Yes (Unique)"
                    else:
                        pk_str = "No"
                    desc = col.description or "-"
                    matched_str = ", ".join(col.matched_in) if col.matched_in else "-"
                    lines.append(
                        f"| `{col.name}` | `{col.data_type}` | {pk_str} | {desc} | {matched_str} |"
                    )
            lines.append("")
        print("\n".join(lines))
    else:
        print(f"❌ Unknown output format: '{args.format}'. Use 'yaml', 'summary', or 'json'.")
        return 1

    return 0


def handle_lineage(args: argparse.Namespace, manager: MetadataManager) -> int:
    """Handles the 'cortex-metadata lineage' subcommand."""
    service = LineageService(manager=manager)
    category = getattr(args, "category", None)
    target_id, table_name = resolve_cli_module_and_table(args, manager=manager)
    fmt = (getattr(args, "format", None) or "tree").lower()

    if not target_id and not table_name:
        print(
            "❌ Please specify a module ID or table name. Example: cortex-metadata lineage erp kna1"
        )
        return 1

    if not target_id and table_name:
        cached = manager.list_cached_tables(category=category, table_name=table_name)
        if not cached:
            print(f"❌ Table '{table_name}' is not in local cache.")
            return 1
        if len(cached) == 1:
            target_id = cached[0]["identifier"]
            category = cached[0]["category"]
        else:
            print(
                f"💡 Table '{table_name}' was found in multiple cached modules. "
                "Please specify --module-id / -m:"
            )
            for t in cached:
                print(f"   - cortex-metadata lineage -m {t['identifier']} -t {table_name}")
            return 0

    if target_id and not table_name:
        cached_tables = manager.list_cached_tables(identifier=target_id, category=category)
        if not cached_tables:
            logger.error("No cached tables found for '%s'.", target_id)
            print(f"❌ No cached tables found for '{target_id}'.")
            print("\n💡 Run the following command to fetch and cache it:")
            print(f"   uv run cortex-metadata fetch {target_id}\n")
            return 1

        if len(cached_tables) == 1:
            table_name = cached_tables[0]["table_name"]
            category = cached_tables[0]["category"]
        else:
            # Multi-table module lineage (e.g. unified Mermaid diagram or combined trees)
            module_results = service.get_module_lineage(target_id, category=category)
            if not module_results:
                print(f"❌ Could not resolve lineage for module '{target_id}'.")
                return 1

            if fmt == "mermaid":
                print(service.format_multi_table_mermaid(module_results))
            elif fmt in ("tree", "summary", "markdown", "md"):
                print(service.format_multi_table_tree(module_results))
            elif fmt == "yaml":
                payload = {
                    "moduleId": target_id,
                    "tables": [r.to_dict() for r in module_results],
                }
                print(
                    yaml.dump(
                        payload,
                        sort_keys=False,
                        default_flow_style=False,
                        allow_unicode=True,
                    )
                )
            elif fmt == "json":
                payload = {
                    "moduleId": target_id,
                    "tables": [r.to_dict() for r in module_results],
                }
                print(json.dumps(payload, indent=2))
            else:
                print(
                    f"❌ Unknown output format: '{args.format}'. Use 'tree', 'mermaid', 'yaml', "
                    "or 'json'."
                )
                return 1
            return 0

    if not target_id or not table_name:
        print(
            "❌ Please specify a module ID and table name. "
            "Example: cortex-metadata lineage erp kna1"
        )
        return 1

    raw_columns = getattr(args, "column", None)
    column_names: list[str] = []
    if raw_columns is not None:
        if isinstance(raw_columns, str):
            column_names = [c.strip() for c in raw_columns.split(",") if c.strip()]
        elif isinstance(raw_columns, list):
            for item in raw_columns:
                for c in str(item).split(","):
                    if c.strip():
                        column_names.append(c.strip())

    if column_names:
        target_meta = manager.get_table_metadata(target_id, table_name, category=category)
        if not target_meta:
            print(f"❌ Table '{table_name}' not found for '{target_id}'.")
            return 1

        col_results: list[ColumnLineageResult] = []
        for col in column_names:
            c_res = service.get_column_lineage(
                module_id=target_id,
                table_name=table_name,
                column_name=col,
                category=category,
            )
            if c_res:
                col_results.append(c_res)

        if not col_results:
            print(
                f"❌ Column(s) '{', '.join(column_names)}' not found in '{target_id}.{table_name}'."
            )
            return 1

        if fmt == "mermaid":
            print(service.format_multi_column_mermaid(col_results))
        elif fmt in ("tree", "summary", "markdown", "md"):
            print(service.format_multi_column_tree(col_results))
        elif fmt == "yaml":
            col_payload: dict[str, Any] = {
                "moduleId": target_id,
                "tableName": table_name,
                "columns": [r.to_dict() for r in col_results],
            }
            print(
                yaml.dump(
                    col_payload,
                    sort_keys=False,
                    default_flow_style=False,
                    allow_unicode=True,
                )
            )
        elif fmt == "json":
            col_payload = {
                "moduleId": target_id,
                "tableName": table_name,
                "columns": [r.to_dict() for r in col_results],
            }
            print(json.dumps(col_payload, indent=2))
        else:
            print(
                f"❌ Unknown output format: '{args.format}'. Use 'tree', 'mermaid', 'yaml', "
                "or 'json'."
            )
            return 1
        return 0

    tbl_res = service.get_table_lineage(
        module_id=target_id,
        table_name=table_name,
        category=category,
    )
    if not tbl_res:
        print(f"❌ Table '{table_name}' not found in cache for '{target_id}'.")
        return 1

    if fmt in ("tree", "summary", "markdown", "md"):
        print(service.format_table_lineage_tree(tbl_res))
    elif fmt == "mermaid":
        print(service.format_table_mermaid(tbl_res))
    elif fmt == "yaml":
        print(
            yaml.dump(
                tbl_res.to_dict(),
                sort_keys=False,
                default_flow_style=False,
                allow_unicode=True,
            )
        )
    elif fmt == "json":
        print(json.dumps(tbl_res.to_dict(), indent=2))
    else:
        print(
            f"❌ Unknown output format: '{args.format}'. Use 'tree', 'mermaid', 'yaml', or 'json'."
        )
        return 1

    return 0


def handle_erd(args: argparse.Namespace, manager: MetadataManager) -> int:
    """Handles the 'cortex-metadata erd' subcommand."""
    service = ErdService(manager=manager)
    category = getattr(args, "category", None)
    target_id, table_name = resolve_cli_module_and_table(args, manager=manager)
    fmt = (getattr(args, "format", None) or "mermaid").lower()
    all_columns = bool(getattr(args, "all_columns", False))
    raw_tables = getattr(args, "tables", None) or []
    tables = [t.strip() for item in raw_tables for t in str(item).split(",") if t.strip()]

    if not target_id and not table_name:
        print(
            "❌ Please specify a module ID (and optionally a table). "
            "Example: cortex-metadata erd sap_customers"
        )
        return 1

    if not target_id and table_name:
        cached = manager.list_cached_tables(category=category, table_name=table_name)
        if len(cached) != 1:
            print(
                f"❌ Table '{table_name}' is ambiguous or not cached. "
                "Please specify --module-id / -m."
            )
            return 1
        target_id, category = cached[0]["identifier"], cached[0]["category"]

    assert target_id is not None
    needs_fetch = (
        not manager.get_table_metadata(target_id, table_name, category=category)
        if table_name
        else not manager.list_cached_tables(identifier=target_id, category=category)
    )
    if needs_fetch and not getattr(args, "no_auto_fetch", False):
        print(
            f"💡 '{target_id}{'.' + table_name if table_name else ''}' is not cached; fetching..."
        )
        _attempt_auto_fetch(args, manager, target_id, table_name, category, None, None)

    result: ErdResult | None
    if tables:
        result = service.get_observed_erd(target_id, tables, category=category)
    elif table_name:
        result = service.get_table_erd(target_id, table_name, category=category)
    else:
        result = service.get_module_erd(target_id, category=category)
    if result is None:
        print(f"❌ No cached metadata for '{target_id}{'.' + table_name if table_name else ''}'.")
        print(f"\n💡 Run: uv run cortex-metadata fetch {target_id} {table_name or ''}".rstrip())
        return 1

    if fmt == "mermaid":
        output = service.format_mermaid(result, all_columns=all_columns)
    elif fmt in ("markdown", "md"):
        output = service.format_markdown(result, all_columns=all_columns)
    elif fmt == "json":
        output = service.format_json(result)
    elif fmt == "dot":
        output = service.format_dot(result, all_columns=all_columns)
    else:
        print(f"❌ Unknown output format: '{fmt}'. Use 'mermaid', 'markdown', 'json' or 'dot'.")
        return 1

    out_path = getattr(args, "output", None)
    if out_path:
        out_file = pathlib.Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(output if output.endswith("\n") else output + "\n", encoding="utf-8")
        print(f"✅ ER diagram written to {out_file}")
        for warning in result.warnings:
            print(f"⚠️  {warning}")
    else:
        print(output)
    return 0


def handle_clear(args: argparse.Namespace, manager: MetadataManager) -> int:
    """Handles the 'cortex-metadata clear' subcommand."""
    category = getattr(args, "category", None)
    target_id, table_name = resolve_cli_module_and_table(args, manager=manager)
    deleted = manager.clear_cache(category=category, identifier=target_id, table_name=table_name)
    target_desc = f" for '{target_id}'" if target_id else ""
    if table_name:
        target_desc += f" (table: {table_name})"
    if category:
        target_desc += f" (category: {category})"
    logger.info("Cleared %d cached metadata file(s)%s.", deleted, target_desc)
    return 0


def main(args: Sequence[str] | None = None) -> int:
    """Main CLI entry point for cortex-metadata."""
    setup_logging()

    def _common_args_parser(default: object) -> argparse.ArgumentParser:
        common = argparse.ArgumentParser(add_help=False)
        common.add_argument(
            "--config",
            "-c",
            dest="config_file",
            type=pathlib.Path,
            default=default,
            help="Path to the active config file (default: config/config.yaml)",
        )
        common.add_argument(
            "--workspace-root",
            "-w",
            type=pathlib.Path,
            default=default,
            help="Workspace root directory (default: current working directory)",
        )
        common.add_argument(
            "--cache-dir",
            dest="cache_dir",
            type=pathlib.Path,
            default=default,
            help="Optional custom cache directory (default: <workspace-root>/.cortex/cache)",
        )
        return common

    # The common options are accepted before and after the subcommand. Subparsers use
    # SUPPRESS so a value given before the subcommand (e.g. `cortex-metadata --config
    # dev.yaml show ...`) is not overwritten by the subparser default.
    parent_parser = _common_args_parser(None)
    sub_parent_parser = _common_args_parser(argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        parents=[parent_parser],
        description="Cortex BigQuery metadata extraction, local caching, and query utility",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # 1. fetch
    fetch_parser = subparsers.add_parser(
        "fetch",
        parents=[sub_parent_parser],
        help="Fetch BigQuery schema metadata and update local cache",
    )
    fetch_parser.add_argument(
        "pos_module_id",
        nargs="?",
        default=None,
        help=(
            "Optional module ID (e.g. erp, sap_bdc_catalog) or raw dataset ID (e.g. sap_raw). "
            "If omitted, fetches all configured modules in config.yaml"
        ),
    )
    fetch_parser.add_argument(
        "pos_table_name",
        nargs="?",
        default=None,
        help="Optional table name to fetch specifically (defaults to all tables in module)",
    )
    fetch_parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Module ID (e.g. erp, sap_bdc_catalog) or raw dataset ID (e.g. sap_raw)",
    )
    fetch_parser.add_argument(
        "-t",
        "--table",
        "--table-name",
        dest="table_name",
        default=None,
        help="Specific table name to fetch specifically (defaults to all tables in module)",
    )
    fetch_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Filter by metadata category",
    )
    fetch_parser.add_argument(
        "--discover-only",
        action="store_true",
        help="List available tables in BigQuery without downloading schemas to cache",
    )
    fetch_parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Preserve temporary Dataform build directory for inspection",
    )
    fetch_parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Exit non-zero if any data product model fails the BigQuery dry run "
            "(or no product models are found for a targeted product module). For a targeted "
            "SAP raw table (--table), also exit non-zero when its SAP DDIC metadata is missing"
        ),
    )
    fetch_parser.add_argument(
        "--no-ddic",
        dest="no_ddic",
        action="store_true",
        help="Do not enrich SAP raw tables with SAP Data Dictionary (DDIC) metadata",
    )

    # 2. list
    list_parser = subparsers.add_parser(
        "list",
        parents=[sub_parent_parser],
        help="List cached table schemas in the workspace",
    )
    list_parser.add_argument(
        "pos_module_id",
        nargs="?",
        default=None,
        help="Optional module ID or dataSourceId filter",
    )
    list_parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Filter by module ID or dataSourceId",
    )
    list_parser.add_argument(
        "-t",
        "--table",
        "--table-name",
        dest="table_name",
        default=None,
        help="Filter by table name across cached modules",
    )
    list_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Filter by metadata category",
    )

    # 3. show
    show_parser = subparsers.add_parser(
        "show",
        parents=[sub_parent_parser],
        help="Display schema details for a cached table",
    )
    show_parser.add_argument(
        "pos_module_id",
        nargs="?",
        default=None,
        help="Module ID, dataSourceId, or table name",
    )
    show_parser.add_argument(
        "pos_table_name",
        nargs="?",
        default=None,
        help="Table name to display (optional if module has a single table)",
    )
    show_parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Module ID or dataSourceId (e.g. erp, sap_raw, sap_addresses)",
    )
    show_parser.add_argument(
        "-t",
        "--table",
        "--table-name",
        dest="table_name",
        default=None,
        help="Table name to display",
    )
    show_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Optional category qualifier",
    )
    show_parser.add_argument(
        "--format",
        "-f",
        choices=["yaml", "summary", "markdown", "md", "json"],
        default="yaml",
        help=(
            "Output display format: 'yaml' (default, agent-friendly), "
            "'summary'/'markdown' (human-friendly), or 'json'"
        ),
    )
    show_parser.add_argument(
        "--no-auto-fetch",
        "--no-fetch",
        dest="auto_fetch",
        action="store_false",
        default=True,
        help=(
            "Do not attempt to auto-fetch metadata from source if not found in"
            " local cache; fail immediately."
        ),
    )

    # 4. search
    search_parser = subparsers.add_parser(
        "search",
        parents=[sub_parent_parser],
        help="Search cached table schemas and columns for a query term",
    )
    search_parser.add_argument(
        "query",
        help="Search query term (case-insensitive substring)",
    )
    search_parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Filter search to a specific module ID or dataSourceId",
    )
    search_parser.add_argument(
        "-t",
        "--table",
        "--table-name",
        dest="table_name",
        default=None,
        help="Filter search to a specific table name substring",
    )
    search_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Filter search to a specific metadata category",
    )
    search_parser.add_argument(
        "--columns-only",
        action="store_true",
        help="Search within column names and descriptions only",
    )
    search_parser.add_argument(
        "--tables-only",
        action="store_true",
        help="Search within table names, descriptions, tags, and labels only",
    )
    search_parser.add_argument(
        "--format",
        "-f",
        choices=["yaml", "summary", "markdown", "md", "json"],
        default="yaml",
        help=(
            "Output display format: 'yaml' (default, agent-friendly), "
            "'summary'/'markdown' (human-friendly), or 'json'"
        ),
    )
    search_parser.add_argument(
        "--limit",
        "-l",
        type=int,
        default=50,
        help="Maximum number of matching tables to return (default: 50)",
    )

    # 5. lineage
    lineage_parser = subparsers.add_parser(
        "lineage",
        parents=[sub_parent_parser],
        help="Inspect table-level DAG dependencies and field-level transformation lineage",
    )
    lineage_parser.add_argument(
        "pos_module_id",
        nargs="?",
        default=None,
        help="Module ID, dataSourceId, or table name",
    )
    lineage_parser.add_argument(
        "pos_table_name",
        nargs="?",
        default=None,
        help="Table name to inspect lineage for (optional if module has a single table)",
    )
    lineage_parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Module ID or dataSourceId (e.g. erp, sap_accounting_documents)",
    )
    lineage_parser.add_argument(
        "-t",
        "--table",
        "--table-name",
        dest="table_name",
        default=None,
        help="Table name to inspect lineage for",
    )
    lineage_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Optional category qualifier",
    )
    lineage_parser.add_argument(
        "--column",
        "--columns",
        "-col",
        dest="column",
        nargs="*",
        default=None,
        help="Optional specific column name(s) to trace field-level transformation lineage",
    )
    lineage_parser.add_argument(
        "--format",
        "-f",
        choices=["tree", "summary", "markdown", "md", "mermaid", "yaml", "json"],
        default="tree",
        help=(
            "Output display format: 'tree' (default visual hierarchy), "
            "'mermaid' (flowchart diagram), 'yaml', or 'json'"
        ),
    )

    # 5b. erd
    erd_parser = subparsers.add_parser(
        "erd",
        parents=[sub_parent_parser],
        help="Entity-relationship diagram (keys, joins, cardinality, grain) from cached metadata",
    )
    erd_parser.add_argument(
        "pos_module_id", nargs="?", default=None, help="Module ID, dataSourceId, or table name"
    )
    erd_parser.add_argument(
        "pos_table_name",
        nargs="?",
        default=None,
        help="Table name (optional; default: all cached tables of the module)",
    )
    erd_parser.add_argument(
        "-m", "--module-id", "--module", dest="module_id", default=None, help="Module ID"
    )
    erd_parser.add_argument(
        "-t", "--table", "--table-name", dest="table_name", default=None, help="Table name"
    )
    erd_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Optional category qualifier",
    )
    erd_parser.add_argument(
        "--tables",
        nargs="*",
        default=None,
        help=(
            "Foundation/raw/catalog tables (comma or space separated) to relate using the joins "
            "found in cached data products"
        ),
    )
    erd_parser.add_argument(
        "--all-columns",
        action="store_true",
        help="Show all columns (default: key and join columns only)",
    )
    erd_parser.add_argument(
        "--format",
        "-f",
        choices=["mermaid", "markdown", "md", "json", "dot"],
        default="mermaid",
        help=(
            "'mermaid' (erDiagram, default; draw.io can import it), 'markdown' (diagram + "
            "relationship table), 'json', or 'dot' (Graphviz)"
        ),
    )
    erd_parser.add_argument("--output", "-o", default=None, help="Write the output to this file")
    erd_parser.add_argument(
        "--no-auto-fetch",
        action="store_true",
        help="Do not fetch the target from source when it is missing from the cache",
    )

    # 6. clear
    clear_parser = subparsers.add_parser(
        "clear",
        parents=[sub_parent_parser],
        help="Remove cached metadata files from the workspace",
    )
    clear_parser.add_argument(
        "pos_module_id",
        nargs="?",
        default=None,
        help="Optional module ID or dataSourceId to clear specifically",
    )
    clear_parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Optional module ID or dataSourceId to clear specifically",
    )
    clear_parser.add_argument(
        "-t",
        "--table",
        "--table-name",
        dest="table_name",
        default=None,
        help="Optional specific table name to clear",
    )
    clear_parser.add_argument(
        "-cat",
        "--category",
        "--type",
        dest="category",
        choices=["raw", "foundations", "products", "catalogs"],
        default=None,
        help="Optional category filter to clear",
    )

    parsed_args = parser.parse_args(args)
    root = parsed_args.workspace_root or pathlib.Path.cwd()
    cfg_file = parsed_args.config_file or (root / "config" / "config.yaml")
    if not cfg_file.is_absolute():
        cfg_file = root / cfg_file

    custom_cache = getattr(parsed_args, "cache_dir", None)
    manager = MetadataManager(workspace_root=root, cache_dir=custom_cache, config_path=cfg_file)

    try:
        if parsed_args.subcommand == "list":
            return handle_list(parsed_args, manager)
        elif parsed_args.subcommand == "show":
            return handle_show(
                args=parsed_args,
                manager=manager,
                config_file=cfg_file,
                workspace_root=root,
            )
        elif parsed_args.subcommand == "search":
            return handle_search(parsed_args, manager)
        elif parsed_args.subcommand == "lineage":
            return handle_lineage(parsed_args, manager)
        elif parsed_args.subcommand == "erd":
            return handle_erd(parsed_args, manager)
        elif parsed_args.subcommand == "clear":
            return handle_clear(parsed_args, manager)
        elif parsed_args.subcommand == "fetch":
            workspace = load_resolved_workspace(
                cfg_file,
                workspace_root=root,
            )
            return handle_fetch(
                args=parsed_args,
                manager=manager,
                workspace=workspace,
                config_file=cfg_file,
                workspace_root=root,
            )
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
        return 0
    except CortexError as e:
        logger.error(str(e))
        print(f"❌ {e}")
        return 1
    except Exception as e:
        from google.api_core.exceptions import NotFound

        if isinstance(e, NotFound):
            print(f"[ERROR] {getattr(e, 'message', None) or e}")
            return 1
        logger.exception("An unexpected error occurred: %s", e)
        print(f"❌ An unexpected error occurred: {e}")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
