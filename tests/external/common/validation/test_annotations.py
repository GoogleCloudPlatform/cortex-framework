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

import functools
import json
import os
import pathlib
import re
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

import pydantic
import pytest
import sqlglot
import yaml
from sqlglot import exp

from common.builders.versioned_product_builder import VersionedProductBuilder
from common.schemas import annotation_schema
from common.schemas.config_schema import GlobalConfig, NamespaceConfig
from common.schemas.sap_schemas import SapProductTableSettings
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.module_catalog import ModuleCatalog
from common.services.workspace_resolver import WorkspaceResolver
from common.utils.file_utils import SafeLoader


@functools.lru_cache(maxsize=2048)
def _load_yaml_by_stat(
    path_str: str,
    mtime_ns: int,
    ctime_ns: int,
    size: int,
    inode: int,
) -> Any:
    """Loads a YAML file with SafeLoader, keyed on path and filesystem stat metadata."""
    del mtime_ns, ctime_ns, size, inode
    with open(path_str, encoding="utf-8") as f:
        return yaml.load(f, Loader=SafeLoader)


def _load_yaml_cached(yaml_path: pathlib.Path) -> Any:
    """Loads a YAML file with SafeLoader, caching read-only parses by path and stat metadata.

    Callers must treat the returned structure as read-only to avoid mutating cached entries.
    """
    resolved = yaml_path.resolve()
    st = resolved.stat()
    return _load_yaml_by_stat(str(resolved), st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


_SHIPPED_NAMESPACES = ("cortex", "cortex_samples", "cortex_v6_compatibility")
_JS_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_SFDC_CUSTOM_IDENTIFIER_RE = re.compile(
    r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*(?:__[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*)+\b"
)
_VALID_BQ_COLUMN_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SAP_IDENTIFIER_RE = re.compile(r"(?:/[A-Za-z0-9_]+/[A-Za-z0-9_]+|\b[A-Za-z_][A-Za-z0-9_]*\b)")

# Configurable registry of non-core SAP add-on / industry extension technical
# field prefixes excluded from baseline SAP foundation annotations and
# first-party SAP data product definitions/annotations because they are not
# uniformly present across supported ECC / S/4HANA releases and connectors.
EXCLUDED_SAP_ADDON_PREFIXES: tuple[str, ...] = (
    "fsh_",  # LO-FSH: SAP Fashion Management (EA-FASHION/EA-RETAIL on ECC, S4CORE on S/4HANA)
    "arun_",  # LO-RFM-ARN: Order Allocation Run (S/4HANA Fashion/Retail)
    "vso_",  # /VSO/: Vehicle Space Optimization (DSD_MP; normalized from '/VSO/')
    "dsd_",  # /DSD/: Direct Store Delivery (DSD_MP; normalized from '/DSD/')
)

# ACDOCA Profitability Analysis (CO-PA) characteristic columns. SAP generates every characteristic
# of every account-based CO-PA operating concern (KEA0) into the append ``APPEND_EEW_ACDOC_COPA``,
# which ACDOCA includes via ``INCL_EEW_ACDOC_COPA`` with the structural suffix ``_PA``. The set
# differs per SAP system (e.g. ``kmbrnd_pa``, ``ww001_pa``, ``werks_pa``), so no ``*_pa`` field may
# be shipped in baseline SAP foundation annotations or first-party SAP data products. Only the
# SAP-delivered placeholder of ``INCL_EEW_ACDOC_COPA`` itself exists on every S/4HANA system.
SAP_COPA_CHARACTERISTIC_SUFFIX = "_pa"
ALLOWED_SAP_PA_SUFFIX_FIELDS: tuple[str, ...] = ("acdoc_copa_eew_dummy_pa",)


def _iter_shipped_namespace_dirs(repo_root: pathlib.Path) -> list[pathlib.Path]:
    data_modules_dir = repo_root / "src" / "data_modules"
    assert data_modules_dir.is_dir(), f"Missing data_modules directory: {data_modules_dir}"
    return [data_modules_dir / ns for ns in _SHIPPED_NAMESPACES if (data_modules_dir / ns).is_dir()]


def _collect_missing_field_descriptions(
    fields_list: list[Any],
    rel_path: pathlib.Path,
    missing: list[str],
    prefix: str = "",
) -> None:
    """Recursively checks top-level and nested struct fields for non-empty descriptions."""
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        raw_name = str(field.get("name", "")).strip() or "UNKNOWN_FIELD"
        full_name = f"{prefix}.{raw_name}" if prefix else raw_name
        if "description" not in field or not field["description"]:
            missing.append(f"{rel_path}: Field '{full_name}' is missing a description.")
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            _collect_missing_field_descriptions(nested, rel_path, missing, prefix=full_name)


def _collect_pk_suffix_violations(
    fields_list: list[Any],
    rel_path: pathlib.Path,
    violations: list[str],
    prefix: str = "",
) -> None:
    """Recursively checks top-level and nested struct fields for forbidden ', PK' suffixes."""
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        raw_name = str(field.get("name", "")).strip() or "UNKNOWN_FIELD"
        full_name = f"{prefix}.{raw_name}" if prefix else raw_name
        desc = str(field.get("description", "")).strip()
        if desc.endswith(", PK") or desc.endswith(",PK"):
            violations.append(f"{rel_path}: Field '{full_name}' has forbidden PK suffix: '{desc}'")
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            _collect_pk_suffix_violations(nested, rel_path, violations, prefix=full_name)


def _collect_duplicate_field_names(
    fields_list: list[Any],
    rel_path: pathlib.Path,
    duplicates: list[str],
    prefix: str = "",
) -> None:
    """Recursively reports duplicate (case-insensitive) field names at every nesting level."""
    seen: dict[str, str] = {}
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        raw_name = str(field.get("name", "")).strip()
        full_name = f"{prefix}.{raw_name}" if prefix else raw_name
        if raw_name:
            if raw_name.lower() in seen:
                duplicates.append(
                    f"{rel_path}: Duplicate field name '{full_name}' "
                    f"(already defined as '{seen[raw_name.lower()]}')."
                )
            else:
                seen[raw_name.lower()] = full_name
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            _collect_duplicate_field_names(nested, rel_path, duplicates, prefix=full_name)


def test_annotations_have_descriptions(repo_root: pathlib.Path):
    """
    Validates that all annotation YAML files in data_foundation and data_product
    have descriptions at both the top level and for each field.
    """
    target_dirs = _iter_shipped_namespace_dirs(repo_root)

    missing_descriptions: list[str] = []

    for target in target_dirs:
        # Find all YAML files that are inside an 'annotations' directory (or subdirectory of it)
        for yaml_file in sorted(target.rglob("*.yaml")):
            if "annotations" in yaml_file.parts:
                rel_path = yaml_file.relative_to(repo_root)
                try:
                    data = _load_yaml_cached(yaml_file)
                except Exception as e:
                    missing_descriptions.append(f"Failed to parse {rel_path}: {e}")
                    continue

                if not isinstance(data, dict):
                    missing_descriptions.append(
                        f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
                    )
                    continue

                # Check top-level description
                if "description" not in data or not data["description"]:
                    missing_descriptions.append(f"{rel_path}: Top-level description is missing.")

                # Check fields recursively
                fields = data.get("fields", [])
                if isinstance(fields, list):
                    _collect_missing_field_descriptions(fields, rel_path, missing_descriptions)

    if missing_descriptions:
        error_msg = "\n".join(
            ["The following annotations are missing descriptions:"] + missing_descriptions
        )
        pytest.fail(error_msg)


def test_no_pk_suffix_in_annotations(repo_root: pathlib.Path):
    """
    Validates that no annotation field descriptions end with ', PK' or ',PK' suffix.
    Primary key metadata should not be encoded into user-facing column descriptions
    to reflect BigQuery reality and prevent confusion with Dataform uniqueKey mechanisms.
    """
    target_dirs = _iter_shipped_namespace_dirs(repo_root)

    pk_violations: list[str] = []

    for target in target_dirs:
        for yaml_file in sorted(target.rglob("*.yaml")):
            if "annotations" in yaml_file.parts:
                rel_path = yaml_file.relative_to(repo_root)
                try:
                    data = _load_yaml_cached(yaml_file)
                except Exception as e:
                    pk_violations.append(f"Failed to parse {rel_path}: {e}")
                    continue

                if not isinstance(data, dict):
                    pk_violations.append(
                        f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
                    )
                    continue

                fields = data.get("fields", [])
                if isinstance(fields, list):
                    _collect_pk_suffix_violations(fields, rel_path, pk_violations)

    if pk_violations:
        error_msg = "\n".join(
            ["The following annotations have forbidden ', PK' suffixes:"] + pk_violations
        )
        pytest.fail(error_msg)


def is_sfdc_custom_field(field_name: str) -> bool:
    """Returns True if a Salesforce field name is a custom or managed-package field.

    Salesforce's Metadata API reserves '__' (double underscore) as the system
    delimiter for managed-package namespace prefixes (<Namespace>__) and custom/system
    type suffixes (__c, __pc, __s, __r, __x, __b, __e, __mdt), and prohibits two
    consecutive underscores inside user-defined DeveloperNames. Standard SObject API
    names are strictly PascalCase without underscores.
    """
    return "__" in field_name


def test_annotation_schema_strict_keys(repo_root: pathlib.Path):
    """Validates that all annotation YAML files conform strictly to TableAnnotation."""
    target_dirs = _iter_shipped_namespace_dirs(repo_root)

    schema_violations: list[str] = []

    for target in target_dirs:
        for yaml_file in sorted(target.rglob("*.yaml")):
            if "annotations" not in yaml_file.parts:
                continue
            rel_path = yaml_file.relative_to(repo_root)
            try:
                data = _load_yaml_cached(yaml_file)
            except Exception as e:
                schema_violations.append(f"Failed to parse {rel_path}: {e}")
                continue

            try:
                annotation_schema.TableAnnotation.model_validate(data)
            except pydantic.ValidationError as e:
                schema_violations.append(f"{rel_path}: {e}")

    if schema_violations:
        error_msg = "\n".join(
            ["The following annotations failed TableAnnotation schema validation:"]
            + schema_violations
        )
        pytest.fail(error_msg)


def test_no_duplicate_field_names_in_annotations(repo_root: pathlib.Path):
    """Validates that annotation YAMLs have no case-insensitive duplicate sibling field names."""
    target_dirs = _iter_shipped_namespace_dirs(repo_root)

    duplicate_fields: list[str] = []

    for target in target_dirs:
        for yaml_file in sorted(target.rglob("*.yaml")):
            if "annotations" not in yaml_file.parts:
                continue
            rel_path = yaml_file.relative_to(repo_root)
            try:
                data = _load_yaml_cached(yaml_file)
            except Exception as e:
                duplicate_fields.append(f"Failed to parse {rel_path}: {e}")
                continue

            if not isinstance(data, dict):
                duplicate_fields.append(
                    f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
                )
                continue

            fields = data.get("fields", [])
            if isinstance(fields, list):
                _collect_duplicate_field_names(fields, rel_path, duplicate_fields)

    if duplicate_fields:
        error_msg = "\n".join(
            ["The following annotations contain duplicate field names:"] + duplicate_fields
        )
        pytest.fail(error_msg)


def test_no_duplicate_field_names_in_annotations_rejects_duplicates(
    tmp_path: pathlib.Path,
):
    """Verifies that case-variant sibling duplicate field names fail annotation validation."""
    ann_dir = tmp_path / "src" / "data_modules" / "cortex" / "sap" / "annotations"
    ann_dir.mkdir(parents=True)
    (ann_dir / "orders.yaml").write_text(
        "description: Orders table\n"
        "fields:\n"
        "  - name: MANDT\n"
        "    description: Client\n"
        "  - name: mandt\n"
        "    description: Duplicate client\n"
        "  - name: lines\n"
        "    description: Order lines\n"
        "    fields:\n"
        "      - name: ItemId\n"
        "        description: Line item ID\n"
        "      - name: itemid\n"
        "        description: Duplicate line item ID\n",
        encoding="utf-8",
    )

    with pytest.raises(pytest.fail.Exception, match="duplicate field names") as exc_info:
        test_no_duplicate_field_names_in_annotations(tmp_path)
    err_text = str(exc_info.value)
    assert "Duplicate field name 'mandt' (already defined as 'MANDT')." in err_text
    assert "Duplicate field name 'lines.itemid' (already defined as 'lines.ItemId')." in err_text


def _collect_sfdc_custom_field_violations(
    fields_list: list[Any],
    rel_path: pathlib.Path,
    violations: list[str],
    prefix: str = "",
) -> None:
    """Recursively collects custom field violations from SFDC annotation fields."""
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).strip()
        full_name = f"{prefix}.{name}" if (prefix and name) else (name or prefix)
        if name and is_sfdc_custom_field(name):
            violations.append(
                f"{rel_path}: Custom field '{full_name}' must not be present in SFDC annotations."
            )
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            fallback_prefix = f"{prefix}.UNKNOWN_FIELD" if prefix else "UNKNOWN_FIELD"
            nested_prefix = full_name or fallback_prefix
            _collect_sfdc_custom_field_violations(
                nested, rel_path, violations, prefix=nested_prefix
            )


def test_no_custom_fields_in_sfdc_annotations(repo_root: pathlib.Path):
    """Validates that SFDC foundation and product annotations exclude custom fields.

    All tables in src/data_modules/cortex/sfdc/foundations/sfdc/annotations (and SFDC
    data products) must not have annotations for custom or managed-package fields
    (any field name containing '__', including __c, __pc, __s, __r, or namespace__ prefixes).
    """
    sfdc_dir = repo_root / "src" / "data_modules" / "cortex" / "sfdc"
    assert sfdc_dir.is_dir(), f"Missing SFDC data_modules directory: {sfdc_dir}"

    custom_field_violations: list[str] = []

    for yaml_file in sorted(sfdc_dir.rglob("*.yaml")):
        if "annotations" not in yaml_file.parts:
            continue
        rel_path = yaml_file.relative_to(repo_root)
        try:
            data = _load_yaml_cached(yaml_file)
        except Exception as e:
            custom_field_violations.append(f"Failed to parse {rel_path}: {e}")
            continue

        if not isinstance(data, dict):
            custom_field_violations.append(
                f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
            )
            continue

        fields = data.get("fields", [])
        if isinstance(fields, list):
            _collect_sfdc_custom_field_violations(fields, rel_path, custom_field_violations)

    if custom_field_violations:
        error_msg = "\n".join(
            ["The following SFDC annotations contain forbidden custom fields:"]
            + custom_field_violations
        )
        pytest.fail(error_msg)


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        "table: accounts\ndescription: Valid desc\nfields: []\n",
        "- name: AccountId\n  description: Sequence at root\n",
        "",
    ],
    ids=["extra_top_level_key", "non_mapping_list", "empty_file_none"],
)
def test_annotation_schema_strict_keys_rejects_invalid_yaml(
    tmp_path: pathlib.Path, invalid_yaml: str
):
    """Verifies that test_annotation_schema_strict_keys fails on extra keys or non-dict YAML."""
    ann_dir = tmp_path / "src" / "data_modules" / "cortex" / "sfdc" / "annotations"
    ann_dir.mkdir(parents=True)
    (ann_dir / "accounts.yaml").write_text(invalid_yaml, encoding="utf-8")

    with pytest.raises(pytest.fail.Exception, match="failed TableAnnotation schema validation"):
        test_annotation_schema_strict_keys(tmp_path)


