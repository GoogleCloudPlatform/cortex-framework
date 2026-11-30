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

"""Tests for the flat Salesforce product table settings schema."""

import pytest
from cortex.schemas.sfdc_schemas import SfdcProductTableSettings
from pydantic import ValidationError

from common.schemas.enums import MaterializationType


def test_flat_payload_is_valid_and_reports_enabled_tables():
    settings = SfdcProductTableSettings.model_validate(
        {
            "Account": {"materializationType": "table"},
            "Opportunity": {"enabled": False},
            "Lead": {},
        }
    )

    assert set(settings.root) == {"Account", "Opportunity", "Lead"}
    assert settings.root["Account"].materialization_type == MaterializationType.TABLE
    assert settings.get_enabled_tables() == {"account", "lead"}


def test_empty_payload_is_valid():
    settings = SfdcProductTableSettings.model_validate({})

    assert settings.root == {}
    assert settings.get_enabled_tables() == set()


def _section_key_error(payload):
    with pytest.raises(ValidationError) as exc_info:
        SfdcProductTableSettings.model_validate(payload)
    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "section_keys_not_allowed"
    return errors[0]


@pytest.mark.parametrize("section_key", ["common", "ecc", "s4", "Common", "ECC"])
def test_section_keys_are_rejected(section_key):
    payload = {section_key: {"Account": {"materializationType": "table"}}, "Lead": {}}

    error = _section_key_error(payload)

    assert error["ctx"]["product_label"] == "SFDC"
    assert error["ctx"]["section_keys"] == [section_key]


def test_error_names_every_section_key_in_sorted_order():
    payload = {"s4": {}, "Common": {}, "ecc": {}, "Account": {}}

    error = _section_key_error(payload)

    assert error["ctx"]["product_label"] == "SFDC"
    assert error["ctx"]["section_keys"] == ["Common", "ecc", "s4"]


@pytest.mark.parametrize(
    ("payload", "expected_key"),
    [
        pytest.param({"ecc": None}, "ecc", id="empty_section_loaded_as_none"),
        pytest.param(
            {"common": [{"source": {"tableName": "Account"}}]}, "common", id="list_section"
        ),
        pytest.param({"S4": "account"}, "S4", id="scalar_section"),
    ],
)
def test_section_keys_are_rejected_before_entry_validation(payload, expected_key):
    error = _section_key_error(payload)

    assert error["ctx"]["section_keys"] == [expected_key]


def test_table_names_containing_section_words_are_accepted():
    settings = SfdcProductTableSettings.model_validate(
        {
            "Commonwealth": {},
            "EccentricAccount": {},
            "s4_account": {},
            "Account_common_view": {},
            "my_ecc_table": {},
            "custom_s4_metrics": {},
        }
    )

    assert settings.get_enabled_tables() == {
        "commonwealth",
        "eccentricaccount",
        "s4_account",
        "account_common_view",
        "my_ecc_table",
        "custom_s4_metrics",
    }


def test_extra_entry_keys_pass_through():
    settings = SfdcProductTableSettings.model_validate(
        {
            "Account": {
                "bigquery": {"labels": {"team": "crm"}},
                "customOption": "enabled",
            }
        }
    )

    assert settings.root["Account"].bigquery == {"labels": {"team": "crm"}}
    assert settings.root["Account"].model_extra == {
        "customOption": "enabled",
    }


def test_non_string_keys_raise_validation_error():
    with pytest.raises(ValidationError):
        SfdcProductTableSettings.model_validate({1: {}})


@pytest.mark.parametrize(
    "entry_payload",
    [
        {"filters": {"remove_is_deleted": True}},
        {"filters": {"removeIsDeleted": False}},
        {"remove_is_deleted": True},
        {"removeIsDeleted": True},
    ],
)
def test_remove_is_deleted_is_rejected(entry_payload):
    with pytest.raises(ValidationError) as exc_info:
        SfdcProductTableSettings.model_validate({"accounts": entry_payload})
    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "sfdc_remove_is_deleted_not_supported"
    assert errors[0]["ctx"]["table_name"] == "accounts"
