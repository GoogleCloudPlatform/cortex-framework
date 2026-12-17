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

"""Unit tests for assertion_resolver helper module."""

import pathlib

import pytest

from common.builders.assertion_resolver import (
    BlockingAssertions,
    SeverityPolicy,
    blocking_assertion_names,
    escape_sql_string_literal,
    record_blocking_assertions,
    resolve_custom_rule,
    resolve_standard_rule,
    resolve_table_assertions,
    substitute_template_params,
)
from common.errors import CortexConfigError
from common.schemas.assertion_schema import (
    CustomRuleConfig,
    StandardRuleConfig,
    TableAssertionsConfig,
)
from common.schemas.enums import ConfigModuleCategory, StandardRuleType

# A customer that has not opted into severities at all.
NO_SEVERITIES = SeverityPolicy()
# A customer that declared the vocabulary shipped in config.yaml.example.
P_SEVERITIES = SeverityPolicy(vocabulary=("P0", "P1", "P2"), default="P1")


def test_resolve_table_assertions_none():
    assert resolve_table_assertions(None, "mod", "my_table", None, NO_SEVERITIES) is None


def test_resolve_table_assertions_disabled():
    config = TableAssertionsConfig(enabled=False)
    resolved = resolve_table_assertions(config, "mod", "my_table", None, NO_SEVERITIES)
    assert resolved == {"enabled": False}


def test_resolve_standard_rule_camel_case():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.RANGE,
        columns=["net_amount"],
        min_value=0,
        max_value=1000,
        lookback_days=5,
        prune_partition=False,
        blocking=True,
        severity="P0",
    )
    dumped = resolve_standard_rule(rule, "mod", "invoices", P_SEVERITIES)
    assert dumped["ruleType"] == "range"
    assert dumped["columns"] == ["net_amount"]
    assert dumped["minValue"] == 0
    assert dumped["maxValue"] == 1000
    assert dumped["lookbackDays"] == 5
    assert dumped["prunePartition"] is False
    assert dumped["blocking"] is True
    assert dumped["severity"] == "P0"
    assert dumped["assertionName"] == "mod_invoices_assert_range_net_amount"


def test_resolve_standard_rule_foreign_key():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY,
        columns=["customer_id"],
        parent_table="customers",
        parent_columns=["id"],
    )
    dumped = resolve_standard_rule(rule, "mod", "orders", NO_SEVERITIES)
    assert dumped["ruleType"] == "foreign_key"
    assert dumped["parentTable"] == "customers"
    assert dumped["parentColumns"] == ["id"]
    assert dumped["assertionName"] == "mod_orders_assert_foreign_key_customer_id_to_customers"


def test_resolve_custom_rule_inline_sql():
    rule = CustomRuleConfig(
        name="zero_balance",
        sql_expression="SELECT * FROM ${self()} WHERE balance != 0",
        blocking=True,
        severity="P0",
        tags=["finance"],
    )
    resolved = resolve_custom_rule(rule, "mod", "gl_items", pathlib.Path.cwd(), P_SEVERITIES)
    assert resolved["name"] == "zero_balance"
    assert resolved["sqlExpression"] == "SELECT * FROM ${self()} WHERE balance != 0"
    assert resolved["blocking"] is True
    assert resolved["severity"] == "P0"
    assert resolved["tags"] == ["finance"]


def test_resolve_custom_rule_template_file_substitution(tmp_path):
    template_file = tmp_path / "assertions" / "check_balance.sql"
    template_file.parent.mkdir(parents=True)
    template_file.write_text(
        "SELECT account, SUM(amt) FROM ${self()} "
        "WHERE active = ${is_active} AND amt > ${threshold} AND code IN (${allowed_codes}) "
        "GROUP BY 1 HAVING ABS(SUM(amt)) > {{ tolerance }}",
        encoding="utf-8",
    )

    rule = CustomRuleConfig(
        name="balance_tie_out",
        template_file="assertions/check_balance.sql",
        params={
            "is_active": True,
            "threshold": 100.5,
            "allowed_codes": ["A", "B"],
            "tolerance": 0.01,
        },
        blocking=True,
        severity="P1",
    )

    resolved = resolve_custom_rule(rule, "mod", "gl_lines", tmp_path, P_SEVERITIES)
    assert resolved["name"] == "balance_tie_out"
    assert resolved["blocking"] is True
    assert resolved["severity"] == "P1"
    assert "templateFile" not in resolved
    assert "params" not in resolved
    assert "${self()}" in resolved["sqlExpression"]
    assert "active = TRUE" in resolved["sqlExpression"]
    assert "amt > 100.5" in resolved["sqlExpression"]
    assert "code IN ('A', 'B')" in resolved["sqlExpression"]
    assert "ABS(SUM(amt)) > 0.01" in resolved["sqlExpression"]


def test_escape_sql_string_literal_escapes_quotes():
    assert escape_sql_string_literal("O'Brien") == "O\\'Brien"


def test_escape_sql_string_literal_escapes_backslashes_before_quotes():
    # A literal backslash followed by a literal apostrophe. Escaping quotes
    # first would produce "\\\\'" and corrupt the value.
    assert escape_sql_string_literal("\\'") == "\\\\\\'"
    assert escape_sql_string_literal("C:\\temp") == "C:\\\\temp"


def test_escape_sql_string_literal_escapes_line_breaks():
    assert escape_sql_string_literal("a\nb\rc") == "a\\nb\\rc"


def test_escape_sql_string_literal_leaves_plain_values_untouched():
    assert escape_sql_string_literal("ACTIVE") == "ACTIVE"


def test_substitute_template_params_escapes_quotes_in_list_values():
    rendered = substitute_template_params(
        "SELECT * FROM t WHERE owner NOT IN (${owners})",
        {"owners": ["O'Brien", "Smith"]},
        "owner_check",
        "assertions/owner_check.sql",
    )
    assert rendered == "SELECT * FROM t WHERE owner NOT IN ('O\\'Brien', 'Smith')"


def test_substitute_template_params_leaves_scalar_strings_unquoted():
    # Scalars are SQL fragments/identifiers by design; the template owns the quoting.
    rendered = substitute_template_params(
        "SELECT * FROM t WHERE ${column} IS NULL",
        {"column": "order_id"},
        "null_check",
        "assertions/null_check.sql",
    )
    assert rendered == "SELECT * FROM t WHERE order_id IS NULL"


def test_resolve_custom_rule_missing_template_file(tmp_path):
    rule = CustomRuleConfig(
        name="missing_check",
        template_file="assertions/nonexistent.sql",
        params={},
    )
    with pytest.raises(CortexConfigError, match="Custom assertion template file.*not found"):
        resolve_custom_rule(rule, "mod", "my_table", tmp_path, NO_SEVERITIES)


def test_resolve_custom_rule_missing_parameters(tmp_path):
    template_file = tmp_path / "check.sql"
    template_file.write_text("SELECT * FROM ${self()} WHERE amt > ${threshold}", encoding="utf-8")

    rule = CustomRuleConfig(
        name="threshold_check",
        template_file="check.sql",
        params={},
    )
    with pytest.raises(CortexConfigError, match="Missing required parameter.*threshold"):
        resolve_custom_rule(rule, "mod", "my_table", tmp_path, NO_SEVERITIES)


def test_resolve_table_assertions_complete(tmp_path):
    template_file = tmp_path / "rules" / "rule.sql"
    template_file.parent.mkdir(parents=True)
    template_file.write_text("SELECT * FROM ${self()} WHERE diff > ${diff}", encoding="utf-8")

    assertions_config = TableAssertionsConfig(
        enabled=True,
        lookback_days=7,
        standard_rules=[
            StandardRuleConfig(
                rule_type=StandardRuleType.NON_NULL,
                columns=["id"],
            )
        ],
        custom_rules=[
            CustomRuleConfig(
                name="diff_check",
                template_file="rules/rule.sql",
                params={"diff": 5},
            )
        ],
    )

    resolved = resolve_table_assertions(assertions_config, "mod", "orders", tmp_path, NO_SEVERITIES)
    assert resolved["enabled"] is True
    assert resolved["lookbackDays"] == 7
    assert len(resolved["standardRules"]) == 1
    assert resolved["standardRules"][0]["ruleType"] == "non_null"
    assert resolved["standardRules"][0]["columns"] == ["id"]
    assert len(resolved["customRules"]) == 1
    assert resolved["customRules"][0]["name"] == "diff_check"
    assert "diff > 5" in resolved["customRules"][0]["sqlExpression"]


