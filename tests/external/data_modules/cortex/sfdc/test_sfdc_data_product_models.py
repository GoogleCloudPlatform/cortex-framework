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

"""SFDC-specific data product model, soft-delete, and dataformTags validation tests."""

import contextlib
import pathlib
import re

import pydantic
import pytest
import yaml
from cortex.schemas.sfdc_schemas import SfdcProductTableSettings

from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig

ALLOWED_SFDC_DATAFORM_TAGS = frozenset(
    {
        "salesforce",
        "sales",
        "service",
        "sales_cloud",
        "service_cloud",
        "source_aligned_product",
        "consumption_product",
        "masterdata",
        "transactional",
        "reporting",
        "daily",
        "hourly",
    }
)

_FORBIDDEN_SFDC_SOFT_DELETE_KEYS = frozenset({"remove_is_deleted", "removeIsDeleted"})
_FORBIDDEN_SFDC_SOFT_DELETE_SQL_RE = re.compile(
    r"(?:"
    r"\bnot\s+(?:coalesce\s*\(\s*)?[a-zA-Z0-9_]+\.is_?deleted\b"
    r"|"
    r"\b[a-zA-Z0-9_]+\.is_?deleted\s*(?:is\s+(?:not\s+)?(?:false|true)|(?:=|!=|<>)\s*(?:false|true))"
    r")",
    re.IGNORECASE,
)


def validate_sfdc_no_remove_is_deleted(
    sfdc_products_dir: pathlib.Path,
    sfdc_foundation_settings_path: pathlib.Path | None = None,
) -> list[str]:
    """Validates SFDC foundation and product configs/definitions do not filter out IsDeleted."""
    errors: list[str] = []

    if sfdc_foundation_settings_path and sfdc_foundation_settings_path.exists():
        foundation_raw = (
            yaml.safe_load(sfdc_foundation_settings_path.read_text(encoding="utf-8")) or []
        )
        if isinstance(foundation_raw, list):
            for idx, item in enumerate(foundation_raw):
                if not isinstance(item, dict):
                    continue
                matched_keys = sorted(_FORBIDDEN_SFDC_SOFT_DELETE_KEYS & item.keys())
                if matched_keys:
                    table_name = (
                        item.get("source", {}).get("tableName", f"index {idx}")
                        if isinstance(item.get("source"), dict)
                        else f"index {idx}"
                    )
                    errors.append(
                        f"[foundations/sfdc/table_settings.default.yaml] '{table_name}' "
                        f"must not configure {matched_keys}."
                    )

    for product_dir in sorted(d for d in sfdc_products_dir.iterdir() if d.is_dir()):
        manifest_path = product_dir / "manifest.yaml"
        category = ModuleCategory.FOUNDATIONAL_PRODUCT
        if manifest_path.exists():
            with contextlib.suppress(yaml.YAMLError, pydantic.ValidationError):
                manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
                category = ManifestConfig.model_validate(manifest_raw).category

        settings_path = product_dir / "table_settings.default.yaml"
        if settings_path.exists():
            raw = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                for table_name, table_cfg in raw.items():
                    if not isinstance(table_cfg, dict):
                        continue
                    top_matched = sorted(_FORBIDDEN_SFDC_SOFT_DELETE_KEYS & table_cfg.keys())
                    filters_cfg = table_cfg.get("filters")
                    filter_matched = (
                        sorted(_FORBIDDEN_SFDC_SOFT_DELETE_KEYS & filters_cfg.keys())
                        if isinstance(filters_cfg, dict)
                        else []
                    )
                    if top_matched or filter_matched:
                        errors.append(
                            f"[{product_dir.name}/table_settings.default.yaml] "
                            f"'{table_name}' must not configure soft-delete filter keys "
                            f"{top_matched + filter_matched}."
                        )

        for js_path in sorted((product_dir / "definitions").glob("*.js")):
            content = js_path.read_text(encoding="utf-8")
            for forbidden in ("remove_is_deleted", "removeIsDeleted"):
                if forbidden in content:
                    errors.append(
                        f"[{product_dir.name}/definitions/{js_path.name}] "
                        f"Found forbidden soft-delete config token '{forbidden}'."
                    )
            if category == ModuleCategory.FOUNDATIONAL_PRODUCT:
                match = _FORBIDDEN_SFDC_SOFT_DELETE_SQL_RE.search(content)
                if match:
                    errors.append(
                        f"[{product_dir.name}/definitions/{js_path.name}] "
                        f"Found forbidden soft-delete SQL predicate '{match.group(0)}'."
                    )

    return errors


