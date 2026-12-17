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

import contextlib
import pathlib
import re

import pytest
from pydantic import ValidationError

from common.schemas.enums import (
    MaterializationType,
    ParityConversion,
    PartitionDataType,
    PartitionType,
    StandardRuleType,
)
from common.schemas.errors import (
    ASSERTION_ERROR_TEMPLATES,
    AssertionErrorCode,
)
from common.schemas.table_settings_schema import (
    BigQueryLabel,
    CatalogTableSettings,
    ClusterDetails,
    CustomRuleConfig,
    FlatProductTableSettings,
    GenericProductTableSettings,
    ParityMetricConfig,
    PartitionDetails,
    ProductTableItem,
    StandardRuleConfig,
    TableAssertionsConfig,
    VersionedProductTableSettings,
)


@contextlib.contextmanager
def raises_assertion_error(expected_code: AssertionErrorCode):
    """Context manager asserting that a ValidationError contains the expected AssertionErrorCode."""
    with pytest.raises(ValidationError) as exc_info:
        yield
    error_types = [err["type"] for err in exc_info.value.errors()]
    assert expected_code.value in error_types or expected_code in error_types, (
        f"Expected error code '{expected_code}', got: {error_types}"
    )


def test_partition_details_valid_column():
    details = PartitionDetails(
        column="material",
        partition_type=PartitionType.TIME,
        data_type=PartitionDataType.DATE,
    )
    assert details.column == "material"
    assert details.partition_type == PartitionType.TIME
    assert details.data_type == PartitionDataType.DATE


def test_partition_details_invalid_column():
    with raises_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER):
        PartitionDetails(column="material); SELECT 1; --", partition_type=PartitionType.TIME)


def test_partition_details_accepts_clean_strategy_and_data_type_enums():
    assert [member.value for member in PartitionType] == ["time", "integer"]
    assert [member.value for member in PartitionDataType] == ["DATE", "DATETIME", "TIMESTAMP"]
    details = PartitionDetails.model_validate({"column": "budat", "partitionType": "time"})
    assert details.partition_type == PartitionType.TIME
    assert details.data_type is None
    details = PartitionDetails.model_validate(
        {
            "column": "gjahr",
            "partitionType": "integer",
            "rangeStart": 1990,
            "rangeEnd": 2100,
            "rangeInterval": 1,
        }
    )
    assert details.partition_type == PartitionType.INTEGER
    for dt in PartitionDataType:
        details = PartitionDetails.model_validate(
            {"column": "budat", "partitionType": "time", "dataType": dt.value}
        )
        assert details.partition_type == PartitionType.TIME
        assert details.data_type == dt


@pytest.mark.parametrize("time_grain", ["hour", "DAY", "Month", "year", "", None])
def test_partition_details_accepts_every_time_grain_bigquery_has(time_grain):
    """Whether the grain suits the column's type is decided at build time."""
    details = PartitionDetails.model_validate(
        {"column": "budat", "partitionType": "time", "timeGrain": time_grain}
    )
    assert details.time_grain == time_grain


_INTEGER_RANGE = {"rangeStart": 1990, "rangeEnd": 2100, "rangeInterval": 1}


@pytest.mark.parametrize(
    ("settings", "expected_message"),
    [
        (
            {"partitionType": "integer"},
            "'partitionType: integer' on column 'c' needs 'rangeStart', 'rangeEnd' and "
            "'rangeInterval'.",
        ),
        (
            {"partitionType": "integer", "rangeEnd": 2100, "rangeInterval": 1},
            "'partitionType: integer' on column 'c' needs 'rangeStart', 'rangeEnd' and "
            "'rangeInterval'.",
        ),
        (
            {"partitionType": "integer", "rangeStart": 1990, "rangeInterval": 1},
            "'partitionType: integer' on column 'c' needs 'rangeStart', 'rangeEnd' and "
            "'rangeInterval'.",
        ),
        (
            {"partitionType": "integer", "rangeStart": 1990, "rangeEnd": 2100},
            "'partitionType: integer' on column 'c' needs 'rangeStart', 'rangeEnd' and "
            "'rangeInterval'.",
        ),
        (
            {"partitionType": "integer", "rangeStart": 2100, "rangeEnd": 2100, "rangeInterval": 1},
            "'rangeStart' 2100 of column 'c' is not below 'rangeEnd' 2100.",
        ),
        (
            {"partitionType": "integer", "rangeStart": 2100, "rangeEnd": 1990, "rangeInterval": 1},
            "'rangeStart' 2100 of column 'c' is not below 'rangeEnd' 1990.",
        ),
        (
            {"partitionType": "integer", "rangeStart": 1990, "rangeEnd": 2100, "rangeInterval": 0},
            "'rangeInterval' 0 of column 'c' must be greater than 0.",
        ),
        (
            {"partitionType": "integer", "rangeStart": 1990, "rangeEnd": 2100, "rangeInterval": -5},
            "'rangeInterval' -5 of column 'c' must be greater than 0.",
        ),
        (
            {"partitionType": "integer", "timeGrain": "MONTH", **_INTEGER_RANGE},
            "'partitionType: integer' on column 'c' has no 'timeGrain' ('MONTH' is set). "
            "Remove 'timeGrain'.",
        ),
        (
            {"partitionType": "integer", "dataType": "DATE", **_INTEGER_RANGE},
            "'partitionType: integer' on column 'c' has no 'dataType' ('DATE' is set). "
            "Remove 'dataType'.",
        ),
        (
            {"partitionType": "time", "dataType": "DATE", **_INTEGER_RANGE},
            "'partitionType: time' on column 'c' has no 'rangeStart', 'rangeEnd' or "
            "'rangeInterval'. Remove them.",
        ),
        (
            {"partitionType": "time", "rangeInterval": 1},
            "'partitionType: time' on column 'c' has no 'rangeStart', 'rangeEnd' or "
            "'rangeInterval'. Remove them.",
        ),
        (
            {"partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "week"},
            "'timeGrain' 'week' of column 'c' is not supported; use one of: HOUR, DAY, MONTH, "
            "YEAR.",
        ),
        (
            {"partitionType": "time", "timeGrain": "MONTH); DROP TABLE x; --"},
            "'timeGrain' 'MONTH); DROP TABLE x; --' of column 'c' is not supported; use one of: "
            "HOUR, DAY, MONTH, YEAR.",
        ),
        # The legacy spelling is normalized to 'time' first and held to the same rules.
        (
            {"partitionType": "DATE", "timeGrain": "quarter"},
            "'timeGrain' 'quarter' of column 'c' is not supported; use one of: HOUR, DAY, MONTH, "
            "YEAR.",
        ),
    ],
)
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_partition_details_rejects_settings_no_column_could_satisfy(settings, expected_message):
    with pytest.raises(ValidationError) as exc_info:
        PartitionDetails.model_validate({"column": "c", **settings})

    (error,) = exc_info.value.errors()
    assert error["type"] == "invalid_partition_details"
    assert error["msg"] == expected_message


def test_partition_details_error_names_the_table_in_table_settings():
    with pytest.raises(ValidationError) as exc_info:
        FlatProductTableSettings.model_validate(
            {"orders": {"partitionDetails": {"column": "c", "partitionType": "integer"}}}
        )

    (error,) = exc_info.value.errors()
    assert error["loc"] == ("orders", "partitionDetails")


@pytest.mark.parametrize("legacy_type", ["DATE", "DATETIME", "TIMESTAMP"])
def test_partition_details_migrates_legacy_data_type_in_partition_type(legacy_type: str):
    expected_msg = (
        f"'partitionType' '{legacy_type}' in partitionDetails is deprecated; "
        f"use 'partitionType: \"time\"' with 'dataType: \"{legacy_type}\"'. "
        "Scheduled for removal in Cortex 8.0."
    )
    with pytest.warns(DeprecationWarning, match=f"^{re.escape(expected_msg)}$"):
        details = PartitionDetails.model_validate(
            {"column": "budat", "partitionType": legacy_type, "timeGrain": "MONTH"}
        )
    assert details.partition_type == PartitionType.TIME
    assert details.data_type == PartitionDataType(legacy_type)
    assert details.time_grain == "MONTH"


def test_partition_details_rejects_conflicting_legacy_partition_type_and_data_type():
    with pytest.raises(ValidationError, match="Conflicting 'partitionType' 'DATE' and 'dataType'"):
        PartitionDetails.model_validate(
            {"column": "budat", "partitionType": "DATE", "dataType": "TIMESTAMP"}
        )


def test_partition_details_invalid_column_with_spaces():
    with raises_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER):
        PartitionDetails(column="a b", partition_type=PartitionType.TIME)


