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

"""Unit tests for Gemini schemas and ConfigValidator cross-reference checks."""

import pathlib

import pytest
from pydantic import ValidationError

from common.schemas.gemini_schema import (
    GeminiAgentConfig,
    GeminiAppConfig,
    GlobalGeminiConfig,
)
from common.services.config_loader import ConfigLoader


def test_gemini_app_config_valid_and_location_resolution() -> None:
    app = GeminiAppConfig.model_validate(
        {
            "appId": "cortex-gemini-app_01",
            "displayName": "Cortex Gemini Assistant",
            "companyName": "Example Corp",
        }
    )
    assert app.app_id == "cortex-gemini-app_01"
    assert app.location is None
    assert app.resolve_location("US") == "us"
    assert app.resolve_location(" us-east4 ") == "us-east4"

    app_override = GeminiAppConfig.model_validate(
        {
            "appId": "cortex-global-app",
            "displayName": "Global App",
            "location": " GLOBAL ",
        }
    )
    assert app_override.location == "global"
    assert app_override.resolve_location("US") == "global"

    app_without_display_name = GeminiAppConfig.model_validate(
        {
            "appId": "existing-shared-app",
        }
    )
    assert app_without_display_name.app_id == "existing-shared-app"
    assert app_without_display_name.display_name is None


def test_gemini_app_config_valid_and_invalid_boundaries() -> None:
    for valid_id in ("a", "0", "1app", "app_1", "a" * 63):
        assert GeminiAppConfig.model_validate({"appId": valid_id}).app_id == valid_id
    assert GeminiAppConfig.model_validate({"appId": "  my-app  "}).app_id == "my-app"

    with pytest.raises(ValidationError):
        GeminiAppConfig.model_validate({"appId": "   "})

    for invalid_id in ("Invalid_App_ID", "-leading", "trailing-", "_leading", "a" * 64):
        with pytest.raises(ValidationError, match="Invalid appId"):
            GeminiAppConfig.model_validate({"appId": invalid_id})

    for bad_loc in ("us_central1", "us/east1", "attacker.example.com/pwn#"):
        with pytest.raises(ValidationError, match="Invalid gemini.app.location"):
            GeminiAppConfig.model_validate({"appId": "my-app", "location": bad_loc})

    # Whitespace-only optional strings normalize to None; unknown & snake_case keys are rejected
    blank_fields = GeminiAppConfig.model_validate(
        {"appId": "my-app", "displayName": "   ", "companyName": "  \t  "}
    )
    assert blank_fields.display_name is None
    assert blank_fields.company_name is None

    with pytest.raises(ValidationError):
        GeminiAppConfig.model_validate({"app_id": "my-app"})
    with pytest.raises(ValidationError):
        GeminiAppConfig.model_validate({"appId": "my-app", "unknownKey": "x"})


def test_gemini_agent_config_validation() -> None:
    agent = GeminiAgentConfig.model_validate(
        {
            "agentId": "sap-sales-copilot",
            "displayName": "SAP Sales Copilot",
        }
    )
    assert agent.agent_id == "sap-sales-copilot"
    assert agent.enabled is True

    with pytest.raises(ValidationError, match="Invalid agentId"):
        GeminiAgentConfig.model_validate({"agentId": "Invalid_Agent_ID"})

    gemini_cfg = GlobalGeminiConfig.model_validate(
        {
            "enabled": True,
            "app": {"appId": "my-app", "displayName": "My App"},
            "agents": [
                {"agentId": "agent-1"},
                {"agentId": "agent-2", "displayName": "Custom Agent 2", "enabled": False},
            ],
        }
    )
    assert len(gemini_cfg.agents) == 2
    assert gemini_cfg.agents[1].enabled is False

    from common.schemas.agent_settings_schema import AgentSettingsModel

    ca_settings = AgentSettingsModel.model_validate(
        {
            "displayName": "  Agent Title  ",
            "description": "Multiline description\n",
            "dataProducts": [{"id": "customers"}],
            "inlineSystemInstruction": "Line 1\nLine 2\n",
            "goldenQueries": [
                {
                    "question": "Top customers?",
                    "inlineSql": "SELECT *\nFROM customers\n",
                }
            ],
        }
    )
    assert ca_settings.display_name == "Agent Title"
    assert ca_settings.description == "Multiline description\n"
    assert ca_settings.inline_system_instruction == "Line 1\nLine 2\n"
    assert ca_settings.golden_queries[0].inline_sql == "SELECT *\nFROM customers\n"