def test_resolve_custom_rule_candidate_directories_fallback(tmp_path):
    dir1 = tmp_path / "module"
    dir2 = tmp_path / "config"
    dir1.mkdir()
    dir2.mkdir()

    template_file = dir2 / "assertions" / "check.sql"
    template_file.parent.mkdir(parents=True)
    template_file.write_text("SELECT * FROM ${self()} WHERE count > ${max}", encoding="utf-8")

    rule = CustomRuleConfig(
        name="fallback_check",
        template_file="assertions/check.sql",
        params={"max": 10},
    )

    resolved = resolve_custom_rule(rule, "mod", "orders", [dir1, dir2], NO_SEVERITIES)
    assert resolved["name"] == "fallback_check"
    assert "count > 10" in resolved["sqlExpression"]


def test_get_assertion_action_name():
    from common.builders.assertion_resolver import get_assertion_action_name

    assert (
        get_assertion_action_name("sap_customers", "customers", "unique_key")
        == "sap_customers_customers_assert_unique_key"
    )
    assert (
        get_assertion_action_name("sap_orders", "orders", "check_balance")
        == "sap_orders_orders_assert_check_balance"
    )
    assert (
        get_assertion_action_name("mod", "my-table.v1", "foreign-key")
        == "mod_my_table_v1_assert_foreign_key"
    )


def test_standard_rule_resolved_name_is_derived_from_config():
    non_null = StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["mandt", "vbeln"])
    assert non_null.resolved_name == "non_null_mandt_vbeln"

    single = StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["invoice_id"])
    assert single.resolved_name == "non_null_invoice_id"

    ranged = StandardRuleConfig(
        rule_type=StandardRuleType.RANGE, columns=["amount"], min_value=0, max_value=10
    )
    assert ranged.resolved_name == "range_amount"

    accepted = StandardRuleConfig(
        rule_type=StandardRuleType.ACCEPTED_VALUES, columns=["status"], allowed_values=["A"]
    )
    assert accepted.resolved_name == "accepted_values_status"

    foreign = StandardRuleConfig(
        rule_type=StandardRuleType.FOREIGN_KEY, columns=["order_id"], parent_table="orders"
    )
    assert foreign.resolved_name == "foreign_key_order_id_to_orders"


def test_standard_rule_resolved_name_bare_for_inherited_unique_key():
    """Columns inherited from the model at compile time are unknown to the builder.

    The derived suffix must therefore not depend on them, so that the name Python
    registers as a dependency matches the one assertion_helper.js creates.
    """
    rule = StandardRuleConfig(rule_type=StandardRuleType.UNIQUE_KEY)
    assert rule.resolved_name == "unique_key"


def test_standard_rule_explicit_name_overrides_derivation():
    rule = StandardRuleConfig(
        rule_type=StandardRuleType.NON_NULL, columns=["invoice_id"], name="invoice_id_present"
    )
    assert rule.resolved_name == "invoice_id_present"


def test_assertion_names_are_stable_when_rules_are_reordered():
    first = StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["id"], blocking=True)
    second = StandardRuleConfig(
        rule_type=StandardRuleType.RANGE, columns=["price"], min_value=0, blocking=True
    )
    policy = NO_SEVERITIES

    def names(config: TableAssertionsConfig) -> list[str]:
        resolved = resolve_table_assertions(config, "mod", "orders", None, policy)
        assert resolved is not None
        return sorted(rule["assertionName"] for rule in resolved["standardRules"])

    original = TableAssertionsConfig(standard_rules=[first, second])
    reordered = TableAssertionsConfig(standard_rules=[second, first])

    assert names(original) == names(reordered)


# --- SeverityPolicy Tests ---


def test_severity_policy_from_data_config_unconfigured():
    from common.schemas.config_schema import DataConfig

    data_config = DataConfig.model_validate({"bigQueryLocation": "US", "modules": {}})
    policy = SeverityPolicy.from_data_config(data_config)
    assert policy.configured is False
    assert policy.vocabulary == ()
    assert policy.default is None


def test_severity_policy_from_data_config_configured():
    from common.schemas.config_schema import DataConfig

    data_config = DataConfig.model_validate(
        {
            "bigQueryLocation": "US",
            "modules": {},
            "assertionSeverities": ["blocker", "minor"],
            "defaultAssertionSeverity": "minor",
        }
    )
    policy = SeverityPolicy.from_data_config(data_config)
    assert policy.configured is True
    assert policy.vocabulary == ("blocker", "minor")
    assert policy.default == "minor"


def test_severity_policy_unconfigured_returns_none_for_silent_rule():
    assert NO_SEVERITIES.resolve(None, "non_null_id", "orders") is None


def test_severity_policy_unconfigured_rejects_declared_severity():
    """A rule may not declare a severity the customer never defined."""
    with pytest.raises(CortexConfigError, match="no severity vocabulary is configured"):
        NO_SEVERITIES.resolve("P0", "non_null_id", "orders")


def test_severity_policy_applies_default_when_rule_omits_severity():
    assert P_SEVERITIES.resolve(None, "non_null_id", "orders") == "P1"


def test_severity_policy_accepts_declared_member_of_vocabulary():
    assert P_SEVERITIES.resolve("P2", "non_null_id", "orders") == "P2"


def test_severity_policy_rejects_value_outside_vocabulary():
    with pytest.raises(CortexConfigError, match="not in the configured vocabulary"):
        P_SEVERITIES.resolve("P9", "non_null_id", "orders")


def test_severity_policy_is_case_sensitive():
    """Values are emitted as Dataform tags verbatim, so 'p0' is not 'P0'."""
    with pytest.raises(CortexConfigError, match="not in the configured vocabulary"):
        P_SEVERITIES.resolve("p0", "non_null_id", "orders")


def test_resolve_standard_rule_applies_default_severity():
    rule = StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["id"])
    dumped = resolve_standard_rule(rule, "mod", "orders", P_SEVERITIES)
    assert dumped["severity"] == "P1"


def test_resolve_standard_rule_omits_severity_when_unconfigured():
    rule = StandardRuleConfig(rule_type=StandardRuleType.NON_NULL, columns=["id"])
    dumped = resolve_standard_rule(rule, "mod", "orders", NO_SEVERITIES)
    assert "severity" not in dumped


def test_resolve_custom_rule_omits_severity_when_unconfigured():
    rule = CustomRuleConfig(name="zero_balance", sql_expression="SELECT 1")
    resolved = resolve_custom_rule(rule, "mod", "gl_items", None, NO_SEVERITIES)
    assert "severity" not in resolved


