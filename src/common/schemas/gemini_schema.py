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

"""Configuration schema models for Gemini integration."""

import re
from typing import Final

import pydantic

from .agent_settings_schema import (
    OptionalDisplayName,
    validate_gcp_agent_id,
    validate_gcp_location,
)
from .base import (
    OptionalStrippedString,
    StrictCamelBaseModel,
    StrippedNonEmptyString,
)

_APP_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]([a-z0-9_-]{0,61}[a-z0-9_])?$")


class GeminiAppConfig(StrictCamelBaseModel):
    """Configuration for a Gemini Application (Discovery Engine `Engine` resource)."""

    app_id: StrippedNonEmptyString
    display_name: OptionalDisplayName = None
    location: OptionalStrippedString = None
    company_name: OptionalStrippedString = None

    @pydantic.field_validator("app_id")
    @classmethod
    def validate_app_id_format(cls, value: str) -> str:
        """Validates appId against Discovery Engine resource ID constraints."""
        if not _APP_ID_RE.match(value):
            raise ValueError(
                f"Invalid appId '{value}'. Must be 1-63 characters of lowercase letters, "
                "digits, '-', and '_', starting with a lowercase letter or digit and not "
                "ending with '-'."
            )
        return value

    @pydantic.field_validator("location")
    @classmethod
    def normalize_location(cls, value: str | None) -> str | None:
        """Validates and normalizes an explicit location override to lowercase."""
        return validate_gcp_location(value, field_desc="gemini.app.location")

    def resolve_location(self, big_query_location: str) -> str:
        """Resolves the effective Discovery Engine location.

        Defaults to the normalized `data.bigQueryLocation` when `location` is omitted.

        Args:
            big_query_location: The `data.bigQueryLocation` value from `config.yaml`.

        Returns:
            Normalized lowercase location string (e.g., `'global'`, `'us'`, `'eu'`).
        """
        if self.location:
            return self.location
        resolved = validate_gcp_location(
            big_query_location,
            field_desc="data.bigQueryLocation",
        )
        return resolved or "global"


class GeminiAgentConfig(StrictCamelBaseModel):
    """Configuration for registering a Conversational Analytics DataAgent in Gemini."""

    agent_id: StrippedNonEmptyString
    display_name: OptionalDisplayName = None
    enabled: bool = True

    @pydantic.field_validator("agent_id")
    @classmethod
    def validate_agent_id_format(cls, value: str) -> str:
        """Validates agentId against GCP resource ID constraints."""
        return validate_gcp_agent_id(value)


class GlobalGeminiConfig(StrictCamelBaseModel):
    """Top-level configuration for Discovery Engine Gemini Application integration."""

    enabled: bool = True
    app: GeminiAppConfig | None = None
    agents: list[GeminiAgentConfig] = pydantic.Field(default_factory=list)
