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

"""Tests for SAP foundation and product table settings schemas."""

from cortex.schemas.sap_foundation_schemas import (
    SapFoundationSource,
    SapFoundationTableItem,
    SapFoundationTableSettings,
)

from common.schemas.enums import StandardRuleType
from common.schemas.sap_schemas import SapProductTableSettings


def test_sap_foundation_source_defaults_sap_table_name():
    source = SapFoundationSource(table_name="acdoca")
    assert source.table_name == "acdoca"
    assert source.sap_table_name == "acdoca"
    assert source.is_cdc is True
    assert source.keys is None


def test_sap_foundation_source_optional_keys():
    source_default = SapFoundationSource(table_name="acdoca")
    assert source_default.keys is None

    source_with_keys = SapFoundationSource.model_validate(
        {"tableName": "bkpf", "keys": ["mandt", "bukrs", "belnr", "gjahr"]}
    )
    assert source_with_keys.keys == ["mandt", "bukrs", "belnr", "gjahr"]


def test_sap_foundation_source_custom_sap_table_name():
    source = SapFoundationSource.model_validate(
        {"tableName": "raw_acdoca", "sapTableName": "acdoca"}
    )
    assert source.table_name == "raw_acdoca"
    assert source.sap_table_name == "acdoca"


def test_sap_foundation_table_item_normalizes_target_name():
    item = SapFoundationTableItem.model_validate(
        {"source": {"tableName": "raw_bkpf", "sapTableName": "bkpf"}}
    )
    assert item.source is not None
    assert item.source.table_name == "raw_bkpf"
    assert item.source.sap_table_name == "bkpf"
    assert item.target.table_name == "bkpf"


def test_sap_foundation_table_item_explicit_target_name():
    item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "raw_bkpf", "sapTableName": "bkpf"},
            "target": {"tableName": "custom_bkpf_target"},
        }
    )
    assert item.source is not None
    assert item.source.table_name == "raw_bkpf"
    assert item.source.sap_table_name == "bkpf"
    assert item.target.table_name == "custom_bkpf_target"


def test_sap_foundation_table_settings_parsing():
    raw_yaml = {
        "s4": [
            {
                "source": {"tableName": "raw_acdoca", "sapTableName": "acdoca"},
                "target": {"dataformTags": ["sap", "foundation"]},
            }
        ],
        "ecc": [
            {
                "source": {"tableName": "mara"},
            }
        ],
    }
    settings = SapFoundationTableSettings.model_validate(raw_yaml)
    assert len(settings.s4) == 1
    assert settings.s4[0].source is not None
    assert settings.s4[0].source.table_name == "raw_acdoca"
    assert settings.s4[0].source.sap_table_name == "acdoca"
    assert settings.s4[0].target.table_name == "acdoca"
    assert settings.s4[0].target.dataform_tags == ["sap", "foundation"]

    assert len(settings.ecc) == 1
    assert settings.ecc[0].source is not None
    assert settings.ecc[0].source.table_name == "mara"
    assert settings.ecc[0].source.sap_table_name == "mara"
    assert settings.ecc[0].target.table_name == "mara"


def test_sap_foundation_table_settings_with_assertions():
    raw_yaml = {
        "s4": [
            {
                "source": {"tableName": "bkpf"},
                "assertions": {
                    "standardRules": [
                        {
                            "ruleType": "non_null",
                            "columns": ["mandt", "belnr", "gjahr"],
                            "blocking": True,
                        }
                    ]
                },
            }
        ]
    }
    settings = SapFoundationTableSettings.model_validate(raw_yaml)
    assert len(settings.s4) == 1
    item = settings.s4[0]
    assert item.assertions is not None
    assert item.target.assertions is not None
    assert len(item.assertions.standard_rules) == 1
    assert item.assertions.standard_rules[0].rule_type == StandardRuleType.NON_NULL


def test_sap_product_table_settings_valid():
    settings = SapProductTableSettings.model_validate(
        {
            "common": {"shared_tbl": {"enabled": True}},
            "s4": {"s4_tbl": {"enabled": True}},
        }
    )
    assert settings.get_enabled_tables("s4") == {"shared_tbl", "s4_tbl"}