def test_shared_sap_assertion_templates_resolve_and_render():
    from common.builders.assertion_resolver import build_assertion_search_dirs
    from common.builders.sap_product_builder import SapProductBuilder

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    cortex_root = repo_root / "src" / "data_modules" / "cortex"
    annotations_dir = cortex_root / "sap" / "products" / "universal_journal" / "annotations"
    search_dirs = build_assertion_search_dirs(
        annotations_dir=annotations_dir,
        base_dir=repo_root,
        shared_assertion_dirs=SapProductBuilder.get_shared_assertion_dirs(),
        namespace_root=cortex_root,
    )

    template_cases = [
        (
            "iso_domain_compliance.sql",
            {
                "reference_table": "t006",
                "client_col": "client_mandt",
                "entity_key_col": "material_number_matnr",
                "domain_col": "base_unit_of_measure_meins",
                "ref_client_col": "mandt",
                "ref_key_col": "msehi",
                "ref_iso_col": "isocode",
            },
        ),
        (
            "master_text_coverage.sql",
            {
                "text_table": "makt",
                "client_col": "client_mandt",
                "entity_key_col": "material_number_matnr",
                "deletion_flag_col": "flag_material_for_deletion_at_client_level_lvorm",
                "text_client_col": "mandt",
                "text_key_col": "matnr",
                "language_col": "spras",
                "description_col": "maktx",
                "reporting_language": "E",
                "min_coverage_ratio": 0.99,
            },
        ),
        (
            "fiscal_period_boundary_continuity.sql",
            {
                "company_code_table": "t001",
                "fiscal_variant_table": "t009",
                "client_col": "client_rclnt",
                "company_code_col": "company_code_rbukrs",
                "document_number_col": "accounting_document_number_belnr",
                "fiscal_year_col": "fiscal_year_gjahr",
                "posting_period_col": "posting_period_poper",
                "posting_date_col": "posting_date_in_the_document_budat",
                "cc_client_col": "mandt",
                "cc_company_code_col": "bukrs",
                "cc_variant_col": "periv",
                "fv_client_col": "mandt",
                "fv_variant_col": "periv",
                "fv_normal_periods_col": "anzbp",
                "fv_special_periods_col": "anzsp",
                "min_valid_date": "1990-01-01",
                "max_future_days": 365,
            },
        ),
    ]

    for template_name, params in template_cases:
        rule = CustomRuleConfig(
            name=f"test_{template_name.replace('.sql', '')}",
            template_file=template_name,
            params=params,
            blocking=True,
        )
        resolved = resolve_custom_rule(rule, "mod", "test_table", search_dirs, NO_SEVERITIES)
        assert "${self()}" in resolved["sqlExpression"]
        assert "${" not in resolved["sqlExpression"].replace("${self()}", "").replace("${ref(", "")
        assert resolved["blocking"] is True


@pytest.mark.parametrize(
    ("product", "section", "table_name", "expected_rules"),
    [
        (
            "sales_documents",
            "ecc",
            "sales_document_flow",
            {"document_flow_split_validation"},
        ),
        (
            "sales_documents",
            "s4",
            "sales_document_flow",
            {"document_flow_split_validation"},
        ),
        (
            "universal_journal",
            "s4",
            "universal_journal_entry_line_items",
            {"zero_balance_documents", "fsv_account_assignment"},
        ),
    ],
)
def test_shipped_product_local_assertion_rules_resolve(
    product, section, table_name, expected_rules
):
    """Resolves the disabled, product-local rules exactly as shipped.

    Optional rules are disabled individually (`enabled: false` per rule) so they
    can be toggled independently while still being validated at build time.
    """
    import yaml

    from common.builders.assertion_resolver import (
        build_assertion_search_dirs,
        collect_assertion_referenced_tables,
    )

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    product_dir = repo_root / "src" / "data_modules" / "cortex" / "sap" / "products" / product
    settings = yaml.safe_load((product_dir / "table_settings.default.yaml").read_text())
    manifest = yaml.safe_load((product_dir / "manifest.yaml").read_text())
    manifest_tables = manifest.get("dependencies", {}).get("sapModule", {}).get("tables", {})
    foundation_settings = yaml.safe_load(
        (
            repo_root
            / "src"
            / "data_modules"
            / "cortex"
            / "sap"
            / "foundations"
            / "sap"
            / "table_settings.default.yaml"
        ).read_text()
    )
    bound_foundation_tables = {
        item["source"]["tableName"]
        for sec in ("common", section)
        for item in foundation_settings.get(sec, [])
        if item.get("enabled", True)
    }
    allowed_tables = {
        *manifest_tables.get("common", []),
        *manifest_tables.get(section, []),
        *bound_foundation_tables,
    }
    assertions = settings[section][table_name]["assertions"]

    assert assertions["enabled"] is True
    rules = [CustomRuleConfig.model_validate(r) for r in assertions["customRules"]]
    assert {r.name for r in rules} == expected_rules
    assert all(r.enabled is False for r in rules)

    search_dirs = build_assertion_search_dirs(
        annotations_dir=product_dir / "annotations",
        base_dir=repo_root,
    )
    for rule in rules:
        # Must come from the product's own folder, not a shared directory.
        assert (product_dir / "assertions" / rule.template_file).is_file()
        resolved = resolve_custom_rule(rule, product, table_name, search_dirs, NO_SEVERITIES)
        assert "${self()}" in resolved["sqlExpression"]
        assert "${" not in resolved["sqlExpression"].replace("${self()}", "").replace("${ref(", "")
        refs = collect_assertion_referenced_tables(
            {"enabled": True, "standardRules": [], "customRules": [resolved]}
        )
        assert set(refs).issubset({t.lower() for t in allowed_tables})

    parsed_config = TableAssertionsConfig.model_validate(assertions)
    resolved_table = resolve_table_assertions(
        parsed_config, product, table_name, search_dirs, NO_SEVERITIES
    )
    assert resolved_table is not None
    assert resolved_table["customRules"] == []


def test_same_table_and_rule_in_two_modules_get_distinct_action_names():
    """Foundation prcd_elements and product prcd_elements both declaring non_null on knumv
    used to collapse onto one action name in the shared assertion dataset."""
    rule = StandardRuleConfig(ruleType="non_null", columns=["knumv"])
    foundation = resolve_standard_rule(rule, "erp_s4", "prcd_elements", NO_SEVERITIES)
    product = resolve_standard_rule(rule, "v6_sales", "prcd_elements", NO_SEVERITIES)
    assert foundation["assertionName"] == "erp_s4_prcd_elements_assert_non_null_knumv"
    assert product["assertionName"] == "v6_sales_prcd_elements_assert_non_null_knumv"
    assert foundation["assertionName"] != product["assertionName"]


def test_blocking_assertion_names_lists_blocking_rules_in_declaration_order():
    resolved = {
        "enabled": True,
        "standardRules": [
            {"assertionName": "m_t_assert_non_null_id", "blocking": True},
            {"assertionName": "m_t_assert_range_amount", "blocking": False},
        ],
        "customRules": [{"assertionName": "m_t_assert_audit", "blocking": True}],
    }
    assert blocking_assertion_names(resolved) == ["m_t_assert_non_null_id", "m_t_assert_audit"]
    assert blocking_assertion_names(None) == []
    assert blocking_assertion_names({"enabled": False}) == []
    assert blocking_assertion_names({"enabled": True, "standardRules": [], "customRules": []}) == []


def test_record_blocking_assertions_appends_one_record_per_table_with_blocking_rules() -> None:
    records: list[BlockingAssertions] = []
    blocking = {
        "enabled": True,
        "standardRules": [{"assertionName": "erp_vbak_assert_non_null_vbeln", "blocking": True}],
        "customRules": [{"assertionName": "erp_vbak_assert_audit", "blocking": True}],
    }
    audit_only = {
        "enabled": True,
        "standardRules": [{"assertionName": "erp_vbap_assert_range_netwr", "blocking": False}],
        "customRules": [],
    }
    record_blocking_assertions(records, ConfigModuleCategory.FOUNDATION, "erp", "vbak", blocking)
    record_blocking_assertions(
        records, ConfigModuleCategory.FOUNDATION, "erp", "vbap", audit_only
    )  # nothing blocks
    record_blocking_assertions(
        records, ConfigModuleCategory.PRODUCT, "sap_customers", "customers", blocking
    )

    assert records == [
        BlockingAssertions(
            ConfigModuleCategory.FOUNDATION,
            "erp",
            "vbak",
            ("erp_vbak_assert_non_null_vbeln", "erp_vbak_assert_audit"),
        ),
        BlockingAssertions(
            ConfigModuleCategory.PRODUCT,
            "sap_customers",
            "customers",
            ("erp_vbak_assert_non_null_vbeln", "erp_vbak_assert_audit"),
        ),
    ]
    assert records[0].to_json() == {
        "category": ConfigModuleCategory.FOUNDATION.value,
        "moduleId": "erp",
        "tableName": "vbak",
        "assertionNames": ["erp_vbak_assert_non_null_vbeln", "erp_vbak_assert_audit"],
    }