@pytest.mark.parametrize(
    ("invalid_yaml", "expected_substr"),
    [
        (
            "description: Account table\nfields:\n  - name: Custom_Field__c\n"
            "    description: Custom\n",
            "Custom_Field__c",
        ),
        (
            "- name: Custom_Field__c\n",
            "Expected a YAML mapping",
        ),
        (
            "description: Orders\n"
            "fields:\n"
            "  - name: items\n"
            "    description: Items\n"
            "    fields:\n"
            "      - name: Custom_Sub__c\n"
            "        description: Custom nested field\n",
            "items.Custom_Sub__c",
        ),
        (
            "description: Orders\n"
            "fields:\n"
            "  - name: items\n"
            "    description: Items\n"
            "    subfields:\n"
            "      - name: Pkg__Rel__r\n"
            "        description: Managed package nested field\n",
            "items.Pkg__Rel__r",
        ),
    ],
    ids=[
        "custom_field_double_underscore",
        "non_mapping_yaml",
        "nested_fields_custom_subfield",
        "nested_subfields_package_rel",
    ],
)
def test_no_custom_fields_in_sfdc_annotations_rejects_custom_fields(
    tmp_path: pathlib.Path,
    invalid_yaml: str,
    expected_substr: str,
):
    """Verifies that test_no_custom_fields_in_sfdc_annotations fails on custom fields."""
    ann_dir = (
        tmp_path
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "foundations"
        / "sfdc"
        / "annotations"
    )
    ann_dir.mkdir(parents=True)
    (ann_dir / "Account.yaml").write_text(invalid_yaml, encoding="utf-8")

    with pytest.raises(pytest.fail.Exception, match="contain forbidden custom fields") as exc_info:
        test_no_custom_fields_in_sfdc_annotations(tmp_path)
    assert expected_substr in str(exc_info.value)


def test_no_custom_fields_in_sfdc_definitions(repo_root: pathlib.Path):
    """Validates that SFDC Dataform .js definitions do not reference custom or package fields.

    Because SFDC data products alias output columns to snake_case (e.g., acct.Region__c AS
    region_c), checking annotations alone cannot catch custom fields projected under a
    single-underscore alias. This test scans all SFDC definitions/*.js files (with JS comments
    stripped) for Salesforce double-underscore custom or managed-package identifiers.
    """
    sfdc_dir = repo_root / "src" / "data_modules" / "cortex" / "sfdc"
    assert sfdc_dir.is_dir(), f"Missing SFDC data_modules directory: {sfdc_dir}"

    custom_field_violations: list[str] = []

    for js_file in sorted(sfdc_dir.rglob("*.js")):
        if "definitions" not in js_file.parts:
            continue
        rel_path = js_file.relative_to(repo_root)
        stripped = _JS_COMMENT_RE.sub("", js_file.read_text(encoding="utf-8"))
        for match in sorted(set(_SFDC_CUSTOM_IDENTIFIER_RE.findall(stripped))):
            if is_sfdc_custom_field(match):
                custom_field_violations.append(
                    f"{rel_path}: Custom field identifier '{match}' "
                    "must not be referenced in SFDC definitions."
                )

    if custom_field_violations:
        error_msg = "\n".join(
            ["The following SFDC definitions reference forbidden custom fields:"]
            + custom_field_violations
        )
        pytest.fail(error_msg)


def test_no_custom_fields_in_sfdc_definitions_rejects_custom_fields(
    tmp_path: pathlib.Path,
):
    """Verifies that test_no_custom_fields_in_sfdc_definitions catches custom fields."""
    defs_dir = (
        tmp_path
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "products"
        / "accounts"
        / "definitions"
    )
    defs_dir.mkdir(parents=True)
    (defs_dir / "accounts.js").write_text(
        "// ___MODULE_CONTEXT___\n"
        "SELECT acct.Id AS account_id, acct.Data_Quality_Score__c AS dqs, "
        "u.LassoPlus__Google_ID__c AS gid FROM account AS acct;\n",
        encoding="utf-8",
    )

    with pytest.raises(
        pytest.fail.Exception,
        match="Data_Quality_Score__c[\\s\\S]*LassoPlus__Google_ID__c",
    ):
        test_no_custom_fields_in_sfdc_definitions(tmp_path)


def _normalize_sap_addon_token(token: str) -> str:
    """Normalizes a leading SAP '/<ns>/' namespace segment into '<ns>_' form."""
    lowered = token.strip().lower()
    if lowered.startswith("/"):
        return re.sub(r"^/([^/]+)/", r"\1_", lowered)
    return lowered


def find_excluded_sap_addon_prefix(
    field_name: str,
    excluded_prefixes: tuple[str, ...] = EXCLUDED_SAP_ADDON_PREFIXES,
) -> str | None:
    """Returns the matching excluded SAP add-on prefix for a column name, if any.

    Matches both raw SAP technical column names (e.g., ``fsh_season``, ``arun_fix_batch``,
    ``/cwm/kalab``) and friendly Cortex data product aliases embedding the technical name
    (e.g., ``season_fsh_season``, ``allocated_stock_quantity_fsh_salloc_qty``).
    """
    normalized_name = _normalize_sap_addon_token(field_name)
    if not normalized_name:
        return None
    for prefix in excluded_prefixes:
        norm_prefix = _normalize_sap_addon_token(prefix)
        if not norm_prefix:
            continue
        if normalized_name.startswith(norm_prefix) or f"_{norm_prefix}" in normalized_name:
            return prefix
    return None


def find_excluded_sap_generated_copa_field(
    field_name: str,
    allowed_fields: tuple[str, ...] = ALLOWED_SAP_PA_SUFFIX_FIELDS,
) -> str | None:
    """Returns the normalized name if it is a system-specific ACDOCA CO-PA ``*_pa`` field.

    Any raw technical name (``kmbrnd_pa``, ``ww001_pa``) or Cortex alias (``brand_kmbrnd_pa``)
    ending in ``_pa`` matches, except names that are (or end with ``_`` plus) an allowlisted
    SAP-delivered field such as ``acdoc_copa_eew_dummy_pa``.
    """
    normalized_name = field_name.strip().lower()
    if not normalized_name.endswith(SAP_COPA_CHARACTERISTIC_SUFFIX):
        return None
    for allowed in allowed_fields:
        if normalized_name == allowed or normalized_name.endswith(f"_{allowed}"):
            return None
    return normalized_name


def _collect_invalid_bq_column_names(
    fields_list: list, rel_path: pathlib.Path, violations: list[str]
) -> None:
    """Recursively collects field names that are not valid BigQuery identifiers."""
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).strip()
        if name and not _VALID_BQ_COLUMN_NAME_RE.match(name):
            violations.append(
                f"{rel_path}: Field name '{name}' is not a valid BigQuery column identifier "
                "(expected ^[A-Za-z_][A-Za-z0-9_]*$; un-normalized SAP '/<ns>/' names must be "
                "normalized or excluded)."
            )
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            _collect_invalid_bq_column_names(nested, rel_path, violations)


def test_annotation_field_names_are_valid_bigquery_identifiers(repo_root: pathlib.Path):
    """Validates that all shipped annotation field names are valid BigQuery identifiers.

    BigQuery column names must match ``^[A-Za-z_][A-Za-z0-9_]*$``. Un-normalized SAP
    namespace column names such as ``/cwm/kalab`` or ``/sapmp/ltxa1`` contain literal
    slashes and cannot exist as standard BigQuery columns after connector normalization.
    """
    target_dirs = _iter_shipped_namespace_dirs(repo_root)
    invalid_names: list[str] = []

    for target in target_dirs:
        for yaml_file in sorted(target.rglob("*.yaml")):
            if "annotations" not in yaml_file.parts:
                continue
            rel_path = yaml_file.relative_to(repo_root)
            try:
                data = _load_yaml_cached(yaml_file)
            except Exception as e:
                invalid_names.append(f"Failed to parse {rel_path}: {e}")
                continue

            if not isinstance(data, dict):
                invalid_names.append(
                    f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
                )
                continue

            fields = data.get("fields", [])
            if isinstance(fields, list):
                _collect_invalid_bq_column_names(fields, rel_path, invalid_names)

    if invalid_names:
        error_msg = "\n".join(
            ["The following annotation files contain invalid BigQuery column names:"]
            + invalid_names
        )
        pytest.fail(error_msg)


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        "description: MKOL table\nfields:\n  - name: /cwm/kalab\n    description: Parallel qty\n",
        "description: STPO table\nfields:\n  - name: /sapmp/ltxa1\n    description: Long text\n",
        (
            "description: Nested struct\nfields:\n  - name: details\n    description: Details\n"
            "    fields:\n      - name: /cwm/meins\n        description: Parallel UoM\n"
        ),
        "- name: /cwm/kalab\n",
    ],
    ids=["slash_cwm_field", "slash_sapmp_field", "nested_slash_subfield", "non_mapping_yaml"],
)
def test_annotation_field_names_are_valid_bigquery_identifiers_rejects_invalid_names(
    tmp_path: pathlib.Path, invalid_yaml: str
):
    """Verifies that invalid BigQuery column names (including '/<ns>/') are rejected."""
    ann_dir = (
        tmp_path / "src" / "data_modules" / "cortex" / "sap" / "foundations" / "sap" / "annotations"
    )
    ann_dir.mkdir(parents=True)
    (ann_dir / "mkol.yaml").write_text(invalid_yaml, encoding="utf-8")

    with pytest.raises(pytest.fail.Exception, match="invalid BigQuery column names"):
        test_annotation_field_names_are_valid_bigquery_identifiers(tmp_path)


