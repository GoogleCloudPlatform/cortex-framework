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

"""Abstract base builder hierarchy for Cortex Dataform compilation plugins."""

from __future__ import annotations

import abc
import importlib
import inspect
import logging
import pathlib
from collections.abc import Sequence
from typing import Any, ClassVar

from common.builders.assertion_resolver import (
    BlockingAssertions,
    SeverityPolicy,
    build_assertion_search_dirs,
)
from common.builders.context import (
    AssertionBuildContext,
    BuildContext,
    SecurityBuildContext,
    Source,
)
from common.builders.security_resolver import SecurityResolutionTracker
from common.schemas import (
    annotation_schema,
    config_schema,
)
from common.schemas.protocols import (
    BuildNodeProtocol,
    ModuleVariant,
)
from common.schemas.workspace_schema import (
    ResolvedCatalog,
    ResolvedFoundationModule,
    ResolvedModule,
    ResolvedProductModule,
    ResolvedWorkspace,
)

logger = logging.getLogger(__name__)


class BaseBuilder[TNode: BuildNodeProtocol](abc.ABC):
    """Abstract root base class for all Dataform builder plugins."""

    plugin_id: ClassVar[str | None] = None
    plugin_aliases: ClassVar[tuple[str, ...]] = ()
    legacy_aliases: ClassVar[tuple[str, ...]] = ()
    legacy_replacement_id: ClassVar[str | None] = None

    @staticmethod
    def _build_security_context(
        *,
        module_id: str,
        module_config: config_schema.BaseModuleConfig,
        global_config: config_schema.GlobalConfig,
        workspace: ResolvedWorkspace | None = None,
        sources_registry: set[Source] | None = None,
        security_tracker: SecurityResolutionTracker | None = None,
        catalog_service: Any = None,
    ) -> SecurityBuildContext:
        """Constructs the module-level ``SecurityBuildContext`` shared across builders."""
        return SecurityBuildContext(
            module_id=module_id,
            module_config=module_config,
            global_config=global_config,
            workspace=workspace,
            sources_registry=sources_registry,
            tracker=security_tracker,
            catalog_service=catalog_service,
        )

    @staticmethod
    def _build_assertion_context(
        *,
        module_id: str,
        global_config: config_schema.GlobalConfig,
        annotations_dir: pathlib.Path,
        base_dir: pathlib.Path,
        config_dir: pathlib.Path | None = None,
        table_settings_file: pathlib.Path | None = None,
        blocking_assertions: list[BlockingAssertions] | None = None,
        shared_assertion_dirs: Sequence[pathlib.Path] = (),
        namespace_root: pathlib.Path | None = None,
        namespace_roots: Sequence[pathlib.Path] = (),
        warned_legacy_dirs: set[pathlib.Path] | None = None,
    ) -> AssertionBuildContext:
        """Constructs the module-level ``AssertionBuildContext`` shared across builders."""
        search_dirs = build_assertion_search_dirs(
            annotations_dir=annotations_dir,
            table_settings_file=table_settings_file,
            base_dir=base_dir,
            config_dir=config_dir,
            shared_assertion_dirs=shared_assertion_dirs,
            namespace_root=namespace_root,
            namespace_roots=namespace_roots,
            warned_legacy_dirs=warned_legacy_dirs,
        )
        return AssertionBuildContext(
            module_id=module_id,
            search_dirs=tuple(search_dirs),
            severity_policy=SeverityPolicy.from_data_config(global_config.data),
            blocking_assertions=blocking_assertions,
            assertions_enabled=bool(global_config.data.assertions_enabled),
        )

    @staticmethod
    def load_annotation_file(
        yaml_path: pathlib.Path,
    ) -> annotation_schema.TableAnnotation | None:
        """Safely loads and validates a YAML table annotation file."""
        return annotation_schema.load_table_annotation_file(yaml_path)

    @abc.abstractmethod
    def build(self, node: TNode, ctx: BuildContext) -> None:
        """Compiles ``node`` into Dataform artifacts using ``ctx``."""


class CatalogBuilder(BaseBuilder[ResolvedCatalog]):
    """Sub-interface for external catalog builder plugins."""

    def format_source_schema(self, record: Any) -> str:
        """Formats the Dataform source schema identifier for a catalog table record."""
        return str(record.schema_name)

    def build(self, node: ResolvedCatalog, ctx: BuildContext) -> None:
        """Discovers catalog tables and registers Dataform sources in ``ctx``."""
        logger.info("Building catalog sources for module '%s'", node.id)
        service = ctx.catalog_service
        if service is None:
            from common.services.catalog_service import CatalogService

            service = CatalogService([node], bq_client=ctx.bq_client)
        metadata_records = service.get_records_for_catalog(node.id)
        if not metadata_records:
            logger.warning("No external table metadata found for catalog '%s'", node.id)
            return
        for record in metadata_records:
            ctx.add_source(
                record.catalog_project,
                self.format_source_schema(record),
                record.table_name,
            )


