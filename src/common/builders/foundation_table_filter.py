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

"""Canonical filtering helpers for active Data Foundation table items."""

from __future__ import annotations

import pathlib
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from common.builders.assertion_resolver import (
    build_assertion_search_dirs,
    extract_assertion_table_references,
)
from common.errors import CortexConfigError
from common.schemas.table_settings_schema import extract_foundation_table_items


def extract_foundation_item_match_names(item: Any) -> set[str]:
    """Returns lowercase target/source match aliases for a foundation table item."""
    m_names = getattr(item, "match_names", None)
    if isinstance(m_names, (set, frozenset, list, tuple)):
        return {str(n).lower() for n in m_names if isinstance(n, str) and n}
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


def extract_foundation_item_target_name(item: Any) -> str | None:
    """Returns the lowercase published target table name for a foundation table item."""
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


def build_foundation_assertion_search_dirs(
    f_node: Any,
    workspace: Any = None,
    *,
    warned_legacy_dirs: set[pathlib.Path] | None = None,
) -> list[pathlib.Path]:
    """Builds assertion template search directories for a foundation node."""
    ann_dir = getattr(f_node, "annotations_dir", None)
    if not isinstance(ann_dir, pathlib.Path):
        mod_dir = getattr(f_node, "module_dir", None)
        ann_dir = (mod_dir / "annotations") if isinstance(mod_dir, pathlib.Path) else None
    if not isinstance(ann_dir, pathlib.Path):
        return []

    raw_ts_file = getattr(f_node, "table_settings_file", None)
    ts_file = raw_ts_file if isinstance(raw_ts_file, pathlib.Path) else None

    raw_ns_root = getattr(f_node, "namespace_root", None)
    ns_root = raw_ns_root if isinstance(raw_ns_root, pathlib.Path) else None

    raw_ws_root = getattr(workspace, "workspace_root", None) if workspace is not None else None
    ws_root = raw_ws_root if isinstance(raw_ws_root, pathlib.Path) else None

    raw_cfg_dir = getattr(workspace, "config_dir", None) if workspace is not None else None
    cfg_dir = raw_cfg_dir if isinstance(raw_cfg_dir, pathlib.Path) else None

    ns_roots: tuple[pathlib.Path, ...] = ()
    raw_ns = getattr(f_node, "namespace", None)
    raw_tiers = getattr(workspace, "namespace_root_tiers", None) if workspace is not None else None
    if isinstance(raw_ns, str) and isinstance(raw_tiers, Mapping):
        tier_val = raw_tiers.get(raw_ns)
        if isinstance(tier_val, Sequence) and not isinstance(tier_val, (str, bytes)):
            ns_roots = tuple(p for p in tier_val if isinstance(p, pathlib.Path))
    if not ns_roots and ns_root is not None:
        ns_roots = (ns_root,)

    shared_dirs: tuple[pathlib.Path, ...] = ()
    builder_cls = getattr(f_node, "builder_cls", None)
    if isinstance(builder_cls, type):
        get_shared = getattr(builder_cls, "get_shared_assertion_dirs", None)
        if callable(get_shared):
            try:
                raw_shared = get_shared()
            except CortexConfigError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise CortexConfigError(
                    "Failed to resolve shared assertion directories for foundation module "
                    f"'{getattr(f_node, 'module_id', '<unknown>')}' via "
                    f"{builder_cls.__name__}.get_shared_assertion_dirs(): {exc}"
                ) from exc
            if isinstance(raw_shared, Sequence) and not isinstance(raw_shared, (str, bytes)):
                shared_dirs = tuple(p for p in raw_shared if isinstance(p, pathlib.Path))

    return build_assertion_search_dirs(
        ann_dir,
        table_settings_file=ts_file,
        base_dir=ws_root,
        config_dir=cfg_dir,
        shared_assertion_dirs=shared_dirs,
        namespace_root=ns_root,
        namespace_roots=ns_roots,
        warned_legacy_dirs=warned_legacy_dirs,
    )


def filter_required_foundation_tables[TItem](
    raw_tables: Sequence[TItem],
    required_tables: Collection[str] | None,
    *,
    search_dirs: Sequence[pathlib.Path] = (),
) -> list[TItem]:
    """Filters foundation tables to those required by downstream products, flags, and assertions."""
    if required_tables is None:
        return list(raw_tables)

    needed_names = {t.lower() for t in required_tables}
    item_names = [extract_foundation_item_match_names(item) for item in raw_tables]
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


def resolve_active_foundation_table_items(
    f_node: Any,
    *,
    workspace: Any = None,
    warned_legacy_dirs: set[pathlib.Path] | None = None,
) -> list[Any]:
    """Returns canonical active foundation table items for ``f_node``.

    Uses precomputed ``f_node.active_table_items`` when populated by ``WorkspaceResolver`` and
    otherwise computes active items via ``filter_required_foundation_tables`` with full assertion
    ``search_dirs`` (including source/target aliases, ``deploy_always``, and transitive assertion
    parents).
    """
    if (
        getattr(f_node, "has_table_settings_error", False) is True
        or getattr(f_node, "is_table_settings_configured", True) is False
    ):
        return []
    precomputed = getattr(f_node, "active_table_items", None)
    if isinstance(precomputed, (tuple, list)):
        return [item for item in precomputed if getattr(item, "enabled", True) is not False]

    ts = getattr(f_node, "table_settings", None)
    if ts is None:
        return []
    active_ver = getattr(f_node, "active_variant", None)
    enabled_items = [
        item
        for item in extract_foundation_table_items(ts, version=active_ver)
        if getattr(item, "enabled", True) is not False
    ]

    if not enabled_items:
        return []

    req_tables = getattr(f_node, "required_tables", None)
    effective_req = req_tables if isinstance(req_tables, (set, frozenset, list, tuple)) else None
    if effective_req is None:
        return enabled_items

    search_dirs = build_foundation_assertion_search_dirs(
        f_node,
        workspace=workspace,
        warned_legacy_dirs=warned_legacy_dirs,
    )
    builder_cls = getattr(f_node, "builder_cls", None)
    custom_filter = (
        getattr(builder_cls, "filter_required_tables", None)
        if isinstance(builder_cls, type)
        else None
    )
    if callable(custom_filter):
        return list(
            custom_filter(
                enabled_items,
                effective_req,
                search_dirs=search_dirs,
            )
        )
    return filter_required_foundation_tables(
        enabled_items,
        effective_req,
        search_dirs=search_dirs,
    )
