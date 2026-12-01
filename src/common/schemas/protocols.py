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

"""Source-agnostic leaf structural protocols for workspace resolution and builders."""

from __future__ import annotations

import dataclasses
import pathlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, runtime_checkable

if TYPE_CHECKING:
    from .manifest_schema import DependencyType
    from .table_settings_schema import (
        BigQueryLabel,
        ClusterDetails,
        PartitionDetails,
        ProductTableItem,
        TableAssertionsConfig,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class ModuleVariant:
    """Domain-scoped variant emitted by an upstream module (for example ``('sap', 's4')``)."""

    domain: str
    value: str

    def __post_init__(self) -> None:
        for field_name, raw_val in (("domain", self.domain), ("value", self.value)):
            if not (isinstance(raw_val, str) and bool(raw_val) and raw_val == raw_val.strip()):
                raise ValueError(
                    f"ModuleVariant.{field_name} must be a non-empty, unpadded string; "
                    f"got {raw_val!r}."
                )


@runtime_checkable
class BuildNodeProtocol(Protocol):
    """Protocol for resolved workspace nodes executing Dataform generation via double-dispatch."""

    @property
    def module_id(self) -> str:
        """Returns the unique identifier of this build node."""
        ...

    def execute_build(self, ctx: Any) -> None:
        """Executes the build action for this node against ``ctx``."""
        ...


@runtime_checkable
class UpstreamSourceBindingProtocol(Protocol):
    """Polymorphic contract for resolved upstream dependencies bound to a product module."""

    def build_source_config(
        self,
        *,
        dep_key: str,
        dep_info: DependencyType,
        consumer_variant: Callable[[str | None], str | None],
        dependency_domain: str | None = None,
        assertion_upstream_tables: Sequence[str] = (),
        catalog_service: Any = None,
    ) -> dict[str, Any]:
        """Builds the ``config.product[id].sources[dep_key]`` dictionary for Dataform."""
        ...


@runtime_checkable
class TableSettingsProtocol(Protocol):
    """Source-agnostic protocol implemented by all module and catalog table settings models."""

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns enabled table names, optionally filtered by active variant."""
        ...


@runtime_checkable
class ProductTableSettingsProtocol(TableSettingsProtocol, Protocol):
    """Source-agnostic protocol implemented by flat and versioned product table settings models."""

    def get_table_map(
        self,
        version: str | None = None,
    ) -> Mapping[str, ProductTableItem]:
        """Returns the ``{table_key: ProductTableItem}`` mapping for ``version``."""
        ...

    def iter_enabled_table_items(
        self,
        version: str | None = None,
    ) -> Iterator[tuple[str, ProductTableItem]]:
        """Yields ``(published_table_name, ProductTableItem)`` pairs for enabled tables."""
        ...


@runtime_checkable
class FoundationTableItemProtocol(Protocol):
    """Source-agnostic protocol for a single foundation table mapping item."""

    @property
    def source(self) -> Any: ...

    @property
    def target(self) -> Any: ...

    @property
    def assertions(self) -> TableAssertionsConfig | None: ...

    @property
    def deploy_always(self) -> bool: ...

    @property
    def partition_details(self) -> PartitionDetails | None: ...

    @property
    def cluster_details(self) -> ClusterDetails | None: ...

    @property
    def labels(self) -> Sequence[BigQueryLabel]: ...

    @property
    def match_names(self) -> frozenset[str]: ...

    @property
    def resolved_source_table_name(self) -> str: ...

    @property
    def resolved_target_table_name(self) -> str: ...


@runtime_checkable
class FoundationTableSettingsProtocol(TableSettingsProtocol, Protocol):
    """Source-agnostic protocol implemented by foundation table settings models."""

    def get_table_items(
        self,
        version: str | None = None,
    ) -> Sequence[FoundationTableItemProtocol]:
        """Returns foundation table items active for ``version`` (or all sections if ``None``)."""
        ...


@runtime_checkable
class ModuleBuilderProtocol(Protocol):
    """Leaf protocol describing declarative builder attributes and build entry point."""

    plugin_id: ClassVar[str | None]
    plugin_aliases: ClassVar[tuple[str, ...]]
    legacy_aliases: ClassVar[tuple[str, ...]]
    module_settings_schema_cls: ClassVar[type[Any] | None]
    table_settings_schema: ClassVar[type[Any] | None]
    variant_domain: ClassVar[str | None]
    requires_variant: ClassVar[bool]

    @classmethod
    def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None: ...

    @classmethod
    def overrides_module_variant(cls) -> bool: ...

    @classmethod
    def is_variant_producer(cls) -> bool: ...

    @classmethod
    def get_includes_dirs(cls) -> Sequence[pathlib.Path]: ...

    @classmethod
    def get_shared_assertion_dirs(cls) -> Sequence[pathlib.Path]: ...

    def build(self, node: Any, ctx: Any) -> None: ...