def test_cluster_details_valid_columns():
    details = ClusterDetails(columns=["col1", "col2"])
    assert details.columns == ["col1", "col2"]


def test_cluster_details_invalid_columns():
    with raises_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER):
        ClusterDetails(columns=["col1", "col2; DROP TABLE x;"])


def test_cluster_details_accepts_four_columns_and_rejects_five():
    assert ClusterDetails(columns=["a", "b", "c", "d"]).columns == ["a", "b", "c", "d"]
    with pytest.raises(ValidationError, match="lists 5 columns; BigQuery clusters a table by at"):
        ClusterDetails(columns=["a", "b", "c", "d", "e"])


def test_cluster_details_rejects_a_column_listed_twice_in_any_case():
    with pytest.raises(ValidationError, match="Column 'MANDT' is listed more than once"):
        ClusterDetails(columns=["mandt", "matnr", "MANDT"])


def test_product_table_item_enabled_default():
    item = ProductTableItem()
    assert item.enabled is True


def test_product_table_item_enabled_override():
    item = ProductTableItem(enabled=False)
    assert item.enabled is False


def test_flat_product_table_settings_valid():
    raw_data = {
        "sales_performance": {
            "materializationType": "view",
            "dataformTags": ["sales"],
            "enabled": True,
        },
        "supplier_spend_analysis": {
            "materializationType": "view",
            "enabled": False,
        },
    }
    settings = FlatProductTableSettings.model_validate(raw_data)
    assert "sales_performance" in settings.root
    assert settings.root["sales_performance"].materialization_type == MaterializationType.VIEW
    assert settings.root["sales_performance"].dataform_tags == ["sales"]
    assert settings.root["sales_performance"].enabled is True
    assert settings.root["supplier_spend_analysis"].enabled is False


def test_flat_product_table_settings_empty():
    settings = FlatProductTableSettings.model_validate({})
    assert settings.root == {}


def test_generic_product_table_settings_valid():
    raw_data = {
        "customer_contacts": {
            "materializationType": "table",
            "dataformTags": ["crm", "contacts"],
            "enabled": True,
        },
        "disabled_table": {
            "materializationType": "table",
            "enabled": False,
        },
    }
    settings = GenericProductTableSettings.model_validate(raw_data)
    assert "customer_contacts" in settings.root
    assert settings.root["customer_contacts"].materialization_type == MaterializationType.TABLE
    assert settings.root["customer_contacts"].dataform_tags == ["crm", "contacts"]
    assert settings.root["customer_contacts"].enabled is True
    assert settings.root["disabled_table"].enabled is False
    assert settings.get_enabled_tables() == {"customer_contacts"}


def test_flat_and_generic_product_table_settings_are_distinct():
    assert FlatProductTableSettings is not GenericProductTableSettings


def test_catalog_table_settings_valid():
    settings = CatalogTableSettings.model_validate(
        {"tables": ["Company_Profile", "contact_AUTHORITY"]}
    )
    assert settings.tables == ["Company_Profile", "contact_AUTHORITY"]
    assert settings.get_enabled_tables() == {"company_profile", "contact_authority"}


def test_catalog_table_settings_empty_rejected():
    with pytest.raises(ValidationError):
        CatalogTableSettings.model_validate({"tables": []})


def test_catalog_table_settings_empty_string_rejected():
    with pytest.raises(ValidationError):
        CatalogTableSettings.model_validate({"tables": [""]})


# --- Assertion Schema Tests ---


def test_standard_rule_config_non_null():
    rule_col = StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["account_id"])
    assert rule_col.columns == ["account_id"]
    assert rule_col.blocking is False
    # The framework no longer hardcodes a default; it comes from the customer's vocabulary.
    assert rule_col.severity is None

    rule_cols = StandardRuleConfig(
        rule_type=StandardRuleType.NON_NULL, columns=["account_id", "client_id"], blocking=True
    )
    assert rule_cols.columns == ["account_id", "client_id"]
    assert rule_cols.blocking is True

    with raises_assertion_error(AssertionErrorCode.MISSING_COLUMNS):
        StandardRuleConfig(rule_type=StandardRuleType.NON_NULL)


def test_standard_rule_config_unique_key():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.UNIQUE_KEY,
        columns=["mandt", "kunnr"],
        blocking=True,
        severity="P0",
    )
    assert rule.columns == ["mandt", "kunnr"]
    assert rule.blocking is True
    assert rule.severity == "P0"

    # Unique key rule can omit columns to inherit model primary keys at runtime
    rule_inherited = StandardRuleConfig(rule_type=StandardRuleType.UNIQUE_KEY)
    assert rule_inherited.columns is None


def test_standard_rule_config_range():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.RANGE, columns=["amount"], min_value=0.0, max_value=1000.0
    )
    assert rule.columns == ["amount"]
    assert rule.min_value == 0.0
    assert rule.max_value == 1000.0

    rule_min_only = StandardRuleConfig(
        rule_type=StandardRuleType.RANGE, columns=["amount"], min_value=0.0
    )
    assert rule_min_only.min_value == 0.0
    assert rule_min_only.max_value is None

    rule_max_only = StandardRuleConfig(
        rule_type=StandardRuleType.RANGE, columns=["amount"], max_value=100.0
    )
    assert rule_max_only.min_value is None
    assert rule_max_only.max_value == 100.0

    with raises_assertion_error(AssertionErrorCode.RANGE_REQUIRES_SINGLE_COLUMN):
        StandardRuleConfig(rule_type=StandardRuleType.RANGE, min_value=0.0)

    with raises_assertion_error(AssertionErrorCode.RANGE_REQUIRES_BOUND):
        StandardRuleConfig(rule_type=StandardRuleType.RANGE, columns=["amount"])

    with raises_assertion_error(AssertionErrorCode.RANGE_MIN_GREATER_THAN_MAX):
        StandardRuleConfig(
            rule_type=StandardRuleType.RANGE, columns=["amount"], min_value=100.0, max_value=50.0
        )


def test_standard_rule_config_foreign_key():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY,
        columns=["customer_id"],
        parent_table="customers",
        parent_columns=["id"],
    )
    assert rule.parent_table == "customers"
    assert rule.parent_columns == ["id"]

    with raises_assertion_error(AssertionErrorCode.FOREIGN_KEY_MISSING_PARENT_TABLE):
        StandardRuleConfig(rule_type=StandardRuleType.FOREIGN_KEY, columns=["customer_id"])

    with raises_assertion_error(AssertionErrorCode.FOREIGN_KEY_MISSING_COLUMN):
        StandardRuleConfig(rule_type=StandardRuleType.FOREIGN_KEY, parent_table="customers")


def test_standard_rule_config_foreign_key_composite():
    """Composite keys are the norm in SAP, where every table is client-dependent."""
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY,
        columns=["mandt", "vbeln"],
        parent_table="likp",
    )
    # Omitting parent_columns means the parent names its columns identically.
    assert rule.resolved_parent_columns == ["mandt", "vbeln"]
    assert rule.resolved_name == "foreign_key_mandt_vbeln_to_likp"

    renamed = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY,
        columns=["mandt", "delivery_id"],
        parent_table="likp",
        parent_columns=["mandt", "vbeln"],
    )
    assert renamed.resolved_parent_columns == ["mandt", "vbeln"]


def test_standard_rule_config_foreign_key_arity_must_match():
    """Columns are matched positionally, so a length mismatch cannot be resolved."""
    with raises_assertion_error(AssertionErrorCode.FOREIGN_KEY_ARITY_MISMATCH):
        StandardRuleConfig(
            rule_type=StandardRuleType.FOREIGN_KEY,
            columns=["mandt", "vbeln"],
            parent_table="likp",
            parent_columns=["vbeln"],
        )