def test_record_blocking_assertions_is_a_no_op_without_a_collecting_list() -> None:
    record_blocking_assertions(
        None,
        ConfigModuleCategory.PRODUCT,
        "m",
        "t",
        {"enabled": True, "standardRules": [{"assertionName": "m_t_assert_x", "blocking": True}]},
    )


def test_record_blocking_assertions_rejects_non_enum_category() -> None:
    with pytest.raises(ValueError, match="Unknown module category 'catalog'"):
        record_blocking_assertions([], "catalog", "m", "t", {"enabled": True})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unknown module category 'foundation'"):
        record_blocking_assertions([], "foundation", "m", "t", {"enabled": True})  # type: ignore[arg-type]


def test_resolve_table_assertions_omits_disabled_rules_while_keeping_enabled_siblings(tmp_path):
    template_file = tmp_path / "check.sql"
    template_file.write_text("SELECT * FROM ${self()} WHERE x > ${val}", encoding="utf-8")

    config = TableAssertionsConfig(
        enabled=True,
        standard_rules=[
            StandardRuleConfig(
                rule_type=StandardRuleType.NON_NULL,
                columns=["id"],
                enabled=True,
                blocking=True,
            ),
            StandardRuleConfig(
                rule_type=StandardRuleType.UNIQUE_KEY,
                columns=["id"],
                enabled=False,
                blocking=True,
            ),
        ],
        custom_rules=[
            CustomRuleConfig(
                name="enabled_custom",
                template_file="check.sql",
                params={"val": 10},
                enabled=True,
                blocking=True,
            ),
            CustomRuleConfig(
                name="disabled_custom",
                template_file="check.sql",
                params={"val": 20},
                enabled=False,
                blocking=True,
            ),
        ],
    )

    resolved = resolve_table_assertions(config, "mod", "orders", tmp_path, NO_SEVERITIES)
    assert resolved is not None
    assert [r["assertionName"] for r in resolved["standardRules"]] == [
        "mod_orders_assert_non_null_id"
    ]
    assert "enabled" not in resolved["standardRules"][0]
    assert [r["assertionName"] for r in resolved["customRules"]] == [
        "mod_orders_assert_enabled_custom"
    ]
    assert blocking_assertion_names(resolved) == [
        "mod_orders_assert_non_null_id",
        "mod_orders_assert_enabled_custom",
    ]


def test_resolve_table_assertions_validates_disabled_rules_and_disabled_tables(tmp_path):
    template_file = tmp_path / "check.sql"
    template_file.write_text(
        'SELECT * FROM ${self()} JOIN ${ref("undeployed_ref")} WHERE x > ${val}',
        encoding="utf-8",
    )

    # 1. Missing template file on a disabled rule still fails build
    bad_template_cfg = TableAssertionsConfig(
        enabled=True,
        custom_rules=[
            CustomRuleConfig(
                name="disabled_missing_tpl",
                template_file="nonexistent.sql",
                enabled=False,
            )
        ],
    )
    with pytest.raises(CortexConfigError, match="Custom assertion template file.*not found"):
        resolve_table_assertions(bad_template_cfg, "mod", "orders", tmp_path, NO_SEVERITIES)

    # 2. Missing template parameter on a table with assertions.enabled=False still fails build
    bad_param_cfg = TableAssertionsConfig(
        enabled=False,
        custom_rules=[
            CustomRuleConfig(
                name="disabled_missing_param",
                template_file="check.sql",
                params={},
            )
        ],
    )
    with pytest.raises(CortexConfigError, match="Missing required parameter.*val"):
        resolve_table_assertions(bad_param_cfg, "mod", "orders", tmp_path, NO_SEVERITIES)

    # 3. Disabled rules are omitted from resolved output while enabled=False returns minimal dict
    disabled_rule_cfg = TableAssertionsConfig(
        enabled=True,
        custom_rules=[
            CustomRuleConfig(
                name="disabled_rule",
                template_file="check.sql",
                params={"val": 1},
                enabled=False,
            )
        ],
    )
    assert resolve_table_assertions(
        disabled_rule_cfg,
        "mod",
        "orders",
        tmp_path,
        NO_SEVERITIES,
    ) == {
        "enabled": True,
        "standardRules": [],
        "customRules": [],
    }

    disabled_table_fk_cfg = TableAssertionsConfig(
        enabled=False,
        standard_rules=[
            StandardRuleConfig(
                rule_type=StandardRuleType.FOREIGN_KEY,
                columns=["cust_id"],
                parent_table="customers",
            )
        ],
    )
    assert resolve_table_assertions(
        disabled_table_fk_cfg,
        "mod",
        "orders",
        tmp_path,
        NO_SEVERITIES,
    ) == {"enabled": False}


def test_build_assertion_search_dirs_is_source_agnostic(tmp_path):
    import warnings

    from common.builders.assertion_resolver import build_assertion_search_dirs

    tmp_root = tmp_path.resolve()
    ns_root = tmp_root / "src" / "data_modules" / "acme"
    annotations_dir = ns_root / "sfdc" / "products" / "opportunities" / "annotations"
    shared_dir = tmp_root / "src" / "data_modules" / "cortex" / "assertions"
    settings_file = tmp_root / "config" / "sfdc" / "table_settings.yaml"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        dirs = build_assertion_search_dirs(
            annotations_dir=annotations_dir,
            table_settings_file=settings_file,
            base_dir=tmp_root,
            shared_assertion_dirs=[shared_dir],
            namespace_root=ns_root,
        )
    assert [w for w in caught if issubclass(w.category, DeprecationWarning)] == []
    module_dir = annotations_dir.parent
    assert dirs == [
        module_dir,
        module_dir / "assertions",
        settings_file.parent,
        settings_file.parent / "assertions",
        ns_root / "assertions",
        shared_dir,
        tmp_root,
    ]


def test_build_assertion_search_dirs_legacy_intermediate_assertions_warns_once_and_resolves(
    tmp_path,
):
    import warnings

    from common.builders.assertion_resolver import build_assertion_search_dirs

    tmp_root = tmp_path.resolve()
    ns_root = tmp_root / "src" / "data_modules" / "legacy_ns"
    annotations_dir = ns_root / "sap" / "products" / "orders" / "annotations"
    annotations_dir.mkdir(parents=True)
    # Empty intermediate `assertions/` directory must NOT warn or pollute search_dirs
    (ns_root / "sap" / "products" / "assertions").mkdir(parents=True)
    # Non-empty legacy intermediate `<ns>/sap/assertions/` warns once (`8.0`) and resolves in 7.x
    legacy_assert_dir = ns_root / "sap" / "assertions"
    legacy_assert_dir.mkdir(parents=True)
    (legacy_assert_dir / "legacy_check.sql").write_text(
        "SELECT * FROM ${ctx.self()} WHERE `${col}` IS NULL",
        encoding="utf-8",
    )

    # 1. Independent calls (`warned_legacy_dirs=None`) do NOT share hidden process-global state:
    #    each independent call emits 1 DeprecationWarning (`w1 == 1 and w2 == 1`).
    with warnings.catch_warnings(record=True) as caught_ind_1:
        warnings.simplefilter("always")
        dirs_ind_1 = build_assertion_search_dirs(
            annotations_dir=annotations_dir,
            base_dir=tmp_root,
            namespace_root=ns_root,
        )
    with warnings.catch_warnings(record=True) as caught_ind_2:
        warnings.simplefilter("always")
        dirs_ind_2 = build_assertion_search_dirs(
            annotations_dir=annotations_dir,
            base_dir=tmp_root,
            namespace_root=ns_root,
        )
    w1 = [w for w in caught_ind_1 if issubclass(w.category, DeprecationWarning)]
    w2 = [w for w in caught_ind_2 if issubclass(w.category, DeprecationWarning)]
    assert len(w1) == 1 and len(w2) == 1
    msg = str(w1[0].message)
    assert "8.0" in msg
    assert str(legacy_assert_dir.resolve()) in msg
    assert str((ns_root / "assertions").resolve()) in msg

    # 2. Calls sharing an explicit `warned_legacy_dirs` set (e.g. per-build `BuildContext` or
    #    per-resolve `WorkspaceResolver`) emit 1 warning on first call and 0 on subsequent calls.
    shared_warned: set[pathlib.Path] = set()
    with warnings.catch_warnings(record=True) as caught_shared_1:
        warnings.simplefilter("always")
        dirs_first = build_assertion_search_dirs(
            annotations_dir=annotations_dir,
            base_dir=tmp_root,
            namespace_root=ns_root,
            warned_legacy_dirs=shared_warned,
        )
    with warnings.catch_warnings(record=True) as caught_shared_2:
        warnings.simplefilter("always")
        dirs_second = build_assertion_search_dirs(
            annotations_dir=annotations_dir,
            base_dir=tmp_root,
            namespace_root=ns_root,
            warned_legacy_dirs=shared_warned,
        )
    assert len([w for w in caught_shared_1 if issubclass(w.category, DeprecationWarning)]) == 1
    assert len([w for w in caught_shared_2 if issubclass(w.category, DeprecationWarning)]) == 0
    assert dirs_ind_1 == dirs_ind_2 == dirs_first == dirs_second

    module_dir = annotations_dir.parent
    assert dirs_first == [
        module_dir,
        module_dir / "assertions",
        legacy_assert_dir,
        ns_root / "assertions",
        tmp_root,
    ]

    rule = CustomRuleConfig(
        name="legacy_null_check",
        template_file="legacy_check.sql",
        params={"col": "order_id"},
    )
    resolved = resolve_custom_rule(rule, "orders", "orders", dirs_first, NO_SEVERITIES)
    assert "`order_id` IS NULL" in resolved["sqlExpression"]