def test_sfdc_products_do_not_filter_or_configure_remove_is_deleted(repo_root: pathlib.Path):
    """Verifies SFDC data products preserve IsDeleted in-place without remove_is_deleted filters."""
    sfdc_products_dir = repo_root / "src" / "data_modules" / "cortex" / "sfdc" / "products"
    if not sfdc_products_dir.exists():
        pytest.skip("No SFDC products directory found.")
    foundation_settings_path = (
        repo_root
        / "src"
        / "data_modules"
        / "cortex"
        / "sfdc"
        / "foundations"
        / "sfdc"
        / "table_settings.default.yaml"
    )
    errors = validate_sfdc_no_remove_is_deleted(sfdc_products_dir, foundation_settings_path)
    assert not errors, "SFDC product soft-delete regressions found:\n" + "\n".join(errors)


def test_validate_sfdc_no_remove_is_deleted_catches_regressions(tmp_path: pathlib.Path):
    """Verifies negative and non-soft-delete filter cases for validate_sfdc_no_remove_is_deleted."""
    products_dir = tmp_path / "products"
    prod_dir = products_dir / "accounts"
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: cortex.sfdc:sfdc_product\n",
        encoding="utf-8",
    )
    (prod_dir / "table_settings.default.yaml").write_text(
        "accounts:\n  materializationType: incremental\n  filters:\n    min_revenue: 1000\n",
        encoding="utf-8",
    )
    (prod_dir / "definitions" / "accounts.js").write_text(
        "SELECT account.Id AS account_id, account.IsDeleted AS is_deleted FROM account\n",
        encoding="utf-8",
    )
    foundation_yaml = tmp_path / "foundation_settings.yaml"
    foundation_yaml.write_text("- source:\n    tableName: Account\n", encoding="utf-8")
    assert validate_sfdc_no_remove_is_deleted(products_dir, foundation_yaml) == []

    (prod_dir / "table_settings.default.yaml").write_text(
        "accounts:\n  filters:\n    remove_is_deleted: true\n",
        encoding="utf-8",
    )
    (prod_dir / "definitions" / "accounts.js").write_text(
        "SELECT account.Id FROM account "
        "WHERE NOT account.IsDeleted AND account.isdeleted = false\n",
        encoding="utf-8",
    )
    foundation_yaml.write_text(
        "- source:\n    tableName: Account\n  removeIsDeleted: true\n", encoding="utf-8"
    )
    errors = validate_sfdc_no_remove_is_deleted(products_dir, foundation_yaml)
    joined = "\n".join(errors)
    assert "[foundations/sfdc/table_settings.default.yaml] 'Account'" in joined
    assert "[accounts/table_settings.default.yaml] 'accounts'" in joined
    assert "Found forbidden soft-delete SQL predicate 'NOT account.IsDeleted'" in joined


