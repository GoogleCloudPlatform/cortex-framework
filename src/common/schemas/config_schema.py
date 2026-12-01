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

"""Pure syntactic configuration schema AST models for workspace config.yaml."""

import keyword
import pathlib
import re
from typing import Annotated, Any, Final, Literal

import pydantic

from common.errors import CortexConfigError
from common.utils.deprecation import warn_deprecated
from common.utils.id_utils import (
    RESERVED_NAMESPACE_NAMES,
    is_valid_namespace_name,
    sanitize_bq_identifier,
)

from .agent_settings_schema import (
    AgentSettingsModel,
    OptionalDisplayName,
    validate_gcp_agent_id,
    validate_gcp_location,
)
from .base import (
    NonEmptyString,
    OptionalNonEmptyString,
    OptionalStrippedString,
)
from .enums import AgentContextVersion, DeploymentTargetType
from .gemini_schema import GlobalGeminiConfig
from .security_schema import GlobalSecurityConfig, normalize_service_account_email
from .table_settings_schema import CatalogTableSettings, CortexBaseModel

# Assertion severities are interpolated into Dataform tags as 'severity_<value>'.
# Commas and whitespace would break '--tags a,b' selectors, so they are rejected here.
_SEVERITY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-zA-Z0-9_-]+$")

# Permissive Git commit email pattern: requires '<local>@<domain>' without whitespace,
# angle brackets, control characters, or a leading '-' (prevents CLI flag ambiguity).
_GIT_AUTHOR_EMAIL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?!-)[^@\s<>\x00-\x1f\x7f]+@[^@\s<>\x00-\x1f\x7f]+$"
)


def _check_table_settings_exclusivity(table_settings: Any, inline_table_settings: Any) -> None:
    """Raises ValueError if both external and inline table settings are provided."""
    if table_settings is not None and inline_table_settings is not None:
        raise ValueError("Cannot specify both 'tableSettings' and 'inlineTableSettings'")


class DatasetConfig(CortexBaseModel):
    id: NonEmptyString
    project_id: NonEmptyString
    dataset_id: NonEmptyString


class BaseModuleConfig(CortexBaseModel):
    """Base syntactic configuration model for foundation and product module entries."""

    module_id: NonEmptyString
    enabled: bool = True
    dependency_bindings: dict[str, str] = pydantic.Field(default_factory=dict)
    table_settings: OptionalNonEmptyString = None
    inline_table_settings: dict[str, Any] | list[Any] | None = None
    namespace: str | None = None
    module_path: str

    @property
    def module_name(self) -> str:
        """Returns the leaf module name (the last dot-separated segment of ``module_path``)."""
        return self.module_path.split(".")[-1]

    @pydantic.model_validator(mode="before")
    @classmethod
    def handle_namespaced_type(cls, data: Any) -> Any:
        """Strips deprecated ``moduleType`` and derives ``namespace`` from ``modulePath``."""
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        if "moduleType" in copied or "module_type" in copied:
            copied.pop("moduleType", None)
            copied.pop("module_type", None)
            warn_deprecated(
                "Field 'moduleType' on module configuration is deprecated and ignored; "
                "builder resolution uses manifest.yaml."
            )
        if "modulePath" in copied:
            full_type = copied["modulePath"]
            if "namespace" not in copied and isinstance(full_type, str):
                if "." in full_type:
                    copied["namespace"] = full_type.split(".", 1)[0]
                else:
                    raise ValueError(
                        f"Module path '{full_type}' must be namespaced (e.g. 'cortex.{full_type}')"
                    )
        return copied

    @property
    def namespaced_type(self) -> str:
        """Returns the fully qualified namespaced module path."""
        if self.namespace and "." not in self.module_path:
            return f"{self.namespace}.{self.module_path}"
        return str(self.module_path)

    @pydantic.model_validator(mode="after")
    def validate_table_settings_exclusivity(self) -> "BaseModuleConfig":
        """Ensures tableSettings and inlineTableSettings are mutually exclusive."""
        _check_table_settings_exclusivity(self.table_settings, self.inline_table_settings)
        return self


class DataFoundationModuleConfig(BaseModuleConfig):
    """Syntactic configuration model for data foundation module entries."""

    data_source_id: NonEmptyString
    data_target_id: str | None = None
    external: bool = False
    module_settings: dict[str, Any] | None = None


