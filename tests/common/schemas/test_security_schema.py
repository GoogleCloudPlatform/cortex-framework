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

"""Unit tests for 3-tier declarative security schemas and foundation target unification."""

import pathlib

import pytest
from cortex.schemas.sap_foundation_schemas import (
    SapFoundationTableItem,
    SapFoundationTableSettings,
    SapFoundationTarget,
)
from cortex.schemas.sfdc_schemas import (
    SfdcFoundationTableConfig,
    SfdcFoundationTableSettings,
    SfdcFoundationTarget,
    SfdcProductTableSettings,
)
from pydantic import ValidationError

from common.builders.flat_product_builder import FlatProductBuilder
from common.schemas.config_schema import DataConfig, GlobalConfig
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.sap_schemas import SapProductTableSettings
from common.schemas.security_schema import (
    POLICY_TAG_URI_RE,
    ColumnTagOverride,
    ColumnTagRule,
    DomainSecurityRule,
    GlobalSecurityConfig,
    MandatoryRowFilter,
    RowAccessPolicyConfig,
    TableSecurityConfig,
)
from common.schemas.table_settings_schema import (
    BaseFoundationTableItem,
    BaseFoundationTarget,
    FlatProductTableSettings,
    GenericProductTableSettings,
    ProductTableItem,
)
from common.services.config_loader import ConfigLoader

VALID_TAG_BANK = "projects/my-gov-project/locations/us/taxonomies/123456789/policyTags/987654321"
VALID_TAG_AMT = "projects/my-gov-project/locations/us/taxonomies/123456789/policyTags/111222333"
VALID_TAG_DOMAIN_SCOPED = (
    "projects/example.com:gov-proj/locations/europe-west3/taxonomies/tax_01/policyTags/tag-02"
)


def test_canonical_tier1_and_tier2_global_security_config() -> None:
    """Validates the canonical Tier 1 + Tier 2 data.security YAML contract."""
    cfg = GlobalSecurityConfig.model_validate(
        {
            "enabled": True,
            "autoGrantDataformServiceAccount": True,
            "pipelineServiceAccount": None,
            "policyTags": {
                "pii_bank_details": VALID_TAG_BANK,
                "fin_sensitive_amount": VALID_TAG_AMT,
                "eu_domain_scoped": VALID_TAG_DOMAIN_SCOPED,
            },
            "domainRules": [
                {
                    "name": "sap_enterprise_governance",
                    "modulePaths": ["cortex.sap.*", "cortex_samples.sap.*"],
                    "moduleIds": ["sap_s4_eu", "sap_s4_us"],
                    "columnTags": [
                        {
                            "policyTag": "pii_bank_details",
                            "matchExact": ["bankn", "iban", "hktid"],
                            "matchSuffix": ["_bankn", "_iban", "_hktid"],
                        }
                    ],
                    "mandatoryRowFilters": [
                        {
                            "name": "sap_mandt_baseline",
                            "filterPredicate": "mandt = '100'",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:sap-base-readers@example.com"],
                        }
                    ],
                }
            ],
        }
    )

    assert cfg.enabled is True
    assert cfg.auto_grant_dataform_service_account is True
    assert cfg.pipeline_service_account is None
    assert cfg.policy_tags["pii_bank_details"] == VALID_TAG_BANK
    assert cfg.policy_tags["eu_domain_scoped"] == VALID_TAG_DOMAIN_SCOPED
    assert len(cfg.domain_rules) == 1
    rule = cfg.domain_rules[0]
    assert rule.name == "sap_enterprise_governance"
    assert rule.enabled is True
    assert rule.module_paths == ["cortex.sap.*", "cortex_samples.sap.*"]
    assert rule.module_ids == ["sap_s4_eu", "sap_s4_us"]
    assert rule.column_tags[0].policy_tag == "pii_bank_details"
    assert rule.mandatory_row_filters[0].name == "sap_mandt_baseline"

    dumped = cfg.model_dump(by_alias=True, exclude_none=True)
    assert dumped["autoGrantDataformServiceAccount"] is True
    assert "strictPropagationCheck" not in dumped


def test_global_security_defaults_and_backward_compatibility() -> None:
    """Ensures DataConfig.security defaults to None and empty GlobalSecurityConfig uses defaults."""
    data_cfg = DataConfig.model_validate(
        {
            "bigQueryLocation": "US",
            "modules": {"foundation": [], "product": []},
        }
    )
    assert data_cfg.security is None

    empty_sec = GlobalSecurityConfig.model_validate({})
    assert empty_sec.enabled is True
    assert empty_sec.auto_grant_dataform_service_account is True
    assert empty_sec.pipeline_service_account is None
    assert empty_sec.policy_tags == {}
    assert empty_sec.domain_rules == []

    bypass_sec = GlobalSecurityConfig.model_validate(
        {
            "enabled": False,
            "pipelineServiceAccount": "  runner@my-proj.iam.gserviceaccount.com  ",
        }
    )
    assert bypass_sec.enabled is False
    assert bypass_sec.pipeline_service_account == "runner@my-proj.iam.gserviceaccount.com"

    prefixed_sa = GlobalSecurityConfig.model_validate(
        {
            "pipelineServiceAccount": "  serviceAccount:sa@proj.iam.gserviceaccount.com  ",
        }
    )
    assert prefixed_sa.pipeline_service_account == "sa@proj.iam.gserviceaccount.com"

    blank_sa = GlobalSecurityConfig.model_validate({"pipelineServiceAccount": "   "})
    assert blank_sa.pipeline_service_account is None