def test_standard_rule_config_foreign_key_qualified_parent_table():
    valid_parents = (
        "likp",
        "my_schema.likp",
        "my_project.my_schema.likp",
        "my-gcp-project.my_schema.likp",
    )
    for parent in valid_parents:
        rule = StandardRuleConfig(
            rule_type=StandardRuleType.FOREIGN_KEY,
            columns=["vbeln"],
            parent_table=parent,
        )
        assert rule.parent_table == parent

    with raises_assertion_error(AssertionErrorCode.INVALID_QUALIFIED_NAME):
        StandardRuleConfig(
            rule_type=StandardRuleType.FOREIGN_KEY,
            columns=["vbeln"],
            parent_table="a.b.c.d",
        )

    with raises_assertion_error(AssertionErrorCode.INVALID_QUALIFIED_NAME):
        StandardRuleConfig(
            rule_type=StandardRuleType.FOREIGN_KEY,
            columns=["vbeln"],
            parent_table="invalid-table-name",
        )


def test_foreign_key_resolved_name_extracts_leaf_table_name():
    """Qualified and unqualified parent table references only use the leaf table name."""
    dotted = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY, columns=["vbeln"], parent_table="my_schema.likp"
    )
    undotted = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY, columns=["vbeln"], parent_table="likp"
    )
    assert dotted.resolved_name == undotted.resolved_name == "foreign_key_vbeln_to_likp"

    with raises_assertion_error(AssertionErrorCode.DUPLICATE_RULE_NAME):
        TableAssertionsConfig(standard_rules=[dotted, undotted])


def test_standard_rule_config_accepted_values():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.ACCEPTED_VALUES,
        columns=["status"],
        allowed_values=["OPEN", "CLOSED", "PENDING"],
    )
    assert rule.allowed_values == ["OPEN", "CLOSED", "PENDING"]

    # SAP carries many single-character flag columns sharing one domain, so the same
    # allow-list is applied across several columns rather than repeated per rule.
    multi = StandardRuleConfig(
        rule_type=StandardRuleType.ACCEPTED_VALUES,
        columns=["loekz", "kzbew"],
        allowed_values=["X", ""],
    )
    assert multi.columns == ["loekz", "kzbew"]
    assert multi.resolved_name == "accepted_values_loekz_kzbew"

    with raises_assertion_error(AssertionErrorCode.ACCEPTED_VALUES_EMPTY):
        StandardRuleConfig(
            rule_type=StandardRuleType.ACCEPTED_VALUES, columns=["status"], allowed_values=[]
        )

    with raises_assertion_error(AssertionErrorCode.MISSING_COLUMNS):
        StandardRuleConfig(rule_type=StandardRuleType.ACCEPTED_VALUES, allowed_values=["OPEN"])


def test_standard_rule_config_accepted_values_numeric_and_strict_types():
    """Numeric domain codes must preserve their runtime types and reject booleans/NaN/Inf."""
    numeric_rule = StandardRuleConfig.model_validate(
        {
            "ruleType": "accepted_values",
            "columns": ["status_code"],
            "allowedValues": [0, 1, 2, 3.5, "01"],
        }
    )
    assert numeric_rule.allowed_values == [0, 1, 2, 3.5, "01"]
    dumped = numeric_rule.model_dump(by_alias=True, exclude_none=True)["allowedValues"]
    assert [type(v) for v in dumped] == [int, int, int, float, str]

    for invalid_val in (True, False, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            StandardRuleConfig.model_validate(
                {
                    "ruleType": "accepted_values",
                    "columns": ["status_code"],
                    "allowedValues": [invalid_val],
                }
            )


def test_range_rejects_multiple_columns():
    """Bounds describe one column's domain, so 'range' stays deliberately single-column."""
    with raises_assertion_error(AssertionErrorCode.RANGE_REQUIRES_SINGLE_COLUMN):
        StandardRuleConfig(
            rule_type=StandardRuleType.RANGE, columns=["netwr", "kwert"], min_value=0.0
        )


def test_standard_rule_config_injection_prevention():
    with raises_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER):
        StandardRuleConfig(
            rule_type=StandardRuleType.NON_NULL, columns=["col; DROP TABLE students; --"]
        )

    with raises_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER):
        StandardRuleConfig(
            rule_type=StandardRuleType.UNIQUE_KEY, columns=["valid_col", "invalid col with spaces"]
        )

    with raises_assertion_error(AssertionErrorCode.INVALID_QUALIFIED_NAME):
        StandardRuleConfig(
            rule_type=StandardRuleType.FOREIGN_KEY,
            columns=["ref_id"],
            parent_table="parent; DELETE FROM x;",
        )


def test_custom_rule_config_valid():
    sql_rule = CustomRuleConfig(
        name="check_negative_margins",
        sql_expression="SELECT * FROM ${self()} WHERE margin < 0",
        blocking=True,
        severity="P0",
    )
    assert sql_rule.name == "check_negative_margins"
    assert sql_rule.blocking is True
    assert sql_rule.sql_expression is not None

    template_rule = CustomRuleConfig(
        name="zero_balance_tie_out",
        template_file="assertions/gl_zero_balance.sql",
        params={"tolerance": 0.01},
    )
    assert template_rule.template_file == "assertions/gl_zero_balance.sql"
    assert template_rule.params == {"tolerance": 0.01}


def test_custom_rule_config_invalid():
    with raises_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER):
        CustomRuleConfig(name="invalid rule name with spaces", sql_expression="SELECT 1")

    with raises_assertion_error(AssertionErrorCode.CUSTOM_RULE_MISSING_SOURCE):
        CustomRuleConfig(name="empty_rule")

    with raises_assertion_error(AssertionErrorCode.CUSTOM_RULE_CONFLICTING_SOURCE):
        CustomRuleConfig(
            name="conflicting_rule",
            sql_expression="SELECT 1",
            template_file="rules/my_rule.sql",
        )


def test_product_table_settings_with_assertions():
    raw_yaml = {
        "ecc": {
            "sales_orders": {
                "materializationType": "incremental",
                "assertions": {
                    "enabled": True,
                    "lookbackDays": 7,
                    "standardRules": [
                        {
                            "ruleType": "unique_key",
                            "columns": ["client_mandt", "vbeln"],
                            "blocking": True,
                            "severity": "P0",
                            "lookbackDays": 14,
                            "prunePartition": False,
                        },
                        {
                            "ruleType": "range",
                            "columns": ["netwr"],
                            "minValue": 0.0,
                            "blocking": False,
                            "severity": "P1",
                        },
                    ],
                    "customRules": [
                        {
                            "name": "sales_tax_check",
                            "sqlExpression": "SELECT * FROM ${self()} WHERE tax < 0",
                            "blocking": True,
                        }
                    ],
                },
            }
        }
    }
    settings = VersionedProductTableSettings.model_validate(raw_yaml)
    assert "sales_orders" in settings.root["ecc"]
    item = settings.root["ecc"]["sales_orders"]
    assert item.assertions is not None
    assert item.assertions.enabled is True
    assert item.assertions.lookback_days == 7
    assert len(item.assertions.standard_rules) == 2
    assert item.assertions.standard_rules[0].rule_type == StandardRuleType.UNIQUE_KEY
    assert item.assertions.standard_rules[0].blocking is True
    assert item.assertions.standard_rules[0].lookback_days == 14
    assert item.assertions.standard_rules[0].prune_partition is False
    assert item.assertions.standard_rules[1].rule_type == StandardRuleType.RANGE
    assert item.assertions.standard_rules[1].min_value == 0.0
    assert item.assertions.standard_rules[1].lookback_days is None
    assert item.assertions.standard_rules[1].prune_partition is False
    assert len(item.assertions.custom_rules) == 1
    assert item.assertions.custom_rules[0].name == "sales_tax_check"


def test_table_assertions_lookback_days_validation():
    valid = TableAssertionsConfig(lookback_days=5)
    assert valid.lookback_days == 5

    # CamelCase parsing
    parsed = TableAssertionsConfig.model_validate({"lookbackDays": 10})
    assert parsed.lookback_days == 10

    # Invalid lookback_days <= 0
    with raises_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS):
        TableAssertionsConfig(lookback_days=0)

    with raises_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS):
        TableAssertionsConfig(lookback_days=-2)

    with raises_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS):
        TableAssertionsConfig.model_validate({"lookback_days": False})