def _collect_excluded_sap_addon_fields(
    fields_list: list,
    rel_path: pathlib.Path,
    violations: list[str],
    excluded_prefixes: tuple[str, ...] = EXCLUDED_SAP_ADDON_PREFIXES,
) -> None:
    """Recursively collects excluded SAP add-on fields from an annotation fields list."""
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).strip()
        matched_prefix = find_excluded_sap_addon_prefix(name, excluded_prefixes) if name else None
        if matched_prefix is not None:
            violations.append(
                f"{rel_path}: Excluded SAP add-on field '{name}' "
                f"(matches prefix '{matched_prefix}') must not be present in SAP annotations."
            )
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            _collect_excluded_sap_addon_fields(nested, rel_path, violations, excluded_prefixes)


def test_no_excluded_sap_addon_fields_in_sap_annotations(repo_root: pathlib.Path):
    """Validates that SAP foundation and product annotations exclude optional add-on prefixes.

    Optional SAP Industry Solution and Add-On fields listed in ``EXCLUDED_SAP_ADDON_PREFIXES``
    are absent in standard SAP ECC / S/4HANA systems and are not shipped in baseline Cortex
    SAP annotations.
    """
    sap_dir = repo_root / "src" / "data_modules" / "cortex" / "sap"
    assert sap_dir.is_dir(), f"Missing SAP data_modules directory: {sap_dir}"

    addon_violations: list[str] = []

    for yaml_file in sorted(sap_dir.rglob("*.yaml")):
        if "annotations" not in yaml_file.parts:
            continue
        rel_path = yaml_file.relative_to(repo_root)
        try:
            data = _load_yaml_cached(yaml_file)
        except Exception as e:
            addon_violations.append(f"Failed to parse {rel_path}: {e}")
            continue

        if not isinstance(data, dict):
            addon_violations.append(
                f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
            )
            continue

        fields = data.get("fields", [])
        if isinstance(fields, list):
            _collect_excluded_sap_addon_fields(fields, rel_path, addon_violations)

    if addon_violations:
        error_msg = "\n".join(
            ["The following SAP annotations contain excluded SAP add-on fields:"] + addon_violations
        )
        pytest.fail(error_msg)


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        "description: VBAP table\nfields:\n  - name: fsh_season\n    description: Season\n",
        "description: MARC table\nfields:\n  - name: arun_fix_batch\n    description: Batch\n",
        "description: KNA1 table\nfields:\n  - name: vso_r_pkgrp\n    description: Packing\n",
        "description: MARA table\nfields:\n  - name: dsd_sv_cnt_grp\n    description: DSD\n",
        ("description: Product\nfields:\n  - name: season_fsh_season\n    description: Season\n"),
        (
            "description: Nested\nfields:\n  - name: details\n    description: Details\n"
            "    fields:\n      - name: fsh_collection\n        description: Collection\n"
        ),
        "- name: fsh_season\n",
    ],
    ids=[
        "fsh_prefix",
        "arun_prefix",
        "vso_prefix",
        "dsd_prefix",
        "product_friendly_fsh",
        "nested_fsh_subfield",
        "non_mapping_yaml",
    ],
)
def test_no_excluded_sap_addon_fields_in_sap_annotations_rejects_excluded_fields(
    tmp_path: pathlib.Path, invalid_yaml: str
):
    """Verifies that test_no_excluded_sap_addon_fields_in_sap_annotations rejects add-on fields."""
    ann_dir = (
        tmp_path / "src" / "data_modules" / "cortex" / "sap" / "foundations" / "sap" / "annotations"
    )
    ann_dir.mkdir(parents=True)
    (ann_dir / "vbap.yaml").write_text(invalid_yaml, encoding="utf-8")

    with pytest.raises(pytest.fail.Exception, match="contain excluded SAP add-on fields"):
        test_no_excluded_sap_addon_fields_in_sap_annotations(tmp_path)


def test_no_excluded_sap_addon_fields_in_sap_definitions(repo_root: pathlib.Path):
    """Validates that SAP Dataform .js definitions do not reference excluded SAP add-on fields."""
    sap_dir = repo_root / "src" / "data_modules" / "cortex" / "sap"
    assert sap_dir.is_dir(), f"Missing SAP data_modules directory: {sap_dir}"

    addon_violations: list[str] = []

    for js_file in sorted(sap_dir.rglob("*.js")):
        if "definitions" not in js_file.parts:
            continue
        rel_path = js_file.relative_to(repo_root)
        stripped = _JS_COMMENT_RE.sub("", js_file.read_text(encoding="utf-8"))
        for match in sorted(set(_SAP_IDENTIFIER_RE.findall(stripped))):
            matched_prefix = find_excluded_sap_addon_prefix(match)
            if matched_prefix is not None:
                addon_violations.append(
                    f"{rel_path}: Excluded SAP add-on identifier '{match}' "
                    f"(matches prefix '{matched_prefix}') must not be referenced "
                    "in SAP definitions."
                )

    if addon_violations:
        error_msg = "\n".join(
            ["The following SAP definitions reference excluded SAP add-on fields:"]
            + addon_violations
        )
        pytest.fail(error_msg)


def test_no_excluded_sap_addon_fields_in_sap_definitions_rejects_excluded_fields(
    tmp_path: pathlib.Path,
):
    """Verifies that test_no_excluded_sap_addon_fields_in_sap_definitions catches add-on fields."""
    defs_dir = (
        tmp_path
        / "src"
        / "data_modules"
        / "cortex"
        / "sap"
        / "products"
        / "sales_orders"
        / "definitions"
    )
    defs_dir.mkdir(parents=True)
    (defs_dir / "sales_orders.js").write_text(
        "// ___MODULE_CONTEXT___\n"
        "SELECT vbap.mandt AS client_mandt, vbap.fsh_season AS season_fsh_season, "
        "marc.arun_fix_batch, kna1.vso_r_pkgrp, mara.dsd_sv_cnt_grp FROM vbap;\n",
        encoding="utf-8",
    )

    with pytest.raises(
        pytest.fail.Exception,
        match="arun_fix_batch[\\s\\S]*dsd_sv_cnt_grp[\\s\\S]*fsh_season[\\s\\S]*vso_r_pkgrp",
    ):
        test_no_excluded_sap_addon_fields_in_sap_definitions(tmp_path)


@pytest.mark.parametrize(
    ("field_name", "prefixes", "expected"),
    [
        ("fsh_season", EXCLUDED_SAP_ADDON_PREFIXES, "fsh_"),
        ("FSH_COLLECTION", EXCLUDED_SAP_ADDON_PREFIXES, "fsh_"),
        ("allocated_stock_quantity_fsh_salloc_qty", EXCLUDED_SAP_ADDON_PREFIXES, "fsh_"),
        ("arun_fix_batch", EXCLUDED_SAP_ADDON_PREFIXES, "arun_"),
        ("vso_r_pkgrp", EXCLUDED_SAP_ADDON_PREFIXES, "vso_"),
        ("dsd_sv_cnt_grp", EXCLUDED_SAP_ADDON_PREFIXES, "dsd_"),
        ("/cwm/kalab", ("cwm_",), "cwm_"),
        ("/bev1/luleinh", ("/bev1/", "cwm_"), "/bev1/"),
        ("parallel_qty_cwm_kalab", ("cwm_",), "cwm_"),
        ("client_mandt", EXCLUDED_SAP_ADDON_PREFIXES, None),
        ("fashion_indicator", EXCLUDED_SAP_ADDON_PREFIXES, None),
    ],
)
def test_find_excluded_sap_addon_prefix_supports_multiple_namespaces(
    field_name: str, prefixes: tuple[str, ...], expected: str | None
):
    """Verifies configurable multi-namespace SAP add-on matching and normalization."""
    assert find_excluded_sap_addon_prefix(field_name, prefixes) == expected


def _collect_excluded_sap_generated_copa_fields(
    fields_list: list, rel_path: pathlib.Path, violations: list[str]
) -> None:
    """Recursively collects system-specific ACDOCA CO-PA ``*_pa`` fields from annotations."""
    for field in fields_list:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).strip()
        matched = find_excluded_sap_generated_copa_field(name) if name else None
        if matched is not None:
            violations.append(
                f"{rel_path}: System-specific CO-PA field '{name}' (structural "
                f"'{SAP_COPA_CHARACTERISTIC_SUFFIX}' suffix) must not be present in SAP "
                "annotations."
            )
        nested = field.get("fields") or field.get("subfields")
        if isinstance(nested, list):
            _collect_excluded_sap_generated_copa_fields(nested, rel_path, violations)


def test_no_generated_copa_fields_in_sap_annotations(repo_root: pathlib.Path):
    """Validates that SAP annotations exclude operating-concern-specific ACDOCA ``*_pa`` fields.

    These columns only exist on SAP systems whose account-based CO-PA operating concerns define
    the same characteristics, so shipping them breaks deployments elsewhere.
    """
    sap_dir = repo_root / "src" / "data_modules" / "cortex" / "sap"
    assert sap_dir.is_dir(), f"Missing SAP data_modules directory: {sap_dir}"

    violations: list[str] = []
    for yaml_file in sorted(sap_dir.rglob("*.yaml")):
        if "annotations" not in yaml_file.parts:
            continue
        rel_path = yaml_file.relative_to(repo_root)
        try:
            data = _load_yaml_cached(yaml_file)
        except Exception as e:
            violations.append(f"Failed to parse {rel_path}: {e}")
            continue
        if not isinstance(data, dict):
            violations.append(
                f"{rel_path}: Expected a YAML mapping (dict), got {type(data).__name__}."
            )
            continue
        fields = data.get("fields", [])
        if isinstance(fields, list):
            _collect_excluded_sap_generated_copa_fields(fields, rel_path, violations)

    if violations:
        pytest.fail(
            "\n".join(
                ["The following SAP annotations contain system-specific CO-PA fields:"] + violations
            )
        )


def test_no_generated_copa_fields_in_sap_definitions(repo_root: pathlib.Path):
    """Validates that SAP Dataform definitions do not reference system-specific CO-PA fields."""
    sap_dir = repo_root / "src" / "data_modules" / "cortex" / "sap"
    assert sap_dir.is_dir(), f"Missing SAP data_modules directory: {sap_dir}"

    violations: list[str] = []
    for js_file in sorted(sap_dir.rglob("*.js")):
        if "definitions" not in js_file.parts:
            continue
        rel_path = js_file.relative_to(repo_root)
        stripped = _JS_COMMENT_RE.sub("", js_file.read_text(encoding="utf-8"))
        for match in sorted(set(_SAP_IDENTIFIER_RE.findall(stripped))):
            matched = find_excluded_sap_generated_copa_field(match)
            if matched is not None:
                violations.append(
                    f"{rel_path}: System-specific CO-PA identifier '{match}' (structural "
                    f"'{SAP_COPA_CHARACTERISTIC_SUFFIX}' suffix) must not be referenced in SAP "
                    "definitions."
                )

    if violations:
        pytest.fail(
            "\n".join(
                ["The following SAP definitions reference system-specific CO-PA fields:"]
                + violations
            )
        )


def test_no_generated_copa_fields_in_sap_annotations_rejects_fields(tmp_path: pathlib.Path):
    """Verifies that the annotation guard rejects raw and aliased CO-PA ``*_pa`` fields."""
    foundation_dir = (
        tmp_path / "src" / "data_modules" / "cortex" / "sap" / "foundations" / "sap" / "annotations"
    )
    foundation_dir.mkdir(parents=True)
    (foundation_dir / "acdoca.yaml").write_text(
        "description: ACDOCA\nfields:\n"
        "  - name: acdoc_copa_eew_dummy_pa\n    description: Dummy Function in Length 1\n"
        "  - name: kmbrnd_pa\n    description: Brand\n"
        "  - name: ww001_pa\n    description: Customer Characteristic\n",
        encoding="utf-8",
    )
    product_dir = (
        tmp_path
        / "src"
        / "data_modules"
        / "cortex"
        / "sap"
        / "products"
        / "universal_journal"
        / "annotations"
        / "s4"
    )
    product_dir.mkdir(parents=True)
    (product_dir / "universal_journal_entry_line_items.yaml").write_text(
        "description: Line items\nfields:\n"
        "  - name: sales_office_vkbur_pa\n    description: Sales Office\n",
        encoding="utf-8",
    )

    with pytest.raises(
        pytest.fail.Exception, match=r"kmbrnd_pa[\s\S]*ww001_pa[\s\S]*sales_office_vkbur_pa"
    ) as exc_info:
        test_no_generated_copa_fields_in_sap_annotations(tmp_path)
    assert "acdoc_copa_eew_dummy_pa" not in str(exc_info.value)


