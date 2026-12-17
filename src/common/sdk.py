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

"""Public Tier 3 Python Plugin SDK facade for Cortex namespace and builder plugins."""

from common.builders.base import (
    BaseBuilder,
    CatalogBuilder,
    ModuleBuilder,
)
from common.builders.context import (
    AssertionBuildContext,
    BuildContext,
    SecurityBuildContext,
    Source,
)
from common.builders.flat_product_builder import FlatProductBuilder, ProductBuilder
from common.builders.foundation_builder import FoundationBuilder
from common.builders.sap_product_builder import SapProductBuilder
from common.builders.versioned_product_builder import VersionedProductBuilder
from common.errors import CortexBuildError, CortexConfigError, CortexError
from common.metadata.base import MetadataProvider
from common.schemas.annotation_schema import (
    FieldAnnotation,
    TableAnnotation,
    flatten_field_annotations,
)
from common.schemas.assertion_schema import (
    AllowedValue,
    BaseSchemaModel,
    CustomRuleConfig,
    NonEmptyString,
    ParityMetricConfig,
    StandardRuleConfig,
    StrictAssertionSchemaModel,
    StrictFiniteFloat,
    TableAssertionsConfig,
    validate_column_path,
    validate_identifier,
    validate_lookback_days,
    validate_qualified_name,
)
from common.schemas.config_schema import (
    CortexBaseModel,
    DataFoundationModuleConfig,
    DataProductModuleConfig,
    DatasetConfig,
    GlobalConfig,
)
from common.schemas.enums import (
    ConfigModuleCategory,
    MaterializationType,
    ModuleCategory,
    ParityConversion,
    PartitionDataType,
    PartitionType,
    StandardRuleType,
)
from common.schemas.manifest_schema import (
    ManifestConfig,
    ModuleDependencyInfo,
    VersionedDependencyInfo,
)
from common.schemas.metadata_schema import (
    ColumnMetadata,
    TableMetadata,
    TableOrigin,
    TableProperties,
)
from common.schemas.protocols import (
    BuildNodeProtocol,
    FoundationTableItemProtocol,
    FoundationTableSettingsProtocol,
    ModuleBuilderProtocol,
    ModuleVariant,
    ProductTableSettingsProtocol,
    TableSettingsProtocol,
    UpstreamSourceBindingProtocol,
)
from common.schemas.sap_schemas import (
    SapProductTableSettings,
    SapVersion,
)
from common.schemas.table_settings_schema import (
    BaseFoundationTableItem,
    BaseFoundationTarget,
    BigQueryLabel,
    CatalogTableSettings,
    ClusterDetails,
    FlatProductTableSettings,
    PartitionDetails,
    PartitionPruning,
    ProductTableItem,
    ProductTableSettingsBase,
    VersionedProductTableSettings,
)
from common.schemas.workspace_schema import (
    BuildStage,
    ResolvedCatalog,
    ResolvedCatalogBinding,
    ResolvedFoundationModule,
    ResolvedModule,
    ResolvedProductModule,
    ResolvedWorkspace,
)
from common.services.builder_resolver import PluginOverrides
from common.utils.dataform_js import DataformVar
from common.utils.id_utils import pascal_to_snake
from common.utils.labels import get_module_labels, sanitize_labels

__all__ = (
    "AllowedValue",
    "AssertionBuildContext",
    "BaseBuilder",
    "BaseFoundationTableItem",
    "BaseFoundationTarget",
    "BaseSchemaModel",
    "BigQueryLabel",
    "BuildContext",
    "BuildNodeProtocol",
    "BuildStage",
    "CatalogBuilder",
    "CatalogTableSettings",
    "ClusterDetails",
    "ColumnMetadata",
    "ConfigModuleCategory",
    "CortexBaseModel",
    "CortexBuildError",
    "CortexConfigError",
    "CortexError",
    "CustomRuleConfig",
    "DataFoundationModuleConfig",
    "DataProductModuleConfig",
    "DataformVar",
    "DatasetConfig",
    "FieldAnnotation",
    "FlatProductBuilder",
    "FlatProductTableSettings",
    "FoundationBuilder",
    "FoundationTableItemProtocol",
    "FoundationTableSettingsProtocol",
    "GlobalConfig",
    "ManifestConfig",
    "MaterializationType",
    "MetadataProvider",
    "ModuleBuilder",
    "ModuleBuilderProtocol",
    "ModuleCategory",
    "ModuleDependencyInfo",
    "ModuleVariant",
    "NonEmptyString",
    "ParityConversion",
    "ParityMetricConfig",
    "PartitionDataType",
    "PartitionDetails",
    "PartitionPruning",
    "PartitionType",
    "PluginOverrides",
    "ProductBuilder",
    "ProductTableItem",
    "ProductTableSettingsBase",
    "ProductTableSettingsProtocol",
    "ResolvedCatalog",
    "ResolvedCatalogBinding",
    "ResolvedFoundationModule",
    "ResolvedModule",
    "ResolvedProductModule",
    "ResolvedWorkspace",
    "SapProductBuilder",
    "SapProductTableSettings",
    "SapVersion",
    "SecurityBuildContext",
    "Source",
    "StandardRuleConfig",
    "StandardRuleType",
    "StrictAssertionSchemaModel",
    "StrictFiniteFloat",
    "TableAnnotation",
    "TableAssertionsConfig",
    "TableMetadata",
    "TableOrigin",
    "TableProperties",
    "TableSettingsProtocol",
    "UpstreamSourceBindingProtocol",
    "VersionedDependencyInfo",
    "VersionedProductBuilder",
    "VersionedProductTableSettings",
    "flatten_field_annotations",
    "get_module_labels",
    "pascal_to_snake",
    "sanitize_labels",
    "validate_column_path",
    "validate_identifier",
    "validate_lookback_days",
    "validate_qualified_name",
)
