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

"""Tests for SFDC foundation table settings schemas in cortex.schemas.sfdc_schemas."""

import pathlib

import pytest
import yaml
from cortex.schemas.sfdc_schemas import (
    SfdcFoundationSource,
    SfdcFoundationTableConfig,
    SfdcFoundationTableSettings,
    SfdcFoundationTarget,
)
from pydantic import ValidationError


def test_sfdc_foundation_table_settings_default_yaml():
    default_path = (
        pathlib.Path(__file__).resolve().parents[5]
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "foundations"
        / "sfdc"
        / "table_settings.default.yaml"
    )
    assert default_path.exists()

    with open(default_path) as f:
        raw_data = yaml.safe_load(f)

    settings = SfdcFoundationTableSettings.model_validate(raw_data)
    items = settings.get_table_items()
    assert len(items) == 27

    def _find_item(name: str) -> SfdcFoundationTableConfig | None:
        target = name.lower()
        return next((cfg for cfg in items if target in cfg.match_names), None)

    account = _find_item("Account")
    assert account is not None
    assert account.source.table_name == "Account"
    assert account.source.is_cdc is True
    assert account.source.keys is None
    assert account.target.table_name == "account"
    assert account.target.cluster_details is None
    assert account.target.partition_details is None
    assert account.target.dataform_tags == [
        "salesforce",
        "sales",
        "sales_cloud",
        "service_cloud",
        "foundation",
        "masterdata",
        "daily",
    ]
    for item in items:
        assert "sfdc" not in item.target.dataform_tags
        assert "salesforce" in item.target.dataform_tags
        assert "foundation" in item.target.dataform_tags
        assert bool(set(item.target.dataform_tags) & {"daily", "hourly"})

    opp = _find_item("Opportunity")
    assert opp is not None
    assert opp.target.cluster_details is None
    assert opp.target.partition_details is None

    lead = _find_item("lead")
    assert lead is not None
    assert lead.target.cluster_details is None
    assert lead.target.partition_details is None

    record_type = _find_item("recordtype")
    assert record_type is not None
    assert record_type.source.is_cdc is False

    currency_type = _find_item("CurrencyType")
    assert currency_type is not None
    assert currency_type.source.is_cdc is False

    org = _find_item("Organization")
    assert org is not None
    assert org.source.is_cdc is False

    asset = _find_item("Asset")
    assert asset is not None
    assert asset.source.is_cdc is True

    camp_member = _find_item("CampaignMember")
    assert camp_member is not None
    assert camp_member.target.table_name == "campaign_member"

    case_hist = _find_item("CaseHistory")
    assert case_hist is not None
    assert case_hist.target.table_name == "case_history"

    user_role = _find_item("UserRole")
    assert user_role is not None
    assert user_role.target.table_name == "user_role"

    expected_enabled = {
        "account",
        "asset",
        "campaign",
        "campaign_member",
        "campaignmember",
        "case",
        "case_comment",
        "case_history",
        "casecomment",
        "casehistory",
        "contact",
        "currency_type",
        "currencytype",
        "dated_conversion_rate",
        "datedconversionrate",
        "email_message",
        "emailmessage",
        "event",
        "group",
        "lead",
        "opportunity",
        "opportunity_contact_role",
        "opportunity_history",
        "opportunity_line_item",
        "opportunitycontactrole",
        "opportunityhistory",
        "opportunitylineitem",
        "organization",
        "pricebook2",
        "pricebook_entry",
        "pricebookentry",
        "product2",
        "profile",
        "record_type",
        "recordtype",
        "task",
        "user",
        "user_role",
        "userrole",
    }
    assert settings.get_enabled_tables() == expected_enabled


def test_sfdc_foundation_source_and_target_custom_names():
    source = SfdcFoundationSource(table_name="Raw_Account", keys=["Custom_Id__c"], is_cdc=True)
    assert source.table_name == "Raw_Account"
    assert source.sfdc_table_name == "Raw_Account"

    source_with_canonical = SfdcFoundationSource.model_validate(
        {"tableName": "raw_account", "sfdcTableName": "Account"}
    )
    assert source_with_canonical.table_name == "raw_account"
    assert source_with_canonical.sfdc_table_name == "Account"

    item = SfdcFoundationTableConfig.model_validate(
        {"source": {"tableName": "raw_account", "sfdcTableName": "Account"}}
    )
    assert item.target.table_name == "account"

    target = SfdcFoundationTarget(table_name="Account_Target", dataform_tags=["custom"])
    config_direct = SfdcFoundationTableConfig(source=source, target=target, deploy_always=True)
    assert config_direct.source.table_name == "Raw_Account"
    assert config_direct.source.keys == ["Custom_Id__c"]
    assert config_direct.source.is_cdc is True
    assert config_direct.target.table_name == "Account_Target"
    assert config_direct.target.dataform_tags == ["custom"]
    assert config_direct.deploy_always is True

    config = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Raw_Account", "keys": ["Custom_Id__c"], "isCdc": True},
            "target": {"tableName": "Account_Target", "dataformTags": ["custom"]},
            "deployAlways": True,
        }
    )
    assert config.source.table_name == "Raw_Account"
    assert config.source.keys == ["Custom_Id__c"]
    assert config.source.is_cdc is True
    assert config.target.table_name == "Account_Target"
    assert config.target.dataform_tags == ["custom"]
    assert config.deploy_always is True


def test_sfdc_foundation_table_settings_empty():
    settings = SfdcFoundationTableSettings.model_validate([])
    assert settings.get_table_items() == []
    assert settings.get_enabled_tables() == set()


def test_sfdc_foundation_table_config_rejects_remove_is_deleted():
    """Verifies SfdcFoundationTableConfig rejects retired removeIsDeleted / remove_is_deleted."""
    assert "remove_is_deleted" not in SfdcFoundationTableConfig.model_fields
    for retired_key in ("removeIsDeleted", "remove_is_deleted"):
        with pytest.raises(ValidationError) as exc_info:
            SfdcFoundationTableConfig.model_validate(
                {"source": {"tableName": "Account"}, retired_key: True}
            )
        assert exc_info.value.errors()[0]["type"] == "sfdc_remove_is_deleted_not_supported"