def validate_sfdc_product_dataform_tags(sfdc_products_dir: pathlib.Path) -> list[str]:
    """Validates SFDC product table_settings.default.yaml schemas, asset keys, and dataformTags."""
    valid_cadences = {"daily", "hourly"}
    errors: list[str] = []

    for product_dir in sorted(d for d in sfdc_products_dir.iterdir() if d.is_dir()):
        manifest_path = product_dir / "manifest.yaml"
        if not manifest_path.exists():
            errors.append(f"[{product_dir.name}] Missing manifest.yaml")
            continue

        try:
            manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            manifest = ManifestConfig.model_validate(manifest_raw)
        except (yaml.YAMLError, pydantic.ValidationError) as exc:
            errors.append(f"[{product_dir.name}/manifest.yaml] Invalid manifest: {exc}")
            continue

        if manifest.category == ModuleCategory.FOUNDATIONAL_PRODUCT:
            expected_category_tag = "source_aligned_product"
            valid_data_classes = {"masterdata", "transactional"}
        elif manifest.category == ModuleCategory.COMPOSITE_PRODUCT:
            expected_category_tag = "consumption_product"
            valid_data_classes = {"reporting"}
        else:
            errors.append(
                f"[{product_dir.name}/manifest.yaml] Unsupported product category "
                f"{manifest.category!r} for SFDC product directory."
            )
            continue

        valid_sfdc_lobs = {"sales", "service"}
        valid_sfdc_modules = {"sales_cloud", "service_cloud"}
        manifest_labels = manifest.labels or {}
        manifest_lobs: set[str] = set()
        manifest_modules: set[str] = set()
        for label_key, allowed_values, target_set in (
            ("line_of_business", valid_sfdc_lobs, manifest_lobs),
            ("salesforce_module", valid_sfdc_modules, manifest_modules),
        ):
            raw_val = manifest_labels.get(label_key)
            if raw_val is None:
                errors.append(
                    f"[{product_dir.name}/manifest.yaml] Missing required label "
                    f"{label_key!r} in labels."
                )
            else:
                values = [raw_val] if isinstance(raw_val, str) else list(raw_val)
                invalid_vals = sorted(set(values) - allowed_values)
                if not values or invalid_vals:
                    errors.append(
                        f"[{product_dir.name}/manifest.yaml] Invalid {label_key!r} value(s) "
                        f"{invalid_vals or values}; allowed: {sorted(allowed_values)}."
                    )
                else:
                    target_set.update(values)

        settings_path = product_dir / "table_settings.default.yaml"
        if not settings_path.exists():
            errors.append(f"[{product_dir.name}] Missing table_settings.default.yaml")
            continue

        try:
            settings_data = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            errors.append(f"[{product_dir.name}/table_settings.default.yaml] Invalid YAML: {exc}")
            continue

        if not isinstance(settings_data, dict) or not settings_data:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Settings file must be a "
                "non-empty mapping of data asset names to table settings."
            )
            continue

        try:
            parsed_settings = SfdcProductTableSettings.model_validate(settings_data)
        except pydantic.ValidationError as exc:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Schema validation failed: {exc}"
            )
            continue

        asset_keys = list(settings_data.keys())
        if asset_keys != sorted(asset_keys):
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Asset keys must be ordered "
                f"alphabetically: got {asset_keys}, expected {sorted(asset_keys)}"
            )

        definitions_dir = product_dir / "definitions"
        definition_stems = (
            {p.stem for p in definitions_dir.glob("*.js")} if definitions_dir.exists() else set()
        )
        if set(asset_keys) != definition_stems:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Configured asset keys "
                f"{sorted(asset_keys)} do not match definition stems {sorted(definition_stems)}."
            )

        product_cadences: set[str] = set()
        for asset_name, asset_item in parsed_settings.root.items():
            tags = list(asset_item.dataform_tags)
            tag_set = set(tags)

            if len(tags) != len(tag_set):
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Duplicate entries found in "
                    f"dataformTags {tags}."
                )

            if "sfdc" in tag_set:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Legacy 'sfdc' tag found in "
                    f"dataformTags {tags}; use 'salesforce' instead."
                )

            unknown_tags = sorted(tag_set - ALLOWED_SFDC_DATAFORM_TAGS - {"sfdc"})
            if unknown_tags:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Unrecognized tag(s) {unknown_tags} in "
                    f"dataformTags {tags}; allowed tags: {sorted(ALLOWED_SFDC_DATAFORM_TAGS)}."
                )

            if "salesforce" not in tag_set:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Missing 'salesforce' tag in "
                    f"dataformTags {tags}."
                )
            if expected_category_tag not in tag_set:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Missing {expected_category_tag!r} tag in "
                    f"dataformTags {tags} for category {manifest.category.value!r}."
                )
            if not (tag_set & {"sales_cloud", "service_cloud"}):
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Missing cloud tag ('sales_cloud' or "
                    f"'service_cloud') in dataformTags {tags}."
                )
            elif manifest_modules and not (manifest_modules & tag_set):
                errors.append(
                    f"[{product_dir.name}/{asset_name}] None of manifest.yaml "
                    f"labels.salesforce_module {sorted(manifest_modules)} found in "
                    f"dataformTags {tags}."
                )

            matched_classes = tag_set & valid_data_classes
            if len(matched_classes) != 1:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Expected exactly 1 data_class tag from "
                    f"{sorted(valid_data_classes)} in dataformTags {tags}."
                )
            else:
                tag_data_class = next(iter(matched_classes))
                label_map = {lbl.key: lbl.value for lbl in asset_item.big_query_labels}
                label_data_class = label_map.get("data_class")
                if label_data_class != tag_data_class:
                    errors.append(
                        f"[{product_dir.name}/{asset_name}] data_class tag {tag_data_class!r} in "
                        f"dataformTags {tags} does not match bigQueryLabels data_class "
                        f"{label_data_class!r}."
                    )
                label_lob = label_map.get("line_of_business")
                if manifest_lobs and label_lob and label_lob not in manifest_lobs:
                    errors.append(
                        f"[{product_dir.name}/{asset_name}] bigQueryLabels line_of_business "
                        f"{label_lob!r} not in manifest.yaml labels.line_of_business "
                        f"{sorted(manifest_lobs)}."
                    )

            matched_cadences = tag_set & valid_cadences
            if len(matched_cadences) != 1:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Expected exactly 1 cadence tag from "
                    f"{sorted(valid_cadences)} in dataformTags {tags}."
                )
            else:
                product_cadences.update(matched_cadences)

        if len(product_cadences) > 1:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Mixed schedule cadence tags "
                f"across data assets: {sorted(product_cadences)}. All assets in a product must "
                "share the same cadence tag."
            )

    return errors