def test_config_validator_gemini_cross_references(tmp_path: pathlib.Path) -> None:
    base_data = {
        "bigQueryLocation": "US",
        "datasets": [
            {"id": "raw", "projectId": "test-proj", "datasetId": "raw_ds"},
            {"id": "cdc", "projectId": "test-proj", "datasetId": "cdc_ds"},
            {"id": "prod", "projectId": "test-proj", "datasetId": "prod_ds"},
        ],
        "namespaces": [{"name": "cortex"}],
        "modules": {
            "foundations": [
                {
                    "moduleId": "erp",
                    "modulePath": "cortex.sap.foundations.sap",
                    "dataSourceId": "raw",
                    "dataTargetId": "cdc",
                    "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                }
            ],
            "products": [
                {
                    "moduleId": "sap_s4_customers",
                    "modulePath": "cortex.sap.products.customers",
                    "dependencyBindings": {"sapModule": "erp"},
                    "dataTargetId": "prod",
                }
            ],
        },
    }

    # 1. Valid end-to-end configuration (including padded buildProjectId & a disabled Gemini agent)
    valid_raw = {
        "buildEnvironment": {"buildProjectId": "  test-proj  "},
        "data": base_data,
        "conversationalAnalytics": {
            "enabled": True,
            "agents": [
                {
                    "agentId": "ca-customers-agent",
                    "displayName": "CA Customers Agent",
                    "contextVersion": "published",
                    "inlineAgentSettings": {
                        "description": "Customers agent",
                        "dataProducts": [{"id": "sap_s4_customers"}],
                    },
                }
            ],
        },
        "gemini": {
            "enabled": True,
            "app": {"appId": "my-gemini-app", "displayName": "My Gemini App"},
            "agents": [
                {
                    "agentId": "ca-customers-agent",
                    "displayName": "Gemini Override Name",
                },
                {
                    "agentId": "disabled-unreferenced-agent",
                    "enabled": False,
                },
            ],
        },
    }
    global_config, errors = ConfigLoader.load_and_validate_dict(valid_raw, config_dir=tmp_path)
    assert not errors, f"Unexpected errors: {errors}"
    assert global_config is not None
    assert global_config.build_environment.build_project_id == "test-proj"
    assert global_config.gemini is not None

    # 2. Blank buildProjectId normalizes to None, duplicate agentId, and invalid CA agent refs
    invalid_raw = {
        "buildEnvironment": {"buildProjectId": "   "},
        "data": base_data,
        "conversationalAnalytics": {
            "enabled": True,
            "agents": [
                {
                    "agentId": "disabled-ca-agent",
                    "displayName": "Disabled",
                    "enabled": False,
                    "inlineAgentSettings": {
                        "description": "Disabled",
                        "dataProducts": [{"id": "sap_s4_customers"}],
                    },
                },
                {
                    "agentId": "staging-ca-agent",
                    "displayName": "Staging",
                    "contextVersion": "staging",
                    "inlineAgentSettings": {
                        "description": "Staging",
                        "dataProducts": [{"id": "sap_s4_customers"}],
                    },
                },
            ],
        },
        "gemini": {
            "enabled": True,
            "app": {"appId": "my-gemini-app", "displayName": "My Gemini App"},
            "agents": [
                {"agentId": "unknown-ca-agent"},
                {"agentId": "unknown-ca-agent"},
                {"agentId": "disabled-ca-agent"},
                {"agentId": "staging-ca-agent"},
            ],
        },
    }
    bad_config, bad_errors = ConfigLoader.load_and_validate_dict(invalid_raw, config_dir=tmp_path)
    assert bad_config is None
    assert any("Duplicate agentId 'unknown-ca-agent'" in e for e in bad_errors)
    assert any("buildEnvironment.buildProjectId" in e for e in bad_errors)
    assert any(
        "Gemini agent 'unknown-ca-agent' was not found in 'conversationalAnalytics -> agents'" in e
        for e in bad_errors
    )
    assert any(
        "Gemini agent 'disabled-ca-agent' references a disabled Conversational Analytics agent" in e
        for e in bad_errors
    )
    assert any("requires 'contextVersion: published'" in e for e in bad_errors)

    # 3. Whitespace-only location normalizes to None, disabled gemini skips cross-check,
    #    and disabled conversationalAnalytics with enabled Gemini agent produces an error
    app_blank_loc = GeminiAppConfig.model_validate({"appId": "my-app", "location": "   "})
    assert app_blank_loc.location is None

    disabled_gemini_raw = {
        **valid_raw,
        "gemini": {
            "enabled": False,
            "app": {"appId": "my-gemini-app"},
            "agents": [{"agentId": "nonexistent-agent"}],
        },
    }
    disabled_gemini_cfg, disabled_gemini_errors = ConfigLoader.load_and_validate_dict(
        disabled_gemini_raw, config_dir=tmp_path
    )
    assert not disabled_gemini_errors
    assert disabled_gemini_cfg is not None

    disabled_ca_raw = {
        **valid_raw,
        "conversationalAnalytics": {
            **valid_raw["conversationalAnalytics"],  # type: ignore[dict-item]
            "enabled": False,
        },
    }
    _, disabled_ca_errors = ConfigLoader.load_and_validate_dict(
        disabled_ca_raw, config_dir=tmp_path
    )
    assert any("requires 'conversationalAnalytics' to be enabled" in e for e in disabled_ca_errors)

    typo_gemini_raw = {
        **valid_raw,
        "gemini": {
            "enabled": True,
            "app": {"appId": "my-gemini-app"},
            "agents": [{"agentId": "ca-customers-agen"}],
        },
    }
    _, typo_errors = ConfigLoader.load_and_validate_dict(typo_gemini_raw, config_dir=tmp_path)
    assert any("Did you mean one of these" in e for e in typo_errors)

    # 4. `gemini.app` is optional when disabled, but required by ConfigValidator when enabled
    disabled_without_app_raw = {
        **valid_raw,
        "gemini": {"enabled": False},
    }
    disabled_no_app_cfg, disabled_no_app_errors = ConfigLoader.load_and_validate_dict(
        disabled_without_app_raw, config_dir=tmp_path
    )
    assert not disabled_no_app_errors
    assert disabled_no_app_cfg is not None
    assert disabled_no_app_cfg.gemini is not None
    assert disabled_no_app_cfg.gemini.app is None

    enabled_without_app_raw = {
        **valid_raw,
        "gemini": {"enabled": True},
    }
    _, enabled_no_app_errors = ConfigLoader.load_and_validate_dict(
        enabled_without_app_raw, config_dir=tmp_path
    )
    assert any(
        "Field 'gemini.app' is required when Gemini is enabled" in e for e in enabled_no_app_errors
    )