class DataProductModuleConfig(BaseModuleConfig):
    """Syntactic configuration model for data product module entries."""

    sync_to_kc: bool = True
    data_source_id: OptionalNonEmptyString = None
    data_target_id: NonEmptyString
    module_settings: dict[str, Any] | None = None


class ShareConfig(CortexBaseModel):
    share_id: NonEmptyString

    @property
    def sanitized_share_id(self) -> str:
        """Returns share_id sanitized for BigQuery/Dataform dataset compatibility."""
        return sanitize_bq_identifier(self.share_id)


class LakehouseCatalogConnectionSettings(CortexBaseModel):
    """Connection settings for external lakehouse delta sharing catalogs."""

    catalog_id: NonEmptyString = pydantic.Field(
        validation_alias=pydantic.AliasChoices("catalogId", "catalog_id")
    )
    project_id: NonEmptyString = pydantic.Field(
        validation_alias=pydantic.AliasChoices("projectId", "project_id", "project")
    )
    location: NonEmptyString
    shares: list[ShareConfig] = pydantic.Field(default_factory=list)


class AnalyticsHubConnectionSettings(CortexBaseModel):
    """Connection settings for Google Cloud Analytics Hub linked datasets."""

    project_id: NonEmptyString = pydantic.Field(
        validation_alias=pydantic.AliasChoices("projectId", "project_id", "project")
    )
    dataset_id: NonEmptyString = pydantic.Field(
        validation_alias=pydantic.AliasChoices("datasetId", "dataset_id")
    )
    location: OptionalNonEmptyString = None
    listing_id: OptionalNonEmptyString = pydantic.Field(
        default=None,
        validation_alias=pydantic.AliasChoices("listingId", "listing_id"),
    )


class BaseCatalogConfig(CortexBaseModel):
    """Base syntactic configuration model for external catalog entries."""

    id: NonEmptyString
    type: Any = "lakehouse_delta_share"
    enabled: bool = True
    binds_namespaces: list[str] = pydantic.Field(
        default_factory=list,
        validation_alias=pydantic.AliasChoices("bindsNamespaces", "binds_namespaces"),
    )
    variants: dict[NonEmptyString, NonEmptyString] | None = None
    connection_settings: Any = pydantic.Field(
        validation_alias=pydantic.AliasChoices("connectionSettings", "connection_settings")
    )


class LakehouseCatalogConfig(BaseCatalogConfig):
    """Configuration model for BigLake Delta Sharing catalogs."""

    type: Literal["lakehouse_delta_share"] = "lakehouse_delta_share"
    connection_settings: LakehouseCatalogConnectionSettings = pydantic.Field(
        validation_alias=pydantic.AliasChoices("connectionSettings", "connection_settings")
    )
    table_settings: OptionalNonEmptyString = None
    inline_table_settings: CatalogTableSettings | None = pydantic.Field(
        default=None,
        validation_alias=pydantic.AliasChoices("inlineTableSettings", "inline_table_settings"),
    )

    @pydantic.model_validator(mode="after")
    def validate_table_settings_exclusivity(self) -> "LakehouseCatalogConfig":
        """Ensures tableSettings and inlineTableSettings are mutually exclusive."""
        _check_table_settings_exclusivity(self.table_settings, self.inline_table_settings)
        return self