def test_sfdc_source_aligned_product_dataform_tags(repo_root: pathlib.Path):
    """Validates SFDC product dataformTags use salesforce and uniform time grain."""
    sfdc_products_dir = repo_root / "src" / "data_modules" / "cortex" / "sfdc" / "products"
    if not sfdc_products_dir.exists():
        pytest.skip("No cortex/sfdc/products directory found.")

    errors = validate_sfdc_product_dataform_tags(sfdc_products_dir)
    if errors:
        pytest.fail("\n".join(["SFDC dataformTags validation errors:"] + errors))


def test_validate_sfdc_product_dataform_tags_catches_invalid_configs(tmp_path: pathlib.Path):
    """Verifies negative and consumption_product cases for validate_sfdc_product_dataform_tags."""
    consumption_dir = tmp_path / "case_management"
    (consumption_dir / "definitions").mkdir(parents=True)
    (consumption_dir / "definitions" / "case_management.js").write_text("// js\n", encoding="utf-8")
    (consumption_dir / "definitions" / "case_management_overview.js").write_text(
        "// js\n", encoding="utf-8"
    )
    (consumption_dir / "manifest.yaml").write_text(
        "category: consumption_product\n"
        "builder: cortex.sfdc:sfdc_product\n"
        "labels:\n"
        "  line_of_business: service\n"
        "  salesforce_module:\n"
        "    - sales_cloud\n"
        "    - service_cloud\n",
        encoding="utf-8",
    )
    (consumption_dir / "table_settings.default.yaml").write_text(
        "case_management:\n"
        "  materializationType: incremental\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: service\n"
        "    - key: data_class\n"
        "      value: reporting\n"
        "  dataformTags: "
        "[salesforce, sales_cloud, service_cloud, consumption_product, reporting, daily]\n"
        "case_management_overview:\n"
        "  materializationType: incremental\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: service\n"
        "    - key: data_class\n"
        "      value: reporting\n"
        "  dataformTags: "
        "[salesforce, sales_cloud, service_cloud, consumption_product, reporting, daily]\n",
        encoding="utf-8",
    )
    assert validate_sfdc_product_dataform_tags(tmp_path) == []

    bad_dir = tmp_path / "bad_product"
    (bad_dir / "definitions").mkdir(parents=True)
    (bad_dir / "definitions" / "alpha_asset.js").write_text("// js\n", encoding="utf-8")
    (bad_dir / "definitions" / "missing_from_yaml.js").write_text("// js\n", encoding="utf-8")
    (bad_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: cortex.sfdc:sfdc_product\n",
        encoding="utf-8",
    )
    (bad_dir / "table_settings.default.yaml").write_text(
        "zeta_asset:\n"
        "  materializationType: incremental\n"
        "  bigQueryLabels:\n"
        "    - key: data_class\n"
        "      value: transactional\n"
        "  dataformTags: [sfdc, salesforce, sales_cloud, source_aligned_product, "
        "masterdata, daily, weekly]\n"
        "alpha_asset:\n"
        "  materializationType: incremental\n"
        "  bigQueryLabels:\n"
        "    - key: data_class\n"
        "      value: transactional\n"
        "  dataformTags: "
        "[salesforce, sales, sales_cloud, source_aligned_product, transactional, hourly]\n",
        encoding="utf-8",
    )
    dup_dir = tmp_path / "dup_tags_product"
    dup_dir.mkdir(parents=True)
    (dup_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: cortex.sfdc_product\n",
        encoding="utf-8",
    )
    (dup_dir / "table_settings.default.yaml").write_text(
        "alpha_asset:\n"
        "  materializationType: incremental\n"
        "  dataformTags: [salesforce, salesforce, sales_cloud, source_aligned_product, "
        "masterdata, daily]\n",
        encoding="utf-8",
    )
    empty_dir = tmp_path / "empty_product"
    empty_dir.mkdir(parents=True)
    (empty_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: cortex.sfdc:sfdc_product\n",
        encoding="utf-8",
    )
    (empty_dir / "table_settings.default.yaml").write_text("", encoding="utf-8")

    errors = validate_sfdc_product_dataform_tags(tmp_path)
    joined = "\n".join(errors)
    assert "Asset keys must be ordered alphabetically" in joined
    assert "do not match definition stems" in joined
    assert "Duplicate entries found in dataformTags" in joined
    assert "Legacy 'sfdc' tag found" in joined
    assert "Unrecognized tag(s) ['weekly']" in joined
    assert "does not match bigQueryLabels data_class" in joined
    assert "Mixed schedule cadence tags" in joined
    assert "Settings file must be a non-empty mapping" in joined
    assert "Missing required label 'line_of_business' in labels." in joined
    assert "Missing required label 'salesforce_module' in labels." in joined