def test_build_assertion_search_dirs_pep420_multi_root_overlay_precedence(
    tmp_path: pathlib.Path,
) -> None:
    """PEP-420 multi-root `namespace_roots` preserves `[overlay/assertions, base/assertions]`
    for BOTH (B1) overlaid `cortex` without cloning `manifest.yaml` AND (B2) declarative
    `FlatProductBuilder` (`shared_assertion_dirs == ()`).
    """
    from common.builders.assertion_resolver import build_assertion_search_dirs
    from common.builders.context import BuildContext
    from common.builders.sap_product_builder import SapProductBuilder
    from common.schemas.config_schema import GlobalConfig
    from common.services.namespace_import import LocalNamespaceFinder
    from common.services.workspace_resolver import WorkspaceResolver

    tmp_root = tmp_path.resolve()

    # --- Case B1: Customer overlays `cortex` (`[my_cortex_ov, builtin_cortex]`) without cloning
    # `sales_documents/manifest.yaml` (`namespace_root == builtin_cortex`).
    repo_root = pathlib.Path(__file__).resolve().parents[3]
    builtin_cortex = (repo_root / "src" / "data_modules" / "cortex").resolve()
    my_cortex_ov = tmp_root / "my_cortex_ov"
    (my_cortex_ov / "assertions").mkdir(parents=True)
    (my_cortex_ov / "assertions" / "iso_domain_compliance.sql").write_text(
        "--CUSTOMER_OVERLAY_ISO--\nSELECT * FROM ${ctx.self()} WHERE `${domain_col}` = 'BAD'",
        encoding="utf-8",
    )

    try:
        LocalNamespaceFinder.reconcile([("cortex", my_cortex_ov), ("cortex", builtin_cortex)])
        sd_annotations = builtin_cortex / "sap" / "products" / "sales_documents" / "annotations"
        b1_dirs = build_assertion_search_dirs(
            annotations_dir=sd_annotations,
            base_dir=tmp_root,
            shared_assertion_dirs=SapProductBuilder.get_shared_assertion_dirs(),
            namespace_root=builtin_cortex,
            namespace_roots=(my_cortex_ov, builtin_cortex),
        )
        ov_idx = b1_dirs.index(my_cortex_ov / "assertions")
        builtin_idx = b1_dirs.index(builtin_cortex / "assertions")
        assert ov_idx < builtin_idx

        # Also verify end-to-end through WorkspaceResolver + ModuleBuilder.build_assertion_context
        cfg_b1 = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "cortex", "path": str(my_cortex_ov)},
                        {"name": "cortex"},
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "catalogs": [
                            {
                                "id": "sap_cdc",
                                "type": "analytics_hub",
                                "connectionSettings": {"projectId": "p", "datasetId": "raw"},
                                "bindsNamespaces": ["cortex.sap.foundations.sap"],
                                "variants": {"sap": "s4"},
                                "inlineTableSettings": {
                                    "tables": ["vbak", "vbap", "vbep", "vbpa", "vbfa", "tcurx"]
                                },
                            }
                        ],
                        "products": [
                            {
                                "moduleId": "sd",
                                "modulePath": "cortex.sap.products.sales_documents",
                                "dataTargetId": "tgt",
                                "dependencyBindings": {"sapModule": "sap_cdc"},
                            }
                        ],
                    },
                }
            }
        )
        ws_b1 = WorkspaceResolver.resolve(cfg_b1, config_dir=tmp_root)
        assert not ws_b1.resolution_errors, ws_b1.resolution_errors
        sd_mod = ws_b1.products[0]
        ctx_b1 = BuildContext(output_dir=tmp_root / "out_b1", workspace=ws_b1)
        actx_b1 = SapProductBuilder().build_assertion_context(sd_mod, ctx_b1)
        resolved_b1 = resolve_custom_rule(
            CustomRuleConfig(
                name="ov_iso",
                template_file="iso_domain_compliance.sql",
                params={"domain_col": "waerk"},
            ),
            "sd",
            "sales_documents",
            actx_b1.search_dirs,
            NO_SEVERITIES,
        )
        assert "--CUSTOMER_OVERLAY_ISO--" in resolved_b1["sqlExpression"]
    finally:
        LocalNamespaceFinder.reconcile(())

    # --- Case B2: Multi-root `[acme_ov, acme_base]` on declarative `FlatProductBuilder`
    # (`shared_assertion_dirs == ()`) where `orders/manifest.yaml` lives in `acme_ov`.
    acme_ov = tmp_root / "acme_ov"
    acme_base = tmp_root / "acme_base"
    (acme_ov / "assertions").mkdir(parents=True)
    (acme_ov / "assertions" / "ov_only.sql").write_text("SELECT 1", encoding="utf-8")
    (acme_base / "assertions").mkdir(parents=True)
    (acme_base / "assertions" / "base_only.sql").write_text("SELECT 2", encoding="utf-8")
    orders_annotations = acme_ov / "products" / "orders" / "annotations"
    orders_annotations.mkdir(parents=True)

    b2_dirs = build_assertion_search_dirs(
        annotations_dir=orders_annotations,
        base_dir=tmp_root,
        shared_assertion_dirs=(),
        namespace_root=acme_ov,
        namespace_roots=(acme_ov, acme_base),
    )
    assert b2_dirs == [
        orders_annotations.parent,
        orders_annotations.parent / "assertions",
        acme_ov / "assertions",
        acme_base / "assertions",
        tmp_root,
    ]