@pytest.mark.parametrize(
    ("payload", "err_match"),
    [
        (
            {"pipelineServiceAccount": "user:alice@example.com"},
            "not 'user:'",
        ),
        (
            {"pipelineServiceAccount": "group:team@example.com"},
            "not 'group:'",
        ),
        (
            {"pipelineServiceAccount": "serviceAccount:   "},
            "Expected a valid service account email",
        ),
        (
            {"pipelineServiceAccount": "not-an-email"},
            "Expected a valid service account email",
        ),
        (
            {"policyTags": {"   ": VALID_TAG_BANK}},
            "Invalid policyTags alias key",
        ),
        (
            {"policyTags": {"projects/not-an-alias": VALID_TAG_BANK}},
            "Invalid policyTags alias key",
        ),
        (
            {"policyTags": {"pii": "projects/my-proj/locations/us/taxonomies/123"}},
            "Invalid Policy Tag URI",
        ),
        (
            {
                "policyTags": {
                    "pii": "projects/my-proj/locations/us/taxonomies/1/policyTags/2'); DROP--"
                }
            },
            "Invalid Policy Tag URI",
        ),
        (
            {"strictPropagationCheck": True},
            "Extra inputs are not permitted",
        ),
        (
            {"policy_tags": {}},
            "Extra inputs are not permitted",
        ),
        (
            {
                "domainRules": [
                    {"name": "dup_rule", "modulePaths": ["cortex.*"]},
                    {"name": "DUP_RULE", "moduleIds": ["mod_1"]},
                ]
            },
            "Duplicate domainRules name",
        ),
    ],
)
def test_global_security_config_invalid_inputs(payload: dict, err_match: str) -> None:
    with pytest.raises(ValidationError, match=err_match):
        GlobalSecurityConfig.model_validate(payload)


def test_policy_tag_uri_named_groups_and_flexible_aliases() -> None:
    """Verifies POLICY_TAG_URI_RE named capture groups and arbitrary non-URI alias keys."""
    m = POLICY_TAG_URI_RE.match(VALID_TAG_DOMAIN_SCOPED)
    assert m is not None
    assert m.groupdict() == {
        "project": "example.com:gov-proj",
        "location": "europe-west3",
        "taxonomy": "tax_01",
        "policy_tag": "tag-02",
    }

    cfg = GlobalSecurityConfig.model_validate({"policyTags": {"sap/pii:bank": VALID_TAG_BANK}})
    assert cfg.policy_tags["sap/pii:bank"] == VALID_TAG_BANK
    rule = ColumnTagRule.model_validate({"policyTag": "sap/pii:bank", "matchExact": ["iban"]})
    assert rule.policy_tag == "sap/pii:bank"


def test_domain_security_rule_targeting_combinations_and_errors() -> None:
    """Tests modulePaths, moduleIds, combined targeting, and invalid selector permutations."""
    paths_only = DomainSecurityRule.model_validate(
        {"name": "rule_paths", "modulePaths": ["acme.erp.*"], "enabled": False}
    )
    assert paths_only.module_paths == ["acme.erp.*"]
    assert paths_only.module_ids is None
    assert paths_only.enabled is False

    ids_only = DomainSecurityRule.model_validate(
        {"name": "rule_ids", "moduleIds": ["erp_eu_100", "erp_us_200"]}
    )
    assert ids_only.module_paths is None
    assert ids_only.module_ids == ["erp_eu_100", "erp_us_200"]

    with pytest.raises(ValidationError, match="at least one of 'modulePaths' or 'moduleIds'"):
        DomainSecurityRule.model_validate({"name": "no_selectors"})

    with pytest.raises(ValidationError, match="modulePaths cannot be an empty list"):
        DomainSecurityRule.model_validate({"name": "empty_paths", "modulePaths": []})

    with pytest.raises(ValidationError, match="moduleIds cannot be an empty list"):
        DomainSecurityRule.model_validate({"name": "empty_ids", "moduleIds": []})

    with pytest.raises(ValidationError):
        DomainSecurityRule.model_validate({"name": "blank_path", "modulePaths": ["   "]})

    with pytest.raises(ValidationError, match="Duplicate entries in 'modulePaths'"):
        DomainSecurityRule.model_validate({"name": "dup_paths", "modulePaths": ["a.*", "a.*"]})

    with pytest.raises(ValidationError, match="Duplicate entries in 'moduleIds'"):
        DomainSecurityRule.model_validate({"name": "dup_ids", "moduleIds": ["m1", "m1"]})


def test_column_tag_rule_direct_uri_and_disabled() -> None:
    rule = ColumnTagRule.model_validate(
        {
            "policyTag": VALID_TAG_BANK,
            "enabled": False,
            "matchSuffix": ["_iban"],
        }
    )
    assert rule.policy_tag == VALID_TAG_BANK
    assert rule.enabled is False


@pytest.mark.parametrize(
    ("payload", "err_match"),
    [
        ({"policyTag": "pii_bank"}, "at least one column selector"),
        (
            {"policyTag": "projects/bad-uri", "matchExact": ["iban"]},
            "Invalid Policy Tag URI",
        ),
        (
            {"policyTag": "pii_bank", "matchExact": ["123bad"]},
            "Invalid matchExact column",
        ),
        (
            {"policyTag": "pii_bank", "matchExact": ["iban", "iban"]},
            "Duplicate entries in 'matchExact'",
        ),
        (
            {"policyTag": "pii_bank", "matchSuffix": ["   "]},
            "at least 1 character",
        ),
        (
            {"policyTag": "pii_bank", "matchSuffix": ["_iban", "_iban"]},
            "Duplicate entries in 'matchSuffix'",
        ),
    ],
)
def test_column_tag_rule_invalid_inputs(payload: dict, err_match: str) -> None:
    with pytest.raises(ValidationError, match=err_match):
        ColumnTagRule.model_validate(payload)