def test_no_generated_copa_fields_in_sap_definitions_rejects_fields(tmp_path: pathlib.Path):
    """Verifies that the definition guard rejects CO-PA ``*_pa`` references but keeps the dummy."""
    defs_dir = (
        tmp_path
        / "src"
        / "data_modules"
        / "cortex"
        / "sap"
        / "products"
        / "accounts_payable"
        / "definitions"
        / "s4"
    )
    defs_dir.mkdir(parents=True)
    (defs_dir / "accounts_payable.js").write_text(
        "// ___MODULE_CONTEXT___\n"
        "SELECT acdoca.acdoc_copa_eew_dummy_pa AS dummy_acdoc_copa_eew_dummy_pa,\n"
        "  acdoca.paph1_pa AS prod_hierarchy01_1_paph1_pa,\n"
        "  acdoca.werks_pa AS plant_werks_pa FROM acdoca;\n",
        encoding="utf-8",
    )

    with pytest.raises(pytest.fail.Exception, match=r"paph1_pa[\s\S]*werks_pa") as exc_info:
        test_no_generated_copa_fields_in_sap_definitions(tmp_path)
    assert "acdoc_copa_eew_dummy_pa" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("field_name", "expected"),
    [
        ("kmbrnd_pa", "kmbrnd_pa"),
        ("KMBRND_PA", "kmbrnd_pa"),
        ("brand_kmbrnd_pa", "brand_kmbrnd_pa"),
        ("prodhierarchy013_paph3_pa", "prodhierarchy013_paph3_pa"),
        ("ww001_pa", "ww001_pa"),
        ("kndnr_pa", "kndnr_pa"),
        ("artnr_pa", "artnr_pa"),
        ("plant_werks_pa", "plant_werks_pa"),
        ("acdoc_copa_eew_dummy_pa", None),
        ("dummy_function_in_length_1_acdoc_copa_eew_dummy_pa", None),
        ("product_sold_matnr_copa", None),
        ("sales_office_vkbur", None),
        ("pa", None),
        ("", None),
    ],
)
def test_find_excluded_sap_generated_copa_field(field_name: str, expected: str | None):
    """Verifies the structural ``_pa`` suffix rule and the SAP placeholder allowlist."""
    assert find_excluded_sap_generated_copa_field(field_name) == expected


_DATAFORM_DIST_EVAL_JS = """
// Evaluates generated Dataform definitions hermetically. `includes/...` requires resolve via
// NODE_PATH=<dist_dir>; workflow vars are parsed from workflow_settings.yaml in Python.
const fs = require("node:fs");
const path = require("node:path");

const distDir = path.resolve(process.argv[2]);
const vars = JSON.parse(process.env.CORTEX_DATAFORM_VARS || "{}");
global.dataform = {
  projectConfig: { vars, defaultDatabase: "test-project-id", defaultSchema: "test_ds" }
};

const incDir = path.join(distDir, "includes");
if (fs.existsSync(incDir)) {
  for (const f of fs.readdirSync(incDir)) {
    if (f.endsWith(".js")) {
      global[path.basename(f, ".js")] = require(path.join(incDir, f));
    }
  }
}

const actions = [];
let currentFile = "";

function makeCtx() {
  return {
    ref: (...args) => {
      if (args.length === 1 && typeof args[0] === "object" && args[0] !== null) {
        const { database, schema, name } = args[0];
        return "`" + [database || "proj", schema || "ds", name].join(".") + "`";
      }
      if (args.length === 1) return "`proj.product_ds." + args[0] + "`";
      if (args.length === 2) return "`proj." + args[0] + "." + args[1] + "`";
      return "`" + args.join(".") + "`";
    },
    self: () => "`proj.product_ds.self_tbl`",
    incremental: () => false,
    when: (cond, t, f = "") => (cond ? t : f),
  };
}

global.publish = function(name, cfg) {
  const rec = { fileName: currentFile, publishName: name, config: cfg || {}, query: "" };
  actions.push(rec);
  const chain = {
    query: (fn) => {
      rec.query = typeof fn === "function" ? fn(makeCtx()) : String(fn);
      return chain;
    },
    preOps: () => chain,
    postOps: () => chain,
    dependencies: () => chain,
  };
  return chain;
};

global.operate = function() {
  const chain = { queries: () => chain, dependencies: () => chain };
  return chain;
};
global.assert = function() {
  const chain = { query: () => chain, dependencies: () => chain };
  return chain;
};
global.declare = function() { return {}; };

function walk(dir) {
  const entries = fs
    .readdirSync(dir, { withFileTypes: true })
    .sort((a, b) => a.name.localeCompare(b.name));
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full);
    else if (entry.isFile() && entry.name.endsWith(".js")) {
      currentFile = path.relative(distDir, full);
      require(full);
    }
  }
}

walk(path.join(distDir, "definitions"));
process.stdout.write(JSON.stringify(actions));
"""


def _load_workflow_vars(dist_dir: pathlib.Path) -> dict[str, str]:
    """Parses ``vars`` from the generated workflow_settings.yaml as Dataform string vars."""
    settings = yaml.load(
        (dist_dir / "workflow_settings.yaml").read_text(encoding="utf-8"), Loader=SafeLoader
    )
    assert isinstance(settings, dict), "workflow_settings.yaml must be a YAML mapping."
    raw_vars = settings.get("vars") or {}
    assert isinstance(raw_vars, dict), "workflow_settings.yaml 'vars' must be a mapping."
    return {
        str(key): value if isinstance(value, str) else json.dumps(value)
        for key, value in raw_vars.items()
    }


def _check_publish_coverage(
    definition_files: list[str], actions: list[dict[str, Any]]
) -> list[str]:
    """Checks that every generated definition file publishes exactly one evaluated action."""
    counts: dict[str, int] = {}
    for act in actions:
        fname = str(act.get("fileName", ""))
        counts[fname] = counts.get(fname, 0) + 1
    errors = [
        f"[{fname}] Generated definition evaluated {counts.get(fname, 0)} publish() actions "
        "(expected exactly 1)."
        for fname in sorted(definition_files)
        if counts.get(fname, 0) != 1
    ]
    errors.extend(
        f"[{fname}] publish() action has no matching generated definition file."
        for fname in sorted(set(counts) - set(definition_files))
    )
    return errors


def _struct_element_name(elem: exp.Expression) -> tuple[str, exp.Expression] | None:
    """Returns ``(name, value)`` for an aliased STRUCT/SELECT AS STRUCT element, else None."""
    if isinstance(elem, exp.PropertyEQ) and isinstance(elem.this, exp.Expression):
        return elem.this.name, elem.expression
    if isinstance(elem, exp.Alias) and elem.alias:
        return elem.alias, elem.this
    if isinstance(elem, exp.Column) and not isinstance(elem.this, exp.Star) and elem.name:
        return elem.name, elem
    return None


ColumnResolver = Callable[[exp.Column], list[str] | None]
SelectResolver = Callable[[exp.Expression], tuple[list[str], dict[str, list[str]], list[str]]]

# Scalar contexts in which a nested STRUCT constructor never yields a STRUCT-typed column.
_STRUCT_SCALAR_CONTEXTS: tuple[type[exp.Expression], ...] = (
    exp.Dot,
    exp.JSONFormat,
    exp.Count,
    exp.ArraySize,
    exp.Select,
    exp.Subquery,
)


def _unwrap_struct_wrappers(expr: Any) -> list[exp.Expression]:
    """Returns the value-producing candidates of ``expr`` after STRUCT-transparent wrappers.

    ``IF``/``CASE``/``COALESCE`` yield all result branches; window functions, ``IGNORE NULLS``,
    parentheses and ``ARRAY_AGG``/``ANY_VALUE`` modifiers are peeled off.
    """
    node = expr
    while isinstance(node, (exp.Paren, exp.IgnoreNulls, exp.RespectNulls, exp.Window)):
        node = node.this
    if isinstance(node, exp.If):
        return [
            c
            for branch in (node.args.get("true"), node.args.get("false"))
            if isinstance(branch, exp.Expression)
            for c in _unwrap_struct_wrappers(branch)
        ]
    if isinstance(node, exp.Case):
        branches = [i.args.get("true") for i in node.args.get("ifs") or []]
        branches.append(node.args.get("default"))
        return [
            c
            for branch in branches
            if isinstance(branch, exp.Expression)
            for c in _unwrap_struct_wrappers(branch)
        ]
    if isinstance(node, exp.Coalesce):
        return [
            c
            for branch in [node.this, *node.expressions]
            if isinstance(branch, exp.Expression)
            for c in _unwrap_struct_wrappers(branch)
        ]
    return [node] if isinstance(node, exp.Expression) else []


def _struct_subfields_of_datatype(
    to_type: exp.DataType,
    prefix: str,
) -> tuple[list[str], list[str]] | None:
    """Extracts STRUCT/ARRAY<STRUCT> subfields from a DataType node without mutating the AST."""
    if to_type.is_type(exp.DataType.Type.ARRAY) and to_type.expressions:
        elem_type = to_type.expressions[0]
        if not isinstance(elem_type, exp.DataType):
            return None
        to_type = elem_type
    if not to_type.is_type(exp.DataType.Type.STRUCT):
        return None
    paths: list[str] = []
    issues: list[str] = []
    for col_def in to_type.expressions:
        if not isinstance(col_def, exp.ColumnDef) or not col_def.name:
            issues.append(f"Unnamed STRUCT type field: `{col_def.sql('bigquery')}`.")
            continue
        full_sub = f"{prefix}.{col_def.name}" if prefix else col_def.name
        paths.append(full_sub)
        kind = col_def.args.get("kind")
        if isinstance(kind, exp.DataType):
            nested = _struct_subfields_of_datatype(kind, full_sub)
            if nested:
                paths.extend(nested[0])
                issues.extend(nested[1])
    return paths, issues


def _struct_subfields_of_value(
    node: exp.Expression,
    prefix: str,
    resolve_column: ColumnResolver | None,
    resolve_select: SelectResolver | None,
) -> tuple[list[str], list[str]] | None:
    """Returns ``(paths, issues)`` when ``node`` is STRUCT/ARRAY<STRUCT>-typed, else None."""

    def _prefixed(name: str) -> str:
        return f"{prefix}.{name}" if prefix else name

    if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star):
        sub = resolve_column(node) if resolve_column else None
        return ([_prefixed(s) for s in sub], []) if sub else None
    if isinstance(node, exp.Bracket):
        # items[OFFSET(n)] has the element type of the array.
        inner = node.this
        return _struct_subfields_of_value(inner, prefix, resolve_column, resolve_select)
    if isinstance(node, exp.Struct):
        paths: list[str] = []
        issues: list[str] = []
        for elem in node.expressions:
            named = _struct_element_name(elem)
            if named is None:
                issues.append(f"Unaliased STRUCT element: `{elem.sql('bigquery')}`.")
                continue
            sub_name, value = named
            full_sub = _prefixed(sub_name)
            paths.append(full_sub)
            nested_paths, nested_issues = _extract_struct_subfields(
                value, full_sub, resolve_column, resolve_select
            )
            paths.extend(nested_paths)
            issues.extend(nested_issues)
        return paths, issues
    if isinstance(node, exp.Cast) and isinstance(node.to, exp.DataType):
        return _struct_subfields_of_datatype(node.to, prefix)
    if isinstance(node, (exp.ArrayAgg, exp.AnyValue)):
        inner = node.this
        while isinstance(inner, (exp.Limit, exp.Order, exp.Paren)):
            inner = inner.this
        if isinstance(inner, exp.Distinct):
            inner = inner.expressions[0] if len(inner.expressions) == 1 else None
        if not isinstance(inner, exp.Expression):
            return None
        paths, issues = _extract_struct_subfields(inner, prefix, resolve_column, resolve_select)
        return (paths, issues) if paths or issues else None
    if isinstance(node, exp.Array) and node.expressions:
        first = node.expressions[0]
        sel = first.this if isinstance(first, exp.Subquery) else first
        if isinstance(sel, exp.Select):
            is_struct_select = str(sel.args.get("kind") or "").upper() == "STRUCT"
            if resolve_select is not None:
                cols, structs, sel_issues = resolve_select(sel)
                if is_struct_select:
                    paths = []
                    for col in cols:
                        paths.append(_prefixed(col))
                        paths.extend(_prefixed(f"{col}.{s}") for s in structs.get(col, []))
                    return paths, list(sel_issues)
                if len(cols) == 1 and structs.get(cols[0]):
                    return [_prefixed(s) for s in structs[cols[0]]], list(sel_issues)
                # ARRAY(SELECT <expr> ...) elements need no alias: classify the expression.
            elif is_struct_select:
                paths, issues = [], []
                for proj in sel.expressions:
                    named = _struct_element_name(proj)
                    if named is None:
                        issues.append(f"Unaliased STRUCT element: `{proj.sql('bigquery')}`.")
                        continue
                    paths.append(_prefixed(named[0]))
                    nested_paths, nested_issues = _extract_struct_subfields(
                        named[1], _prefixed(named[0])
                    )
                    paths.extend(nested_paths)
                    issues.extend(nested_issues)
                return paths, issues
            if len(sel.expressions) == 1:
                only = sel.expressions[0]
                paths, issues = _extract_struct_subfields(
                    only.this if isinstance(only, exp.Alias) else only, prefix
                )
                return (paths, issues) if paths or issues else None
            return None
        paths, issues = _extract_struct_subfields(first, prefix, resolve_column, resolve_select)
        return (paths, issues) if paths or issues else None
    return None