def test_table_assertions_ignores_per_table_dataset():
    """Assertions always land in the dataset named by data.defaultAssertionDataset.

    A per-table override used to exist and was honoured when generating the Dataform
    action, but the environment checker only ever provisioned the global dataset, so any
    table using it produced assertions pointing at a dataset nobody created.

    StrictAssertionSchemaModel sets extra="forbid" on assertion models, so any attempt
    to specify a per-table assertionDataset override is rejected at validation time.
    """
    with pytest.raises(ValidationError):
        TableAssertionsConfig.model_validate({"assertionDataset": "custom_dataset"})


def test_standard_rule_lookback_days_validation():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.NON_NULL,
        columns=["col1"],
        lookback_days=3,
        prune_partition=False,
    )
    assert rule.lookback_days == 3
    assert rule.prune_partition is False

    with raises_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS):
        StandardRuleConfig(
            rule_type=StandardRuleType.NON_NULL,
            columns=["col1"],
            lookback_days=0,
        )

    with raises_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS):
        StandardRuleConfig(
            rule_type=StandardRuleType.NON_NULL,
            columns=["col1"],
            lookback_days=-5,
        )

    with raises_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS):
        StandardRuleConfig.model_validate(
            {"rule_type": "non_null", "columns": ["col1"], "lookback_days": True}
        )


def test_all_assertion_error_templates_registered():
    """Ensures every AssertionErrorCode enum has a corresponding error message template."""
    assert set(ASSERTION_ERROR_TEMPLATES.keys()) == set(AssertionErrorCode)
    for template in ASSERTION_ERROR_TEMPLATES.values():
        assert isinstance(template, str) and len(template) > 0
        assert any(token in template for token in ("{", "requires", "rule"))


def test_duplicate_derived_rule_names_rejected():
    """Two rules deriving the same name would collapse into one Dataform action."""
    with pytest.raises(ValidationError) as exc_info:
        TableAssertionsConfig(
            standard_rules=[
                StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["id"]),
                StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["id"]),
            ]
        )
    assert "resolve to the same name" in str(exc_info.value)
    assert "non_null_id" in str(exc_info.value)


def test_duplicate_names_detected_across_standard_and_custom_rules():
    """Both rule types share the '${table}_assert_${name}' namespace."""
    with pytest.raises(ValidationError) as exc_info:
        TableAssertionsConfig(
            standard_rules=[
                StandardRuleConfig(
                    rule_type=StandardRuleType.NON_NULL, columns=["id"], name="id_check"
                ),
            ],
            custom_rules=[
                CustomRuleConfig(name="id_check", sql_expression="SELECT 1"),
            ],
        )
    assert "resolve to the same name" in str(exc_info.value)


def test_explicit_name_disambiguates_colliding_rules():
    config = TableAssertionsConfig(
        standard_rules=[
            StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["id"]),
            StandardRuleConfig(
                rule_type=StandardRuleType.NON_NULL, columns=["id"], name="id_not_null_strict"
            ),
        ]
    )
    assert [rule.resolved_name for rule in config.standard_rules] == [
        "non_null_id",
        "id_not_null_strict",
    ]


def test_standard_rule_name_must_be_a_valid_identifier():
    with pytest.raises(ValidationError) as exc_info:
        StandardRuleConfig(
            rule_type=StandardRuleType.NON_NULL, columns=["id"], name="not a valid name"
        )
    assert "standard assertion rule name" in str(exc_info.value)


# ---------------------------------------------------------------------------
# cross_layer_parity
# ---------------------------------------------------------------------------


def _parity_kwargs(**overrides):
    kwargs = {
        "rule_type": StandardRuleType.CROSS_LAYER_PARITY,
        "parent_table": "acdoca",
        "columns": ["client_mandt", "document_number_belnr"],
        "parent_columns": ["rclnt", "belnr"],
        "metrics": [
            {
                "name": "amount_company_currency",
                "column": "amount_hsl",
                "parent_column": "hsl",
                "conversion": "sap_currency_decimal_shift",
                "parent_currency_column": "rhcur",
            },
            {"column": "quantity_msl", "parent_column": "msl"},
        ],
    }
    kwargs.update(overrides)
    return kwargs


def test_parity_rule_valid_and_defaults():
    rule = StandardRuleConfig(**_parity_kwargs())
    assert rule.resolved_name == "cross_layer_parity_to_acdoca"
    assert rule.compare_row_counts is True
    assert rule.tolerance is None
    assert rule.metrics is not None
    assert rule.metrics[1].conversion == ParityConversion.NONE
    assert rule.metrics[1].resolved_name == "quantity_msl"


def test_parity_rule_resolved_name_uses_leaf_parent_and_explicit_name_wins():
    rule = StandardRuleConfig(**_parity_kwargs(parent_table="s4_cdc.acdoca"))
    assert rule.resolved_name == "cross_layer_parity_to_acdoca"
    named = StandardRuleConfig(**_parity_kwargs(name="ar_parity"))
    assert named.resolved_name == "ar_parity"


def test_parity_rule_camel_case_yaml_round_trip():
    """YAML is camelCase; the dump fed to assertion_helper.js must stay camelCase, nested too."""
    rule = StandardRuleConfig.model_validate(
        {
            "ruleType": "cross_layer_parity",
            "parentTable": "acdoca",
            "columns": ["mandt"],
            "compareRowCounts": False,
            "parentFilter": {"koart": ["D"]},
            "childFilter": {"account_type_koart": ["D"]},
            "metrics": [
                {
                    "column": "amount_hsl",
                    "parentColumn": "hsl",
                    "conversion": "sap_currency_decimal_shift",
                    "currencyColumn": "currency_hwaer",
                }
            ],
        }
    )
    dumped = rule.model_dump(by_alias=True, exclude_none=True)
    assert dumped["compareRowCounts"] is False
    assert dumped["parentFilter"] == {"koart": ["D"]}
    assert dumped["childFilter"] == {"account_type_koart": ["D"]}
    assert dumped["metrics"] == [
        {
            "column": "amount_hsl",
            "parentColumn": "hsl",
            "conversion": "sap_currency_decimal_shift",
            "currencyColumn": "currency_hwaer",
        }
    ]


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"columns": None}, AssertionErrorCode.PARITY_MISSING_COLUMN),
        ({"parent_table": None}, AssertionErrorCode.PARITY_MISSING_PARENT_TABLE),
        ({"parent_columns": ["rclnt"]}, AssertionErrorCode.PARITY_ARITY_MISMATCH),
        ({"metrics": None}, AssertionErrorCode.PARITY_MISSING_METRICS),
        ({"metrics": []}, AssertionErrorCode.PARITY_MISSING_METRICS),
        (
            {
                "metrics": [
                    {"column": "a", "parent_column": "x"},
                    {"name": "a", "column": "b", "parent_column": "y"},
                ]
            },
            AssertionErrorCode.PARITY_DUPLICATE_METRIC,
        ),
        ({"tolerance": -0.01}, AssertionErrorCode.PARITY_NEGATIVE_TOLERANCE),
        ({"prune_partition": True}, AssertionErrorCode.PARITY_PRUNE_NOT_SUPPORTED),
        ({"blocking": True}, AssertionErrorCode.PARITY_BLOCKING_NOT_SUPPORTED),
        ({"parent_filter": {"koart": []}}, AssertionErrorCode.PARITY_EMPTY_FILTER_VALUES),
        ({"child_filter": {"bad-col": ["D"]}}, AssertionErrorCode.INVALID_IDENTIFIER),
    ],
)
def test_parity_rule_semantic_errors(overrides, code):
    with raises_assertion_error(code):
        StandardRuleConfig(**_parity_kwargs(**overrides))


@pytest.mark.parametrize(
    ("metric", "code"),
    [
        (
            {"column": "a", "parent_column": "b", "conversion": "sap_currency_decimal_shift"},
            AssertionErrorCode.PARITY_CURRENCY_SOURCE,
        ),
        (
            {
                "column": "a",
                "parent_column": "b",
                "conversion": "sap_currency_decimal_shift",
                "currency_column": "waers",
                "parent_currency_column": "rhcur",
            },
            AssertionErrorCode.PARITY_CURRENCY_SOURCE,
        ),
        (
            {"column": "a", "parent_column": "b", "currency_column": "waers"},
            AssertionErrorCode.PARITY_CURRENCY_WITHOUT_SHIFT,
        ),
        ({"column": "a;drop", "parent_column": "b"}, AssertionErrorCode.INVALID_IDENTIFIER),
    ],
)
def test_parity_metric_errors(metric, code):
    with raises_assertion_error(code):
        StandardRuleConfig(**_parity_kwargs(metrics=[metric]))