def test_mandatory_row_filter_active_and_day2_disabled_teardown() -> None:
    """Verifies active MandatoryRowFilter requirements and disabled Day-2 teardown flexibility."""
    active = MandatoryRowFilter.model_validate(
        {
            "name": "mandt_baseline",
            "filterPredicate": "mandt = '${mandt}'",
            "applyIfColumnsExist": ["mandt"],
            "defaultGrantees": ["group:readers@example.com"],
        }
    )
    assert active.enabled is True

    # Day-2 teardown with minimal fields (enabled: false)
    teardown_minimal = MandatoryRowFilter.model_validate(
        {
            "name": "mandt_baseline",
            "enabled": False,
            "applyIfColumnsExist": ["mandt"],
        }
    )
    assert teardown_minimal.enabled is False
    assert teardown_minimal.filter_predicate is None
    assert teardown_minimal.default_grantees == []

    # Missing predicate or grantees when enabled=True must fail
    with pytest.raises(ValidationError, match="non-empty 'filterPredicate' when enabled"):
        MandatoryRowFilter.model_validate(
            {
                "name": "mandt_baseline",
                "applyIfColumnsExist": ["mandt"],
                "defaultGrantees": ["group:readers@example.com"],
            }
        )

    with pytest.raises(ValidationError, match="at least one grantee in 'defaultGrantees'"):
        MandatoryRowFilter.model_validate(
            {
                "name": "mandt_baseline",
                "filterPredicate": "mandt = '100'",
                "applyIfColumnsExist": ["mandt"],
            }
        )

    with pytest.raises(ValidationError, match="at least one column in 'applyIfColumnsExist'"):
        MandatoryRowFilter.model_validate(
            {
                "name": "mandt_baseline",
                "enabled": False,
            }
        )

    # Duplicate mandatoryRowFilters within a domain rule rejected
    with pytest.raises(ValidationError, match="Duplicate mandatoryRowFilters name"):
        DomainSecurityRule.model_validate(
            {
                "name": "domain_dup_filters",
                "moduleIds": ["mod_a"],
                "mandatoryRowFilters": [
                    {
                        "name": "same_filter",
                        "enabled": False,
                        "applyIfColumnsExist": ["mandt"],
                    },
                    {
                        "name": "SAME_FILTER",
                        "enabled": False,
                        "applyIfColumnsExist": ["rclnt"],
                    },
                ],
            }
        )


@pytest.mark.parametrize(
    "valid_grantee",
    [
        "user:alice.smith+1@example.com",
        "group:ap-analysts-emea@example.com",
        "serviceAccount:service-123456@gcp-sa-dataform.iam.gserviceaccount.com",
        "domain:corp.example.com",
        "allAuthenticatedUsers",
        "principal://iam.googleapis.com/locations/global/workforcePools/pool-1/subject/alice",
        "principalSet://iam.googleapis.com/locations/global/workforcePools/pool-1/group/fin-team",
        "principalSet://iam.googleapis.com/projects/12345/locations/global/workloadIdentityPools/p/*",
    ],
)
def test_iam_grantee_accepts_all_supported_principal_formats(valid_grantee: str) -> None:
    policy = RowAccessPolicyConfig.model_validate(
        {
            "name": "valid_grantee_policy",
            "grantees": [valid_grantee],
            "filterPredicate": "TRUE",
        }
    )
    assert policy.grantees == [valid_grantee]


def test_grantees_reject_blank_and_duplicate_entries() -> None:
    """Rejects blank or duplicate grantee strings on RLS policy configs."""
    with pytest.raises(ValidationError, match="at least 1 character"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "blank_grantee_policy",
                "grantees": ["   "],
                "filterPredicate": "TRUE",
            }
        )

    with pytest.raises(ValidationError, match="Duplicate entries in 'grantees'"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "dup_grantee_policy",
                "grantees": ["group:a@example.com", "  group:a@example.com  "],
                "filterPredicate": "TRUE",
            }
        )

    with pytest.raises(ValidationError, match="Duplicate entries in 'defaultGrantees'"):
        MandatoryRowFilter.model_validate(
            {
                "name": "dup_default_grantee",
                "filterPredicate": "TRUE",
                "applyIfColumnsExist": ["mandt"],
                "defaultGrantees": ["group:a@example.com", "group:a@example.com"],
            }
        )