def _contains_unclassified_struct(expr: exp.Expression) -> bool:
    """True if ``expr`` builds a STRUCT outside a scalar context (fail-closed guard)."""
    for node in expr.walk():
        is_struct = isinstance(node, exp.Struct) or (
            isinstance(node, exp.Select) and str(node.args.get("kind") or "").upper() == "STRUCT"
        )
        if not is_struct:
            continue
        parent = node.parent
        scalar = False
        while parent is not None and parent is not expr.parent:
            if isinstance(parent, _STRUCT_SCALAR_CONTEXTS) and parent is not node:
                scalar = True
                break
            parent = parent.parent
        if not scalar:
            return True
    return False


def _extract_struct_subfields(
    expr: Any,
    prefix: str = "",
    resolve_column: ColumnResolver | None = None,
    resolve_select: SelectResolver | None = None,
) -> tuple[list[str], list[str]]:
    """Returns dotted STRUCT subfield paths of a projected expression and issues.

    Supported STRUCT shapes: ``STRUCT(...)``, ``STRUCT<...>(...)``/CAST to STRUCT or
    ARRAY<STRUCT>, ``ARRAY_AGG([DISTINCT] STRUCT(...) [ORDER BY] [LIMIT]) [OVER (...)]``,
    ``ANY_VALUE(STRUCT)``, ``[STRUCT(...)]``, ``ARRAY(SELECT AS STRUCT ...)``,
    ``ARRAY(SELECT <struct> ...)``, ``arr[OFFSET(n)]``, ``IF``/``CASE``/``COALESCE`` branches,
    and (with resolvers) upstream STRUCT column references, including nested ones inside
    ``STRUCT(c.inner AS x)``. Scalar contexts (``TO_JSON_STRING``, ``COUNT``, ``ARRAY_LENGTH``,
    field access ``.x``) return no subfields. Unnamed STRUCT elements, branches with different
    subfields, and STRUCT constructors that match none of these shapes are reported.
    """
    candidates = _unwrap_struct_wrappers(expr)
    results = [
        r
        for c in candidates
        if (r := _struct_subfields_of_value(c, prefix, resolve_column, resolve_select)) is not None
    ]
    if not results:
        if isinstance(expr, exp.Expression) and _contains_unclassified_struct(expr):
            return [], [
                f"Unclassified STRUCT expression `{expr.sql('bigquery')}`: the annotation parity "
                "check cannot derive its subfields."
            ]
        return [], []
    paths, issues = results[0]
    issues = list(issues)
    for other_paths, other_issues in results[1:]:
        issues.extend(other_issues)
        if other_paths != paths:
            issues.append(
                f"Conditional STRUCT branches with different subfields in "
                f"`{expr.sql('bigquery')}`: {paths} vs {other_paths}."
            )
    return paths, issues


def _merge_local_with_ctes(
    expr: exp.Expression,
    base_ctes: dict[str, exp.Expression],
) -> dict[str, exp.Expression]:
    """Merges any local WITH clause attached to ``expr`` into a scoped CTE dictionary."""
    with_clause = expr.args.get("with_")
    if not isinstance(with_clause, exp.With):
        return base_ctes
    merged = dict(base_ctes)
    for cte in with_clause.expressions:
        if isinstance(cte, exp.CTE) and cte.alias_or_name and isinstance(cte.this, exp.Expression):
            merged[cte.alias_or_name.lower()] = cte.this
    return merged


_ResolvedProjection = tuple[list[str], dict[str, list[str]], list[str]]


def _resolve_query_projected_columns(
    select_expr: exp.Expression,
    cte_map: dict[str, exp.Expression],
    external_cols: dict[str, list[str]],
    external_structs: dict[str, dict[str, list[str]]],
    visited: set[str] | None = None,
    memo: dict[int, _ResolvedProjection] | None = None,
) -> _ResolvedProjection:
    """Resolves case-preserving outer SELECT columns, STRUCT subfields, and SQL AST issues.

    STRUCT subfields are propagated through ``SELECT *``, named column references and aliases
    of upstream CTEs, subqueries and external tables, and merged across UNION branches.
    """
    if visited is None:
        visited = set()
    if memo is None:
        memo = {}
    memo_key = id(select_expr)
    if memo_key in memo:
        return memo[memo_key]
    local_ctes = _merge_local_with_ctes(select_expr, cte_map)

    def _recurse(
        node: exp.Expression, ctes: dict[str, exp.Expression], seen: set[str]
    ) -> _ResolvedProjection:
        return _resolve_query_projected_columns(
            node, ctes, external_cols, external_structs, seen, memo
        )

    if isinstance(select_expr, exp.Subquery):
        if not isinstance(select_expr.this, exp.Expression):
            return [], {}, ["Empty subquery expression."]
        result = _recurse(select_expr.this, local_ctes, visited)
        memo[memo_key] = result
        return result

    if isinstance(select_expr, exp.SetOperation):
        left_node = select_expr.left
        right_node = select_expr.right
        if not isinstance(left_node, exp.Expression):
            return [], {}, ["Malformed SetOperation left branch."]
        l_cols, l_structs, l_issues = _recurse(left_node, local_ctes, visited)
        set_issues = list(l_issues)
        merged_structs = dict(l_structs)
        if isinstance(right_node, exp.Expression):
            r_cols, r_structs, r_issues = _recurse(right_node, local_ctes, visited)
            set_issues.extend(r_issues)
            if l_cols and r_cols and len(l_cols) != len(r_cols):
                set_issues.append(
                    f"SetOperation branch column count mismatch: "
                    f"left={len(l_cols)} vs right={len(r_cols)}."
                )
            else:
                for l_col, r_col in zip(l_cols, r_cols, strict=False):
                    l_sub = l_structs.get(l_col)
                    r_sub = r_structs.get(r_col)
                    if r_sub is None:
                        continue
                    if l_sub is None:
                        merged_structs[l_col] = r_sub
                    elif l_sub != r_sub:
                        set_issues.append(
                            f"SetOperation STRUCT subfield mismatch for '{l_col}': "
                            f"left={l_sub} vs right={r_sub}."
                        )
        result = (l_cols, merged_structs, set_issues)
        memo[memo_key] = result
        return result

    if not isinstance(select_expr, exp.Select):
        return [], {}, []

    sources: list[tuple[str, str, Any]] = []
    from_clause = select_expr.args.get("from_")
    joins = select_expr.args.get("joins") or []
    source_exprs: list[exp.Expression] = []
    if isinstance(from_clause, exp.From) and isinstance(from_clause.this, exp.Expression):
        source_exprs.append(from_clause.this)
    for join_node in joins:
        if isinstance(join_node, exp.Join) and isinstance(join_node.this, exp.Expression):
            source_exprs.append(join_node.this)

    for src in source_exprs:
        if isinstance(src, exp.Table):
            tname = src.name
            alias = src.alias or tname
            if tname.lower() in local_ctes:
                sources.append((alias.lower(), "cte", tname.lower()))
            else:
                sources.append((alias.lower(), "ext", tname.lower()))
        elif isinstance(src, exp.Subquery):
            sources.append(((src.alias or "").lower(), "subq", src.this))
        elif isinstance(src, exp.Unnest):
            table_alias = src.args.get("alias")
            alias_cols = table_alias.columns if isinstance(table_alias, exp.TableAlias) else []
            unnest_alias = alias_cols[0].name if alias_cols else src.alias
            if unnest_alias and src.expressions:
                sources.append((unnest_alias.lower(), "unnest", (unnest_alias, src.expressions[0])))
            offset = src.args.get("offset")
            if isinstance(offset, exp.Expression) and offset.name:
                sources.append((offset.name.lower(), "unnest_offset", offset.name))

    out_cols: list[str] = []
    struct_fields: dict[str, list[str]] = {}
    issues: list[str] = []
    expanded: dict[int, _ResolvedProjection] = {}

    def _expand_source(kind: str, ref_obj: Any) -> _ResolvedProjection:
        if kind == "cte":
            cname = str(ref_obj)
            if cname in visited:
                return [], {}, []
            return _recurse(local_ctes[cname], local_ctes, visited | {cname})
        if kind == "subq" and isinstance(ref_obj, exp.Expression):
            return _recurse(ref_obj, local_ctes, visited)
        if kind == "ext":
            ext_key = str(ref_obj)
            if ext_key not in external_cols:
                return [], {}, [f"Unresolved SELECT * from unknown source table '{ext_key}'."]
            return (
                list(external_cols[ext_key]),
                dict(external_structs.get(ext_key, {})),
                [],
            )
        if kind == "unnest":
            # The UNNEST alias is one column whose type is the array element type.
            alias_name, array_expr = ref_obj
            element_paths, element_issues = _extract_struct_subfields(
                array_expr, "", _referenced_struct, _resolve_select
            )
            return (
                [alias_name],
                {alias_name: element_paths} if element_paths else {},
                list(element_issues),
            )
        if kind == "unnest_offset":
            return [str(ref_obj)], {}, []
        return [], {}, [f"Unsupported SELECT * source kind '{kind}'."]

    def _resolve_select(node: exp.Expression) -> _ResolvedProjection:
        return _recurse(node, local_ctes, visited)

    def _expand_cached(idx: int) -> _ResolvedProjection:
        if idx not in expanded:
            _, skind, sref = sources[idx]
            expanded[idx] = _expand_source(skind, sref)
        return expanded[idx]

    def _referenced_struct(col: exp.Column) -> list[str] | None:
        """Returns the STRUCT subfields of a named column reference to an upstream source.

        Handles ``src.col``/``col`` and field access on an UNNEST element (``item.sub``).
        """
        qualifier = col.table.lower() if col.table else ""
        col_low = col.name.lower()
        for idx, (salias, skind, _) in enumerate(sources):
            if skind == "unnest" and qualifier == salias:
                _, sstructs, _ = _expand_cached(idx)
                element = next(iter(sstructs.values()), [])
                nested = [
                    p.split(".", 1)[1] for p in element if p.lower().startswith(col_low + ".")
                ]
                return nested or None
            if qualifier and salias != qualifier:
                continue
            _, sstructs, _ = _expand_cached(idx)
            for sname, sfields in sstructs.items():
                if sname.lower() == col_low:
                    return sfields
        return None

    def _projection_struct(value: exp.Expression) -> list[str]:
        sub_cols, sub_issues = _extract_struct_subfields(
            value, "", _referenced_struct, _resolve_select
        )
        issues.extend(sub_issues)
        return sub_cols

    for proj in select_expr.expressions:
        star_node: exp.Star | None = None
        qual_table: str | None = None
        if isinstance(proj, exp.Star):
            star_node = proj
        elif isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star):
            star_node = proj.this
            qual_table = proj.table

        if star_node is not None:
            except_lower = {
                ident.name.lower()
                for ident in (star_node.args.get("except_") or [])
                if isinstance(ident, exp.Expression) and ident.name
            }
            replace_exprs: dict[str, tuple[str, exp.Expression]] = {}
            for rep in star_node.args.get("replace") or []:
                if isinstance(rep, exp.Expression) and rep.alias_or_name:
                    rep_inner = rep.this if isinstance(rep, exp.Alias) else rep
                    replace_exprs[rep.alias_or_name.lower()] = (rep.alias_or_name, rep_inner)

            matched_idx = [
                i for i, s in enumerate(sources) if not qual_table or s[0] == qual_table.lower()
            ]
            if not matched_idx:
                target_lbl = f"{qual_table}.*" if qual_table else "*"
                issues.append(f"SELECT {target_lbl} matched no FROM/JOIN sources.")
            for idx in matched_idx:
                scols, sstructs, s_issues = _expand_cached(idx)
                issues.extend(s_issues)
                if qual_table and sources[idx][1] == "unnest":
                    # item.* over an UNNEST alias expands the element STRUCT's fields.
                    element = sstructs.get(scols[0], []) if scols else []
                    top_fields = [p for p in element if "." not in p]
                    if not top_fields:
                        issues.append(
                            f"SELECT {qual_table}.* over UNNEST of a non-STRUCT or "
                            "unresolved array."
                        )
                    scols = top_fields
                    sstructs = {
                        f: [p.split(".", 1)[1] for p in element if p.startswith(f + ".")]
                        for f in top_fields
                    }
                    sstructs = {k: v for k, v in sstructs.items() if v}
                for col in scols:
                    col_l = col.lower()
                    if col_l in except_lower:
                        continue
                    if col_l in replace_exprs:
                        final_col, rep_inner = replace_exprs[col_l]
                        out_cols.append(final_col)
                        rep_sub = _projection_struct(rep_inner)
                        if rep_sub:
                            struct_fields[final_col] = rep_sub
                    else:
                        out_cols.append(col)
                        if col in sstructs:
                            struct_fields[col] = sstructs[col]
        elif isinstance(proj, (exp.Alias, exp.Column)) and (
            proj.alias if isinstance(proj, exp.Alias) else proj.name
        ):
            col_name = proj.alias if isinstance(proj, exp.Alias) else proj.name
            out_cols.append(col_name)
            inner = proj.this if isinstance(proj, exp.Alias) else proj
            sub_cols = _projection_struct(inner)
            if sub_cols:
                struct_fields[col_name] = sub_cols
        else:
            issues.append(f"Unaliased SELECT projection expression: `{proj.sql('bigquery')}`.")

    result = (out_cols, struct_fields, issues)
    memo[memo_key] = result
    return result