def test_parity_rules_to_same_parent_require_explicit_names():
    with raises_assertion_error(AssertionErrorCode.DUPLICATE_RULE_NAME):
        TableAssertionsConfig(
            standard_rules=[
                StandardRuleConfig(**_parity_kwargs()),
                StandardRuleConfig(**_parity_kwargs()),
            ]
        )


def test_currency_decimal_table_constant_matches_js_include():
    """The builder validates the table the generated SQL reads; the two must not drift."""
    js_path = (
        pathlib.Path(__file__).resolve().parents[3]
        / "src"
        / "dataform_includes"
        / "assertion_helper.js"
    )
    match = re.search(r'const SAP_CURRENCY_DECIMAL_TABLE = "([^"]+)";', js_path.read_text())
    assert match is not None
    assert (match.group(1),) == ParityConversion.SAP_CURRENCY_DECIMAL_SHIFT.required_tables


def test_rule_enabled_flag_defaults_true_and_accepts_false():
    std_default = StandardRuleConfig(rule_type=StandardRuleType.UNIQUE_KEY)
    assert std_default.enabled is True
    std_disabled = StandardRuleConfig.model_validate({"ruleType": "unique_key", "enabled": False})
    assert std_disabled.enabled is False

    custom_default = CustomRuleConfig(name="chk", sql_expression="SELECT 1")
    assert custom_default.enabled is True
    custom_disabled = CustomRuleConfig.model_validate(
        {"name": "chk", "sqlExpression": "SELECT 1", "enabled": False}
    )
    assert custom_disabled.enabled is False


@pytest.mark.parametrize(
    ("model_cls", "payload"),
    [
        (StandardRuleConfig, {"ruleType": "unique_key", "unknownKey": 123}),
        (CustomRuleConfig, {"name": "chk", "sqlExpression": "SELECT 1", "typoField": True}),
        (
            ParityMetricConfig,
            {"column": "a", "parentColumn": "b", "unexpectedOption": "x"},
        ),
        (TableAssertionsConfig, {"enabled": True, "unknownTopLevelKey": []}),
    ],
)
def test_assertion_models_forbid_unknown_keys(model_cls, payload):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        model_cls.model_validate(payload)


def test_catalog_table_settings_variants_and_strict_rejection(tmp_path):
    from common.schemas.annotation_schema import load_table_annotation_file
    from common.schemas.table_settings_schema import _PRODUCT_ITEM_KEYS

    # Explicit tables only
    s1 = CatalogTableSettings.model_validate({"tables": ["KNA1", "T001"]})
    assert s1.get_enabled_tables() == {"kna1", "t001"}
    assert s1.get_enabled_tables(lowercase=False) == {"KNA1", "T001"}
    assert CatalogTableSettings.model_validate(s1) is s1

    # Shared tables + variants (case-insensitive variant key normalization)
    s_var = CatalogTableSettings.model_validate(
        {
            "tables": ["Shared_Dim"],
            "variants": {
                "S4": ["ACDOCA"],
                "ecc": ["BSEG"],
                "r12": ["GL_JE_LINES"],
            },
        }
    )
    assert set(s_var.variants.keys()) == {"s4", "ecc", "r12"}
    assert s_var.get_enabled_tables(version="s4") == {"shared_dim", "acdoca"}
    assert s_var.get_enabled_tables(version="S4", lowercase=False) == {"Shared_Dim", "ACDOCA"}
    assert s_var.get_enabled_tables(version="ecc") == {"shared_dim", "bseg"}
    assert s_var.get_enabled_tables() == {"shared_dim", "acdoca", "bseg", "gl_je_lines"}

    # Variants-only (empty base tables list) is valid when at least one variant declares a table
    s_var_only = CatalogTableSettings.model_validate({"variants": {"s4": ["acdoca"]}})
    assert s_var_only.get_enabled_tables("s4") == {"acdoca"}
    assert s_var_only.get_enabled_tables("ecc") == set()

    # Legacy foundation/product shapes, empty payloads, and malformed inputs raise ValidationError
    for bad_payload in (
        {},
        {"tables": []},
        {"variants": {}},
        {"variants": {"s4": []}},
        {"tables": ["t1"], "variants": {"s4": []}},
        {"tables": ["   "]},
        {"variants": {"   ": ["t1"]}},
        {"variants": {"s4": ["   "]}},
        {"tables": ["t1"], "unexpectedExtra": True},
        [{"source": {"tableName": "raw_acct"}, "target": {"tableName": "Account"}}],
        {
            "common": [{"source": {"tableName": "t001"}}],
            "s4": [{"source": {"tableName": "acdoca"}}],
        },
        {"common": {"shared_dim": {"enabled": True}}, "s4": {"s4_fact": {"enabled": True}}},
        {"Account": {"enabled": True}},
        "not_a_mapping",
        123,
    ):
        with pytest.raises(ValidationError):
            CatalogTableSettings.model_validate(bad_payload)

    # ProductTableItem explicit bigquery & filters + derived _PRODUCT_ITEM_KEYS
    assert {"bigquery", "filters", "materializationType", "materialization_type"}.issubset(
        _PRODUCT_ITEM_KEYS
    )
    item = ProductTableItem.model_validate(
        {
            "enabled": True,
            "bigquery": {"requirePartitionFilter": True},
            "filters": {"doc_cat": ["C"]},
            "customParam": 42,
        }
    )
    assert item.bigquery == {"requirePartitionFilter": True}
    assert item.filters == {"doc_cat": ["C"]}
    assert item.model_extra == {"customParam": 42}

    # Shared load_table_annotation_file helper
    ann_file = tmp_path / "orders.yaml"
    ann_file.write_text(
        "description: Orders table\nfields:\n  - name: order_id\n    description: Primary key\n",
        encoding="utf-8",
    )
    parsed_ann = load_table_annotation_file(ann_file)
    assert parsed_ann is not None
    assert parsed_ann.description == "Orders table"
    assert len(parsed_ann.fields) == 1
    assert load_table_annotation_file(tmp_path / "missing.yaml") is None


def test_table_settings_submodels_forbid_unknown_keys():
    """Verify BigQueryLabel, PartitionDetails, and ClusterDetails reject extra keys."""
    with pytest.raises(ValidationError) as label_exc:
        BigQueryLabel.model_validate({"key": "env", "value": "prod", "extraKey": "x"})
    assert label_exc.value.errors()[0]["type"] == "extra_forbidden"

    with pytest.raises(ValidationError) as canonical_part_exc:
        PartitionDetails.model_validate(
            {"column": "budat", "partitionType": "time", "extraKey": "x"}
        )
    assert canonical_part_exc.value.errors()[0]["type"] == "extra_forbidden"

    with (
        pytest.warns(DeprecationWarning, match="'partitionType' 'DATE' in partitionDetails"),
        pytest.raises(ValidationError) as legacy_part_exc,
    ):
        PartitionDetails.model_validate(
            {"column": "budat", "partitionType": "DATE", "extraKey": "x"}
        )
    assert legacy_part_exc.value.errors()[0]["type"] == "extra_forbidden"

    with pytest.warns(DeprecationWarning, match="'partitionType' 'DATE' in partitionDetails"):
        migrated_part = PartitionDetails.model_validate(
            {"column": "budat", "partition_type": "DATE", "data_type": None}
        )
    assert migrated_part.partition_type == PartitionType.TIME
    assert migrated_part.data_type == PartitionDataType.DATE

    with pytest.raises(ValidationError) as cluster_exc:
        ClusterDetails.model_validate({"columns": ["mandt"], "extraKey": "x"})
    assert cluster_exc.value.errors()[0]["type"] == "extra_forbidden"