def test_tier3_table_security_config_canonical_and_edge_cases() -> None:
    """Validates canonical Tier 3 TableSecurityConfig, explicit null opt-out, and RLS teardown."""
    sec = TableSecurityConfig.model_validate(
        {
            "columnTags": {
                "amount_in_company_code_currency_hsl": {
                    "policyTag": "fin_sensitive_amount",
                },
                "vendor_lifnr": {
                    "policyTag": VALID_TAG_AMT,
                },
                "account_id_hktid": {
                    "policyTag": None,
                },
            },
            "rowAccessPolicies": [
                {
                    "name": "ap_emea_company_codes",
                    "grantees": ["group:ap-analysts-emea@example.com"],
                    "filterPredicate": "company_code_rbukrs IN ('1000', '1010')",
                },
                {
                    "name": "global_sox_auditors",
                    "inheritDomainFilter": False,
                    "grantees": ["group:external-sox-auditors@example.com"],
                    "filterPredicate": "fiscal_year_gjahr >= '2025'",
                },
                {
                    "name": "retired_emea_policy",
                    "enabled": False,
                },
            ],
        }
    )

    assert sec.enabled is True
    assert (
        sec.column_tags["amount_in_company_code_currency_hsl"].policy_tag == "fin_sensitive_amount"
    )
    assert sec.column_tags["vendor_lifnr"].policy_tag == VALID_TAG_AMT
    assert sec.column_tags["account_id_hktid"].policy_tag is None
    assert sec.row_access_policies[0].inherit_domain_filter is True
    assert sec.row_access_policies[1].inherit_domain_filter is False
    assert sec.row_access_policies[2].enabled is False

    # Empty dict {} on ColumnTagOverride must fail (must explicitly pass policyTag: null to clear)
    with pytest.raises(ValidationError):
        ColumnTagOverride.model_validate({})

    # Blank string "" on ColumnTagOverride must fail (never silently clear column tag)
    with pytest.raises(ValidationError, match="use explicit null to clear"):
        ColumnTagOverride.model_validate({"policyTag": "   "})

    # Reserved policy name must fail
    with pytest.raises(ValidationError, match="reserved for Cortex internal pipeline"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "CORTEX_PIPELINE_SA_BYPASS",
                "grantees": ["group:readers@example.com"],
                "filterPredicate": "TRUE",
            }
        )

    # Policy name > 256 chars or invalid chars must fail
    with pytest.raises(ValidationError, match="Invalid Row Access Policy name"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "a" * 257,
                "grantees": ["group:readers@example.com"],
                "filterPredicate": "TRUE",
            }
        )

    with pytest.raises(ValidationError, match="Invalid Row Access Policy name"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "invalid-hyphen-name",
                "grantees": ["group:readers@example.com"],
                "filterPredicate": "TRUE",
            }
        )

    # Duplicate policy names on same table must fail
    with pytest.raises(ValidationError, match="Duplicate rowAccessPolicies name"):
        TableSecurityConfig.model_validate(
            {
                "rowAccessPolicies": [
                    {
                        "name": "emea_only",
                        "grantees": ["group:a@example.com"],
                        "filterPredicate": "TRUE",
                    },
                    {
                        "name": "EMEA_ONLY",
                        "enabled": False,
                    },
                ]
            }
        )

    # Invalid column key in columnTags must fail
    with pytest.raises(ValidationError, match="Invalid columnTags key"):
        TableSecurityConfig.model_validate({"columnTags": {"bad-column-name": {"policyTag": None}}})


def test_shared_base_foundation_target_and_root_security_rejection() -> None:
    """Verifies BaseFoundationTarget inheritance and root item.security rejection."""
    assert issubclass(SapFoundationTarget, BaseFoundationTarget)
    assert issubclass(SfdcFoundationTarget, BaseFoundationTarget)
    assert issubclass(SapFoundationTableItem, BaseFoundationTableItem)
    assert issubclass(SfdcFoundationTableConfig, BaseFoundationTableItem)

    expected_fields = {
        "table_name",
        "dataform_tags",
        "big_query_labels",
        "cluster_details",
        "partition_details",
        "assertions",
        "security",
    }
    assert expected_fields.issubset(BaseFoundationTarget.model_fields.keys())
    assert SapFoundationTarget().security is None
    assert SfdcFoundationTarget().security is None

    # SapFoundationTableItem.source remains optional; target.security parses cleanly
    sap_default = SapFoundationTableItem()
    assert sap_default.source is None
    assert sap_default.target.security is None

    sap_secured = SapFoundationTableSettings.model_validate(
        {
            "s4": [
                {
                    "source": {"tableName": "acdoca"},
                    "target": {
                        "security": {
                            "columnTags": {"hsl": {"policyTag": "fin_sensitive_amount"}},
                            "rowAccessPolicies": [
                                {
                                    "name": "company_1000",
                                    "grantees": ["group:fin@example.com"],
                                    "filterPredicate": "rbukrs = '1000'",
                                }
                            ],
                        }
                    },
                }
            ]
        }
    )
    assert sap_secured.s4[0].target.security is not None
    assert sap_secured.s4[0].target.security.column_tags["hsl"].policy_tag == "fin_sensitive_amount"

    # SfdcFoundationTableConfig.source remains required; target.security parses cleanly
    with pytest.raises(ValidationError):
        SfdcFoundationTableConfig.model_validate({})

    sfdc_secured = SfdcFoundationTableSettings.model_validate(
        [
            {
                "source": {"tableName": "Account"},
                "target": {
                    "security": {
                        "enabled": False,
                    }
                },
            }
        ]
    )
    assert sfdc_secured.root[0].target.table_name == "account"
    assert sfdc_secured.root[0].target.security is not None
    assert sfdc_secured.root[0].target.security.enabled is False

    # Root-level 'security' on SAP or SFDC foundation items raises
    # foundation_root_security_not_allowed
    for cls, item_payload in (
        (SapFoundationTableItem, {"source": {"tableName": "acdoca"}, "security": {}}),
        (SfdcFoundationTableConfig, {"source": {"tableName": "Account"}, "security": {}}),
    ):
        with pytest.raises(ValidationError) as exc_info:
            cls.model_validate(item_payload)
        err_types = [err["type"] for err in exc_info.value.errors()]
        assert "foundation_root_security_not_allowed" in err_types

    # SfdcFoundationTableConfig still rejects retired removeIsDeleted
    with pytest.raises(ValidationError) as sfdc_retired_exc:
        SfdcFoundationTableConfig.model_validate(
            {"source": {"tableName": "Account"}, "removeIsDeleted": True}
        )
    assert sfdc_retired_exc.value.errors()[0]["type"] == "sfdc_remove_is_deleted_not_supported"