def _parse_sql_root(
    sql: str,
) -> tuple[exp.Select | exp.SetOperation | None, dict[str, exp.Expression]]:
    """Parses BigQuery SQL once and extracts the root SELECT/SetOperation and top-level CTEs."""
    for ast in sqlglot.parse(sql, read="bigquery"):
        if not ast or not isinstance(ast, exp.Expression):
            continue
        cte_map = _merge_local_with_ctes(ast, {})
        root_expr: exp.Expression | None = ast
        while isinstance(root_expr, exp.Subquery):
            cte_map = _merge_local_with_ctes(root_expr, cte_map)
            root_expr = root_expr.this if isinstance(root_expr.this, exp.Expression) else None
        if isinstance(root_expr, (exp.Select, exp.SetOperation)):
            return root_expr, cte_map
    return None, {}


def _parse_sql_columns(
    sql: str,
    external_cols: dict[str, list[str]],
    external_structs: dict[str, dict[str, list[str]]] | None = None,
) -> tuple[list[str], dict[str, list[str]], list[str]]:
    """Parses BigQuery SQL and extracts top-level output columns, STRUCT subfields, and issues."""
    ext_structs = external_structs or {}
    root_expr, cte_map = _parse_sql_root(sql)
    if root_expr is not None:
        return _resolve_query_projected_columns(root_expr, cte_map, external_cols, ext_structs)
    return [], {}, ["No SELECT or SetOperation root found in SQL."]


def _find_case_insensitive_duplicates(names: list[str]) -> list[str]:
    """Returns duplicate identifiers under case-insensitive BigQuery column comparison."""
    seen: dict[str, str] = {}
    dups: list[str] = []
    for name in names:
        low = name.lower()
        if low in seen:
            dups.append(f"'{seen[low]}' vs '{name}'")
        else:
            seen[low] = name
    return dups


def _validate_v6_compatibility_annotations_completeness(v6_products_dir: pathlib.Path) -> list[str]:
    """Validates annotation completeness, non-empty fields, and absence of orphans in v6_compat."""
    errors: list[str] = []
    for product_dir in sorted(d for d in v6_products_dir.iterdir() if d.is_dir()):
        prod_name = product_dir.name
        ts_path = product_dir / "table_settings.default.yaml"
        if not ts_path.is_file():
            errors.append(f"[{prod_name}] Missing table_settings.default.yaml.")
            continue
        ts_data = _load_yaml_cached(ts_path) or {}
        try:
            # Same schema as SapProductBuilder.table_settings_schema: only the "common", "ecc"
            # and "s4" sections are allowed, so misspelled sections (e.g. "s4hana:") fail.
            table_settings: SapProductTableSettings | None = SapProductTableSettings.model_validate(
                ts_data
            )
        except pydantic.ValidationError as exc:
            errors.append(f"[{prod_name}] Invalid table_settings.default.yaml: {exc}")
            table_settings = None

        ann_dir = product_dir / "annotations"
        stems_by_flavor: dict[str, set[str]] = {}
        matched_ann_files: set[pathlib.Path] = set()

        for flavor in ("ecc", "s4"):
            discovered = VersionedProductBuilder.discover_definition_files(
                product_dir, active_variant=flavor
            )
            def_stems = {fp.stem for fp in discovered.values()}
            stems_by_flavor[flavor] = def_stems

            if table_settings is not None:
                ts_stems = {
                    stem
                    for stem, item in table_settings.get_table_map(flavor).items()
                    if item.enabled
                }
                if ts_stems != def_stems:
                    errors.append(
                        f"[{prod_name}/{flavor}] Enabled table_settings stems "
                        f"{sorted(ts_stems)} do not match definition stems {sorted(def_stems)}."
                    )

            for stem in sorted(def_stems):
                scoped_yaml = ann_dir / flavor / f"{stem}.yaml"
                root_yaml = ann_dir / f"{stem}.yaml"
                chosen = (
                    scoped_yaml
                    if scoped_yaml.is_file()
                    else (root_yaml if root_yaml.is_file() else None)
                )
                if chosen is None:
                    errors.append(
                        f"[{prod_name}/{flavor}/{stem}] Missing annotation YAML "
                        f"(expected annotations/{flavor}/{stem}.yaml or annotations/{stem}.yaml)."
                    )
                    continue

                matched_ann_files.add(chosen)
                try:
                    raw = _load_yaml_cached(chosen)
                except Exception as exc:
                    errors.append(
                        f"[{prod_name}/{chosen.relative_to(product_dir)}] Invalid annotation: {exc}"
                    )
                    continue

                rel_label = pathlib.Path(prod_name) / chosen.relative_to(product_dir)
                raw_fields = raw.get("fields") if isinstance(raw, dict) else None
                if isinstance(raw_fields, list):
                    _collect_missing_field_descriptions(raw_fields, rel_label, errors)
                    _collect_pk_suffix_violations(raw_fields, rel_label, errors)
                    _collect_duplicate_field_names(raw_fields, rel_label, errors)

                try:
                    parsed = annotation_schema.TableAnnotation.model_validate(raw)
                except Exception as exc:
                    errors.append(
                        f"[{prod_name}/{chosen.relative_to(product_dir)}] Invalid annotation: {exc}"
                    )
                    continue

                if not parsed.description or not parsed.description.strip():
                    errors.append(
                        f"[{prod_name}/{chosen.relative_to(product_dir)}] Empty description."
                    )
                if not parsed.fields:
                    errors.append(
                        f"[{prod_name}/{chosen.relative_to(product_dir)}] "
                        "Annotation 'fields' list must not be empty."
                    )

        if ann_dir.is_dir():
            all_defined = stems_by_flavor.get("ecc", set()) | stems_by_flavor.get("s4", set())
            for yaml_file in sorted(ann_dir.rglob("*.yaml")):
                rel = yaml_file.relative_to(ann_dir)
                stem = yaml_file.stem
                if len(rel.parts) == 1:
                    if stem not in all_defined or yaml_file not in matched_ann_files:
                        errors.append(
                            f"[{prod_name}/annotations/{rel}] Orphan or shadowed annotation YAML "
                            f"with no active definition resolving to it."
                        )
                elif len(rel.parts) == 2:
                    flavor_dir = rel.parts[0]
                    if flavor_dir not in ("ecc", "s4") or stem not in stems_by_flavor.get(
                        flavor_dir, set()
                    ):
                        errors.append(
                            f"[{prod_name}/annotations/{rel}] Orphan annotation YAML "
                            f"(no matching '{stem}.js' definition in variant '{flavor_dir}')."
                        )
                else:
                    errors.append(
                        f"[{prod_name}/annotations/{rel}] Invalid nested annotation path."
                    )

    return errors


def _validate_compiled_actions_match_annotations(
    actions: list[dict[str, Any]],
    foundation_cols: dict[str, list[str]],
) -> list[str]:
    """Validates case-sensitive SQL projection and STRUCT subfield parity against YAML columns."""
    ext_cols: dict[str, list[str]] = dict(foundation_cols)
    ext_structs: dict[str, dict[str, list[str]]] = {}
    resolved: dict[str, tuple[list[str], dict[str, list[str]], list[str], dict[str, Any]]] = {}

    parsed_actions: list[
        tuple[
            dict[str, Any],
            str,
            str,
            exp.Select | exp.SetOperation | None,
            dict[str, exp.Expression],
        ]
    ] = []
    for act in actions:
        tname = str(act.get("config", {}).get("name") or act.get("publishName") or "")
        fname = str(act["fileName"])
        root_expr, cte_map = _parse_sql_root(str(act.get("query", "")))
        parsed_actions.append((act, tname, fname, root_expr, cte_map))

    max_passes = max(len(parsed_actions) + 1, 2)
    for _ in range(max_passes):
        changed = False
        for act, tname, fname, root_expr, cte_map in parsed_actions:
            if root_expr is not None:
                cols, structs, sql_issues = _resolve_query_projected_columns(
                    root_expr, cte_map, ext_cols, ext_structs
                )
            else:
                cols, structs, sql_issues = [], {}, ["No SELECT or SetOperation root found in SQL."]
            prev = resolved.get(fname)
            if prev is None or prev[:3] != (cols, structs, sql_issues):
                changed = True
            resolved[fname] = (cols, structs, sql_issues, act)
            if cols and not sql_issues:
                for alias_key in (tname.lower(), str(act.get("publishName") or "").lower()):
                    if alias_key:
                        ext_cols[alias_key] = cols
                        ext_structs[alias_key] = structs
        if not changed:
            break

    errors: list[str] = []
    for fname in sorted(resolved):
        cols, structs, sql_issues, act = resolved[fname]
        cfg = act.get("config") or {}
        tname = str(cfg.get("name") or act.get("publishName") or "")
        if not cfg.get("description"):
            errors.append(f"[{fname} ({tname})] Missing table description in publishConfig.")

        for issue in sql_issues:
            errors.append(f"[{fname} ({tname})] SQL projection error: {issue}")

        ann_cols_dict: dict[str, str] = cfg.get("columns") or {}
        if not ann_cols_dict:
            errors.append(f"[{fname} ({tname})] Missing or empty column annotations.")
            continue

        top_ann = [k for k in ann_cols_dict if "." not in k]
        sub_ann_by_lower: dict[str, tuple[str, list[str]]] = {}
        for k in ann_cols_dict:
            if "." in k:
                parent_col, sub_col = k.split(".", 1)
                p_low = parent_col.lower()
                existing_parent, existing_subs = sub_ann_by_lower.get(p_low, (parent_col, []))
                sub_ann_by_lower[p_low] = (existing_parent, [*existing_subs, sub_col])

        if not cols:
            errors.append(f"[{fname} ({tname})] Could not extract outer SELECT columns from SQL.")
            continue

        sql_dups = _find_case_insensitive_duplicates(cols)
        if sql_dups:
            errors.append(f"[{fname} ({tname})] Duplicate SQL output columns: {sql_dups}")
        ann_dups = _find_case_insensitive_duplicates(top_ann)
        if ann_dups:
            errors.append(f"[{fname} ({tname})] Duplicate YAML field names: {ann_dups}")

        sql_lower = {c.lower(): c for c in cols}
        ann_lower = {c.lower(): c for c in top_ann}
        only_sql = [c for c in cols if c.lower() not in ann_lower]
        only_ann = [c for c in top_ann if c.lower() not in sql_lower]
        case_diffs = [
            f"SQL '{sql_lower[k]}' != YAML '{ann_lower[k]}'"
            for k in sorted(set(sql_lower) & set(ann_lower))
            if sql_lower[k] != ann_lower[k]
        ]

        sql_structs_by_lower = {sc.lower(): (sc, sfields) for sc, sfields in structs.items()}
        struct_diffs: list[str] = []
        for p_low in sorted(set(sql_structs_by_lower) | set(sub_ann_by_lower)):
            sql_parent, sfields = sql_structs_by_lower.get(p_low, ("", []))
            ann_parent, afields = sub_ann_by_lower.get(p_low, ("", []))
            label = sql_parent or ann_parent
            sub_sql_dups = _find_case_insensitive_duplicates(sfields)
            if sub_sql_dups:
                struct_diffs.append(f"STRUCT '{label}': duplicate SQL subfields {sub_sql_dups}")
            sub_ann_dups = _find_case_insensitive_duplicates(afields)
            if sub_ann_dups:
                struct_diffs.append(f"STRUCT '{label}': duplicate YAML subfields {sub_ann_dups}")
            sub_sql_lower = {s.lower(): s for s in sfields}
            sub_ann_lower = {a.lower(): a for a in afields}
            sub_case_diffs = [
                f"SQL '{sub_sql_lower[k]}' != YAML '{sub_ann_lower[k]}'"
                for k in sorted(set(sub_sql_lower) & set(sub_ann_lower))
                if sub_sql_lower[k] != sub_ann_lower[k]
            ]
            if set(sub_sql_lower) != set(sub_ann_lower):
                struct_diffs.append(f"STRUCT '{label}': SQL={sfields} vs YAML={afields}")
            if sub_case_diffs:
                struct_diffs.append(f"STRUCT '{label}': case mismatches {sub_case_diffs}")

        if only_sql or only_ann or case_diffs or struct_diffs:
            parts = [f"[{fname} ({tname})] Annotation columns diverge from compiled SQL:"]
            if only_sql:
                parts.append(f"  In SQL SELECT but missing in YAML: {only_sql}")
            if only_ann:
                parts.append(f"  In YAML but missing from SQL SELECT: {only_ann}")
            if case_diffs:
                parts.append(f"  Case mismatches: {case_diffs}")
            if struct_diffs:
                parts.append("  STRUCT subfield mismatches: " + "; ".join(struct_diffs))
            errors.append("\n".join(parts))

    return errors