def test_partition_pruning_model_and_compiler_validation() -> None:
    import datetime

    from common.schemas.table_settings_schema import (
        MAX_PARTITION_PRUNING_LOOKBACK_DAYS,
        MAX_PARTITION_PRUNING_LOOKBACK_HOURS,
        PartitionPruning,
        compile_partition_pruning_filter,
    )

    # Accepts valid mutually exclusive bounds and normalizes YAML date/datetime objects.
    p_days = PartitionPruning.model_validate({"lookbackDays": 90, "timeZone": "America/New_York"})
    assert p_days.lookback_days == 90
    assert p_days.time_zone == "America/New_York"

    p_min_days = PartitionPruning.model_validate({"lookbackDays": 1})
    assert p_min_days.lookback_days == 1

    p_min_hours = PartitionPruning.model_validate({"lookbackHours": 1})
    assert p_min_hours.lookback_hours == 1

    p_max_days = PartitionPruning.model_validate(
        {"lookbackDays": MAX_PARTITION_PRUNING_LOOKBACK_DAYS}
    )
    assert p_max_days.lookback_days == MAX_PARTITION_PRUNING_LOOKBACK_DAYS

    p_max_hours = PartitionPruning.model_validate(
        {"lookbackHours": MAX_PARTITION_PRUNING_LOOKBACK_HOURS}
    )
    assert p_max_hours.lookback_hours == MAX_PARTITION_PRUNING_LOOKBACK_HOURS

    p_yaml_date = PartitionPruning.model_validate({"minValue": datetime.date(2026, 1, 15)})
    assert p_yaml_date.min_value == "2026-01-15"

    p_yaml_dt_naive = PartitionPruning.model_validate(
        {"minValue": datetime.datetime(2026, 1, 15, 12, 30, 0)}
    )
    assert p_yaml_dt_naive.min_value == "2026-01-15T12:30:00"

    p_yaml_ts_utc = PartitionPruning.model_validate(
        {"minValue": datetime.datetime(2026, 1, 15, 0, 0, 0, tzinfo=datetime.UTC)}
    )
    assert p_yaml_ts_utc.min_value == "2026-01-15T00:00:00Z"

    p_int = PartitionPruning.model_validate({"minValue": 2024})
    assert p_int.min_value == 2024

    # Rejects empty/multiple bounds, unknown keys, bad bounds, bad timeZone, and timeZone+minValue.
    for bad_payload in (
        {},
        {"lookbackDays": 30, "lookbackHours": 12},
        {"lookbackDays": 30, "minValue": "2026-01-01"},
        {"lookbackHours": 12, "minValue": "2026-01-01T00:00:00Z"},
        {"minValue": "2026-01-01", "timeZone": "UTC"},
        {"lookbackDays": 0},
        {"lookbackDays": -1},
        {"lookbackDays": True},
        {"lookbackDays": MAX_PARTITION_PRUNING_LOOKBACK_DAYS + 1},
        {"lookbackHours": 0},
        {"lookbackHours": -1},
        {"lookbackHours": MAX_PARTITION_PRUNING_LOOKBACK_HOURS + 1},
        {"minValue": True},
        {"minValue": 2025.5},
        {"minValue": ""},
        {"minValue": "   "},
        {"minValue": 2**63},
        {"lookbackDays": 30, "timeZone": "Not/A_Zone"},
        {"lookbackDays": 30, "timeZone": "UTC'; DROP TABLE x --"},
        {"lookbackDays": 30, "timeZone": "Factory"},
        {"lookbackDays": 30, "timeZone": "localtime"},
        {"lookbackDays": 30, "timeZone": "posixrules"},
        {"lookbackDays": 30, "unknownKey": 1},
    ):
        with pytest.raises(ValidationError):
            PartitionPruning.model_validate(bad_payload)

    # Rejects malformed/mismatched minValue formats and incompatible timeGrain/column combos.
    date_part = PartitionDetails.model_validate(
        {"column": "budat", "partitionType": "time", "dataType": "DATE", "timeGrain": "month"}
    )
    dt_part = PartitionDetails.model_validate(
        {"column": "created_dt", "partitionType": "time", "dataType": "DATETIME"}
    )
    ts_part = PartitionDetails.model_validate(
        {"column": "created_ts", "partitionType": "time", "dataType": "TIMESTAMP"}
    )
    int_part = PartitionDetails.model_validate(
        {
            "column": "fiscal_year",
            "partitionType": "integer",
            "rangeStart": 2020,
            "rangeEnd": 2030,
            "rangeInterval": 1,
        }
    )

    assert compile_partition_pruning_filter(
        PartitionPruning.model_validate({"lookbackDays": 60, "timeZone": "Europe/Berlin"}),
        date_part,
    ) == ("`budat` >= DATE_TRUNC(DATE_SUB(CURRENT_DATE('Europe/Berlin'), INTERVAL 60 DAY), MONTH)")
    assert compile_partition_pruning_filter(
        PartitionPruning.model_validate({"minValue": "2026-01-01"}),
        dt_part,
    ) == ("`created_dt` >= DATETIME '2026-01-01'")
    assert compile_partition_pruning_filter(
        PartitionPruning.model_validate({"minValue": "2026-01-01 12:30:00+02:00"}),
        ts_part,
    ) == ("`created_ts` >= TIMESTAMP '2026-01-01 12:30:00+02:00'")
    assert (
        compile_partition_pruning_filter(
            PartitionPruning.model_validate({"minValue": 2024}),
            int_part,
        )
        == "`fiscal_year` >= 2024"
    )

    for bad_pruning, part in (
        ({"minValue": "2025-02-30"}, date_part),
        ({"minValue": "2026-01-01T00:00:00Z"}, date_part),
        ({"minValue": 20260101}, date_part),
        ({"minValue": "2026-01-01' OR 1=1 --"}, date_part),
        ({"lookbackHours": 24}, date_part),
        ({"minValue": "2026-01-01T00:00:00Z"}, dt_part),
        ({"minValue": "2025-02-30T00:00:00"}, dt_part),
        ({"minValue": "2026-01-01"}, ts_part),
        ({"minValue": "2026-01-01T00:00:00"}, ts_part),
        ({"minValue": "2026-01-01T00:00:00+14:01"}, ts_part),
        ({"minValue": "2025-02-29T00:00:00Z"}, ts_part),
        ({"lookbackDays": 30, "timeZone": "UTC"}, ts_part),
        ({"minValue": "2024"}, int_part),
        ({"lookbackDays": 30}, int_part),
        (
            {"lookbackDays": 30},
            PartitionDetails.model_validate(
                {
                    "column": "budat",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "hour",
                }
            ),
        ),
    ):
        with pytest.raises(ValueError):
            compile_partition_pruning_filter(PartitionPruning.model_validate(bad_pruning), part)


def test_unique_key_prune_partition_conflict_with_partition_pruning() -> None:
    from cortex.schemas.sap_foundation_schemas import SapFoundationTableItem

    from common.schemas.table_settings_schema import merge_product_table_maps

    part = {"column": "budat", "partitionType": "time", "dataType": "DATE"}
    pruned_uk_assertions = {
        "enabled": True,
        "standardRules": [
            {"ruleType": "unique_key", "columns": ["id"], "prunePartition": True},
        ],
    }
    unpruned_uk_assertions = {
        "enabled": True,
        "standardRules": [
            {"ruleType": "unique_key", "columns": ["id"], "prunePartition": False},
            {"ruleType": "non_null", "columns": ["id"], "prunePartition": True},
        ],
    }

    # Rejected directly on ProductTableItem when active unique_key has prunePartition: true.
    with pytest.raises(ValidationError, match="prunePartition: true"):
        ProductTableItem.model_validate(
            {
                "materializationType": "incremental",
                "partitionDetails": part,
                "partitionPruning": {"minValue": "2026-01-01"},
                "assertions": pruned_uk_assertions,
            }
        )

    # Allowed when unique_key has prunePartition: false (other rules may set prunePartition: true).
    ok_prod = ProductTableItem.model_validate(
        {
            "materializationType": "incremental",
            "partitionDetails": part,
            "partitionPruning": {"minValue": "2026-01-01"},
            "assertions": unpruned_uk_assertions,
        }
    )
    assert ok_prod.partition_pruning is not None
    assert ok_prod.partition_pruning.min_value == "2026-01-01"

    # Rejected on sparse merge when default has pruned unique_key and override adds pruning.
    def_with_pruned_uk = ProductTableItem.model_validate(
        {
            "materializationType": "incremental",
            "partitionDetails": part,
            "assertions": pruned_uk_assertions,
        }
    )
    over_pruning = ProductTableItem.model_validate({"partitionPruning": {"lookbackDays": 30}})
    with pytest.raises(ValueError, match="prunePartition: true"):
        merge_product_table_maps({"journal": def_with_pruned_uk}, {"journal": over_pruning})

    # Rejected on override-only entries in merge_product_table_maps too (missing partitionDetails
    # or unique_key conflict).
    with pytest.raises(ValueError, match="partitionDetails"):
        merge_product_table_maps(
            {"other": ProductTableItem.model_validate({})},
            {"new_tbl": over_pruning},
        )
    with pytest.raises(ValueError, match="partitionDetails"):
        merge_product_table_maps({}, {"new_tbl": over_pruning})
    override_only_conflict = ProductTableItem.model_construct(
        materialization_type=MaterializationType.INCREMENTAL,
        partition_details=PartitionDetails.model_validate(part),
        partition_pruning=ok_prod.partition_pruning,
        assertions=def_with_pruned_uk.assertions,
    )
    with pytest.raises(ValueError, match="prunePartition: true"):
        merge_product_table_maps(
            {"other": ProductTableItem.model_validate({})},
            {"new_tbl": override_only_conflict},
        )

    # Rejected on foundation items (both target.assertions and item-level assertions).
    for foundation_payload in (
        {
            "source": {"tableName": "ACDOCA", "isCdc": True},
            "target": {
                "tableName": "acdoca",
                "partitionDetails": part,
                "partitionPruning": {"minValue": "2026-01-01"},
                "assertions": pruned_uk_assertions,
            },
        },
        {
            "source": {"tableName": "ACDOCA", "isCdc": True},
            "assertions": pruned_uk_assertions,
            "target": {
                "tableName": "acdoca",
                "partitionDetails": part,
                "partitionPruning": {"minValue": "2026-01-01"},
            },
        },
    ):
        with pytest.raises(ValidationError, match="prunePartition: true"):
            SapFoundationTableItem.model_validate(foundation_payload)


