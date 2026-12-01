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

"""Stateless structural builder for version-sectioned Data Product plugins."""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Mapping
from typing import ClassVar

import pydantic

from common.builders.flat_product_builder import FlatProductBuilder
from common.errors import CortexBuildError, CortexConfigError
from common.schemas.table_settings_schema import (
    ProductTableItem,
    VersionedProductTableSettings,
)
from common.schemas.workspace_schema import ResolvedProductModule

logger = logging.getLogger(__name__)


class VersionedProductBuilder(FlatProductBuilder):
    """Builder plugin for data products with variant-sectioned settings and definitions."""

    plugin_id: ClassVar[str | None] = "versioned_product"
    table_settings_schema: ClassVar[type[pydantic.BaseModel] | None] = VersionedProductTableSettings
    requires_variant: ClassVar[bool] = True

    def _require_active_variant(self, resolved_module: ResolvedProductModule) -> str:
        """Resolves the active variant for ``resolved_module`` or raises ``CortexBuildError``."""
        active_variant = resolved_module.active_variant
        if (
            active_variant is None
            and self.variant_domain is None
            and len(resolved_module.domain_variants) == 1
        ):
            only_vals = next(iter(resolved_module.domain_variants.values()))
            if len(only_vals) == 1:
                active_variant = next(iter(only_vals))
        if not active_variant:
            domain_desc = f" for domain '{self.variant_domain}'" if self.variant_domain else ""
            raise CortexBuildError(
                f"Active variant{domain_desc} could not be resolved for module "
                f"'{resolved_module.module_id}'.",
                hint=(
                    "Ensure an enabled upstream dependency or catalog provides an unambiguous "
                    "variant for this versioned product module."
                ),
            )
        known_variants = getattr(resolved_module, "known_variants", ())
        if (
            isinstance(known_variants, (frozenset, set, tuple, list))
            and known_variants
            and active_variant.lower() not in known_variants
        ):
            raise CortexBuildError(
                f"Product module '{resolved_module.module_id}' resolved active variant "
                f"'{active_variant}', which is not supported by blueprint "
                f"'{resolved_module.module_path}' (supported variants: "
                f"[{', '.join(sorted(known_variants))}])."
            )
        return active_variant

    def _resolve_settings_variant(
        self,
        resolved_module: ResolvedProductModule,
    ) -> str:
        """Resolves and validates the required active variant for ``resolved_module``."""
        return self._require_active_variant(resolved_module)

    def load_default_table_settings(
        self,
        resolved_module: ResolvedProductModule,
    ) -> Mapping[str, ProductTableItem]:
        """Loads and merges ``common`` + ``<active_variant>`` defaults from disk."""
        if self.table_settings_schema is None:
            return {}
        default_settings_file = resolved_module.module_dir / "table_settings.default.yaml"
        if not default_settings_file.is_file():
            return {}
        active_variant = self._require_active_variant(resolved_module)
        return self._load_validated_default_table_settings(
            resolved_module,
            version=active_variant,
        )

    @classmethod
    def discover_definition_files(
        cls,
        module_dir: pathlib.Path,
        active_variant: str | None = None,
        *,
        warn_overrides: bool = False,
    ) -> dict[str, pathlib.Path]:
        """Discovers shared/common definitions and overlays ``<active_variant>/`` definitions."""
        if not active_variant:
            return {}
        parent_definitions_dir = module_dir / "definitions"
        files_to_process = super().discover_definition_files(module_dir)

        common_dir = parent_definitions_dir / "common"
        if common_dir.is_dir():
            for ext in ("*.js", "*.sqlx"):
                for source_file in sorted(common_dir.glob(ext)):
                    if source_file.is_file():
                        files_to_process[source_file.name] = source_file

        variant_dir = parent_definitions_dir / active_variant
        if variant_dir.is_dir():
            for ext in ("*.js", "*.sqlx"):
                for source_file in sorted(variant_dir.glob(ext)):
                    if source_file.is_file():
                        if warn_overrides and source_file.name in files_to_process:
                            logger.warning(
                                "Definition '%s' in '%s' overrides shared definition '%s'.",
                                source_file.name,
                                variant_dir,
                                files_to_process[source_file.name],
                            )
                        files_to_process[source_file.name] = source_file

        return files_to_process

    def discover_definitions(
        self,
        resolved_module: ResolvedProductModule,
    ) -> dict[str, pathlib.Path]:
        """Discovers shared/common definitions and overlays ``<active_variant>/`` definitions."""
        active_variant = self._require_active_variant(resolved_module)
        parent_definitions_dir = resolved_module.module_dir / "definitions"
        variant_dir = parent_definitions_dir / active_variant
        files_to_process = self.discover_definition_files(
            resolved_module.module_dir,
            active_variant=active_variant,
            warn_overrides=True,
        )
        if not files_to_process:
            raise CortexConfigError(
                f"No definition files found for variant '{active_variant}' in "
                f"{variant_dir} or {parent_definitions_dir}"
            )
        return files_to_process