def test_shared_sfdc_assertion_templates_resolve_and_render():
    from cortex.builders.sfdc_product_builder import SfdcProductBuilder

    from common.builders.assertion_resolver import build_assertion_search_dirs

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    cortex_root = repo_root / "src" / "data_modules" / "cortex"
    annotations_dir = cortex_root / "sfdc" / "products" / "opportunities" / "annotations"
    search_dirs = build_assertion_search_dirs(
        annotations_dir=annotations_dir,
        table_settings_file=None,
        base_dir=repo_root,
        shared_assertion_dirs=SfdcProductBuilder.get_shared_assertion_dirs(),
        namespace_root=cortex_root,
    )

    acm_rule = CustomRuleConfig(
        name="acm_opportunity_amount_tie_out",
        template_file="acm_currency_conversion_check.sql",
        params={
            "entity_key_col": "opportunity_id",
            "currency_col": "currency_iso_code",
            "effective_date_col": "close_date",
            "amount_col": "amount",
            "converted_amount_col": "amount_corporate_currency",
            "tolerance": 0.01,
        },
    )
    resolved_acm = resolve_custom_rule(
        acm_rule, "sfdc_opportunities", "opportunities", search_dirs, NO_SEVERITIES
    )
    assert '${ref("dated_conversion_rate")}' in resolved_acm["sqlExpression"]
    assert '${ref("currency_type")}' in resolved_acm["sqlExpression"]
    assert "> CAST(0.01 AS NUMERIC)" in resolved_acm["sqlExpression"]

    owner_rule = CustomRuleConfig(
        name="polymorphic_owner_integrity",
        template_file="polymorphic_owner_integrity.sql",
        params={
            "entity_key_col": "case_id",
            "owner_id_col": "owner_id",
            "owner_name_col": "owner_name",
            "owner_username_col": "owner_username",
        },
    )
    resolved_owner = resolve_custom_rule(
        owner_rule, "sfdc_cases", "cases", search_dirs, NO_SEVERITIES
    )
    assert '${ref("user")}' in resolved_owner["sqlExpression"]
    assert "STARTS_WITH(t.`owner_id`, '005')" in resolved_owner["sqlExpression"]
    assert "STARTS_WITH(t.`owner_id`, '00G')" in resolved_owner["sqlExpression"]
    assert "IS DISTINCT FROM u.Name" in resolved_owner["sqlExpression"]

    lead_rule = CustomRuleConfig(
        name="lead_conversion_completeness",
        template_file="lead_conversion_completeness.sql",
        params={
            "entity_key_col": "lead_id",
            "is_converted_col": "is_converted",
            "converted_date_col": "converted_date",
            "converted_account_id_col": "converted_account_id",
            "converted_contact_id_col": "converted_contact_id",
        },
    )
    resolved_lead = resolve_custom_rule(
        lead_rule, "sfdc_leads", "leads", search_dirs, NO_SEVERITIES
    )
    assert "COALESCE(t.`is_converted`, FALSE) IS TRUE" in resolved_lead["sqlExpression"]
    assert "t.`converted_account_id` IS NULL" in resolved_lead["sqlExpression"]

    opp_pipeline_search_dirs = build_assertion_search_dirs(
        annotations_dir=repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "products"
        / "opportunity_pipeline"
        / "annotations",
        table_settings_file=None,
        base_dir=repo_root,
    )
    opp_pipeline_rule = CustomRuleConfig(
        name="opportunity_pipeline_integrity",
        template_file="opportunity_pipeline_integrity.sql",
        params={
            "entity_key_col": "opportunity_id",
            "tolerance": 0.01,
        },
    )
    resolved_opp_pipeline = resolve_custom_rule(
        opp_pipeline_rule,
        "sfdc_opportunity_pipeline",
        "opportunity_pipeline",
        opp_pipeline_search_dirs,
        NO_SEVERITIES,
    )
    assert "t.`opportunity_id` AS entity_key" in resolved_opp_pipeline["sqlExpression"]
    assert (
        "t.history_snapshot_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.stage_history), 0)"
        in resolved_opp_pipeline["sqlExpression"]
    )
    assert "> CAST(0.01 AS NUMERIC)" in resolved_opp_pipeline["sqlExpression"]

    sales_act_search_dirs = build_assertion_search_dirs(
        annotations_dir=repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "products"
        / "sales_activities"
        / "annotations",
        table_settings_file=None,
        base_dir=repo_root,
    )
    sales_act_rule = CustomRuleConfig(
        name="sales_activities_integrity",
        template_file="sales_activities_integrity.sql",
        params={
            "entity_key_col": "activity_id",
        },
    )
    resolved_sales_act = resolve_custom_rule(
        sales_act_rule,
        "sfdc_sales_activities",
        "sales_activities",
        sales_act_search_dirs,
        NO_SEVERITIES,
    )
    assert "t.`activity_id` AS entity_key" in resolved_sales_act["sqlExpression"]
    assert "NOT STARTS_WITH(t.owner_id, '00G')" in resolved_sales_act["sqlExpression"]
    assert (
        "COALESCE(t.activity_type, '') NOT IN ('Task', 'Event')"
        in (resolved_sales_act["sqlExpression"])
    )

    case_mgmt_search_dirs = build_assertion_search_dirs(
        annotations_dir=repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "products"
        / "case_management"
        / "annotations",
        table_settings_file=None,
        base_dir=repo_root,
    )
    case_mgmt_rule = CustomRuleConfig(
        name="case_management_integrity",
        template_file="case_management_integrity.sql",
        params={
            "entity_key_col": "case_id",
        },
    )
    resolved_case_mgmt = resolve_custom_rule(
        case_mgmt_rule,
        "sfdc_case_management",
        "case_management",
        case_mgmt_search_dirs,
        NO_SEVERITIES,
    )
    assert "t.`case_id` AS entity_key" in resolved_case_mgmt["sqlExpression"]
    assert (
        "t.case_comment_count IS DISTINCT FROM (\n"
        "    t.published_comment_count + t.internal_comment_count\n"
        "  )"
    ) in resolved_case_mgmt["sqlExpression"]
    assert (
        "COALESCE(t.total_customer_touchpoint_count, 0) != 1"
        in (resolved_case_mgmt["sqlExpression"])
    )

    leads_conv_search_dirs = build_assertion_search_dirs(
        annotations_dir=repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "products"
        / "leads_capture_conversions"
        / "annotations",
        table_settings_file=None,
        base_dir=repo_root,
    )
    leads_conv_rule = CustomRuleConfig(
        name="leads_conversion_integrity",
        template_file="leads_conversion_integrity.sql",
        params={
            "entity_key_col": "lead_id",
        },
    )
    resolved_leads_conv = resolve_custom_rule(
        leads_conv_rule,
        "sfdc_leads_capture_conversions",
        "leads_capture_conversions",
        leads_conv_search_dirs,
        NO_SEVERITIES,
    )
    assert "t.`lead_id` AS entity_key" in resolved_leads_conv["sqlExpression"]
    assert (
        "t.activity_count IS DISTINCT FROM (\n"
        "    t.completed_activity_count + t.open_activity_count\n"
        "  )"
    ) in resolved_leads_conv["sqlExpression"]
    assert (
        "STARTS_WITH(COALESCE(t.lead_owner_id, ''), '00G')"
        in (resolved_leads_conv["sqlExpression"])
    )


def test_resolve_table_assertions_global_kill_switch_disables_output_and_blocking():
    from common.builders.assertion_resolver import record_blocking_assertions
    from common.schemas.enums import ConfigModuleCategory

    assertions_config = TableAssertionsConfig(
        enabled=True,
        lookback_days=7,
        standard_rules=[
            StandardRuleConfig(
                rule_type=StandardRuleType.FOREIGN_KEY,
                columns=["kunnr"],
                parent_table="undeployed_kna1",
                blocking=True,
            )
        ],
    )
    blocking_records = []
    resolved = resolve_table_assertions(
        assertions_config,
        "sap_customers",
        "customers",
        None,
        NO_SEVERITIES,
        assertions_enabled=False,
    )
    assert resolved == {"enabled": False}
    record_blocking_assertions(
        blocking_records,
        ConfigModuleCategory.PRODUCT,
        "sap_customers",
        "customers",
        resolved,
    )
    assert blocking_records == []


def test_resolve_table_assertions_global_kill_switch_still_validates_static_authoring(tmp_path):
    assertions_config = TableAssertionsConfig(
        enabled=True,
        custom_rules=[
            CustomRuleConfig(
                name="missing_template_check",
                template_file="missing_rule.sql",
            )
        ],
    )
    with pytest.raises(CortexConfigError, match="missing_rule.sql"):
        resolve_table_assertions(
            assertions_config,
            "mod",
            "orders",
            tmp_path,
            NO_SEVERITIES,
            assertions_enabled=False,
        )