def test_declarative_lookback_minutes_schema_and_sparse_merge() -> None:
    from cortex.schemas.sap_foundation_schemas import SapFoundationTableItem

    from common.schemas.table_settings_schema import (
        MAX_LOOKBACK_MINUTES,
        merge_product_table_maps,
    )

    assert MAX_LOOKBACK_MINUTES == 5_259_600

    # Any integer within [0, MAX_LOOKBACK_MINUTES] is accepted.
    for val in (0, 30, 1440, 600_000, MAX_LOOKBACK_MINUTES):
        p_item = ProductTableItem.model_validate({"lookbackMinutes": val})
        assert p_item.lookback_minutes == val
        f_item = SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "isCdc": True},
                "target": {"tableName": "acdoca", "lookbackMinutes": val},
            }
        )
        assert f_item.target.lookback_minutes == val

    # Rejects bool, negative, >10-year cap, float, and string values.
    for bad in (True, False, -1, MAX_LOOKBACK_MINUTES + 1, 1.5, "30"):
        with pytest.raises(ValidationError, match="lookbackMinutes"):
            ProductTableItem.model_validate({"lookbackMinutes": bad})
        with pytest.raises(ValidationError, match="lookbackMinutes"):
            SapFoundationTableItem.model_validate(
                {
                    "source": {"tableName": "ACDOCA", "isCdc": True},
                    "target": {"tableName": "acdoca", "lookbackMinutes": bad},
                }
            )

    # Rejects misplaced lookbackMinutes on foundation root/source and non-CDC foundations.
    with pytest.raises(ValidationError, match=r"target\.lookbackMinutes"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "isCdc": True},
                "lookbackMinutes": 60,
                "target": {"tableName": "acdoca"},
            }
        )
    with pytest.raises(ValidationError, match="CDC foundation"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "T001", "isCdc": False},
                "target": {"tableName": "t001", "lookbackMinutes": 60},
            }
        )

    # Rejects non-incremental product items; clears inherited lookbackMinutes on table switch.
    with pytest.raises(ValidationError, match="incremental"):
        ProductTableItem.model_validate({"materializationType": "table", "lookbackMinutes": 60})

    default_inc = ProductTableItem.model_validate(
        {"materializationType": "incremental", "lookbackMinutes": 1440}
    )
    switched = merge_product_table_maps(
        {"journal": default_inc},
        {"journal": ProductTableItem.model_validate({"materializationType": "table"})},
    )
    assert switched["journal"].lookback_minutes is None

    overridden = merge_product_table_maps(
        {"journal": default_inc},
        {"journal": ProductTableItem.model_validate({"lookbackMinutes": 60})},
    )
    assert overridden["journal"].lookback_minutes == 60


def test_foundation_partition_pruning_schema_validation() -> None:
    from cortex.schemas.sap_foundation_schemas import SapFoundationTableItem
    from cortex.schemas.sfdc_schemas import SfdcFoundationTableConfig

    valid = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "ACDOCA", "isCdc": True},
            "target": {
                "tableName": "acdoca",
                "partitionDetails": {
                    "column": "budat",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "month",
                },
                "partitionPruning": {"lookbackDays": 365},
            },
        }
    )
    assert valid.target.partition_pruning is not None
    assert valid.target.partition_pruning.lookback_days == 365

    valid_sfdc = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Opportunity", "isCdc": True},
            "target": {
                "tableName": "opportunity",
                "partitionDetails": {
                    "column": "CreatedDate",
                    "partitionType": "time",
                    "dataType": "TIMESTAMP",
                },
                "partitionPruning": {"lookbackHours": 720},
            },
        }
    )
    assert valid_sfdc.target.partition_pruning is not None
    assert valid_sfdc.target.partition_pruning.lookback_hours == 720

    # Misplaced on root or source -> rejected with placement hint.
    with pytest.raises(ValidationError, match=r"target\.partitionPruning"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA"},
                "partitionPruning": {"lookbackDays": 30},
                "target": {"tableName": "acdoca"},
            }
        )
    with pytest.raises(ValidationError, match=r"target\.partitionPruning"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "partition_pruning": {"lookbackDays": 30}},
                "target": {"tableName": "acdoca"},
            }
        )

    # Legacy target.updatePartitionFilter is rejected on foundation targets (extra="forbid").
    with pytest.raises(ValidationError) as extra_exc:
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "isCdc": True},
                "target": {
                    "tableName": "acdoca",
                    "partitionDetails": {
                        "column": "budat",
                        "partitionType": "time",
                        "dataType": "DATE",
                    },
                    "updatePartitionFilter": "budat >= DATE '2026-01-01'",
                },
            }
        )
    assert extra_exc.value.errors()[0]["type"] == "extra_forbidden"

    # Unpartitioned foundation target or missing dataType -> rejected.
    with pytest.raises(ValidationError, match="partitionDetails"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "isCdc": True},
                "target": {
                    "tableName": "acdoca",
                    "partitionPruning": {"lookbackDays": 30},
                },
            }
        )
    with pytest.raises(ValidationError, match="dataType"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "isCdc": True},
                "target": {
                    "tableName": "acdoca",
                    "partitionDetails": {"column": "budat", "partitionType": "time"},
                    "partitionPruning": {"lookbackDays": 30},
                },
            }
        )

    # Non-CDC or sourceless foundation -> rejected.
    with pytest.raises(ValidationError, match="CDC foundation"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "T001", "isCdc": False},
                "target": {
                    "tableName": "t001",
                    "partitionDetails": {
                        "column": "budat",
                        "partitionType": "time",
                        "dataType": "DATE",
                    },
                    "partitionPruning": {"lookbackDays": 30},
                },
            }
        )
    with pytest.raises(ValidationError, match="CDC foundation"):
        SapFoundationTableItem.model_validate(
            {
                "target": {
                    "tableName": "acdoca",
                    "partitionDetails": {
                        "column": "budat",
                        "partitionType": "time",
                        "dataType": "DATE",
                    },
                    "partitionPruning": {"lookbackDays": 30},
                }
            }
        )