class AnalyticsHubCatalogConfig(BaseCatalogConfig):
    """Configuration model for Analytics Hub linked dataset catalogs."""

    type: Literal["analytics_hub"] = "analytics_hub"
    connection_settings: AnalyticsHubConnectionSettings = pydantic.Field(
        validation_alias=pydantic.AliasChoices("connectionSettings", "connection_settings")
    )
    inline_table_settings: CatalogTableSettings = pydantic.Field(
        validation_alias=pydantic.AliasChoices("inlineTableSettings", "inline_table_settings")
    )

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns enabled tables declared in ``inlineTableSettings``."""
        del include_source_aliases
        return self.inline_table_settings.get_enabled_tables(
            version=version,
            lowercase=lowercase,
        )


def _catalog_discriminator(v: Any) -> str:
    if isinstance(v, dict):
        return v.get("type", "lakehouse_delta_share")
    return getattr(v, "type", "lakehouse_delta_share")


CatalogConfigUnion = Annotated[
    Annotated[LakehouseCatalogConfig, pydantic.Tag("lakehouse_delta_share")]
    | Annotated[AnalyticsHubCatalogConfig, pydantic.Tag("analytics_hub")],
    pydantic.Discriminator(_catalog_discriminator),
]

CatalogConfigAdapter: pydantic.TypeAdapter[CatalogConfigUnion] = pydantic.TypeAdapter(
    CatalogConfigUnion
)


class CatalogConfig(BaseCatalogConfig):
    """Polymorphic catalog configuration proxy and model validator."""

    @classmethod
    def model_validate(cls, obj: Any, *args: Any, **kwargs: Any) -> Any:
        return CatalogConfigAdapter.validate_python(obj, *args, **kwargs)

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
        return CatalogConfigAdapter.core_schema


class ModulesConfig(CortexBaseModel):
    foundation: list[DataFoundationModuleConfig] = pydantic.Field(
        default_factory=list,
        validation_alias=pydantic.AliasChoices("foundations", "foundation"),
        serialization_alias="foundations",
    )
    product: list[DataProductModuleConfig] = pydantic.Field(
        default_factory=list,
        validation_alias=pydantic.AliasChoices("products", "product"),
        serialization_alias="products",
    )
    catalogs: list[CatalogConfig] = pydantic.Field(default_factory=list)

    @property
    def foundations(self) -> list[DataFoundationModuleConfig]:
        return self.foundation

    @property
    def products(self) -> list[DataProductModuleConfig]:
        return self.product


class NamespaceConfig(CortexBaseModel):
    name: NonEmptyString
    path: NonEmptyString | None = None

    @pydantic.field_validator("name")
    @classmethod
    def validate_namespace_name(cls, value: str) -> str:
        """Rejects invalid identifiers and reserved stdlib/Cortex top-level package names."""
        if not value.isidentifier() or keyword.iskeyword(value):
            raise ValueError(
                f"Invalid namespace name '{value}': must be a valid non-keyword Python identifier."
            )
        if not is_valid_namespace_name(value) or value in RESERVED_NAMESPACE_NAMES:
            raise ValueError(
                f"Namespace name '{value}' is reserved or collides with an installed Python "
                "package and cannot be used as a Cortex namespace."
            )
        return value

    @pydantic.field_validator("path")
    @classmethod
    def validate_namespace_path(cls, value: str | None) -> str | None:
        """Rejects empty or whitespace-only namespace paths while allowing None."""
        if value is not None and not value.strip():
            raise ValueError("Namespace 'path' must not be empty or whitespace-only.")
        return value

    def resolve_path(self, config_dir: pathlib.Path) -> pathlib.Path | None:
        """Resolves the namespace path relative to the config file directory."""
        if self.path is None:
            return None
        p = pathlib.Path(self.path)
        if p.is_absolute():
            return p.resolve()
        return (config_dir / p).resolve()


class DataConfig(CortexBaseModel):
    big_query_location: str
    assertions_enabled: bool = True
    default_assertion_dataset: NonEmptyString = "dataform_assertions"
    assertion_severities: list[NonEmptyString] | None = None
    default_assertion_severity: OptionalNonEmptyString = None
    security: GlobalSecurityConfig | None = None
    # ``None`` (key absent) enables auto-discovery; a list (including ``[]``) is a strict allowlist.
    # An explicit ``null`` is rejected and ``None`` is omitted from dumps.
    namespaces: list[NamespaceConfig] | None = None
    datasets: list[DatasetConfig] = pydantic.Field(default_factory=list)
    modules: ModulesConfig

    @property
    def namespaces_strict(self) -> bool:
        """Returns True when ``namespaces`` is an explicit allowlist (including ``[]``)."""
        return self.namespaces is not None

    @pydantic.field_validator("namespaces", mode="before")
    @classmethod
    def _reject_explicit_null_namespaces(cls, value: Any) -> Any:
        """Rejects ``namespaces: null`` (e.g. a list with every entry commented out)."""
        if value is None:
            raise ValueError(
                "data.namespaces must be a list (use 'namespaces: []' for an empty "
                "allowlist, or omit 'namespaces' for auto-discovery)."
            )
        return value

    @pydantic.model_serializer(mode="wrap")
    def _omit_unset_namespaces(
        self,
        handler: pydantic.SerializerFunctionWrapHandler,
    ) -> dict[str, Any]:
        """Omits ``namespaces`` when unset so dumps round-trip to auto-discovery."""
        data: dict[str, Any] = handler(self)
        if self.namespaces is None:
            data.pop("namespaces", None)
        return data

    @pydantic.model_validator(mode="after")
    def validate_assertion_severities(self) -> "DataConfig":
        """Validates the assertion severity vocabulary and its default."""
        if self.assertion_severities is None and self.default_assertion_severity is None:
            return self

        if not self.assertion_severities:
            raise ValueError(
                "'default_assertion_severity' requires 'assertion_severities' to be set."
            )
        if not self.default_assertion_severity:
            raise ValueError(
                "'assertion_severities' requires 'default_assertion_severity' to be set, "
                "so that rules omitting 'severity' still receive a severity tag."
            )

        invalid = [s for s in self.assertion_severities if not _SEVERITY_PATTERN.match(s)]
        if invalid:
            raise ValueError(
                f"Invalid assertion severity value(s) {sorted(invalid)}. Severities become "
                "Dataform tags as 'severity_<value>' and must contain only letters, digits, "
                "underscores and hyphens."
            )

        if self.default_assertion_severity not in self.assertion_severities:
            raise ValueError(
                f"'default_assertion_severity' ({self.default_assertion_severity!r}) must be "
                f"one of 'assertion_severities' {list(self.assertion_severities)}."
            )
        return self


class BaseDeploymentTargetConfig(CortexBaseModel):
    enabled: bool = True


class DataformTargetSettings(CortexBaseModel):
    """Dataform-specific target settings."""

    repository_project_id: NonEmptyString
    repository_region: NonEmptyString
    repository_name: NonEmptyString
    workspace_name: NonEmptyString
    service_account: OptionalNonEmptyString = None
    ignored_paths: list[NonEmptyString] = pydantic.Field(
        default_factory=lambda: ["definitions/custom"]
    )

    @pydantic.field_validator("service_account")
    @classmethod
    def validate_service_account_email(cls, value: str | None) -> str | None:
        """Validates serviceAccount and strips an optional 'serviceAccount:' prefix."""
        if value is None:
            return None
        return normalize_service_account_email(value, field_name="serviceAccount")


class DataformDeploymentTargetConfig(BaseDeploymentTargetConfig):
    """Configuration for a Dataform deployment target."""

    type: Literal[DeploymentTargetType.DATAFORM]
    target_settings: DataformTargetSettings


class GitAuthConfig(CortexBaseModel):
    """Authentication configuration for Git repositories."""

    credentials_env_var: OptionalNonEmptyString = None
    credentials_path: OptionalNonEmptyString = None
    strict_host_key_checking: bool = True
    allow_system_auth: bool = True
    ssh_known_hosts_path: OptionalNonEmptyString = None

    @pydantic.model_validator(mode="after")
    def validate_credentials_exclusivity(self) -> "GitAuthConfig":
        """Ensures credentials_env_var and credentials_path are mutually exclusive."""
        if self.credentials_env_var and self.credentials_path:
            raise ValueError(
                "Cannot specify both 'credentialsEnvVar' and 'credentialsPath'. "
                "Specify at most one credential source."
            )
        return self


class GitTargetSettings(CortexBaseModel):
    """Target settings for Git-based deployments."""

    repository_url: NonEmptyString
    branch: NonEmptyString = "main"
    target_dir: str = ""
    commit_message: str = "Deploy Cortex Framework artifacts {timestamp}"
    author_name: OptionalStrippedString = None
    author_email: OptionalStrippedString = None
    ignore_patterns: list[str] = pydantic.Field(default_factory=list)
    push: bool = True
    skip_preflight_checks: bool = False
    auth: GitAuthConfig = pydantic.Field(default_factory=GitAuthConfig)

    @pydantic.field_validator("author_name")
    @classmethod
    def validate_author_name(cls, value: str | None) -> str | None:
        """Rejects characters that corrupt Git commit ident headers."""
        if value is None:
            return None
        if any(ch in ("<", ">") or ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError(
                "authorName must not contain angle brackets ('<', '>') or control characters."
            )
        return value

    @pydantic.field_validator("author_email")
    @classmethod
    def validate_author_email(cls, value: str | None) -> str | None:
        """Validates Git commit email syntax when explicitly configured."""
        if value is None:
            return None
        if not _GIT_AUTHOR_EMAIL_PATTERN.match(value):
            raise ValueError(
                f"Invalid authorEmail {value!r}. Expected a valid email address "
                "(e.g., 'deployer@company.com')."
            )
        return value


class GitDeploymentTargetConfig(BaseDeploymentTargetConfig):
    """Configuration for a Git deployment target."""

    type: Literal[DeploymentTargetType.GIT]
    target_settings: GitTargetSettings


DeploymentTargetConfig = Annotated[
    DataformDeploymentTargetConfig | GitDeploymentTargetConfig,
    pydantic.Field(discriminator="type"),
]


class DeploymentConfig(CortexBaseModel):
    targets: list[DeploymentTargetConfig] = pydantic.Field(default_factory=list)


class BuildEnvironmentConfig(CortexBaseModel):
    build_project_id: OptionalStrippedString = None
    timeout: int | None = None


class AgentConfig(CortexBaseModel):
    """Syntactic configuration for a BigQuery Conversational Analytics Data Agent."""

    agent_id: NonEmptyString
    display_name: OptionalDisplayName = None
    enabled: bool = True
    context_version: AgentContextVersion = AgentContextVersion.PUBLISHED
    agent_settings: OptionalNonEmptyString = None
    inline_agent_settings: AgentSettingsModel | None = None

    @property
    def effective_display_name(self) -> str:
        """Returns the effective display name (agent override or inline settings default)."""
        if self.display_name:
            return self.display_name
        if self.inline_agent_settings and self.inline_agent_settings.display_name:
            return self.inline_agent_settings.display_name
        return ""

    @pydantic.field_validator("agent_id")
    @classmethod
    def validate_agent_id_format(cls, value: str) -> str:
        """Validates agentId against GCP DataAgent resource ID constraints."""
        return validate_gcp_agent_id(value)

    @pydantic.model_validator(mode="after")
    def validate_agent_settings_exclusivity(self) -> "AgentConfig":
        """Ensures exactly one of agentSettings or inlineAgentSettings is provided."""
        if self.agent_settings is not None and self.inline_agent_settings is not None:
            raise ValueError("Cannot specify both 'agentSettings' and 'inlineAgentSettings'")
        if self.agent_settings is None and self.inline_agent_settings is None:
            raise ValueError("Must specify either 'agentSettings' or 'inlineAgentSettings'")
        if (
            self.inline_agent_settings is not None
            and not self.display_name
            and not self.inline_agent_settings.display_name
        ):
            raise ValueError(
                f"Agent '{self.agent_id}' must specify 'displayName' either on the agent "
                "entry or inside 'inlineAgentSettings'."
            )
        return self


class GlobalConversationalAnalyticsConfig(CortexBaseModel):
    """Top-level configuration for BigQuery Conversational Analytics Data Agents."""

    enabled: bool = True
    location: OptionalNonEmptyString = None
    agents: list[AgentConfig] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("location")
    @classmethod
    def validate_location_format(cls, value: str | None) -> str | None:
        """Validates and normalizes the optional Conversational Analytics location."""
        return validate_gcp_location(value, field_desc="conversationalAnalytics location")


class GlobalConfig(CortexBaseModel):
    """Pure, immutable syntactic AST representing a parsed workspace config.yaml."""

    build_environment: BuildEnvironmentConfig = pydantic.Field(
        default_factory=BuildEnvironmentConfig
    )
    deployment: DeploymentConfig | None = None
    data: DataConfig
    conversational_analytics: GlobalConversationalAnalyticsConfig | None = None
    gemini: GlobalGeminiConfig | None = None

    def get_dataset(self, dataset_id: str) -> DatasetConfig:
        """Resolves a dataset configuration by its identifier."""
        for d in self.data.datasets:
            if d.id == dataset_id:
                return d
        raise CortexConfigError(
            f"Dataset '{dataset_id}' not found in configuration",
            hint="Define this dataset in 'data -> datasets' in config.yaml.",
        )
