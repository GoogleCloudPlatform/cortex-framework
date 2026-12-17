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

"""Configuration schema models for module manifests."""

import logging
import re
from collections.abc import Mapping
from typing import Annotated, Any

import pydantic
from pydantic import Discriminator, StringConstraints, Tag, alias_generators

from common.utils.deprecation import warn_deprecated

from .enums import ModuleCategory

logger = logging.getLogger(__name__)

_LABEL_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_LABEL_VALUE_PATTERN = re.compile(r"^[a-z0-9_-]{1,63}$")

NonEmptyString = Annotated[str, StringConstraints(min_length=1)]


class BaseDependencyInfo(pydantic.BaseModel):
    """Base schema for module dependency descriptors."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=False,
    )
    module_path: str
    supported_versions: list[NonEmptyString] | None = None

    @pydantic.field_validator("supported_versions")
    @classmethod
    def validate_supported_versions(
        cls, v: list[NonEmptyString] | None
    ) -> list[NonEmptyString] | None:
        """Validates that supported_versions, when provided, is non-empty and excludes 'common'."""
        if v is not None:
            if not v:
                raise ValueError("supported_versions cannot be empty")
            if any(item.lower() == "common" for item in v):
                raise ValueError("'common' is not a valid version in supportedVersions")
        return v

    def is_active_for_version(self, version: str | None) -> bool:
        """Returns whether this dependency is active for the resolved variant version."""
        if self.supported_versions is None or version is None:
            return True
        version_lower = str(version).lower()
        return any(sv.lower() == version_lower for sv in self.supported_versions)

    def get_required_tables(self, version: str | None = None) -> list[str]:
        """Returns the list of required tables for this dependency."""
        del version
        return []


class VersionedDependencyInfo(BaseDependencyInfo):
    """Dependency descriptor for modules declaring version-sectioned table lists."""

    tables: dict[NonEmptyString, list[NonEmptyString]]
    supported_versions: list[NonEmptyString]

    @pydantic.model_validator(mode="before")
    @classmethod
    def validate_raw_section_lists(cls, data: Any) -> Any:
        """Validates raw section values before Pydantic coerces item lists."""
        if isinstance(data, dict):
            raw_tables = data.get("tables")
            if isinstance(raw_tables, dict):
                if not raw_tables:
                    raise ValueError(
                        "Versioned dependencies require 'common' or at least one supported "
                        "version section to be specified"
                    )
                for sec_key, sec_val in raw_tables.items():
                    if sec_val is None or (isinstance(sec_val, list) and not sec_val):
                        raise ValueError(f"'{sec_key}' list cannot be empty if specified")
        return data

    @pydantic.model_validator(mode="after")
    def validate_tables_match_versions(self) -> "VersionedDependencyInfo":
        """Ensures non-'common' table sections correspond to declared supported_versions."""
        if not self.tables:
            raise ValueError(
                "Versioned dependencies require 'common' or at least one supported "
                "version section to be specified"
            )
        allowed_lower = {v.lower() for v in self.supported_versions}
        for section_key, table_list in self.tables.items():
            if not table_list:
                raise ValueError(f"'{section_key}' list cannot be empty if specified")
            if section_key.lower() != "common" and section_key.lower() not in allowed_lower:
                raise ValueError(
                    f"Dependency provides {section_key.upper()} tables, but "
                    f"{section_key.upper()} is not in supported_versions."
                )
        return self

    def is_active_for_version(self, version: str | None) -> bool:
        """Returns True as sectioned dependencies are required bindings validated by version."""
        del version
        return True

    def get_required_tables(self, version: str | None = None) -> list[str]:
        """Returns consolidated required table names filtered by ``version`` when provided."""
        required_tables: list[str] = []
        for section_key, section_tables in self.tables.items():
            if section_key.lower() == "common":
                required_tables.extend(section_tables)
        if version is not None:
            version_lower = str(version).lower()
            for section_key, section_tables in self.tables.items():
                if section_key.lower() != "common" and section_key.lower() == version_lower:
                    required_tables.extend(section_tables)
        else:
            for section_key, section_tables in self.tables.items():
                if section_key.lower() != "common":
                    required_tables.extend(section_tables)
        return required_tables


class ModuleDependencyInfo(BaseDependencyInfo):
    """Dependency descriptor for flat table lists or wildcard module/catalog bindings."""

    tables: list[str] | None = None

    @pydantic.field_validator("tables")
    @classmethod
    def validate_tables(cls, v: list[str] | None) -> list[str] | None:
        """Validates that the tables list, when provided, contains at least one item."""
        if v is not None and not v:
            raise ValueError("tables list cannot be empty")
        return v

    def get_required_tables(self, version: str | None = None) -> list[str]:
        """Returns the list of required tables, or an empty list if wildcard omitted."""
        del version
        return list(self.tables) if self.tables else []


def get_dependency_type_tag(v: Any) -> str:
    """Discriminator helper routing dependency descriptors to versioned or module models."""
    if isinstance(v, VersionedDependencyInfo):
        return "versioned"
    if isinstance(v, ModuleDependencyInfo):
        return "module"
    if isinstance(v, dict) and isinstance(v.get("tables"), dict):
        return "versioned"
    return "module"


DependencyType = Annotated[
    Annotated[VersionedDependencyInfo, Tag("versioned")]
    | Annotated[ModuleDependencyInfo, Tag("module")],
    Discriminator(get_dependency_type_tag),
]


class ManifestConfig(pydantic.BaseModel):
    """Root configuration model for a module's manifest.yaml."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=False,
    )
    category: ModuleCategory
    dependencies: dict[str, DependencyType] = pydantic.Field(default_factory=dict)
    builder: str | None = None
    display_name: str | None = None
    description: str | None = None
    documentation: str | None = pydantic.Field(
        default=None,
        description=(
            "Optional documentation metadata for the module. Currently not persisted "
            "on Dataplex DataProduct resources and ignored during Knowledge Catalog "
            "sync diffing."
        ),
    )
    labels: dict[str, str | list[str]] | None = None

    @pydantic.model_validator(mode="before")
    @classmethod
    def warn_and_strip_deprecated_type(cls, data: Any) -> Any:
        """Emits a visible deprecation notice and strips legacy 'type' from 7.0 manifests."""
        if isinstance(data, Mapping) and "type" in data:
            deprecated_val = data.get("type")
            msg = (
                f"'type' ({deprecated_val!r}) in manifest.yaml is deprecated in Cortex 7.1 "
                "and ignored (derived from directory leaf)."
            )
            logger.warning(msg)
            warn_deprecated(msg)
            cleaned = dict(data)
            cleaned.pop("type", None)
            return cleaned
        return data

    @pydantic.model_validator(mode="after")
    def validate_foundation_dependencies(self) -> "ManifestConfig":
        """Rejects version-scoped ModuleDependencyInfo on foundation or source-aligned manifests."""
        if self.category in (
            ModuleCategory.FOUNDATION,
            ModuleCategory.FOUNDATIONAL_PRODUCT,
        ):
            for dep_key, dep_info in self.dependencies.items():
                if (
                    isinstance(dep_info, ModuleDependencyInfo)
                    and dep_info.supported_versions is not None
                ):
                    raise ValueError(
                        f"Dependency '{dep_key}' with supportedVersions on a "
                        f"'{self.category.value}' manifest must use sectioned tables."
                    )
        return self

    @pydantic.field_validator("labels")
    @classmethod
    def validate_labels(
        cls, v: dict[str, str | list[str]] | None
    ) -> dict[str, str | list[str]] | None:
        """Validates that label keys and values conform to GCP label constraints.

        - Keys must match ^[a-z][a-z0-9_-]{0,62}$
        - Values (or list tokens) must match ^[a-z0-9_-]{1,63}$
        """
        if v is None:
            return v
        for key, val in v.items():
            if not _LABEL_KEY_PATTERN.match(key):
                raise ValueError(
                    f"Invalid label key '{key}': must start with a lowercase letter "
                    "and contain only lowercase letters, digits, underscores, or hyphens."
                )
            items = [val] if isinstance(val, str) else list(val or [])
            if not items:
                raise ValueError(f"Label '{key}' must have a non-empty string or list value.")
            for item in items:
                if not isinstance(item, str) or not _LABEL_VALUE_PATTERN.match(item):
                    raise ValueError(
                        f"Invalid label value '{item}' for key '{key}': must contain only "
                        "lowercase letters, digits, underscores, or hyphens (1-63 chars)."
                    )
        return v