class ModuleBuilder[TNode: ResolvedModule](BaseBuilder[TNode]):
    """Intermediate base class for manifest-backed module builder plugins."""

    module_settings_schema_cls: ClassVar[type[Any] | None] = None
    table_settings_schema: ClassVar[type[Any] | None] = None
    variant_domain: ClassVar[str | None] = None
    requires_variant: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        _validate_module_variant_domain(cls)

    @staticmethod
    def resolve_package_subdirs(
        package_name: str,
        subdir: str,
        *,
        reverse: bool = False,
    ) -> tuple[pathlib.Path, ...]:
        """Resolves existing ``subdir`` paths across a Python (namespace) package's ``__path__``."""
        if not package_name:
            return ()
        try:
            pkg = importlib.import_module(package_name)
        except ModuleNotFoundError as exc:
            if (
                exc.name is None
                or package_name == exc.name
                or package_name.startswith(f"{exc.name}.")
            ):
                return ()
            raise
        pkg_paths = list(getattr(pkg, "__path__", ()))
        if reverse:
            pkg_paths.reverse()
        resolved: list[pathlib.Path] = []
        for p in pkg_paths:
            candidate = pathlib.Path(p) / subdir
            if candidate.is_dir():
                resolved.append(candidate.resolve())
        if reverse:
            return tuple(reversed(list(dict.fromkeys(reversed(resolved)))))
        return tuple(dict.fromkeys(resolved))

    @classmethod
    def mro_namespaces(cls) -> tuple[str, ...]:
        """Returns the owning and inherited data namespaces of ``cls`` in MRO order."""
        excluded_roots = {"", "common", "builtins", "__main__"}
        ordered_namespaces: list[str] = []
        for base in cls.__mro__:
            if not (
                isinstance(base, type)
                and issubclass(base, ModuleBuilder)
                and base is not ModuleBuilder
            ):
                continue
            ns_name = (getattr(base, "__module__", "") or "").split(".", 1)[0]
            if ns_name in excluded_roots or ns_name in ordered_namespaces:
                continue
            ordered_namespaces.append(ns_name)
        return tuple(ordered_namespaces)

    @classmethod
    def resolve_namespace_subdirs(
        cls,
        subdir: str,
        *,
        reverse: bool = False,
    ) -> tuple[pathlib.Path, ...]:
        """Resolves existing ``subdir`` paths across owning and inherited PEP-420 namespaces."""
        ordered_namespaces = list(cls.mro_namespaces())
        if reverse:
            ordered_namespaces.reverse()

        resolved_dirs: list[pathlib.Path] = []
        for ns_name in ordered_namespaces:
            resolved_dirs.extend(cls.resolve_package_subdirs(ns_name, subdir, reverse=reverse))

        if reverse:
            return tuple(reversed(list(dict.fromkeys(reversed(resolved_dirs)))))
        return tuple(dict.fromkeys(resolved_dirs))

    @classmethod
    def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
        """Extracts a domain-scoped ``ModuleVariant`` from validated ``module_settings``."""
        del module_settings
        return None

    @classmethod
    def overrides_module_variant(cls) -> bool:
        """Returns True when ``cls`` overrides ``ModuleBuilder.get_module_variant``."""
        return inspect.getattr_static(
            cls, "get_module_variant", None
        ) is not inspect.getattr_static(ModuleBuilder, "get_module_variant")

    @classmethod
    def is_variant_producer(cls) -> bool:
        """Returns True when ``cls`` declares ``variant_domain`` and overrides variant lookup."""
        return (
            isinstance(cls.variant_domain, str)
            and bool(cls.variant_domain)
            and cls.variant_domain == cls.variant_domain.strip()
            and cls.overrides_module_variant()
        )

    @classmethod
    def get_includes_dirs(cls) -> Sequence[pathlib.Path]:
        """Returns shared Dataform JS ``includes/`` directories shipped by this plugin."""
        return cls.resolve_namespace_subdirs("includes", reverse=True)

    @classmethod
    def get_shared_assertion_dirs(cls) -> Sequence[pathlib.Path]:
        """Returns shared SQL assertion template directories shipped by this plugin."""
        return cls.resolve_namespace_subdirs("assertions", reverse=False)

    def build_assertion_context(
        self,
        resolved_module: ResolvedModule,
        ctx: BuildContext,
    ) -> AssertionBuildContext:
        """Builds an ``AssertionBuildContext`` from a ``ResolvedModule`` and ``BuildContext``."""
        ns_roots = ctx.workspace.namespace_root_tiers.get(resolved_module.namespace) or (
            resolved_module.namespace_root,
        )
        return self._build_assertion_context(
            module_id=resolved_module.module_id,
            global_config=ctx.workspace.global_config,
            annotations_dir=resolved_module.annotations_dir,
            base_dir=ctx.workspace.workspace_root,
            config_dir=ctx.workspace.config_dir,
            table_settings_file=resolved_module.table_settings_file,
            blocking_assertions=ctx.blocking_assertions,
            shared_assertion_dirs=self.get_shared_assertion_dirs(),
            namespace_root=resolved_module.namespace_root,
            namespace_roots=ns_roots,
            warned_legacy_dirs=ctx.warned_legacy_assertion_dirs,
        )

    def build_security_context(
        self,
        resolved_module: ResolvedFoundationModule | ResolvedProductModule,
        ctx: BuildContext,
    ) -> SecurityBuildContext:
        """Builds a ``SecurityBuildContext`` from a resolved module and ``BuildContext``."""
        return self._build_security_context(
            module_id=resolved_module.module_id,
            module_config=resolved_module.config,
            global_config=ctx.workspace.global_config,
            workspace=ctx.workspace,
            sources_registry=ctx.sources,
            security_tracker=ctx.security_tracker,
            catalog_service=ctx.catalog_service,
        )


def _validate_module_variant_domain(cls: type[Any]) -> None:
    """Validates that ``cls.variant_domain`` is ``None`` or a non-empty, unpadded ``str``."""
    v_dom = getattr(cls, "variant_domain", None)
    if v_dom is not None and not (
        isinstance(v_dom, str) and bool(v_dom) and v_dom == v_dom.strip()
    ):
        raise TypeError(
            f"{cls.__name__}.variant_domain must be None or a non-empty, unpadded string, "
            f"got {v_dom!r}."
        )


__all__ = (
    "AssertionBuildContext",
    "BaseBuilder",
    "BuildContext",
    "CatalogBuilder",
    "ModuleBuilder",
    "SecurityBuildContext",
    "Source",
)