def test_product_table_item_security_across_all_product_settings_and_builder() -> None:
    """Verifies ProductTableItem.security parses across schemas without leaking model_extra."""
    assert ProductTableItem().security is None

    sec_payload = {
        "columnTags": {"iban": {"policyTag": VALID_TAG_BANK}},
        "rowAccessPolicies": [
            {
                "name": "emea_customers",
                "grantees": ["group:sales-emea@example.com"],
                "filterPredicate": "country_land1 IN ('DE', 'FR')",
            }
        ],
    }

    sap_prod = SapProductTableSettings.model_validate(
        {"s4": {"customers": {"materializationType": "table", "security": sec_payload}}}
    )
    item = sap_prod.s4["customers"]
    assert item.security is not None
    assert item.security.row_access_policies[0].name == "emea_customers"
    assert not item.model_extra

    for flat_cls in (
        GenericProductTableSettings,
        SfdcProductTableSettings,
        FlatProductTableSettings,
    ):
        parsed = flat_cls.model_validate({"accounts": {"security": sec_payload}})
        assert parsed.root["accounts"].security is not None
        assert not parsed.root["accounts"].model_extra

    # Verify FlatProductBuilder.build_table_config does not dump raw security via model_extra
    builder = FlatProductBuilder()
    manifest = ManifestConfig.model_validate(
        {
            "category": "source_aligned_product",
        }
    )
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "product": [
                        {
                            "moduleId": "cust_mod",
                            "modulePath": "acme.erp.products.customers",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            }
        }
    )
    built_cfg = builder.build_table_config(
        table_name="customers",
        t_config=item,
        module_id="cust_mod",
        module_path=global_cfg.data.modules.product[0].namespaced_type,
        manifest=manifest,
    )
    assert "security" not in built_cfg


