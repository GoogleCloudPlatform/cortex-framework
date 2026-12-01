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

"""Node-agnostic Dataform workspace compiler consuming an immutable ResolvedWorkspace."""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import pathlib
import re
import shutil
import uuid
from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any, NamedTuple

import google.auth
import yaml
from google.auth import exceptions as auth_exceptions

import common
from common.builders.assertion_resolver import BlockingAssertions
from common.builders.base import ModuleBuilder
from common.builders.context import BuildContext, Source
from common.errors import CortexBuildError, CortexError
from common.schemas.enums import ConfigModuleCategory
from common.schemas.workspace_schema import (
    ResolvedModule,
    ResolvedWorkspace,
)
from common.services.catalog_service import CatalogService
from common.services.namespace_import import discover_builtin_namespace_roots
from common.utils.dataform_js import DataformVar, dict_to_js_with_vars
from common.utils.deprecation import warn_deprecated
from common.utils.file_utils import load_yaml

logger = logging.getLogger(__name__)

__all__ = (
    "BuildContext",
    "DataformVar",
    "DataformWorkspaceBuilder",
    "DatasetIdentifier",
    "dict_to_js_with_vars",
)


class DatasetIdentifier(NamedTuple):
    """Dataset key ``(project, dataset)`` for grouping Dataform source declarations."""

    project: str
    dataset: str


def _resolve_package_asset_root() -> pathlib.Path:
    """Resolves the root directory with ``dataform_includes/`` and ``workflow_settings.yaml``."""
    pkg_parent = pathlib.Path(common.__file__).resolve().parent.parent
    if (pkg_parent / "dataform_includes").is_dir():
        return pkg_parent
    repo_src = pkg_parent / "src"
    if (repo_src / "dataform_includes").is_dir():
        return repo_src
    return pkg_parent


def _infer_namespace_for_dir(
    inc_dir: pathlib.Path,
    workspace: ResolvedWorkspace,
    fallback_ns: str,
) -> str:
    """Infers the owning namespace label for a builder ``includes/`` directory.

    The label only drives staging precedence and diagnostics; it is never used to filter.
    """
    resolved = inc_dir.resolve()
    for ns_name, ns_roots in workspace.namespace_root_tiers.items():
        for ns_root in ns_roots:
            if resolved.is_relative_to(ns_root.resolve()):
                return ns_name
    for ns_name, ns_root in workspace.namespace_roots.items():
        if resolved.is_relative_to(ns_root.resolve()):
            return ns_name
    for builtin_ns, builtin_roots in discover_builtin_namespace_roots().items():
        for builtin_root in builtin_roots:
            if resolved.is_relative_to(builtin_root.resolve()):
                return builtin_ns
    return fallback_ns


def _ancestor_includes_chain(mod: ResolvedModule) -> list[pathlib.Path]:
    """Returns ``[namespace_root/includes, ..., module_dir/includes]`` for any depth."""
    ns_root = mod.namespace_root.resolve()
    mod_dir = mod.module_dir.resolve()
    dirs: list[pathlib.Path] = [ns_root / "includes"]
    try:
        rel_parts = mod_dir.relative_to(ns_root).parts
    except ValueError:
        if mod_dir != ns_root:
            dirs.append(mod_dir / "includes")
        return dirs

    cur = ns_root
    for part in rel_parts:
        cur = cur / part
        dirs.append(cur / "includes")
    return dirs


