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

"""Build context and source registration models for Dataform workspace compilation."""

from __future__ import annotations

import dataclasses
import pathlib
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from common.builders.assertion_resolver import (
    BlockingAssertions,
    SeverityPolicy,
)
from common.builders.security_resolver import SecurityResolutionTracker
from common.schemas import config_schema
from common.schemas.workspace_schema import (
    ResolvedModule,
    ResolvedWorkspace,
    Source,
)


@dataclasses.dataclass(frozen=True)
class AssertionBuildContext:
    """Module-level inputs for resolving table assertions."""

    module_id: str
    search_dirs: tuple[pathlib.Path, ...]
    severity_policy: SeverityPolicy
    blocking_assertions: list[BlockingAssertions] | None = None
    assertions_enabled: bool = True


@dataclasses.dataclass(frozen=True)
class SecurityBuildContext:
    """Module-level inputs for resolving 3-tier Row- and Column-Level Security."""

    module_id: str
    module_config: config_schema.BaseModuleConfig
    global_config: config_schema.GlobalConfig
    workspace: ResolvedWorkspace | None = None
    sources_registry: set[Source] | None = None
    tracker: SecurityResolutionTracker | None = None
    catalog_service: Any = None


@dataclasses.dataclass
class BuildContext:
    """Mutable accumulator passed across workspace build stages."""

    output_dir: pathlib.Path
    workspace: ResolvedWorkspace
    staged_includes: Mapping[str, tuple[str, str]] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )
    sources: set[Source] = dataclasses.field(default_factory=set)
    config_entries: dict[str, dict[str, Any]] = dataclasses.field(
        default_factory=lambda: {"foundation": {}, "product": {}}
    )
    blocking_assertions: list[BlockingAssertions] = dataclasses.field(default_factory=list)
    warned_legacy_assertion_dirs: set[pathlib.Path] = dataclasses.field(default_factory=set)
    security_tracker: SecurityResolutionTracker = dataclasses.field(
        default_factory=SecurityResolutionTracker
    )
    bq_client: Any = None
    catalog_service: Any = None

    def __post_init__(self) -> None:
        if not isinstance(self.staged_includes, MappingProxyType):
            self.staged_includes = MappingProxyType(dict(self.staged_includes))

    def add_source(self, project: str, dataset: str, table: str) -> None:
        """Registers a centralized Dataform source table declaration."""
        self.sources.add(Source(project=project, dataset=dataset, table=table))

    def add_config_entry(self, category: str, module_id: str, entry: dict[str, Any]) -> None:
        """Registers an ``includes/config.js`` entry under ``foundation`` or ``product``."""
        self.config_entries.setdefault(category, {})[module_id] = entry

    def module_output_dir(self, resolved_module: ResolvedModule) -> pathlib.Path:
        """Returns the target ``definitions/...`` output directory for ``resolved_module``."""
        return self.output_dir / resolved_module.definitions_dir


__all__ = (
    "AssertionBuildContext",
    "BuildContext",
    "SecurityBuildContext",
    "Source",
)