def test_product_table_item_partition_pruning_and_legacy_deprecation() -> None:
    part = {"column": "budat", "partitionType": "time", "dataType": "DATE"}

    # Declarative partitionPruning is validated cleanly with partitionDetails.
    item = ProductTableItem.model_validate(
        {
            "materializationType": "incremental",
            "partitionDetails": part,
            "partitionPruning": {"lookbackDays": 90, "timeZone": "UTC"},
        }
    )
    assert item.partition_pruning is not None
    assert item.partition_pruning.lookback_days == 90

    # Misplaced partitionPruning inside bigquery -> rejected.
    with pytest.raises(ValidationError, match="directly at the table item root"):
        ProductTableItem.model_validate(
            {
                "partitionDetails": part,
                "bigquery": {"partitionPruning": {"lookbackDays": 30}},
            }
        )

    # Legacy bigquery.updatePartitionFilter emits deprecation warning (removal 8.0) and stays
    # untouched as a 7.0 pass-through.
    with pytest.warns(DeprecationWarning, match="bigquery.updatePartitionFilter"):
        legacy = ProductTableItem.model_validate(
            {
                "partitionDetails": part,
                "bigquery": {
                    "requirePartitionFilter": True,
                    "updatePartitionFilter": "budat >= DATE '2026-01-01'",
                },
            }
        )
    assert legacy.partition_pruning is None
    assert legacy.bigquery == {
        "requirePartitionFilter": True,
        "updatePartitionFilter": "budat >= DATE '2026-01-01'",
    }

    # Combining declarative partitionPruning with legacy bigquery.updatePartitionFilter is rejected.
    with pytest.raises(ValidationError, match="Cannot combine 'partitionPruning'"):
        ProductTableItem.model_validate(
            {
                "partitionDetails": part,
                "partitionPruning": {"lookbackDays": 30},
                "bigquery": {"updatePartitionFilter": "budat >= DATE '2026-01-01'"},
            }
        )

    # Explicit non-incremental materialization rejects partitionPruning.
    for mt in ("table", "view"):
        with pytest.raises(ValidationError, match="incremental"):
            ProductTableItem.model_validate(
                {
                    "materializationType": mt,
                    "partitionDetails": part,
                    "partitionPruning": {"lookbackDays": 30},
                }
            )

    # Time partition without dataType or explicit partitionDetails: null is rejected.
    with pytest.raises(ValidationError, match="dataType"):
        ProductTableItem.model_validate(
            {
                "partitionDetails": {"column": "budat", "partitionType": "time"},
                "partitionPruning": {"lookbackDays": 30},
            }
        )
    with pytest.raises(ValidationError, match="partitionDetails"):
        ProductTableItem.model_validate(
            {
                "partitionDetails": None,
                "partitionPruning": {"lookbackDays": 30},
            }
        )


def test_merge_product_table_maps_reconciles_partition_pruning_overrides() -> None:
    from common.schemas.table_settings_schema import merge_product_table_maps

    part = {"column": "budat", "partitionType": "time", "dataType": "DATE", "timeGrain": "month"}
    default_item = ProductTableItem.model_validate(
        {
            "materializationType": "incremental",
            "partitionDetails": part,
            "partitionPruning": {"lookbackDays": 30},
            "bigquery": {"requirePartitionFilter": True},
        }
    )

    # Sparse override updates partitionPruning while inheriting partitionDetails and bigquery.
    override_pruning = ProductTableItem.model_validate({"partitionPruning": {"lookbackDays": 90}})
    merged = merge_product_table_maps({"journal": default_item}, {"journal": override_pruning})
    assert merged["journal"].partition_pruning is not None
    assert merged["journal"].partition_pruning.lookback_days == 90
    assert merged["journal"].bigquery == {"requirePartitionFilter": True}

    # Explicit null clears inherited partitionPruning while preserving bigquery.
    clear_override = ProductTableItem.model_validate({"partitionPruning": None})
    cleared = merge_product_table_maps({"journal": default_item}, {"journal": clear_override})
    assert cleared["journal"].partition_pruning is None
    assert cleared["journal"].bigquery == {"requirePartitionFilter": True}

    # Switching materializationType to table or view clears inherited partitionPruning cleanly,
    # while explicitly requesting partitionPruning on table/view fails.
    for mt in ("table", "view"):
        switched = merge_product_table_maps(
            {"journal": default_item},
            {"journal": ProductTableItem.model_validate({"materializationType": mt})},
        )
        assert switched["journal"].materialization_type.value == mt
        assert switched["journal"].partition_pruning is None

    # Incompatible bound against inherited partitionDetails (lookbackHours on DATE) fails merge.
    bad_hours_override = ProductTableItem.model_validate(
        {"partitionPruning": {"lookbackHours": 24}}
    )
    with pytest.raises(ValueError, match="lookbackHours"):
        merge_product_table_maps({"journal": default_item}, {"journal": bad_hours_override})

    # Unpartitioned default fails during merge when override requests partitionPruning.
    unpart_default = ProductTableItem.model_validate({"materializationType": "incremental"})
    with pytest.raises(ValueError, match="partitionDetails"):
        merge_product_table_maps({"journal": unpart_default}, {"journal": override_pruning})

    # Combining inherited partitionPruning with legacy bigquery.updatePartitionFilter fails.
    with pytest.warns(DeprecationWarning, match="bigquery.updatePartitionFilter"):
        legacy_override = ProductTableItem.model_validate(
            {"bigquery": {"updatePartitionFilter": "budat >= DATE '2026-01-01'"}}
        )
    with pytest.raises(ValueError, match="cannot combine 'partitionPruning'"):
        merge_product_table_maps({"journal": default_item}, {"journal": legacy_override})

    # Rolling window <= lookbackMinutes fails on direct models and across sparse merges.
    ts_part = {"column": "created_ts", "partitionType": "time", "dataType": "TIMESTAMP"}
    for bad_prod_payload in (
        {
            "partitionDetails": part,
            "partitionPruning": {"lookbackDays": 1},
            "lookbackMinutes": 1440,
        },
        {
            "partitionDetails": part,
            "partitionPruning": {"lookbackDays": 1},
            "lookbackMinutes": 2880,
        },
        {
            "partitionDetails": ts_part,
            "partitionPruning": {"lookbackHours": 1},
            "lookbackMinutes": 60,
        },
    ):
        with pytest.raises(ValidationError, match="must strictly exceed"):
            ProductTableItem.model_validate(bad_prod_payload)

    # Strictly wider rolling window and static minValue with any lookbackMinutes are accepted.
    assert (
        ProductTableItem.model_validate(
            {
                "partitionDetails": part,
                "partitionPruning": {"lookbackDays": 2},
                "lookbackMinutes": 1440,
            }
        ).lookback_minutes
        == 1440
    )
    assert (
        ProductTableItem.model_validate(
            {
                "partitionDetails": part,
                "partitionPruning": {"minValue": "2026-01-01"},
                "lookbackMinutes": 2880,
            }
        ).lookback_minutes
        == 2880
    )

    from cortex.schemas.sap_foundation_schemas import SapFoundationTableItem
    from cortex.schemas.sfdc_schemas import SfdcFoundationTableConfig

    with pytest.raises(ValidationError, match="must strictly exceed"):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "ACDOCA", "isCdc": True},
                "target": {
                    "tableName": "acdoca",
                    "partitionDetails": part,
                    "partitionPruning": {"lookbackDays": 1},
                    "lookbackMinutes": 2880,
                },
            }
        )
    with pytest.raises(ValidationError, match="must strictly exceed"):
        SfdcFoundationTableConfig.model_validate(
            {
                "source": {"tableName": "Case", "isCdc": True},
                "target": {
                    "tableName": "case",
                    "partitionDetails": ts_part,
                    "partitionPruning": {"lookbackHours": 1},
                    "lookbackMinutes": 60,
                },
            }
        )

    # Sparse merge rejects rolling window <= inherited or overridden lookbackMinutes.
    wide_lb_default = ProductTableItem.model_validate(
        {
            "materializationType": "incremental",
            "partitionDetails": part,
            "lookbackMinutes": 2880,
        }
    )
    narrow_pruning_override = ProductTableItem.model_validate(
        {"partitionPruning": {"lookbackDays": 1}}
    )
    with pytest.raises(ValueError, match="must strictly exceed"):
        merge_product_table_maps(
            {"journal": wide_lb_default},
            {"journal": narrow_pruning_override},
        )

    # Untouched default entries are validated both when override_map is empty and when overrides
    # touch other tables.
    unpart_pruning_default = ProductTableItem.model_validate(
        {"partitionPruning": {"lookbackDays": 30}}
    )
    with pytest.raises(ValueError, match=r"Table 'journal'.*partitionDetails"):
        merge_product_table_maps({"journal": unpart_pruning_default}, {})
    with pytest.raises(ValueError, match=r"Table 'journal'.*partitionDetails"):
        merge_product_table_maps(
            {"journal": unpart_pruning_default, "other": default_item},
            {"other": ProductTableItem.model_validate({"lookbackMinutes": 60})},
        )