class DataformWorkspaceBuilder:
    """Compiles a ``ResolvedWorkspace`` into a self-contained Dataform workspace directory."""

    def __init__(
        self,
        workspace: ResolvedWorkspace,
        output_dir: pathlib.Path,
        *,
        default_project: str | None = None,
        assertions_path: pathlib.Path | None = None,
        bq_client: Any = None,
        catalog_service: CatalogService | None = None,
        write_credentials: bool = True,
    ) -> None:
        """Initializes the DataformWorkspaceBuilder.

        Args:
            workspace: Offline-resolved ``ResolvedWorkspace`` semantic IR.
            output_dir: Target directory where Dataform workspace files are emitted.
            default_project: Optional default GCP execution project ID for ``.df-credentials.json``.
            assertions_path: Optional path to a custom ``assertions.sqlx`` file to stage.
            bq_client: Optional injected BigQuery client used by builders/catalog resolution.
            catalog_service: Optional injected ``CatalogService`` instance.
            write_credentials: Whether to write ``.df-credentials.json`` into ``output_dir``.
        """
        self.workspace = workspace
        self.output_dir = output_dir
        self.default_project = default_project
        self.assertions_path = assertions_path
        self._bq_client = bq_client
        self._catalog_service = catalog_service
        self.write_credentials = write_credentials
        self._asset_root = _resolve_package_asset_root()

    def build(self) -> bool:
        """Executes the 3-layer includes staging pass, stage waves, and workspace emission.

        Returns:
            ``True`` when all build stages and workspace file emissions succeed, ``False``
            when a module stage or Tier-2 security validation fails.

        Raises:
            CortexBuildError: If ``output_dir`` targets a protected workspace/system directory,
                staged include files collide, or source project/dataset identifiers are invalid.
        """
        if self.workspace is None:
            logger.error("ResolvedWorkspace not provided to DataformWorkspaceBuilder.")
            return False

        logger.info("Starting Dataform build in %s", self.output_dir)

        staged_includes, prep_ok = self._prepare_workspace_and_stage_includes()
        if not prep_ok:
            return False

        catalog_service = self._catalog_service
        if catalog_service is None and self.workspace.catalogs:
            catalog_service = CatalogService(
                self.workspace.catalogs,
                bq_client=self._bq_client,
            )

        ctx = BuildContext(
            output_dir=self.output_dir,
            workspace=self.workspace,
            staged_includes=staged_includes,
            bq_client=self._bq_client,
            catalog_service=catalog_service,
        )

        # Execute stages with intra-stage error collection and inter-stage fail-fast barrier
        for stage in self.workspace.build_stages:
            stage_succeeded = True
            for node in stage.nodes:
                try:
                    node.execute_build(ctx)
                except CortexError as exc:
                    logger.error(
                        "Failed to process node '%s' in stage '%s': %s",
                        node.module_id,
                        stage.name,
                        exc,
                    )
                    stage_succeeded = False
                except Exception as exc:  # noqa: BLE001
                    logger.exception(
                        "Unexpected error processing node '%s' in stage '%s': %s",
                        node.module_id,
                        stage.name,
                        exc,
                    )
                    stage_succeeded = False

            if not stage_succeeded:
                logger.error(
                    "Build stage '%s' failed. Skipping downstream build stages.",
                    stage.name,
                )
                return False

        try:
            ctx.security_tracker.validate_tier2_matches(self.workspace.global_config)
            ctx.security_tracker.validate_downstream_propagation(self.workspace)
        except CortexError as exc:
            logger.error("Security configuration validation failed: %s", exc)
            return False

        config_payload = self._assemble_ordered_config_payload(ctx)
        collected_vars: dict[str, Any] = {}
        js_code = dict_to_js_with_vars(config_payload, [], collected_vars)

        self._write_workflow_and_credentials(collected_vars)
        self._write_build_info()
        self._write_config_js(js_code, ctx.blocking_assertions)
        self._generate_centralized_sources(ctx.sources)

        logger.info("Dataform build completed successfully.")
        return True

    def _validate_safe_output_dir(self) -> None:
        """Guards ``shutil.rmtree`` against symlinks, non-directories, or protected trees."""
        if self.output_dir.is_symlink():
            raise CortexBuildError(
                f"Refusing to clean symbolic link build output directory: '{self.output_dir}'",
                hint="Specify a real, dedicated build output directory path such as 'dist/'.",
            )
        if self.output_dir.exists() and not self.output_dir.is_dir():
            raise CortexBuildError(
                f"Build output path exists and is not a directory: '{self.output_dir}'",
                hint="Remove the file or specify a different build output directory path.",
            )

        resolved_out = self.output_dir.resolve()
        fs_root = pathlib.Path(resolved_out.anchor).resolve()
        protected_paths: set[pathlib.Path] = set()

        def _add_protected(path: pathlib.Path) -> None:
            protected_paths.add(path.resolve())
            if path.is_symlink() and path.name:
                protected_paths.add(path.parent.resolve() / path.name)

        try:
            protected_paths.add(pathlib.Path.home().resolve())
        except (RuntimeError, OSError):
            logger.debug(
                "Could not determine home directory while validating build output directory."
            )

        for attr in ("workspace_root", "config_dir"):
            candidate = getattr(self.workspace, attr, None)
            if isinstance(candidate, pathlib.Path):
                _add_protected(candidate)

        resolved_asset_root: pathlib.Path | None = None
        if isinstance(self._asset_root, pathlib.Path):
            resolved_asset_root = self._asset_root.resolve()
            _add_protected(self._asset_root)

        namespace_roots = getattr(self.workspace, "namespace_roots", None)
        if isinstance(namespace_roots, Mapping):
            for ns_root in namespace_roots.values():
                if isinstance(ns_root, pathlib.Path):
                    _add_protected(ns_root)
                    _add_protected(ns_root / "includes")

        namespace_root_tiers = getattr(self.workspace, "namespace_root_tiers", None)
        if isinstance(namespace_root_tiers, Mapping):
            for tier_roots in namespace_root_tiers.values():
                if isinstance(tier_roots, Collection) and not isinstance(tier_roots, (str, bytes)):
                    for ns_root in tier_roots:
                        if isinstance(ns_root, pathlib.Path):
                            _add_protected(ns_root)
                            _add_protected(ns_root / "includes")

        for attr in ("all_foundations", "all_products", "foundations", "products"):
            modules = getattr(self.workspace, attr, None)
            if isinstance(modules, Collection) and not isinstance(modules, (str, bytes)):
                for mod in modules:
                    for mod_attr in ("namespace_root", "module_dir"):
                        mod_path = getattr(mod, mod_attr, None)
                        if isinstance(mod_path, pathlib.Path):
                            _add_protected(mod_path)

        if isinstance(self.assertions_path, pathlib.Path):
            _add_protected(self.assertions_path)

        if (
            resolved_out == fs_root
            or resolved_out in protected_paths
            or any(p.is_relative_to(resolved_out) for p in protected_paths)
            or (
                resolved_asset_root is not None and resolved_out.is_relative_to(resolved_asset_root)
            )
        ):
            raise CortexBuildError(
                f"Refusing to clean unsafe build output directory: '{self.output_dir}'",
                hint="Specify a dedicated build output subdirectory such as 'dist/'.",
            )

    def _prepare_workspace_and_stage_includes(
        self,
    ) -> tuple[Mapping[str, tuple[str, str]], bool]:
        """Cleans ``output_dir`` and runs the 3-layer includes pass, returning frozen metadata."""
        self._validate_safe_output_dir()
        if self.output_dir.exists():
            logger.info("Cleaning old dist directory...")
            shutil.rmtree(self.output_dir)

        (self.output_dir / "definitions").mkdir(parents=True, exist_ok=True)
        includes_out = self.output_dir / "includes"
        includes_out.mkdir(parents=True, exist_ok=True)

        staged_map: dict[str, tuple[str, str]] = {}
        staged_meta: dict[str, tuple[int, int, str, pathlib.Path, pathlib.Path, str]] = {}
        staged_layer_dirs: set[tuple[int, int, pathlib.Path]] = set()
        builtin_roots_map = discover_builtin_namespace_roots()
        builtin_ns_names = set(builtin_roots_map.keys())

        def _custom_rank(ns: str) -> int:
            return 0 if ns == "common" or ns in builtin_ns_names else 1

        def _root_priority_index(ns: str, dir_path: pathlib.Path) -> int:
            tiers = self.workspace.namespace_root_tiers.get(ns) or ()
            for idx, r in enumerate(tiers):
                if dir_path.is_relative_to(r.resolve()):
                    return idx
            primary = self.workspace.namespace_roots.get(ns)
            if primary is not None and dir_path.is_relative_to(primary.resolve()):
                return 0
            return 0

        def _stage_directory(
            src_dir: pathlib.Path,
            source_ns: str,
            *,
            layer_num: int,
            sub_rank: int = 0,
        ) -> None:
            if not src_dir.is_dir():
                return
            resolved_src_dir = src_dir.resolve()
            layer_dir_key = (layer_num, sub_rank, resolved_src_dir)
            if layer_dir_key in staged_layer_dirs:
                return
            staged_layer_dirs.add(layer_dir_key)

            for src_file in sorted(src_dir.rglob("*")):
                if not src_file.is_file():
                    continue
                rel = src_file.relative_to(src_dir)
                rel_posix = rel.as_posix()
                raw_bytes = src_file.read_bytes()
                sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

                prev = staged_meta.get(rel_posix)
                if prev is not None:
                    (
                        prev_layer,
                        prev_sub_rank,
                        prev_ns,
                        prev_dir,
                        prev_file,
                        prev_sha256,
                    ) = prev
                    if (layer_num, sub_rank) < (prev_layer, prev_sub_rank):
                        continue
                    if layer_num == prev_layer and sub_rank == prev_sub_rank:
                        cur_parent = resolved_src_dir.parent
                        prev_parent = prev_dir.parent
                        same_ns = source_ns == prev_ns
                        if same_ns:
                            cur_root_idx = _root_priority_index(source_ns, resolved_src_dir)
                            prev_root_idx = _root_priority_index(prev_ns, prev_dir)
                            if cur_root_idx > prev_root_idx:
                                continue
                            if cur_root_idx < prev_root_idx:
                                dest_file = includes_out / rel
                                dest_file.parent.mkdir(parents=True, exist_ok=True)
                                dest_file.write_bytes(raw_bytes)
                                staged_map[rel_posix] = (source_ns, sha256_hex)
                                staged_meta[rel_posix] = (
                                    layer_num,
                                    sub_rank,
                                    source_ns,
                                    resolved_src_dir,
                                    src_file,
                                    sha256_hex,
                                )
                                continue
                        if (
                            same_ns
                            and prev_parent != cur_parent
                            and prev_parent.is_relative_to(cur_parent)
                        ):
                            continue
                        is_deeper_descendant = (
                            same_ns
                            and cur_parent != prev_parent
                            and cur_parent.is_relative_to(prev_parent)
                        )
                        if sha256_hex == prev_sha256:
                            if is_deeper_descendant:
                                staged_meta[rel_posix] = (
                                    layer_num,
                                    sub_rank,
                                    source_ns,
                                    resolved_src_dir,
                                    src_file,
                                    sha256_hex,
                                )
                            continue
                        if not is_deeper_descendant:
                            raise CortexBuildError(
                                f"Conflicting Dataform include file 'includes/{rel_posix}' "
                                f"in staging layer {layer_num}: '{prev_file}' and "
                                f"'{src_file}' have different contents.",
                                hint=(
                                    "Rename one of the conflicting include files or move "
                                    "the intended override to a higher-precedence "
                                    "includes/ directory."
                                ),
                            )
                    elif sha256_hex == prev_sha256:
                        staged_map[rel_posix] = (source_ns, sha256_hex)
                        staged_meta[rel_posix] = (
                            layer_num,
                            sub_rank,
                            source_ns,
                            resolved_src_dir,
                            src_file,
                            sha256_hex,
                        )
                        continue

                dest_file = includes_out / rel
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                dest_file.write_bytes(raw_bytes)
                staged_map[rel_posix] = (source_ns, sha256_hex)
                staged_meta[rel_posix] = (
                    layer_num,
                    sub_rank,
                    source_ns,
                    resolved_src_dir,
                    src_file,
                    sha256_hex,
                )

        # Layer 1: Core src/dataform_includes/
        core_includes = self._asset_root / "dataform_includes"
        if core_includes.is_dir():
            logger.info("Copying global includes from %s", core_includes)
            _stage_directory(core_includes, "common", layer_num=1, sub_rank=0)

        active_modules: tuple[ResolvedModule, ...] = (
            *self.workspace.foundations,
            *self.workspace.products,
        )

        def _roots_for_namespace(ns_name: str) -> tuple[pathlib.Path, ...]:
            tiers = self.workspace.namespace_root_tiers.get(ns_name)
            if tiers:
                return tuple(tiers)
            primary = self.workspace.namespace_roots.get(ns_name)
            if primary is not None:
                return (primary,)
            return tuple(
                dict.fromkeys(
                    mod.namespace_root for mod in active_modules if mod.namespace == ns_name
                )
            )

        active_ns_names = list(dict.fromkeys(mod.namespace for mod in active_modules))
        active_canonical_ns_inc_dirs: set[pathlib.Path] = {
            (ns_root / "includes").resolve()
            for ns_name in active_ns_names
            for ns_root in _roots_for_namespace(ns_name)
        }

        # Layer 2: Builder-declared get_includes_dirs() outside active canonical <ns_root>/includes
        layer2_entries: dict[pathlib.Path, tuple[str, int]] = {}
        for mod in active_modules:
            try:
                raw_inc_dirs = mod.builder_cls.get_includes_dirs()
                b_dirs = [
                    pathlib.Path(inc_dir).resolve()
                    for inc_dir in raw_inc_dirs
                    if pathlib.Path(inc_dir).resolve() not in active_canonical_ns_inc_dirs
                ]
            except CortexBuildError:
                raise
            except CortexError as exc:
                logger.error(
                    "Failed to resolve Dataform includes directories for module '%s' (%s): %s",
                    mod.module_id,
                    mod.builder_cls.__name__,
                    exc,
                )
                return MappingProxyType(staged_map), False
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "Unexpected error resolving Dataform includes directories "
                    "for module '%s' (%s): %s",
                    mod.module_id,
                    mod.builder_cls.__name__,
                    exc,
                )
                return MappingProxyType(staged_map), False
            for chain_depth, resolved_inc in enumerate(b_dirs):
                owner_ns = _infer_namespace_for_dir(resolved_inc, self.workspace, mod.namespace)
                prev_entry = layer2_entries.get(resolved_inc)
                if prev_entry is None or chain_depth > prev_entry[1]:
                    layer2_entries[resolved_inc] = (owner_ns, chain_depth)

        for resolved_inc, (owner_ns, chain_depth) in sorted(
            layer2_entries.items(),
            key=lambda item: (_custom_rank(item[1][0]) * 10_000 + item[1][1], str(item[0])),
        ):
            _stage_directory(
                resolved_inc,
                owner_ns,
                layer_num=2,
                sub_rank=_custom_rank(owner_ns) * 10_000 + chain_depth,
            )

        # Layer 3: Active namespaces' canonical <ns_root>/includes across PEP-420 root tiers,
        # ordered by (_custom_rank, cycle-safe MRO topological depth) so subclass / consumer
        # namespaces cleanly override upstream base builder namespaces when both are active.
        excluded_mro_roots = {"", "common", "builtins", "__main__"}
        mro_parents: dict[str, set[str]] = {}
        for mod in active_modules:
            chain_ns: list[str] = []
            for base in reversed(mod.builder_cls.__mro__):
                if not (
                    isinstance(base, type)
                    and issubclass(base, ModuleBuilder)
                    and base is not ModuleBuilder
                ):
                    continue
                ns = (getattr(base, "__module__", "") or "").split(".", 1)[0]
                if ns not in excluded_mro_roots and ns not in chain_ns:
                    chain_ns.append(ns)
            for anc_ns, sub_ns in zip(chain_ns, chain_ns[1:], strict=False):
                if anc_ns != sub_ns:
                    mro_parents.setdefault(sub_ns, set()).add(anc_ns)
            if (
                chain_ns
                and mod.namespace not in excluded_mro_roots
                and mod.namespace != chain_ns[-1]
            ):
                mro_parents.setdefault(mod.namespace, set()).add(chain_ns[-1])

        def _get_mro_depth(ns: str, visiting: frozenset[str] = frozenset()) -> int:
            if ns in visiting:
                return 0
            parents = mro_parents.get(ns)
            if not parents:
                return 0
            next_visiting = visiting | {ns}
            return max((_get_mro_depth(p, next_visiting) + 1 for p in sorted(parents)), default=0)

        mro_depth: dict[str, int] = {ns: _get_mro_depth(ns) for ns in active_ns_names}
        sorted_layer3_ns = sorted(
            active_ns_names,
            key=lambda n: (_custom_rank(n) * 10_000 + mro_depth.get(n, 0), n),
        )
        warned_legacy_inc_dirs: set[pathlib.Path] = set()
        for ns_name in sorted_layer3_ns:
            ns_sub_rank = _custom_rank(ns_name) * 10_000 + mro_depth.get(ns_name, 0)
            for ns_root in _roots_for_namespace(ns_name):
                _stage_directory(
                    (ns_root / "includes").resolve(),
                    ns_name,
                    layer_num=3,
                    sub_rank=ns_sub_rank,
                )
            # 7.x Legacy Bridge: stage non-root ancestor/leaf includes/ at the same Layer 3
            # namespace rank so same-namespace depth, multi-root priority, custom > built-in,
            # and peer namespace collision checks apply uniformly.
            for mod in active_modules:
                if mod.namespace != ns_name:
                    continue
                canonical_mod_ns_inc = (mod.namespace_root.resolve() / "includes").resolve()
                for anc_inc in _ancestor_includes_chain(mod):
                    resolved_anc = anc_inc.resolve()
                    if (
                        resolved_anc == canonical_mod_ns_inc
                        or resolved_anc in active_canonical_ns_inc_dirs
                    ):
                        continue
                    if not resolved_anc.is_dir():
                        continue
                    if any(f.is_file() for f in resolved_anc.rglob("*")):
                        if resolved_anc not in warned_legacy_inc_dirs:
                            target_inc = mod.namespace_root.resolve() / "includes"
                            msg = (
                                f"Nested Dataform includes directory '{resolved_anc}' in "
                                f"namespace '{mod.namespace}' is deprecated; move shared JS "
                                f"helpers directly under '{target_inc}'."
                            )
                            logger.warning(msg)
                            warn_deprecated(msg, removal_version="8.0")
                            warned_legacy_inc_dirs.add(resolved_anc)
                        _stage_directory(
                            resolved_anc,
                            mod.namespace,
                            layer_num=3,
                            sub_rank=ns_sub_rank,
                        )

        # Optional custom assertions.sqlx file
        if self.assertions_path is not None:
            if self.assertions_path.is_dir():
                logger.error("Assertions path must be a file, not a directory.")
                return MappingProxyType(staged_map), False
            if not self.assertions_path.exists() or not self.assertions_path.is_file():
                logger.error("Assertions file does not exist: %s", self.assertions_path)
                return MappingProxyType(staged_map), False
            dest_assertions_dir = self.output_dir / "definitions" / "assertions"
            dest_assertions_dir.mkdir(parents=True, exist_ok=True)
            logger.info("Copying assertions file %s", self.assertions_path)
            shutil.copy2(self.assertions_path, dest_assertions_dir / "assertions.sqlx")

        return MappingProxyType(staged_map), True

    def _assemble_ordered_config_payload(self, ctx: BuildContext) -> dict[str, Any]:
        """Reorders ``ctx.config_entries`` to match ``config.yaml`` declaration order."""
        f_key = ConfigModuleCategory.FOUNDATION.value
        p_key = ConfigModuleCategory.PRODUCT.value

        raw_foundations = ctx.config_entries.get(f_key, {})
        ordered_foundations: dict[str, Any] = {}
        for f_mod in self.workspace.foundations:
            if f_mod.module_id in raw_foundations:
                ordered_foundations[f_mod.module_id] = raw_foundations[f_mod.module_id]
        for k, v in raw_foundations.items():
            ordered_foundations.setdefault(k, v)

        raw_products = ctx.config_entries.get(p_key, {})
        ordered_products: dict[str, Any] = {}
        for p_mod in self.workspace.products:
            if p_mod.module_id in raw_products:
                ordered_products[p_mod.module_id] = raw_products[p_mod.module_id]
        for k, v in raw_products.items():
            ordered_products.setdefault(k, v)

        return {
            f_key: ordered_foundations,
            p_key: ordered_products,
        }

    def _write_config_js(
        self,
        js_code: str,
        blocking_assertions: Sequence[BlockingAssertions],
    ) -> None:
        """Writes ``includes/config.js`` with declaration-ordered blockingAssertions."""
        mod_order = {
            mod.module_id: idx
            for idx, mod in enumerate((*self.workspace.foundations, *self.workspace.products))
        }
        ordered_blocking = sorted(
            enumerate(blocking_assertions),
            key=lambda pair: (mod_order.get(pair[1].module_id, len(mod_order)), pair[0]),
        )
        records = ",\n".join("  " + json.dumps(record.to_json()) for _, record in ordered_blocking)
        with open(self.output_dir / "includes" / "config.js", "w", encoding="utf-8") as f:
            f.write(
                "const vars = (dataform.projectConfig && dataform.projectConfig.vars) "
                "? dataform.projectConfig.vars : {};\n"
            )
            f.write(f"module.exports = {js_code};\n")
            f.write(f"module.exports.blockingAssertions = [\n{records}\n];\n")

    def _write_workflow_and_credentials(self, collected_vars: Mapping[str, Any]) -> None:
        """Writes ``workflow_settings.yaml`` and (independently) ``.df-credentials.json``."""
        global_config = self.workspace.global_config
        location = global_config.data.big_query_location
        src_workflow_settings = self._asset_root / "workflow_settings.yaml"
        dest_workflow_settings = self.output_dir / "workflow_settings.yaml"

        if src_workflow_settings.is_file():
            settings_yaml = load_yaml(src_workflow_settings)
        else:
            settings_yaml = {"dataformCoreVersion": "3.0.59"}

        settings_yaml["defaultLocation"] = location
        settings_yaml["defaultAssertionDataset"] = global_config.data.default_assertion_dataset
        if (
            global_config.data.assertions_enabled or self.assertions_path is not None
        ) and "default_assertion_dataset" not in global_config.data.model_fields_set:
            logger.warning(
                "data.defaultAssertionDataset is not set; defaulting to shared dataset '%s'. "
                "Multiple Cortex deployments in the same GCP project will overwrite each other's "
                "assertion views unless each deployment configures a unique "
                "data.defaultAssertionDataset (or disables assertions with "
                "data.assertionsEnabled: false).",
                global_config.data.default_assertion_dataset,
            )
        vars_dict = settings_yaml.setdefault("vars", {})
        for k, v in collected_vars.items():
            vars_dict[k] = v

        with open(dest_workflow_settings, "w", encoding="utf-8") as f:
            yaml.safe_dump(settings_yaml, f)

        if self.write_credentials:
            credentials_file = self.output_dir / ".df-credentials.json"
            execution_project = self.default_project
            if not execution_project:
                try:
                    _, current_project = google.auth.default()
                    if current_project:
                        execution_project = current_project
                except auth_exceptions.DefaultCredentialsError as exc:
                    logger.warning(
                        "Could not determine current project for local Dataform "
                        "execution via google.auth: %s",
                        exc,
                    )
            with open(credentials_file, "w", encoding="utf-8") as f:
                json.dump(
                    {"projectId": execution_project, "location": location},
                    f,
                    indent=4,
                )

    def _write_build_info(self) -> None:
        """Writes ``build_info.yaml``."""
        build_info_file = self.output_dir / "build_info.yaml"
        build_id = uuid.uuid4().hex[:6]
        logger.info("Build ID: %s", build_id)
        build_info_yaml = {
            "buildId": build_id,
            "buildDateTime": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(build_info_file, "w", encoding="utf-8") as f:
            yaml.safe_dump(build_info_yaml, f)

    def _generate_centralized_sources(self, sources: Collection[Source]) -> None:
        """Generates deterministic sorted Dataform ``definitions/sources/*_sources.js`` files."""
        if not sources:
            return

        logger.info("Generating centralized source declarations...")
        grouped_sources: dict[DatasetIdentifier, set[str]] = {}
        for source in sources:
            key = DatasetIdentifier(source.project, source.dataset)
            grouped_sources.setdefault(key, set()).add(source.table)

        abs_output_dir = self.output_dir.resolve()
        used_filenames: set[str] = set()

        for dataset_ref in sorted(grouped_sources):
            proj, ds = dataset_ref.project, dataset_ref.dataset
            tables = grouped_sources[dataset_ref]

            if proj in {".", ".."} or not re.match(r"^(?:[a-zA-Z0-9.-]+:)?[a-zA-Z0-9._-]+$", proj):
                raise CortexBuildError(
                    f"Invalid project ID: '{proj}'",
                    hint=(
                        "Ensure the project ID contains only alphanumeric characters, "
                        "dots, underscores, hyphens, or an optional '<domain>:' prefix."
                    ),
                )
            if ds in {".", ".."} or not re.match(r"^[a-zA-Z0-9._-]+$", ds):
                raise CortexBuildError(
                    f"Invalid dataset ID: '{ds}'",
                    hint=(
                        "Ensure the dataset ID contains only alphanumeric characters, "
                        "dots, underscores, or hyphens."
                    ),
                )

            shared_sources_dir = self.output_dir / "definitions" / "sources"
            shared_sources_dir.mkdir(parents=True, exist_ok=True)

            safe_proj = proj.replace(":", "_")
            base_stem = f"{safe_proj}_{ds}"
            safe_filename = pathlib.Path(f"{base_stem}_sources.js").name
            if safe_filename in used_filenames:
                collision_hash = hashlib.sha256(f"{proj}\0{ds}".encode()).hexdigest()[:8]
                safe_filename = pathlib.Path(f"{base_stem}_{collision_hash}_sources.js").name
            used_filenames.add(safe_filename)

            sources_file = shared_sources_dir / safe_filename
            abs_sources_file = sources_file.resolve()

            if not abs_sources_file.is_relative_to(abs_output_dir):
                raise CortexBuildError(
                    f"Path traversal detected: {sources_file} is outside {self.output_dir}",
                    hint=(
                        "Ensure that project ID and dataset ID do not contain "
                        "path traversal sequences."
                    ),
                )

            with open(sources_file, "w", encoding="utf-8") as f:
                for table in sorted(tables):
                    f.write(
                        f"declare({{\n"
                        f"  database: {json.dumps(proj)},\n"
                        f"  schema: {json.dumps(ds)},\n"
                        f"  name: {json.dumps(table)}\n"
                        f"}});\n"
                    )