def test_config_loader_end_to_end_security_validation_and_error_hints(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies ConfigLoader parses valid 3-tier security configs and surfaces actionable hints."""
    base_raw = {
        "data": {
            "bigQueryLocation": "US",
            "security": {
                "enabled": True,
                "autoGrantDataformServiceAccount": True,
                "pipelineServiceAccount": "dataform-sa@test-proj.iam.gserviceaccount.com",
                "policyTags": {
                    "pii_bank_details": VALID_TAG_BANK,
                },
                "domainRules": [
                    {
                        "name": "sap_governance",
                        "modulePaths": ["cortex.sap.*"],
                        "moduleIds": ["erp", "sap_s4_customers"],
                        "columnTags": [
                            {
                                "policyTag": "pii_bank_details",
                                "matchExact": ["iban"],
                            }
                        ],
                        "mandatoryRowFilters": [
                            {
                                "name": "mandt_100",
                                "filterPredicate": "mandt = '100'",
                                "applyIfColumnsExist": ["mandt"],
                                "defaultGrantees": ["group:sap-readers@example.com"],
                            }
                        ],
                    }
                ],
            },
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
                        "inlineTableSettings": {
                            "s4": [
                                {
                                    "source": {"tableName": "kna1"},
                                    "target": {
                                        "security": {
                                            "rowAccessPolicies": [
                                                {
                                                    "name": "kna1_de",
                                                    "grantees": ["group:de@example.com"],
                                                    "filterPredicate": "land1 = 'DE'",
                                                }
                                            ]
                                        }
                                    },
                                },
                                {
                                    "source": {"tableName": "adrc"},
                                },
                            ]
                        },
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_s4_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod",
                        "inlineTableSettings": {
                            "s4": {
                                "customers": {
                                    "security": {
                                        "columnTags": {"iban": {"policyTag": None}},
                                    }
                                }
                            }
                        },
                    }
                ],
            },
        }
    }

    cfg, errors = ConfigLoader.load_and_validate_dict(base_raw, config_dir=tmp_path)
    assert not errors, f"Unexpected ConfigLoader errors: {errors}"
    assert cfg is not None
    assert cfg.data.security is not None
    assert cfg.data.security.domain_rules[0].name == "sap_governance"

    # 1. Casing error under data.security triggers camelCase suggestion
    bad_casing_raw = {
        "data": {
            **base_raw["data"],
            "security": {"policy_tags": {}},
        }
    }
    bad_cfg, casing_errors = ConfigLoader.load_and_validate_dict(
        bad_casing_raw, config_dir=tmp_path
    )
    assert bad_cfg is None
    assert any(
        "Invalid key casing: 'policy_tags' under 'data -> security'. "
        "Please use camelCase format: 'policyTags'." in err
        for err in casing_errors
    ), f"Expected camelCase hint, got: {casing_errors}"

    # 2. Misplaced indentation under data triggers _KNOWN_KEYS_PARENT_MAP suggestion
    misplaced_raw = {
        "data": {
            **{k: v for k, v in base_raw["data"].items() if k != "security"},
            "policyTags": {},
        }
    }
    _, misplaced_errors = ConfigLoader.load_and_validate_dict(misplaced_raw, config_dir=tmp_path)
    assert any("data -> security" in err for err in misplaced_errors), (
        f"Expected indentation hint pointing to 'data -> security', got: {misplaced_errors}"
    )

    # 3. Root-level 'security' inside foundation inlineTableSettings fails ConfigLoader cleanly
    bad_foundation_inline = {
        "data": {
            **base_raw["data"],
            "modules": {
                **base_raw["data"]["modules"],  # type: ignore[dict-item]
                "foundations": [
                    {
                        **base_raw["data"]["modules"]["foundations"][0],  # type: ignore[index]
                        "inlineTableSettings": {
                            "s4": [
                                {
                                    "source": {"tableName": "kna1"},
                                    "security": {"enabled": False},
                                }
                            ]
                        },
                    }
                ],
            },
        }
    }
    _, inline_errors = ConfigLoader.load_and_validate_dict(
        bad_foundation_inline, config_dir=tmp_path
    )
    assert any("target.security" in err for err in inline_errors), (
        f"Expected foundation root security error, got: {inline_errors}"
    )


def test_global_security_domain_rule_policy_tag_alias_validation_enabled_only() -> None:
    """Validates domainRules policyTag aliases against policyTags only for enabled entries."""
    # Enabled GlobalSecurityConfig + DomainSecurityRule + ColumnTagRule rejects missing alias
    with pytest.raises(ValidationError, match="Undefined policyTag alias 'missing_alias'"):
        GlobalSecurityConfig.model_validate(
            {
                "enabled": True,
                "policyTags": {"pii_bank": VALID_TAG_BANK},
                "domainRules": [
                    {
                        "name": "sap_rule",
                        "enabled": True,
                        "modulePaths": ["cortex.sap.*"],
                        "columnTags": [{"policyTag": "missing_alias", "matchExact": ["iban"]}],
                    }
                ],
            }
        )

    # Full Data Catalog URI passes even with empty policyTags catalog
    cfg_uri = GlobalSecurityConfig.model_validate(
        {
            "enabled": True,
            "policyTags": {},
            "domainRules": [
                {
                    "name": "sap_uri_rule",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [{"policyTag": VALID_TAG_BANK, "matchExact": ["iban"]}],
                }
            ],
        }
    )
    assert cfg_uri.domain_rules[0].column_tags[0].policy_tag == VALID_TAG_BANK

    # Disabled entries skip alias cross-reference checks (ColumnTagRule, DomainRule, Global)
    disabled_tag_cfg = GlobalSecurityConfig.model_validate(
        {
            "enabled": True,
            "policyTags": {},
            "domainRules": [
                {
                    "name": "sap_rule",
                    "enabled": True,
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {"policyTag": "draft_alias", "enabled": False, "matchExact": ["iban"]}
                    ],
                }
            ],
        }
    )
    assert disabled_tag_cfg.domain_rules[0].column_tags[0].enabled is False

    disabled_rule_cfg = GlobalSecurityConfig.model_validate(
        {
            "enabled": True,
            "policyTags": {},
            "domainRules": [
                {
                    "name": "draft_rule",
                    "enabled": False,
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [{"policyTag": "draft_alias", "matchExact": ["iban"]}],
                }
            ],
        }
    )
    assert disabled_rule_cfg.domain_rules[0].enabled is False

    disabled_global_cfg = GlobalSecurityConfig.model_validate(
        {
            "enabled": False,
            "policyTags": {},
            "domainRules": [
                {
                    "name": "draft_rule",
                    "enabled": True,
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [{"policyTag": "draft_alias", "matchExact": ["iban"]}],
                }
            ],
        }
    )
    assert disabled_global_cfg.enabled is False


@pytest.mark.parametrize(
    "invalid_grantee",
    [
        "bob",
        "anything goes",
        "alice@example.com",
        "allUsers",
        "user:",
        "group:   ",
        "user:alice bob@example.com",
        "specialGroup:project-owners",
    ],
)
def test_iam_grantee_rejects_invalid_principal_formats(invalid_grantee: str) -> None:
    """Rejects non-IAM or malformed principal strings in both Tier 3 and Tier 2 grantees."""
    with pytest.raises(ValidationError, match="Invalid IAM grantee"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "bad_grantee_policy",
                "grantees": [invalid_grantee],
                "filterPredicate": "TRUE",
            }
        )

    with pytest.raises(ValidationError, match="Invalid IAM grantee"):
        MandatoryRowFilter.model_validate(
            {
                "name": "bad_default_grantee",
                "filterPredicate": "TRUE",
                "applyIfColumnsExist": ["mandt"],
                "defaultGrantees": [invalid_grantee],
            }
        )


@pytest.mark.parametrize("bad_key", ["Security", "SECURITY", "securty", "securtiy", "secrity"])
def test_misspelled_and_misplaced_security_keys_rejected(bad_key: str) -> None:
    """Rejects misspelled or misplaced security keys across Foundation and Product items."""
    # Foundation root item
    with pytest.raises(ValidationError, match="target\\.security"):
        SapFoundationTableItem.model_validate({"source": {"tableName": "acdoca"}, bad_key: {}})
    with pytest.raises(ValidationError, match="target\\.security"):
        SfdcFoundationTableConfig.model_validate({"source": {"tableName": "Account"}, bad_key: {}})

    # Foundation source block (both exact 'security' and typos)
    for src_bad_key in ("security", bad_key):
        with pytest.raises(ValidationError, match="target\\.security"):
            SapFoundationTableItem.model_validate(
                {"source": {"tableName": "acdoca", src_bad_key: {}}}
            )
        with pytest.raises(ValidationError, match="target\\.security"):
            SfdcFoundationTableConfig.model_validate(
                {"source": {"tableName": "Account", src_bad_key: {}}}
            )

    # Foundation target block
    with pytest.raises(ValidationError, match="security"):
        SapFoundationTarget.model_validate({bad_key: {}})
    with pytest.raises(ValidationError, match="security"):
        SfdcFoundationTarget.model_validate({bad_key: {}})

    # ProductTableItem root typos & misplaced target.security / target.<typo>
    with pytest.raises(ValidationError, match="security"):
        ProductTableItem.model_validate({"enabled": True, bad_key: {}})
    with pytest.raises(ValidationError, match="table item root"):
        ProductTableItem.model_validate({"enabled": True, "target": {"security": {}}})
    with pytest.raises(ValidationError, match="table item root"):
        ProductTableItem.model_validate({"enabled": True, "target": {bad_key: {}}})


@pytest.mark.parametrize(
    "child_key",
    ["rowAccessPolicies", "row_access_policies", "columnTags", "column_tags", "RowAccessPolicies"],
)
def test_misplaced_security_child_keys_rejected_outside_security(child_key: str) -> None:
    """Rejects TableSecurityConfig child keys placed directly outside 'security'."""
    with pytest.raises(ValidationError, match="target\\.security"):
        SapFoundationTableItem.model_validate({"source": {"tableName": "acdoca"}, child_key: {}})
    with pytest.raises(ValidationError, match="target\\.security"):
        SapFoundationTableItem.model_validate({"source": {"tableName": "acdoca", child_key: {}}})
    with pytest.raises(ValidationError, match="target\\.security"):
        SfdcFoundationTableConfig.model_validate(
            {"source": {"tableName": "Account"}, child_key: {}}
        )
    with pytest.raises(ValidationError, match="security"):
        SapFoundationTarget.model_validate({child_key: {}})
    with pytest.raises(ValidationError, match="security"):
        SfdcFoundationTarget.model_validate({child_key: {}})
    with pytest.raises(ValidationError, match="security"):
        ProductTableItem.model_validate({"enabled": False, child_key: {}})
    with pytest.raises(ValidationError, match="table item root"):
        ProductTableItem.model_validate({"enabled": True, "target": {child_key: {}}})


@pytest.mark.parametrize("bad_target_key", ["unknownTgt", "securityConfig", "rls"])
def test_foundation_target_forbids_unknown_keys(bad_target_key: str) -> None:
    """BaseFoundationTarget enforces extra='forbid' so unknown keys cannot silently drop."""
    with pytest.raises(ValidationError):
        SapFoundationTableItem.model_validate(
            {"source": {"tableName": "acdoca"}, "target": {bad_target_key: {}}}
        )
    with pytest.raises(ValidationError):
        SfdcFoundationTableConfig.model_validate(
            {"source": {"tableName": "Account"}, "target": {bad_target_key: {}}}
        )


def test_foundation_extra_ignore_and_product_extra_allow_preserved() -> None:
    """Preserves extra='ignore' on Foundation root/source and extra='allow' on ProductTableItem."""
    sap_item = SapFoundationTableItem.model_validate(
        {
            "unknownRoot": 1,
            "source": {"tableName": "acdoca", "unknownSrc": 1},
            "target": {"tableName": "acdoca"},
        }
    )
    assert sap_item.target.security is None

    prod_item = ProductTableItem.model_validate(
        {"enabled": True, "customParam": 42, "severity": "warn"}
    )
    assert prod_item.model_extra == {"customParam": 42, "severity": "warn"}


def test_allow_table_override_defaults_and_camel_case_contract() -> None:
    """Verifies allowTableOverride defaults to False and follows StrictCamelBaseModel."""
    default_rule = DomainSecurityRule.model_validate(
        {
            "name": "sap_domain",
            "moduleIds": ["erp"],
            "columnTags": [{"policyTag": VALID_TAG_BANK, "matchExact": ["iban"]}],
            "mandatoryRowFilters": [
                {
                    "name": "mandt_100",
                    "filterPredicate": "mandt = '100'",
                    "applyIfColumnsExist": ["mandt"],
                    "defaultGrantees": ["group:readers@example.com"],
                }
            ],
        }
    )
    assert default_rule.column_tags[0].allow_table_override is False
    assert default_rule.mandatory_row_filters[0].allow_table_override is False

    override_rule = DomainSecurityRule.model_validate(
        {
            "name": "sap_domain",
            "moduleIds": ["erp"],
            "columnTags": [
                {
                    "policyTag": VALID_TAG_BANK,
                    "allowTableOverride": True,
                    "matchExact": ["iban"],
                }
            ],
            "mandatoryRowFilters": [
                {
                    "name": "mandt_100",
                    "allowTableOverride": True,
                    "filterPredicate": "mandt = '100'",
                    "applyIfColumnsExist": ["mandt"],
                    "defaultGrantees": ["group:readers@example.com"],
                }
            ],
        }
    )
    assert override_rule.column_tags[0].allow_table_override is True
    assert override_rule.mandatory_row_filters[0].allow_table_override is True

    with pytest.raises(ValidationError):
        ColumnTagRule.model_validate(
            {
                "policyTag": VALID_TAG_BANK,
                "allow_table_override": True,
                "matchExact": ["iban"],
            }
        )
    with pytest.raises(ValidationError):
        MandatoryRowFilter.model_validate(
            {
                "name": "mandt_100",
                "allow_table_override": True,
                "filterPredicate": "mandt = '100'",
                "applyIfColumnsExist": ["mandt"],
                "defaultGrantees": ["group:readers@example.com"],
            }
        )


def test_base_foundation_table_item_sync_assertions_runs_without_subclass_call() -> None:
    """BaseFoundationTableItem._sync_assertions runs automatically via model_validator."""

    class _DirectFoundationItem(BaseFoundationTableItem[BaseFoundationTarget]):
        pass

    item_to_target = _DirectFoundationItem.model_validate(
        {
            "target": {"tableName": "orders"},
            "assertions": {"enabled": True, "lookbackDays": 7},
        }
    )
    assert item_to_target.target.assertions is not None
    assert item_to_target.target.assertions.lookback_days == 7

    target_to_item = _DirectFoundationItem.model_validate(
        {
            "target": {"tableName": "orders", "assertions": {"enabled": False, "lookbackDays": 3}},
        }
    )
    assert target_to_item.assertions is not None
    assert target_to_item.assertions.enabled is False
    assert target_to_item.assertions.lookback_days == 3


def test_security_schema_uses_common_base_without_security_base_model() -> None:
    """Verifies shared StrictCamelBaseModel decoupling and SecurityBaseModel removal."""
    import common.schemas.base as base_mod
    import common.schemas.gemini_schema as gemini_mod
    import common.schemas.security_schema as sec_mod

    assert not hasattr(sec_mod, "SecurityBaseModel")
    assert issubclass(GlobalSecurityConfig, base_mod.StrictCamelBaseModel)
    assert issubclass(TableSecurityConfig, base_mod.StrictCamelBaseModel)
    assert issubclass(gemini_mod.GlobalGeminiConfig, base_mod.StrictCamelBaseModel)


def test_case_insensitive_column_uniqueness_across_security_schemas() -> None:
    """Rejects case-colliding column selectors across Tier 2 and Tier 3 schemas."""
    with pytest.raises(ValidationError, match="Duplicate entries in 'matchExact'"):
        ColumnTagRule.model_validate({"policyTag": "pii_bank", "matchExact": ["MANDT", "mandt"]})

    with pytest.raises(ValidationError, match="Duplicate entries in 'matchSuffix'"):
        ColumnTagRule.model_validate({"policyTag": "pii_bank", "matchSuffix": ["_iban", "_IBAN"]})

    with pytest.raises(ValidationError, match="Duplicate entries in 'applyIfColumnsExist'"):
        MandatoryRowFilter.model_validate(
            {
                "name": "bukrs_filter",
                "filterPredicate": "bukrs = '1000'",
                "applyIfColumnsExist": ["bukrs", "BUKRS"],
                "defaultGrantees": ["group:fin@example.com"],
            }
        )

    with pytest.raises(ValidationError, match="Duplicate columnTags column key"):
        TableSecurityConfig.model_validate(
            {
                "columnTags": {
                    "MANDT": {"policyTag": VALID_TAG_BANK},
                    "mandt": {"policyTag": None},
                }
            }
        )


def test_security_build_context_exported_in_builders_and_sdk_all() -> None:
    """Ensures SecurityBuildContext is exported in __all__ across context, base, and sdk."""
    import common.builders.base as base_builders_mod
    import common.builders.context as context_mod
    import common.sdk as sdk_mod

    assert "SecurityBuildContext" in context_mod.__all__
    assert "SecurityBuildContext" in base_builders_mod.__all__
    assert "SecurityBuildContext" in sdk_mod.__all__
    assert base_builders_mod.SecurityBuildContext is context_mod.SecurityBuildContext


def test_case_insensitive_iam_grantee_uniqueness_preserves_federated_subjects() -> None:
    """Rejects case-duplicate email/domain grantees while keeping principal:// case-sensitive."""
    from common.schemas.security_schema import RowAccessPolicyConfig, normalize_iam_grantee_key

    assert normalize_iam_grantee_key("group:Finance@Example.COM") == "group:finance@example.com"
    assert (
        normalize_iam_grantee_key("principal://iam.googleapis.com/locations/global/subject/Alice")
        == "principal://iam.googleapis.com/locations/global/subject/Alice"
    )

    with pytest.raises(ValidationError, match="Duplicate entries in 'defaultGrantees'"):
        MandatoryRowFilter.model_validate(
            {
                "name": "bukrs_filter",
                "filterPredicate": "bukrs = '1000'",
                "applyIfColumnsExist": ["bukrs"],
                "defaultGrantees": ["group:Finance@example.com", "group:finance@example.com"],
            }
        )

    with pytest.raises(ValidationError, match="Duplicate entries in 'grantees'"):
        RowAccessPolicyConfig.model_validate(
            {
                "name": "orders_rls",
                "filterPredicate": "bukrs = '1000'",
                "grantees": ["user:Alice@example.com", "user:alice@example.com"],
            }
        )

    pol = RowAccessPolicyConfig.model_validate(
        {
            "name": "federated_rls",
            "filterPredicate": "TRUE",
            "grantees": [
                "principal://iam.googleapis.com/locations/global/workforcePools/p/subject/Alice",
                "principal://iam.googleapis.com/locations/global/workforcePools/p/subject/alice",
            ],
        }
    )
    assert len(pol.grantees) == 2