def test_base_builder_build_assertion_context_threads_assertions_enabled(tmp_path):
    from unittest import mock

    from common.builders.base import BaseBuilder
    from common.schemas.config_schema import DataConfig

    global_config = mock.MagicMock()
    global_config.data = DataConfig.model_validate(
        {"bigQueryLocation": "US", "assertionsEnabled": False, "modules": {}}
    )
    ctx = BaseBuilder._build_assertion_context(
        module_id="sap_customers",
        global_config=global_config,
        annotations_dir=tmp_path,
        base_dir=tmp_path,
    )
    assert ctx.assertions_enabled is False


def test_collect_assertion_referenced_tables_extracts_fk_parity_and_custom_refs():
    from common.builders.assertion_resolver import collect_assertion_referenced_tables

    resolved = {
        "enabled": True,
        "standardRules": [
            {
                "ruleType": "foreign_key",
                "parentTable": "sapModule.adrc",
            },
            {
                "ruleType": "cross_layer_parity",
                "parentTable": "vbap",
                "metrics": [
                    {
                        "column": "netwr",
                        "parentColumn": "netwr",
                        "conversion": "sap_currency_decimal_shift",
                    }
                ],
            },
        ],
        "customRules": [
            {
                "name": "fsv_check",
                "sqlExpression": (
                    'SELECT * FROM ${self()} JOIN ${ref("t001")} '
                    'JOIN ${ref("fagl_011pc")} JOIN ${ref("fagl_011zc")}'
                ),
            }
        ],
    }
    assert collect_assertion_referenced_tables(resolved) == [
        "adrc",
        "vbap",
        "tcurx",
        "t001",
        "fagl_011pc",
        "fagl_011zc",
    ]
    assert collect_assertion_referenced_tables({"enabled": False}) == []
    assert collect_assertion_referenced_tables(None) == []


def test_enabled_product_assertion_registers_foundation_tables_in_dataform_builder(tmp_path):
    """When fsv_account_assignment is enabled on universal_journal, WorkspaceResolver and
    product builders include fagl_011pc and fagl_011zc in config.product.<mod>.sources and
    foundation.required_tables so ${ref("fagl_011pc")} resolves to the foundation dataset."""
    import copy

    import yaml

    from common.builders.base import BuildContext
    from common.schemas.config_schema import GlobalConfig
    from common.services.catalog_service import CatalogService
    from common.services.workspace_resolver import WorkspaceResolver

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    uj_dir = (
        repo_root / "src" / "data_modules" / "cortex" / "sap" / "products" / "universal_journal"
    )
    uj_settings = copy.deepcopy(
        yaml.safe_load((uj_dir / "table_settings.default.yaml").read_text(encoding="utf-8"))
    )
    uj_assertions = uj_settings["s4"]["universal_journal_entry_line_items"]["assertions"]
    for rule in uj_assertions["customRules"]:
        if rule["name"] == "fsv_account_assignment":
            rule["enabled"] = True

    global_config = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": [
                    {"id": "erp_raw", "projectId": "p", "datasetId": "raw_ds"},
                    {"id": "erp_cdc", "projectId": "p", "datasetId": "cdc_ds"},
                    {"id": "prod_tgt", "projectId": "p", "datasetId": "prod_ds"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "erp_raw",
                            "dataTargetId": "erp_cdc",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sap_uj",
                            "modulePath": "cortex.sap.products.universal_journal",
                            "dataTargetId": "prod_tgt",
                            "dependencyBindings": {"sapModule": "erp"},
                            "inlineTableSettings": uj_settings,
                        }
                    ],
                },
            }
        }
    )

    workspace = WorkspaceResolver.resolve(global_config, config_dir=repo_root / "config")
    assert not workspace.resolution_errors
    erp_mod = workspace.foundations[0]
    assert erp_mod.required_tables is not None
    assert "fagl_011pc" in erp_mod.required_tables
    assert "fagl_011zc" in erp_mod.required_tables

    sap_uj_mod = workspace.products[0]
    out_dir = tmp_path / "dist"
    (out_dir / "definitions").mkdir(parents=True, exist_ok=True)
    ctx = BuildContext(
        workspace=workspace,
        output_dir=out_dir,
        catalog_service=CatalogService(workspace.catalogs),
    )
    sap_uj_mod.builder_cls().build(sap_uj_mod, ctx)
    source_tables = [
        v.value for v in ctx.config_entries["product"]["sap_uj"]["sources"]["sapModule"]["tables"]
    ]
    assert "t001" in source_tables
    assert "fagl_011pc" in source_tables
    assert "fagl_011zc" in source_tables


def test_fsv_and_fiscal_period_templates_handle_s4_carryforward_and_initial_gjahr():
    from common.builders.assertion_resolver import build_assertion_search_dirs
    from common.builders.sap_product_builder import SapProductBuilder

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    cortex_root = repo_root / "src" / "data_modules" / "cortex"
    uj_annotations = cortex_root / "sap" / "products" / "universal_journal" / "annotations"
    search_dirs = build_assertion_search_dirs(
        annotations_dir=uj_annotations,
        base_dir=repo_root,
        shared_assertion_dirs=SapProductBuilder.get_shared_assertion_dirs(),
        namespace_root=cortex_root,
    )

    fsv_rule = CustomRuleConfig(
        name="fsv_account_assignment",
        template_file="fsv_account_assignment_check.sql",
        params={"fsv_version": "BABE", "chart_of_accounts": "CAUS", "ledger": "0L"},
    )
    resolved_fsv = resolve_custom_rule(
        fsv_rule,
        "universal_journal",
        "universal_journal_entry_line_items",
        search_dirs,
        NO_SEVERITIES,
    )
    assert "TRIM(j.document_status_bstat) = 'C'" in resolved_fsv["sqlExpression"]
    assert "SAFE_CAST(j.posting_period_poper AS INT64) = 0" in resolved_fsv["sqlExpression"]
    assert "AND b.account_number_racct BETWEEN a.vonkt AND a.biskt" in resolved_fsv["sqlExpression"]

    fp_rule = CustomRuleConfig(
        name="fiscal_period_check",
        template_file="fiscal_period_boundary_continuity.sql",
        params={
            "company_code_table": "t001",
            "fiscal_variant_table": "t009",
            "client_col": "client_rclnt",
            "company_code_col": "company_code_rbukrs",
            "document_number_col": "accounting_document_number_belnr",
            "fiscal_year_col": "fiscal_year_gjahr",
            "posting_period_col": "posting_period_poper",
            "posting_date_col": "posting_date_in_the_document_budat",
            "cc_client_col": "mandt",
            "cc_company_code_col": "bukrs",
            "cc_variant_col": "periv",
            "fv_client_col": "mandt",
            "fv_variant_col": "periv",
            "fv_normal_periods_col": "anzbp",
            "fv_special_periods_col": "anzsp",
            "min_valid_date": "1990-01-01",
            "max_future_days": 365,
        },
    )
    resolved_fp = resolve_custom_rule(
        fp_rule,
        "universal_journal",
        "universal_journal_entry_line_items",
        search_dirs,
        NO_SEVERITIES,
    )
    assert "SAFE_CAST(t.`fiscal_year_gjahr` AS INT64) <= 0" in resolved_fp["sqlExpression"]
    assert (
        "COALESCE(SAFE_CAST(t.`posting_period_poper` AS INT64), -1) != 0"
        in resolved_fp["sqlExpression"]
    )
    assert "COALESCE(NULLIF(SAFE_CAST(fv.`anzbp` AS INT64), 0), 12)" in resolved_fp["sqlExpression"]
    assert "ELSE (a.applies_to_debit OR a.applies_to_credit)" in resolved_fsv["sqlExpression"]
    assert "COUNTIF(i.ergsl IS NOT NULL AND a.applies_to_debit)" in resolved_fsv["sqlExpression"]