def validate_sfdc_product_display_names(sfdc_products_dir: pathlib.Path) -> list[str]:
    """Validates shipped SFDC data product manifests use the 'Salesforce ' displayName prefix.

    Kept self-contained per source suite to avoid cross-suite test helper coupling.
    """
    expected_prefix = "Salesforce "
    errors: list[str] = []

    product_dirs = sorted(
        d for d in sfdc_products_dir.iterdir() if d.is_dir() and not d.name.startswith((".", "_"))
    )
    for product_dir in product_dirs:
        manifest_path = product_dir / "manifest.yaml"
        if not manifest_path.exists():
            errors.append(f"[{product_dir.name}] Missing manifest.yaml")
            continue

        try:
            manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            manifest = ManifestConfig.model_validate(manifest_raw)
        except (yaml.YAMLError, pydantic.ValidationError) as exc:
            errors.append(f"[{product_dir.name}/manifest.yaml] Invalid manifest: {exc}")
            continue

        display_name = manifest.display_name
        if not isinstance(display_name, str) or not display_name.strip():
            errors.append(f"[{product_dir.name}/manifest.yaml] Missing or empty 'displayName'.")
            continue

        if display_name != display_name.strip():
            errors.append(
                f"[{product_dir.name}/manifest.yaml] displayName {display_name!r} "
                "must not have leading or trailing whitespace."
            )
            continue

        if not display_name.startswith(expected_prefix):
            errors.append(
                f"[{product_dir.name}/manifest.yaml] displayName {display_name!r} "
                f"must start with {expected_prefix!r}."
            )
            continue

        suffix = display_name.removeprefix(expected_prefix)
        if not suffix or not suffix[0].isalnum():
            errors.append(
                f"[{product_dir.name}/manifest.yaml] displayName {display_name!r} "
                "must have a non-empty product title without leading whitespace or separators "
                f"after {expected_prefix!r}."
            )

    return errors


def test_sfdc_product_manifest_display_name_prefixes(repo_root: pathlib.Path):
    """Validates all shipped SFDC data product manifests start with the 'Salesforce ' prefix."""
    sfdc_products_dir = repo_root / "src" / "data_modules" / "cortex" / "sfdc" / "products"
    if not sfdc_products_dir.exists():
        pytest.skip("No cortex/sfdc/products directory found.")

    errors = validate_sfdc_product_display_names(sfdc_products_dir)
    if errors:
        pytest.fail("\n".join(["SFDC displayName prefix validation errors:"] + errors))