def test_cortex_v6_compatibility_annotations_completeness_and_no_orphans(
    repo_root: pathlib.Path,
) -> None:
    """Validates every v6_compatibility table (ecc & s4) has annotations and no orphans."""
    v6_products_dir = (
        repo_root / "src" / "data_modules" / "cortex_v6_compatibility" / "sap" / "products"
    )
    assert v6_products_dir.is_dir(), f"Missing v6_compatibility products dir: {v6_products_dir}"

    errors = _validate_v6_compatibility_annotations_completeness(v6_products_dir)
    if errors:
        pytest.fail("\n".join(["cortex_v6_compatibility annotation completeness errors:"] + errors))


@pytest.mark.parametrize("sap_version", ["ecc", "s4"])
def test_cortex_v6_compatibility_compiled_sql_matches_annotations(
    repo_root: pathlib.Path,
    tmp_path: pathlib.Path,
    sap_version: str,
) -> None:
    """Builds all cortex_v6_compatibility products (ecc & s4) and checks SQL-to-YAML parity."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "Node.js ('node') is required in PATH to evaluate Dataform JS."

    catalog = ModuleCatalog.from_workspace_namespaces(
        [NamespaceConfig(name="cortex"), NamespaceConfig(name="cortex_v6_compatibility")],
        config_dir=repo_root / "config",
    )
    v6_blueprints = {
        mp: bp
        for mp, bp in sorted(catalog.blueprints.items())
        if mp.startswith("cortex_v6_compatibility.")
    }
    assert v6_blueprints, "Expected cortex_v6_compatibility blueprints to be discovered."

    leaf_to_mod_id = {mp.rsplit(".", 1)[-1]: f"v6_{mp.rsplit('.', 1)[-1]}" for mp in v6_blueprints}
    dep_key_to_leaf = {
        "sapMasterData": "master_data",
        "sapFinance": "finance",
        "sapPurchasing": "purchasing",
        "sapSales": "sales",
        "sapInventory": "inventory",
        "sapAccountsPayable": "accounts_payable",
    }

    products_cfg: list[dict[str, Any]] = []
    for mp, bp in v6_blueprints.items():
        leaf = mp.rsplit(".", 1)[-1]
        bindings: dict[str, str] = {}
        for dep_key in bp.manifest.dependencies:
            if dep_key == "sapModule":
                bindings[dep_key] = "erp"
            elif dep_key in dep_key_to_leaf:
                bindings[dep_key] = leaf_to_mod_id[dep_key_to_leaf[dep_key]]
        products_cfg.append(
            {
                "moduleId": leaf_to_mod_id[leaf],
                "modulePath": mp,
                "dependencyBindings": bindings,
                "dataTargetId": "v6_target",
                "moduleSettings": {
                    "targetCurrencies": ["USD"],
                    "rateType": "M",
                    "languages": ["E", "S"],
                },
            }
        )

    global_cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "test-project-id"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {
                        "id": "sap_foundation",
                        "projectId": "test-project-id",
                        "datasetId": f"SAP_FOUNDATION_{sap_version.upper()}",
                    },
                    {
                        "id": "v6_target",
                        "projectId": "test-project-id",
                        "datasetId": f"CORTEX6_{sap_version.upper()}",
                    },
                ],
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "cortex_v6_compatibility"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "external": True,
                            "dataSourceId": "sap_foundation",
                            "moduleSettings": {"sapVersion": sap_version, "mandt": "100"},
                        }
                    ],
                    "products": products_cfg,
                },
            },
        }
    )

    workspace = WorkspaceResolver.resolve(
        global_cfg,
        config_dir=repo_root / "config",
        workspace_root=repo_root,
    ).raise_if_invalid()

    dist_dir = tmp_path / f"dist_{sap_version}"
    assert DataformWorkspaceBuilder(
        workspace,
        dist_dir,
        default_project="test-project-id",
        write_credentials=False,
    ).build()

    eval_script = tmp_path / "eval_dist.js"
    eval_script.write_text(_DATAFORM_DIST_EVAL_JS, encoding="utf-8")
    proc = subprocess.run(
        [node_bin, str(eval_script), str(dist_dir)],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "NODE_PATH": str(dist_dir),
            "CORTEX_DATAFORM_VARS": json.dumps(_load_workflow_vars(dist_dir)),
        },
    )
    assert proc.returncode == 0, f"Node Dataform evaluation failed:\n{proc.stderr}"

    v6_def_root = dist_dir / "definitions" / "cortex_v6_compatibility"
    v6_definition_files = sorted(
        str(p.relative_to(dist_dir)) for p in v6_def_root.rglob("*.js") if p.is_file()
    )
    assert v6_definition_files, (
        f"No generated cortex_v6_compatibility definitions in {v6_def_root}."
    )
    actions = [
        a
        for a in json.loads(proc.stdout)
        if str(a.get("fileName", "")).startswith("definitions/cortex_v6_compatibility/")
    ]
    coverage_errors = _check_publish_coverage(v6_definition_files, actions)
    assert not coverage_errors, "\n".join(
        [f"cortex_v6_compatibility ({sap_version}) publish coverage errors:"] + coverage_errors
    )

    found_ann_dir = (
        repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sap"
        / "foundations"
        / "sap"
        / "annotations"
    )
    foundation_cols = {
        yf.stem.lower(): [
            str(f["name"])
            for f in (_load_yaml_cached(yf) or {}).get("fields", [])
            if isinstance(f, dict) and f.get("name")
        ]
        for yf in sorted(found_ann_dir.glob("*.yaml"))
    }

    errors = _validate_compiled_actions_match_annotations(actions, foundation_cols)
    if errors:
        pytest.fail(
            "\n\n".join(
                [f"cortex_v6_compatibility ({sap_version}) SQL vs. YAML parity errors:"] + errors
            )
        )


def test_v6_compatibility_annotation_guards_reject_defects(tmp_path: pathlib.Path) -> None:
    """Verifies completeness, orphan, empty-fields, case-mismatch, and SQL-parity failure modes."""
    prod_dir = tmp_path / "products" / "sample_prod"
    (prod_dir / "definitions" / "ecc").mkdir(parents=True)
    (prod_dir / "definitions" / "s4").mkdir(parents=True)
    (prod_dir / "annotations" / "ecc").mkdir(parents=True)
    (prod_dir / "annotations" / "s4").mkdir(parents=True)

    (prod_dir / "table_settings.default.yaml").write_text(
        "ecc:\n"
        "  tbl_a:\n    materializationType: view\n"
        "  ecc_only:\n    materializationType: view\n"
        "s4:\n"
        "  tbl_a:\n    materializationType: view\n",
        encoding="utf-8",
    )
    (prod_dir / "definitions" / "tbl_a.js").write_text("// tbl_a\n", encoding="utf-8")
    (prod_dir / "definitions" / "ecc" / "ecc_only.js").write_text("// ecc_only\n", encoding="utf-8")

    # 1. Empty fields: [] on ecc/tbl_a.yaml, missing s4/tbl_a.yaml, missing ecc/ecc_only.yaml,
    #    and orphan s4/ecc_only.yaml
    (prod_dir / "annotations" / "ecc" / "tbl_a.yaml").write_text(
        'description: "Valid desc"\nfields: []\n',
        encoding="utf-8",
    )
    (prod_dir / "annotations" / "s4" / "ecc_only.yaml").write_text(
        'description: "Orphan"\nfields:\n  - name: "col1"\n    description: "Col 1"\n',
        encoding="utf-8",
    )

    comp_errors = "\n".join(
        _validate_v6_compatibility_annotations_completeness(tmp_path / "products")
    )
    assert "Annotation 'fields' list must not be empty" in comp_errors
    assert "[sample_prod/s4/tbl_a] Missing annotation YAML" in comp_errors
    assert "[sample_prod/ecc/ecc_only] Missing annotation YAML" in comp_errors
    assert "[sample_prod/annotations/s4/ecc_only.yaml] Orphan annotation YAML" in comp_errors

    # 2. SQL vs YAML parity: missing col, extra col, case diff, STRUCT subfield mismatch,
    #    orphan YAML subfield on scalar SQL col, duplicate SQL col, unaliased expr,
    #    unresolved SELECT *, and mismatched UNION ALL branch counts
    bad_actions = [
        {
            "fileName": "definitions/v6/sample.js",
            "publishName": "sample",
            "config": {
                "name": "Sample",
                "description": "Sample table",
                "columns": {
                    "client_mandt": "Wrong case",
                    "ExtraCol": "Not in SQL",
                    "ScalarCol": "Scalar col",
                    "ScalarCol.BogusSub": "Orphan YAML subfield on scalar",
                    "ItemStruct": "Struct col",
                    "ItemStruct.WrongSub": "Wrong subfield",
                },
            },
            "query": (
                "SELECT mandt AS Client_MANDT, mandt AS client_mandt, "
                "bukrs AS CompanyCode_BUKRS, lifnr AS ScalarCol, 1 + 2, "
                "STRUCT(posnr AS ItemNo, STRUCT(matnr AS MatCode) AS Inner) AS ItemStruct "
                "FROM `proj.ds.raw`"
            ),
        },
        {
            "fileName": "definitions/v6/unresolved_star.js",
            "publishName": "unresolved_star",
            "config": {
                "name": "UnresolvedStar",
                "description": "Unresolved star",
                "columns": {"extra_col": "Extra"},
            },
            "query": "SELECT u.*, 'x' AS extra_col FROM `proj.ds.unknown_src` AS u",
        },
        {
            "fileName": "definitions/v6/bad_union.js",
            "publishName": "bad_union",
            "config": {
                "name": "BadUnion",
                "description": "Bad union",
                "columns": {"c1": "C1", "c2": "C2"},
            },
            "query": "SELECT 'a' AS c1, 'b' AS c2 UNION ALL SELECT 'a' AS c1",
        },
    ]
    parity_errors = "\n".join(_validate_compiled_actions_match_annotations(bad_actions, {}))
    assert "CompanyCode_BUKRS" in parity_errors
    assert "ExtraCol" in parity_errors
    assert "Duplicate SQL output columns" in parity_errors
    assert "Unaliased SELECT projection expression" in parity_errors
    assert "STRUCT 'ScalarCol': SQL=[] vs YAML=['BogusSub']" in parity_errors
    assert "STRUCT 'ItemStruct'" in parity_errors
    assert "Inner.MatCode" in parity_errors
    assert "Unresolved SELECT * from unknown source table 'unknown_src'" in parity_errors
    assert "SetOperation branch column count mismatch" in parity_errors


@pytest.mark.parametrize(
    ("projection", "expected_structs", "expected_issue"),
    [
        ("STRUCT(a AS k, STRUCT(b AS m) AS n) AS st", {"st": ["k", "n", "n.m"]}, None),
        ("STRUCT<k INT64, s STRING>(1, 'x') AS st", {"st": ["k", "s"]}, None),
        ("ARRAY_AGG(DISTINCT STRUCT(a AS k)) AS arr", {"arr": ["k"]}, None),
        ("ARRAY_AGG(STRUCT(a AS k) ORDER BY a LIMIT 1) AS arr", {"arr": ["k"]}, None),
        ("ARRAY(SELECT AS STRUCT a AS k FROM t) AS arr", {"arr": ["k"]}, None),
        ("ARRAY(SELECT STRUCT(a AS k) FROM t) AS arr", {"arr": ["k"]}, None),
        ("ARRAY(SELECT a AS scalar_elem FROM t) AS arr", {}, None),
        ("TO_JSON_STRING(STRUCT(a AS k)) AS js", {}, None),
        ("COUNT(DISTINCT STRUCT(a AS k)) AS cnt", {}, None),
        ("ARRAY_LENGTH(ARRAY_AGG(STRUCT(a AS k))) AS n", {}, None),
        ("STRUCT(1 + 2, a AS y) AS st", {"st": ["y"]}, "Unaliased STRUCT element: `1 + 2`"),
        ("STRUCT(UPPER(a), a AS y) AS st", {"st": ["y"]}, "Unaliased STRUCT element: `UPPER(a)`"),
    ],
)
def test_struct_subfield_extraction_classifies_projections(
    projection: str, expected_structs: dict[str, list[str]], expected_issue: str | None
) -> None:
    """Only top-level STRUCT/ARRAY<STRUCT> projections carry subfields; unnamed elements fail."""
    _, structs, issues = _parse_sql_columns(f"SELECT {projection} FROM `proj.ds.t`", {"t": ["a"]})
    assert structs == expected_structs
    if expected_issue is None:
        assert issues == []
    else:
        assert any(expected_issue in issue for issue in issues), issues


def test_struct_subfields_propagate_through_references_and_unions() -> None:
    """STRUCT subfields follow named column references, aliases, SELECT * and UNION branches."""
    cols, structs, issues = _parse_sql_columns(
        "WITH c AS (SELECT ARRAY_AGG(STRUCT(1 AS sub1, 2 AS sub2)) AS items FROM t) "
        "SELECT c.items, c.items AS renamed_items, sq.* "
        "FROM c CROSS JOIN (SELECT items AS nested FROM c) AS sq",
        {"t": ["a"]},
    )
    assert issues == []
    assert cols == ["items", "renamed_items", "nested"]
    assert structs == {
        "items": ["sub1", "sub2"],
        "renamed_items": ["sub1", "sub2"],
        "nested": ["sub1", "sub2"],
    }

    _, ext_structs, _ = _parse_sql_columns(
        "SELECT src.addr AS address FROM `proj.ds.ext_tbl` AS src",
        {"ext_tbl": ["addr"]},
        {"ext_tbl": {"addr": ["street", "city"]}},
    )
    assert ext_structs == {"address": ["street", "city"]}

    _, union_structs, union_issues = _parse_sql_columns(
        "SELECT CAST(NULL AS STRING) AS s UNION ALL SELECT STRUCT(1 AS a) AS s", {}
    )
    assert union_structs == {"s": ["a"]}
    assert union_issues == []

    _, _, mismatch_issues = _parse_sql_columns(
        "SELECT STRUCT(1 AS a) AS s UNION ALL SELECT STRUCT(1 AS b) AS s", {}
    )
    assert any("SetOperation STRUCT subfield mismatch for 's'" in i for i in mismatch_issues)


def test_struct_subfield_parity_rejects_duplicates_and_case_mismatches() -> None:
    """Subfield comparison keeps duplicates and case differences instead of collapsing sets."""
    actions = [
        {
            "fileName": "definitions/v6/dup.js",
            "publishName": "dup",
            "config": {
                "name": "Dup",
                "description": "Dup",
                "columns": {"st": "Struct", "st.a": "A"},
            },
            "query": "SELECT STRUCT(1 AS a, 2 AS a) AS st",
        },
        {
            "fileName": "definitions/v6/case.js",
            "publishName": "case",
            "config": {
                "name": "Case",
                "description": "Case",
                "columns": {"st": "Struct", "st.a": "A"},
            },
            "query": "SELECT STRUCT(1 AS A) AS st",
        },
    ]
    errors = "\n".join(_validate_compiled_actions_match_annotations(actions, {}))
    assert "STRUCT 'st': duplicate SQL subfields" in errors
    assert "STRUCT 'st': case mismatches [\"SQL 'A' != YAML 'a'\"]" in errors


def test_publish_coverage_requires_exactly_one_action_per_definition() -> None:
    """A generated definition without publish(), with several, or an unknown file is reported."""
    errors = _check_publish_coverage(
        ["definitions/v6/a.js", "definitions/v6/b.js", "definitions/v6/c.js"],
        [
            {"fileName": "definitions/v6/a.js"},
            {"fileName": "definitions/v6/b.js"},
            {"fileName": "definitions/v6/b.js"},
            {"fileName": "definitions/v6/x.js"},
        ],
    )
    expected_suffix = "publish() actions (expected exactly 1)."
    assert errors == [
        f"[definitions/v6/b.js] Generated definition evaluated 2 {expected_suffix}",
        f"[definitions/v6/c.js] Generated definition evaluated 0 {expected_suffix}",
        "[definitions/v6/x.js] publish() action has no matching generated definition file.",
    ]


def test_load_workflow_vars_parses_yaml(tmp_path: pathlib.Path) -> None:
    """Workflow vars come from YAML parsing and are passed to Node as Dataform string vars."""
    (tmp_path / "workflow_settings.yaml").write_text(
        "defaultProject: p\nvars:\n  plain: abc\n  quoted: 'x: y'\n  flag: true\n  num: 3\n",
        encoding="utf-8",
    )
    assert _load_workflow_vars(tmp_path) == {
        "plain": "abc",
        "quoted": "x: y",
        "flag": "true",
        "num": "3",
    }


def test_v6_compatibility_completeness_checks_nested_fields_and_settings(
    tmp_path: pathlib.Path,
) -> None:
    """Completeness validation checks nested descriptions, PK suffixes and typed table settings."""
    prod_dir = tmp_path / "products" / "nested_prod"
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "annotations").mkdir(parents=True)
    (prod_dir / "table_settings.default.yaml").write_text(
        "common:\n  tbl_n:\n    materializationType: view\n", encoding="utf-8"
    )
    (prod_dir / "definitions" / "tbl_n.js").write_text("// tbl_n\n", encoding="utf-8")
    (prod_dir / "annotations" / "tbl_n.yaml").write_text(
        'description: "Nested"\n'
        "fields:\n"
        '  - name: "Key"\n'
        '    description: "Key, PK"\n'
        '  - name: "St"\n'
        '    description: "Struct"\n'
        "    fields:\n"
        '      - name: "Sub"\n'
        '        description: ""\n',
        encoding="utf-8",
    )
    errors = "\n".join(_validate_v6_compatibility_annotations_completeness(tmp_path / "products"))
    assert "Field 'St.Sub' is missing a description." in errors
    assert "Field 'Key' has forbidden PK suffix: 'Key, PK'" in errors

    (prod_dir / "table_settings.default.yaml").write_text(
        "common:\n  tbl_n:\n    materializationType: view\n"
        "ecc:\n  tbl_n:\n    materializationType: table\n",
        encoding="utf-8",
    )
    errors = "\n".join(_validate_v6_compatibility_annotations_completeness(tmp_path / "products"))
    assert "[nested_prod] Invalid table_settings.default.yaml" in errors


@pytest.mark.parametrize(
    ("sql", "expected_cols", "expected_structs", "expected_issue"),
    [
        (
            "WITH c AS (SELECT [STRUCT(1 AS a, 2 AS b)] AS items FROM t) "
            "SELECT item.* FROM c CROSS JOIN UNNEST(c.items) AS item",
            ["a", "b"],
            {},
            None,
        ),
        (
            "WITH c AS (SELECT [STRUCT(1 AS a, STRUCT(2 AS m) AS n)] AS items FROM t) "
            "SELECT item AS x, item.n AS y FROM c CROSS JOIN UNNEST(c.items) AS item",
            ["x", "y"],
            {"x": ["a", "n", "n.m"], "y": ["m"]},
            None,
        ),
        (
            "SELECT * FROM t CROSS JOIN UNNEST(['E', 'S']) AS lang WITH OFFSET AS pos",
            ["a", "lang", "pos"],
            {},
            None,
        ),
        (
            "SELECT IF(a, STRUCT(1 AS k), NULL) AS s, CASE WHEN a THEN STRUCT(1 AS k) END AS c, "
            "COALESCE(NULL, STRUCT(1 AS k)) AS u, "
            "ARRAY_AGG(STRUCT(1 AS k)) OVER (PARTITION BY a) AS w FROM t",
            ["s", "c", "u", "w"],
            {"s": ["k"], "c": ["k"], "u": ["k"], "w": ["k"]},
            None,
        ),
        (
            "WITH c AS (SELECT [STRUCT(1 AS a)] AS items, STRUCT(1 AS q) AS st FROM t) "
            "SELECT items[OFFSET(0)] AS b, STRUCT(c.st AS nested_st) AS o, "
            "ARRAY(SELECT c.st FROM c) AS arr, ARRAY(SELECT AS STRUCT c.* FROM c) AS arr2 FROM c",
            ["b", "o", "arr", "arr2"],
            {
                "b": ["a"],
                "o": ["nested_st", "nested_st.q"],
                "arr": ["q"],
                "arr2": ["items", "items.a", "st", "st.q"],
            },
            None,
        ),
        (
            "SELECT IF(a, STRUCT(1 AS k), STRUCT(1 AS j)) AS s FROM t",
            ["s"],
            {"s": ["k"]},
            "Conditional STRUCT branches with different subfields",
        ),
        (
            "SELECT ARRAY_AGG(STRUCT(a, a AS b) LIMIT 1)[OFFSET(0)].a AS d, "
            "GREATEST(STRUCT(1 AS k)) AS g FROM t",
            ["d", "g"],
            {},
            "Unclassified STRUCT expression `GREATEST(STRUCT(1 AS k))`",
        ),
        (
            "WITH c AS (SELECT [1, 2] AS nums FROM t) "
            "SELECT n.* FROM c CROSS JOIN UNNEST(c.nums) AS n",
            [],
            {},
            "SELECT n.* over UNNEST of a non-STRUCT or unresolved array.",
        ),
    ],
)
def test_struct_resolver_handles_unnest_wrappers_and_fails_closed(
    sql: str,
    expected_cols: list[str],
    expected_structs: dict[str, list[str]],
    expected_issue: str | None,
) -> None:
    """UNNEST aliases, conditional/window/OFFSET wrappers and nested references keep subfields;
    STRUCTs the resolver cannot classify are reported instead of silently skipped."""
    cols, structs, issues = _parse_sql_columns(sql, {"t": ["a"]})
    assert cols == expected_cols
    assert structs == expected_structs
    if expected_issue is None:
        assert issues == []
    else:
        assert any(expected_issue in issue for issue in issues), issues


def test_v6_compatibility_completeness_rejects_nested_duplicates_and_unknown_sections(
    tmp_path: pathlib.Path,
) -> None:
    """Duplicate nested YAML subfields and unknown SAP table settings sections are reported."""
    prod_dir = tmp_path / "products" / "dup_prod"
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "annotations").mkdir(parents=True)
    (prod_dir / "table_settings.default.yaml").write_text(
        "common:\n  tbl_d:\n    materializationType: view\n", encoding="utf-8"
    )
    (prod_dir / "definitions" / "tbl_d.js").write_text("// tbl_d\n", encoding="utf-8")
    (prod_dir / "annotations" / "tbl_d.yaml").write_text(
        'description: "Dup"\n'
        "fields:\n"
        '  - name: "St"\n'
        '    description: "Struct"\n'
        "    fields:\n"
        '      - name: "a"\n'
        '        description: "A"\n'
        '      - name: "a"\n'
        '        description: "A again"\n',
        encoding="utf-8",
    )
    errors = "\n".join(_validate_v6_compatibility_annotations_completeness(tmp_path / "products"))
    assert "Duplicate field name 'St.a' (already defined as 'St.a')." in errors

    (prod_dir / "table_settings.default.yaml").write_text(
        "common:\n  tbl_d:\n    materializationType: view\n"
        "s4hana:\n  other:\n    materializationType: view\n",
        encoding="utf-8",
    )
    errors = "\n".join(_validate_v6_compatibility_annotations_completeness(tmp_path / "products"))
    assert "[dup_prod] Invalid table_settings.default.yaml" in errors