def test_substitute_template_params_escapes_quoted_strings_and_validates_backticked_identifiers():
    from common.builders.assertion_resolver import substitute_template_params

    template = (
        "SELECT t.`${col_name}` FROM ${self()} AS t "
        "WHERE t.name = '${label}' AND t.raw_expr = ${raw_val}"
    )
    rendered = substitute_template_params(
        template,
        {"col_name": "valid_col_1", "label": "O'Reilly\\Co", "raw_val": "42"},
        "rule_1",
        "mod.tbl",
    )
    assert "t.`valid_col_1`" in rendered
    assert r"t.name = 'O\'Reilly\\Co'" in rendered
    assert "t.raw_expr = 42" in rendered

    with pytest.raises(CortexConfigError, match="Invalid SQL identifier parameter"):
        substitute_template_params(
            "SELECT t.`${col_name}` FROM ${self()} AS t",
            {"col_name": "bad`col; DROP TABLE x"},
            "rule_1",
            "mod.tbl",
        )

    assert (
        substitute_template_params(
            'SELECT * FROM ${ref("${parent_table}")}',
            {"parent_table": "valid_parent_1"},
            "rule_1",
            "mod.tbl",
        )
        == 'SELECT * FROM ${ref("valid_parent_1")}'
    )

    with pytest.raises(CortexConfigError, match="Invalid SQL identifier parameter"):
        substitute_template_params(
            'SELECT * FROM ${ref("${parent_table}")}',
            {"parent_table": 'bad"); DROP TABLE x; --'},
            "rule_1",
            "mod.tbl",
        )


def test_document_flow_split_validation_references_vbap_likp_and_vbrk():
    from common.builders.assertion_resolver import (
        build_assertion_search_dirs,
        collect_assertion_referenced_tables,
    )

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    sd_annotations = (
        repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sap"
        / "products"
        / "sales_documents"
        / "annotations"
    )
    search_dirs = build_assertion_search_dirs(annotations_dir=sd_annotations, base_dir=repo_root)
    rule = CustomRuleConfig(
        name="document_flow_split_validation",
        template_file="document_flow_split_validation.sql",
        params={"tolerance": 0.001},
    )
    resolved = resolve_custom_rule(
        rule,
        "sales_documents",
        "sales_document_flow",
        search_dirs,
        NO_SEVERITIES,
    )
    assert 'LEFT JOIN ${ref("likp")} AS likp' in resolved["sqlExpression"]
    assert 'LEFT JOIN ${ref("vbrk")} AS vbrk' in resolved["sqlExpression"]
    refs = collect_assertion_referenced_tables(
        {"enabled": True, "standardRules": [], "customRules": [resolved]}
    )
    assert refs == ["likp", "vbrk", "vbap"]


def test_unbounded_foundation_dependency_not_narrowed_by_assertion_upstream_tables(tmp_path):
    """When any product has an unbounded foundation dependency (manifest omits tables:),
    foundation.required_tables stays None even with assertion table refs.
    """
    import copy

    import yaml

    from common.schemas.config_schema import GlobalConfig
    from common.services.workspace_resolver import WorkspaceResolver

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    uj_dir = (
        repo_root / "src" / "data_modules" / "cortex" / "sap" / "products" / "universal_journal"
    )
    uj_settings = copy.deepcopy(
        yaml.safe_load((uj_dir / "table_settings.default.yaml").read_text(encoding="utf-8"))
    )
    for rule in uj_settings["s4"]["universal_journal_entry_line_items"]["assertions"][
        "customRules"
    ]:
        if rule["name"] == "fsv_account_assignment":
            rule["enabled"] = True

    custom_ns_root = tmp_path / "custom_ns"
    custom_mod_dir = custom_ns_root / "products" / "unbounded_uj"
    (custom_mod_dir / "annotations").mkdir(parents=True, exist_ok=True)
    (custom_mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "builder": "sap_product",
                "dependencies": {
                    "sapModule": {
                        "modulePath": "cortex.sap.foundations.sap",
                        "supportedVersions": ["s4"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (custom_mod_dir / "table_settings.default.yaml").write_text(
        (uj_dir / "table_settings.default.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    global_config = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {
                        "name": "custom_ns",
                        "path": str(custom_ns_root),
                    },
                ],
                "datasets": [
                    {"id": "erp_raw", "projectId": "p", "datasetId": "raw_ds"},
                    {"id": "erp_cdc", "projectId": "p", "datasetId": "cdc_ds"},
                    {"id": "prod_tgt", "projectId": "p", "datasetId": "prod_ds"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "erp_raw",
                            "dataTargetId": "erp_cdc",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sap_uj",
                            "modulePath": "custom_ns.products.unbounded_uj",
                            "dataTargetId": "prod_tgt",
                            "dependencyBindings": {"sapModule": "erp"},
                            "inlineTableSettings": uj_settings,
                        }
                    ],
                },
            }
        }
    )

    workspace = WorkspaceResolver.resolve(global_config, config_dir=repo_root / "config")
    assert not workspace.resolution_errors
    assert workspace.foundations[0].module_id == "erp"
    assert workspace.foundations[0].required_tables is None


def test_foundation_filter_required_tables_retains_transitive_assertion_parents():
    """Foundation pruning retains transitive parent_table, tcurx, and inline custom refs."""
    from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder
    from cortex.schemas.sap_foundation_schemas import SapFoundationTableItem

    items = [
        SapFoundationTableItem.model_validate(
            {"source": {"tableName": "raw_unused", "sapTableName": "unused_tbl"}}
        ),
        SapFoundationTableItem.model_validate(
            {"source": {"tableName": "raw_tcurx", "sapTableName": "tcurx"}}
        ),
        SapFoundationTableItem.model_validate(
            {"source": {"tableName": "raw_t009", "sapTableName": "t009"}}
        ),
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "raw_t001", "sapTableName": "t001"},
                "assertions": {
                    "enabled": True,
                    "standardRules": [
                        {
                            "ruleType": "cross_layer_parity",
                            "parentTable": "ext_schema.external_parent",
                            "columns": ["bukrs"],
                            "parentColumns": ["bukrs"],
                            "metrics": [
                                {
                                    "column": "waers_amt",
                                    "parentColumn": "waers_amt",
                                    "conversion": "sap_currency_decimal_shift",
                                    "parentCurrencyColumn": "waers",
                                }
                            ],
                        }
                    ],
                    "customRules": [
                        {
                            "name": "inline_fiscal_check",
                            "sqlExpression": 'SELECT * FROM ${self()} JOIN ${ref("t009")} ON 1=1',
                        }
                    ],
                },
            }
        ),
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "raw_t001w", "sapTableName": "t001w"},
                "assertions": {
                    "enabled": True,
                    "standardRules": [
                        {
                            "ruleType": "foreign_key",
                            "parentTable": "t001",
                            "columns": ["bukrs"],
                        },
                        {
                            "ruleType": "foreign_key",
                            "parentTable": "unused_tbl",
                            "columns": ["werks"],
                            "enabled": False,
                        },
                    ],
                },
            }
        ),
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "raw_marc", "sapTableName": "marc"},
                "assertions": {
                    "enabled": True,
                    "standardRules": [
                        {
                            "ruleType": "foreign_key",
                            "parentTable": "t001w",
                            "columns": ["werks"],
                        }
                    ],
                },
            }
        ),
        SapFoundationTableItem.model_validate(
            {"source": {"tableName": "raw_ext", "sapTableName": "external_parent"}}
        ),
    ]

    kept = SapDataFoundationBuilder.filter_required_tables(items, {"marc"})
    kept_names = [i.target.table_name for i in kept]
    # marc -> t001w -> t001 -> (tcurx, t009) retained in declaration order;
    # disabled rule (unused_tbl) and qualified external ref (ext_schema.external_parent) ignored.
    assert kept_names == ["tcurx", "t009", "t001", "t001w", "marc"]


def test_extract_referenced_tables_strips_sql_comments() -> None:
    from common.builders.assertion_resolver import extract_referenced_tables

    sql = """
    -- Single-line comment with ${ref("commented_single_tbl")} and ctx.ref('commented_ctx_tbl')
    /* Multi-line block comment:
       SELECT * FROM ${ref("commented_block_tbl")}
    */
    SELECT a.id
    FROM ${self()} AS a
    JOIN ${ref("active_upstream_tbl")} AS b ON a.id = b.id
    LEFT JOIN ${ctx.ref("schema_x", "active_second_tbl")} AS c ON a.id = c.id
    """
    assert extract_referenced_tables(sql) == ["active_upstream_tbl", "active_second_tbl"]