def test_validate_sfdc_product_display_names_catches_invalid_prefixes(tmp_path: pathlib.Path):
    """Verifies positive and negative cases for validate_sfdc_product_display_names."""

    def _write_manifest(product_name: str, extra_lines: str) -> None:
        product_dir = tmp_path / product_name
        product_dir.mkdir(parents=True)
        (product_dir / "manifest.yaml").write_text(
            "description: Test SFDC product\n"
            "category: consumption_product\n"
            "builder: sfdc_product\n" + extra_lines,
            encoding="utf-8",
        )

    _write_manifest("valid_product", "displayName: Salesforce Case Management\n")
    assert validate_sfdc_product_display_names(tmp_path) == []

    (tmp_path / ".hidden").mkdir()
    (tmp_path / "__pycache__").mkdir()

    _write_manifest("missing_display_name", "")
    _write_manifest("empty_display_name", 'displayName: ""\n')
    _write_manifest("unprefixed", "displayName: Case Management\n")
    _write_manifest("sfdc_abbreviated", "displayName: SFDC Case Management\n")
    _write_manifest("bare_prefix", 'displayName: "Salesforce "\n')
    _write_manifest("bare_prefix_no_space", "displayName: Salesforce\n")
    _write_manifest("colon_prefix", 'displayName: "Salesforce: Case Management"\n')
    _write_manifest("space_colon_prefix", 'displayName: "Salesforce : Case Management"\n')
    _write_manifest("dash_prefix", "displayName: Salesforce - Case Management\n")
    _write_manifest("slash_prefix", "displayName: Salesforce / Case Management\n")
    _write_manifest("pipe_prefix", "displayName: Salesforce | Case Management\n")
    _write_manifest("double_space_prefix", "displayName: Salesforce  Case Management\n")
    _write_manifest("leading_whitespace", 'displayName: " Salesforce Case Management"\n')
    _write_manifest("trailing_whitespace", 'displayName: "Salesforce Case Management "\n')

    errors = validate_sfdc_product_display_names(tmp_path)
    joined = "\n".join(errors)
    assert "valid_product" not in joined
    assert ".hidden" not in joined
    assert "__pycache__" not in joined
    assert "[missing_display_name/manifest.yaml] Missing or empty 'displayName'." in joined
    assert "[empty_display_name/manifest.yaml] Missing or empty 'displayName'." in joined
    assert (
        "[unprefixed/manifest.yaml] displayName 'Case Management' "
        "must start with 'Salesforce '." in joined
    )
    assert (
        "[sfdc_abbreviated/manifest.yaml] displayName 'SFDC Case Management' "
        "must start with 'Salesforce '." in joined
    )
    assert (
        "[bare_prefix/manifest.yaml] displayName 'Salesforce ' "
        "must not have leading or trailing whitespace." in joined
    )
    assert (
        "[bare_prefix_no_space/manifest.yaml] displayName 'Salesforce' "
        "must start with 'Salesforce '." in joined
    )
    assert (
        "[colon_prefix/manifest.yaml] displayName 'Salesforce: Case Management' "
        "must start with 'Salesforce '." in joined
    )
    assert (
        "[space_colon_prefix/manifest.yaml] displayName 'Salesforce : Case Management' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'Salesforce '." in joined
    )
    assert (
        "[dash_prefix/manifest.yaml] displayName 'Salesforce - Case Management' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'Salesforce '." in joined
    )
    assert (
        "[slash_prefix/manifest.yaml] displayName 'Salesforce / Case Management' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'Salesforce '." in joined
    )
    assert (
        "[pipe_prefix/manifest.yaml] displayName 'Salesforce | Case Management' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'Salesforce '." in joined
    )
    assert (
        "[double_space_prefix/manifest.yaml] displayName 'Salesforce  Case Management' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'Salesforce '." in joined
    )
    assert (
        "[leading_whitespace/manifest.yaml] displayName ' Salesforce Case Management' "
        "must not have leading or trailing whitespace." in joined
    )
    assert (
        "[trailing_whitespace/manifest.yaml] displayName 'Salesforce Case Management ' "
        "must not have leading or trailing whitespace." in joined
    )
