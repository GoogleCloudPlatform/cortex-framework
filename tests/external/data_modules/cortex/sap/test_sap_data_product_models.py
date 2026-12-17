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

"""Validation tests for shipped SAP data product and foundation labels and Dataform tags."""

from __future__ import annotations

import pathlib
from collections.abc import Sequence

import pydantic
import pytest
import yaml
from cortex.schemas.sap_foundation_schemas import (
    SapLineOfBusiness,
    SapModule,
)

from common.builders.sap_product_builder import SapProductBuilder
from common.schemas.enums import (
    DataClass,
    FoundationScheduleCadence,
    ModuleCategory,
    ProductScheduleCadence,
)
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.sap_schemas import SapProductTableSettings
from common.schemas.table_settings_schema import FlatProductTableSettings

SAP_LOB_TAGS = frozenset(e.value for e in SapLineOfBusiness)
SAP_MODULE_TAGS = frozenset(e.value for e in SapModule)
SAP_CATEGORY_TAGS = frozenset(
    {
        ModuleCategory.FOUNDATIONAL_PRODUCT.value,
        ModuleCategory.COMPOSITE_PRODUCT.value,
    }
)
SAP_DATA_CLASS_TAGS = frozenset(e.value for e in DataClass)
SAP_CADENCE_TAGS = frozenset(e.value for e in ProductScheduleCadence)
SAP_FOUNDATION_CADENCE_TAGS = frozenset(e.value for e in FoundationScheduleCadence)

ALLOWED_SAP_DATAFORM_TAGS = (
    frozenset({"sap"})
    | SAP_LOB_TAGS
    | SAP_MODULE_TAGS
    | SAP_CATEGORY_TAGS
    | SAP_DATA_CLASS_TAGS
    | SAP_CADENCE_TAGS
)


def _validate_sap_foundation_labels_and_tags(
    sap_products_dir: pathlib.Path,
    errors: list[str],
) -> None:
    """Validates upstream SAP foundation table cadences and enum vocabularies."""
    found_settings_path = (
        sap_products_dir.parent / "foundations" / "sap" / "table_settings.default.yaml"
    )
    if not found_settings_path.exists():
        return

    allowed_foundation_tags = (
        frozenset({"sap", ModuleCategory.FOUNDATION.value})
        | SAP_LOB_TAGS
        | SAP_MODULE_TAGS
        | SAP_DATA_CLASS_TAGS
        | SAP_FOUNDATION_CADENCE_TAGS
    )
    found_data = yaml.safe_load(found_settings_path.read_text(encoding="utf-8")) or {}

    def _validate_entry(sec_name: str, entry: dict) -> None:
        tname = entry["source"]["tableName"].lower()
        target = entry.get("target") or {}
        tags = list(target.get("dataformTags") or [])
        unknown_ftags = sorted(set(tags) - allowed_foundation_tags)
        if unknown_ftags:
            errors.append(
                f"[foundations/sap/{sec_name}/{tname}] Unrecognized foundation dataformTags "
                f"{unknown_ftags}."
            )
        for lbl in target.get("bigQueryLabels") or []:
            lkey = lbl.get("key")
            lval = lbl.get("value")
            if lkey == "line_of_business" and lval not in SAP_LOB_TAGS:
                errors.append(
                    f"[foundations/sap/{sec_name}/{tname}] Unrecognized foundation "
                    f"line_of_business={lval!r}."
                )
            elif lkey == "sap_module" and lval not in SAP_MODULE_TAGS:
                errors.append(
                    f"[foundations/sap/{sec_name}/{tname}] Unrecognized foundation "
                    f"sap_module={lval!r}."
                )
            elif lkey == "data_class" and lval not in SAP_DATA_CLASS_TAGS:
                errors.append(
                    f"[foundations/sap/{sec_name}/{tname}] Unrecognized foundation "
                    f"data_class={lval!r}."
                )
        cads = [t for t in tags if t in SAP_FOUNDATION_CADENCE_TAGS]
        if len(cads) != 1:
            errors.append(
                f"[foundations/sap/{sec_name}/{tname}] Expected exactly 1 foundation cadence tag "
                f"in {tags}, got {cads}."
            )

    for entry in found_data.get("common") or []:
        _validate_entry("common", entry)

    for ver in ("ecc", "s4"):
        for entry in found_data.get(ver) or []:
            _validate_entry(ver, entry)


def _extract_sap_manifest_labels(
    product_name: str,
    manifest: ManifestConfig,
    errors: list[str],
) -> tuple[set[str], set[str]]:
    """Extracts and validates ``line_of_business`` and ``sap_module`` tokens from a manifest."""
    raw_labels = manifest.labels or {}
    parsed: dict[str, set[str]] = {}
    for lbl_key, allowed_set in (
        ("line_of_business", SAP_LOB_TAGS),
        ("sap_module", SAP_MODULE_TAGS),
    ):
        raw_val = raw_labels.get(lbl_key)
        tokens: set[str] = set()
        if isinstance(raw_val, str) and raw_val.strip():
            tokens = {raw_val.strip()}
        elif isinstance(raw_val, list):
            tokens = {str(x).strip() for x in raw_val if str(x).strip()}
        if not tokens:
            errors.append(
                f"[{product_name}/manifest.yaml] Missing required label {lbl_key!r} in labels."
            )
        unknown_tokens = sorted(tokens - allowed_set)
        if unknown_tokens:
            errors.append(
                f"[{product_name}/manifest.yaml] Unrecognized {lbl_key} "
                f"{unknown_tokens}; allowed: {sorted(allowed_set)}."
            )
        parsed[lbl_key] = tokens & allowed_set
    return parsed["line_of_business"], parsed["sap_module"]


def validate_sap_product_labels_and_tags(sap_products_dir: pathlib.Path) -> list[str]:
    """Validates SAP product data_class labels, dataformTags, and ECC/S4 parity."""
    errors: list[str] = []
    _validate_sap_foundation_labels_and_tags(sap_products_dir, errors)

    for product_dir in sorted(d for d in sap_products_dir.iterdir() if d.is_dir()):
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
                "non-empty mapping."
            )
            continue

        try:
            parsed_settings = SapProductTableSettings.model_validate(settings_data)
        except pydantic.ValidationError as exc:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Schema validation failed: {exc}"
            )
            continue

        empty_explicit_sections = sorted(
            sec
            for sec in ("ecc", "s4", "common")
            if sec in settings_data and not settings_data.get(sec)
        )
        if empty_explicit_sections:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Shipped SAP product section(s) "
                f"cannot be empty when specified: {empty_explicit_sections}."
            )

        if not parsed_settings.ecc and not parsed_settings.s4:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Shipped SAP products must "
                "specify at least one non-empty 'ecc' or 's4' section."
            )

        if parsed_settings.common:
            errors.append(
                f"[{product_dir.name}/table_settings.default.yaml] Shipped SAP products must "
                f"declare assets under 'ecc' and/or 's4' rather than 'common' "
                f"({sorted(parsed_settings.common)})."
            )

        manifest_path = product_dir / "manifest.yaml"
        expected_category: str | None = None
        manifest_lobs: set[str] = set()
        manifest_modules: set[str] = set()
        if not manifest_path.exists():
            errors.append(f"[{product_dir.name}] Missing manifest.yaml")
        else:
            try:
                manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
                manifest = ManifestConfig.model_validate(manifest_raw)
                expected_category = manifest.category.value
                manifest_lobs, manifest_modules = _extract_sap_manifest_labels(
                    product_dir.name, manifest, errors
                )

                sap_dep = (manifest_raw.get("dependencies") or {}).get("sapModule") or {}
                supported_versions = set(sap_dep.get("supportedVersions") or [])
                active_sections = {
                    sec
                    for sec, sec_map in (
                        ("ecc", parsed_settings.ecc),
                        ("s4", parsed_settings.s4),
                    )
                    if sec_map
                }
                if supported_versions and supported_versions != active_sections:
                    errors.append(
                        f"[{product_dir.name}] manifest.yaml supportedVersions "
                        f"{sorted(supported_versions)} do not match active table_settings "
                        f"sections {sorted(active_sections)}."
                    )
            except (yaml.YAMLError, pydantic.ValidationError) as exc:
                errors.append(f"[{product_dir.name}/manifest.yaml] Invalid manifest: {exc}")

        for section_name, section_map in (
            ("ecc", parsed_settings.ecc),
            ("s4", parsed_settings.s4),
        ):
            if not section_map:
                continue

            defs_dir = product_dir / "definitions"
            ver_defs_dir = defs_dir / section_name
            expected_stems = {p.stem for p in defs_dir.glob("*.js")} if defs_dir.exists() else set()
            if ver_defs_dir.exists():
                expected_stems |= {p.stem for p in ver_defs_dir.glob("*.js")}
            if set(section_map.keys()) != expected_stems:
                errors.append(
                    f"[{product_dir.name}/{section_name}] table_settings assets "
                    f"{sorted(section_map.keys())} do not match definition stems "
                    f"{sorted(expected_stems)}."
                )

            for asset_name, asset_item in section_map.items():
                tags = list(asset_item.dataform_tags)
                tag_set = set(tags)

                if "sap" not in tag_set:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Missing 'sap' tag in "
                        f"dataformTags {tags}."
                    )

                unknown_tags = sorted(tag_set - ALLOWED_SAP_DATAFORM_TAGS)
                if unknown_tags:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Unrecognized tag(s) "
                        f"{unknown_tags} in dataformTags {tags}; allowed tags: "
                        f"{sorted(ALLOWED_SAP_DATAFORM_TAGS)}."
                    )

                label_map = {lbl.key: lbl.value for lbl in asset_item.big_query_labels}
                expected_asset_lobs = manifest_lobs | (
                    {"cross_domain"} if len(manifest_lobs) > 1 else set()
                )
                for required_lbl, allowed_set, manifest_vals in (
                    ("line_of_business", SAP_LOB_TAGS, expected_asset_lobs),
                    ("sap_module", SAP_MODULE_TAGS, manifest_modules),
                ):
                    lbl_val = label_map.get(required_lbl)
                    if not lbl_val:
                        errors.append(
                            f"[{product_dir.name}/{section_name}/{asset_name}] Missing "
                            f"bigQueryLabels {required_lbl!r}."
                        )
                    else:
                        if lbl_val not in allowed_set:
                            errors.append(
                                f"[{product_dir.name}/{section_name}/{asset_name}] Invalid "
                                f"bigQueryLabels {required_lbl}={lbl_val!r}; allowed: "
                                f"{sorted(allowed_set)}."
                            )
                        elif manifest_vals and lbl_val not in manifest_vals:
                            errors.append(
                                f"[{product_dir.name}/{section_name}/{asset_name}] bigQueryLabels "
                                f"{required_lbl}={lbl_val!r} does not match manifest.yaml labels "
                                f"{sorted(manifest_vals)}."
                            )
                        if lbl_val not in tag_set:
                            errors.append(
                                f"[{product_dir.name}/{section_name}/{asset_name}] bigQueryLabels "
                                f"{required_lbl}={lbl_val!r} is missing from dataformTags {tags}."
                            )

                matched_categories = tag_set & SAP_CATEGORY_TAGS
                if len(matched_categories) != 1:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Expected exactly 1 "
                        f"category tag from {sorted(SAP_CATEGORY_TAGS)} in dataformTags {tags}."
                    )
                elif expected_category and next(iter(matched_categories)) != expected_category:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Category tag "
                        f"{next(iter(matched_categories))!r} in dataformTags {tags} does not "
                        f"match manifest.yaml category {expected_category!r}."
                    )

                label_data_class = label_map.get("data_class")
                if label_data_class not in SAP_DATA_CLASS_TAGS:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Expected "
                        f"bigQueryLabels data_class in {sorted(SAP_DATA_CLASS_TAGS)}, "
                        f"got {label_data_class!r}."
                    )
                elif (
                    expected_category == ModuleCategory.COMPOSITE_PRODUCT.value
                    and label_data_class != DataClass.REPORTING.value
                ):
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Expected "
                        f"bigQueryLabels data_class={DataClass.REPORTING.value!r} for "
                        f"{expected_category} asset, got {label_data_class!r}."
                    )

                matched_classes = tag_set & SAP_DATA_CLASS_TAGS
                if len(matched_classes) != 1:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Expected exactly 1 "
                        f"data_class tag from {sorted(SAP_DATA_CLASS_TAGS)} in dataformTags {tags}."
                    )
                else:
                    tag_data_class = next(iter(matched_classes))
                    if label_data_class != tag_data_class:
                        errors.append(
                            f"[{product_dir.name}/{section_name}/{asset_name}] data_class tag "
                            f"{tag_data_class!r} in dataformTags {tags} does not match "
                            f"bigQueryLabels data_class {label_data_class!r}."
                        )

                matched_cadences = tag_set & SAP_CADENCE_TAGS
                if len(matched_cadences) != 1:
                    errors.append(
                        f"[{product_dir.name}/{section_name}/{asset_name}] Expected exactly 1 "
                        f"cadence tag from {sorted(SAP_CADENCE_TAGS)} in dataformTags {tags}."
                    )

        for shared_asset in sorted(set(parsed_settings.ecc) & set(parsed_settings.s4)):
            ecc_item = parsed_settings.ecc[shared_asset]
            s4_item = parsed_settings.s4[shared_asset]
            ecc_labels = {lbl.key: lbl.value for lbl in ecc_item.big_query_labels}
            s4_labels = {lbl.key: lbl.value for lbl in s4_item.big_query_labels}
            if ecc_labels != s4_labels or set(ecc_item.dataform_tags) != set(s4_item.dataform_tags):
                errors.append(
                    f"[{product_dir.name}/{shared_asset}] ECC and S4 label/tag mismatch on shared "
                    f"asset: ecc=({ecc_labels}, {ecc_item.dataform_tags}) vs "
                    f"s4=({s4_labels}, {s4_item.dataform_tags})."
                )

    return errors


def validate_sap_bdc_sample_product_labels(sap_bdc_products_dir: pathlib.Path) -> list[str]:
    """Validates SAP BDC flat sample product BigQuery labels, Dataform tags, and manifest parity."""
    errors: list[str] = []

    for product_dir in sorted(
        d
        for d in sap_bdc_products_dir.iterdir()
        if d.is_dir() and not d.name.startswith((".", "_"))
    ):
        manifest_path = product_dir / "manifest.yaml"
        expected_category: str | None = None
        manifest_lobs: set[str] = set()
        manifest_modules: set[str] = set()
        if not manifest_path.exists():
            errors.append(f"[{product_dir.name}] Missing manifest.yaml")
        else:
            manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            manifest = ManifestConfig.model_validate(manifest_raw)
            expected_category = manifest.category.value
            manifest_lobs, manifest_modules = _extract_sap_manifest_labels(
                product_dir.name, manifest, errors
            )

        settings_path = product_dir / "table_settings.default.yaml"
        if not settings_path.exists():
            errors.append(f"[{product_dir.name}] Missing table_settings.default.yaml")
            continue

        settings_data = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
        parsed_settings = FlatProductTableSettings.model_validate(settings_data)

        defs_dir = product_dir / "definitions"
        expected_stems = {p.stem for p in defs_dir.glob("*.js")} if defs_dir.exists() else set()
        if set(parsed_settings.root.keys()) != expected_stems:
            errors.append(
                f"[{product_dir.name}] table_settings assets "
                f"{sorted(parsed_settings.root.keys())} do not match definition stems "
                f"{sorted(expected_stems)}."
            )

        for asset_name, asset_item in parsed_settings.root.items():
            tags = list(asset_item.dataform_tags)
            tag_set = set(tags)
            label_map = {lbl.key: lbl.value for lbl in asset_item.big_query_labels}
            for required_lbl, allowed_set, manifest_vals in (
                ("line_of_business", SAP_LOB_TAGS, manifest_lobs),
                ("sap_module", SAP_MODULE_TAGS, manifest_modules),
                ("data_class", SAP_DATA_CLASS_TAGS, set()),
            ):
                lbl_val = label_map.get(required_lbl)
                if not lbl_val:
                    errors.append(
                        f"[{product_dir.name}/{asset_name}] Missing bigQueryLabels "
                        f"{required_lbl!r}."
                    )
                else:
                    if lbl_val not in allowed_set:
                        errors.append(
                            f"[{product_dir.name}/{asset_name}] Invalid bigQueryLabels "
                            f"{required_lbl}={lbl_val!r}; allowed: {sorted(allowed_set)}."
                        )
                    elif manifest_vals and lbl_val not in manifest_vals:
                        errors.append(
                            f"[{product_dir.name}/{asset_name}] bigQueryLabels "
                            f"{required_lbl}={lbl_val!r} does not match manifest.yaml labels "
                            f"{sorted(manifest_vals)}."
                        )
                    elif (
                        required_lbl == "data_class"
                        and expected_category == ModuleCategory.COMPOSITE_PRODUCT.value
                    ):
                        expected_dc = (
                            DataClass.MASTERDATA.value
                            if asset_name.endswith("_directory")
                            else DataClass.REPORTING.value
                        )
                        if lbl_val != expected_dc:
                            errors.append(
                                f"[{product_dir.name}/{asset_name}] Expected bigQueryLabels "
                                f"data_class={expected_dc!r} for {expected_category} asset, got "
                                f"{lbl_val!r}."
                            )
                    if lbl_val in allowed_set and lbl_val not in tag_set:
                        errors.append(
                            f"[{product_dir.name}/{asset_name}] bigQueryLabels "
                            f"{required_lbl}={lbl_val!r} is missing from dataformTags {tags}."
                        )

            required_tags = {"sap", "sap_bdc", "cortex_samples"}
            if expected_category:
                required_tags.add(expected_category)
            missing_tags = sorted(required_tags - tag_set)
            if missing_tags:
                errors.append(
                    f"[{product_dir.name}/{asset_name}] Missing required dataformTags "
                    f"{missing_tags} in {tags}."
                )

    return errors


def test_sap_product_labels_and_dataform_tags(repo_root: pathlib.Path):
    """Validates SAP product data_class labels, dataformTags cadences, and ECC/S4 parity."""
    candidate_dirs = (
        repo_root / "src" / "data_modules" / "cortex" / "sap" / "products",
        repo_root / "src" / "data_modules" / "cortex_samples" / "sap" / "products",
    )
    existing_dirs = [d for d in candidate_dirs if d.exists()]
    if not existing_dirs:
        pytest.skip("No SAP products directory found.")

    errors: list[str] = []
    for sap_products_dir in existing_dirs:
        errors.extend(validate_sap_product_labels_and_tags(sap_products_dir))
    if errors:
        pytest.fail("\n".join(["SAP product label/tag validation errors:"] + errors))


def test_sap_bdc_sample_product_labels(repo_root: pathlib.Path):
    """Validates shipped SAP BDC sample product BigQuery labels and manifest alignment."""
    sap_bdc_products_dir = (
        repo_root / "src" / "data_modules" / "cortex_samples" / "sap_bdc" / "products"
    )
    if not sap_bdc_products_dir.exists():
        pytest.skip("No cortex_samples/sap_bdc/products directory found.")

    errors = validate_sap_bdc_sample_product_labels(sap_bdc_products_dir)
    if errors:
        pytest.fail("\n".join(["SAP BDC sample product label validation errors:"] + errors))


def test_validate_sap_bdc_sample_product_labels_catches_missing_labels(tmp_path: pathlib.Path):
    """Verifies positive and negative cases for validate_sap_bdc_sample_product_labels."""
    valid_dir = tmp_path / "valid_bdc_product"
    (valid_dir / "definitions").mkdir(parents=True)
    (valid_dir / "definitions" / "main_view.js").write_text("// js\n", encoding="utf-8")
    (valid_dir / "definitions" / "city_directory.js").write_text("// js\n", encoding="utf-8")
    (valid_dir / "manifest.yaml").write_text(
        "displayName: Valid BDC Product\n"
        "description: Valid BDC Product\n"
        "category: consumption_product\n"
        "builder: flat_product\n"
        "labels:\n"
        "  line_of_business: supply_chain\n"
        "  sap_module:\n"
        "    - sap_mm\n"
        "    - sap_le\n",
        encoding="utf-8",
    )
    (valid_dir / "table_settings.default.yaml").write_text(
        "main_view:\n"
        "  materializationType: view\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: supply_chain\n"
        "    - key: sap_module\n"
        "      value: sap_mm\n"
        "    - key: data_class\n"
        "      value: reporting\n"
        "  dataformTags: [sap, sap_bdc, cortex_samples, consumption_product, "
        "supply_chain, sap_mm, reporting]\n"
        "city_directory:\n"
        "  materializationType: table\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: supply_chain\n"
        "    - key: sap_module\n"
        "      value: sap_le\n"
        "    - key: data_class\n"
        "      value: masterdata\n"
        "  dataformTags: [sap, sap_bdc, cortex_samples, consumption_product, "
        "supply_chain, sap_le, masterdata]\n",
        encoding="utf-8",
    )
    assert validate_sap_bdc_sample_product_labels(tmp_path) == []

    missing_lbl_dir = tmp_path / "missing_labels_product"
    (missing_lbl_dir / "definitions").mkdir(parents=True)
    (missing_lbl_dir / "definitions" / "sales_view.js").write_text("// js\n", encoding="utf-8")
    (missing_lbl_dir / "manifest.yaml").write_text(
        "displayName: Missing Labels\n"
        "description: Missing Labels\n"
        "category: consumption_product\n"
        "builder: flat_product\n"
        "labels:\n"
        "  line_of_business: sales\n"
        "  sap_module: sap_sd\n",
        encoding="utf-8",
    )
    (missing_lbl_dir / "table_settings.default.yaml").write_text(
        "sales_view:\n  materializationType: view\n  bigQueryLabels: []\n",
        encoding="utf-8",
    )

    mismatch_dir = tmp_path / "mismatch_product"
    (mismatch_dir / "definitions").mkdir(parents=True)
    (mismatch_dir / "definitions" / "spend_view.js").write_text("// js\n", encoding="utf-8")
    (mismatch_dir / "definitions" / "extra_def.js").write_text("// js\n", encoding="utf-8")
    (mismatch_dir / "manifest.yaml").write_text(
        "displayName: Mismatch Product\n"
        "description: Mismatch Product\n"
        "category: consumption_product\n"
        "builder: flat_product\n"
        "labels:\n"
        "  line_of_business: supply_chain\n"
        "  sap_module: sap_mm\n",
        encoding="utf-8",
    )
    (mismatch_dir / "table_settings.default.yaml").write_text(
        "spend_view:\n"
        "  materializationType: view\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: sales\n"
        "    - key: sap_module\n"
        "      value: sap_sd\n"
        "    - key: data_class\n"
        "      value: invalid_dc\n"
        "  dataformTags: [dataproduct]\n",
        encoding="utf-8",
    )

    wrong_dc_dir = tmp_path / "wrong_dc_bdc_product"
    (wrong_dc_dir / "definitions").mkdir(parents=True)
    (wrong_dc_dir / "definitions" / "risk_view.js").write_text("// js\n", encoding="utf-8")
    (wrong_dc_dir / "manifest.yaml").write_text(
        "displayName: Wrong DC Product\n"
        "description: Wrong DC Product\n"
        "category: consumption_product\n"
        "builder: flat_product\n",
        encoding="utf-8",
    )
    (wrong_dc_dir / "table_settings.default.yaml").write_text(
        "risk_view:\n"
        "  materializationType: view\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: invalid_lob\n"
        "    - key: sap_module\n"
        "      value: sap_mm\n"
        "    - key: data_class\n"
        "      value: transactional\n"
        "  dataformTags: [sap, sap_bdc, cortex_samples, consumption_product, sap_mm]\n",
        encoding="utf-8",
    )

    no_manifest_dir = tmp_path / "no_manifest_bdc_product"
    (no_manifest_dir / "definitions").mkdir(parents=True)
    (no_manifest_dir / "definitions" / "orphan_view.js").write_text("// js\n", encoding="utf-8")
    (no_manifest_dir / "table_settings.default.yaml").write_text(
        "orphan_view:\n"
        "  materializationType: view\n"
        "  bigQueryLabels:\n"
        "    - key: line_of_business\n"
        "      value: supply_chain\n"
        "    - key: sap_module\n"
        "      value: sap_mm\n"
        "    - key: data_class\n"
        "      value: reporting\n"
        "  dataformTags: [dataproduct, supply_chain, sap_mm, reporting]\n",
        encoding="utf-8",
    )

    no_files_dir = tmp_path / "empty_bdc_product"
    no_files_dir.mkdir(parents=True)

    errors = validate_sap_bdc_sample_product_labels(tmp_path)
    joined = "\n".join(errors)
    assert (
        "[missing_labels_product/sales_view] Missing bigQueryLabels 'line_of_business'." in joined
    )
    assert "[missing_labels_product/sales_view] Missing bigQueryLabels 'sap_module'." in joined
    assert "[missing_labels_product/sales_view] Missing bigQueryLabels 'data_class'." in joined
    assert (
        "[missing_labels_product/sales_view] Missing required dataformTags "
        "['consumption_product', 'cortex_samples', 'sap', 'sap_bdc'] in []." in joined
    )
    assert (
        "[mismatch_product] table_settings assets ['spend_view'] do not match definition stems "
        "['extra_def', 'spend_view']." in joined
    )
    assert (
        "[mismatch_product/spend_view] bigQueryLabels line_of_business='sales' does not match "
        "manifest.yaml labels ['supply_chain']." in joined
    )
    assert (
        "[mismatch_product/spend_view] bigQueryLabels sap_module='sap_sd' does not match "
        "manifest.yaml labels ['sap_mm']." in joined
    )
    assert "[mismatch_product/spend_view] Invalid bigQueryLabels data_class='invalid_dc'" in joined
    assert (
        "[mismatch_product/spend_view] bigQueryLabels line_of_business='sales' is missing from "
        "dataformTags ['dataproduct']." in joined
    )
    assert (
        "[mismatch_product/spend_view] bigQueryLabels sap_module='sap_sd' is missing from "
        "dataformTags ['dataproduct']." in joined
    )
    assert "bigQueryLabels data_class='invalid_dc' is missing from dataformTags" not in joined
    assert (
        "[mismatch_product/spend_view] Missing required dataformTags "
        "['consumption_product', 'cortex_samples', 'sap', 'sap_bdc'] "
        "in ['dataproduct']." in joined
    )
    assert (
        "[wrong_dc_bdc_product/manifest.yaml] Missing required label 'line_of_business' in labels."
        in joined
    )
    assert (
        "[wrong_dc_bdc_product/manifest.yaml] Missing required label 'sap_module' in labels."
        in joined
    )
    assert (
        "[wrong_dc_bdc_product/risk_view] Invalid bigQueryLabels line_of_business='invalid_lob'"
        in joined
    )
    assert (
        "[wrong_dc_bdc_product/risk_view] Expected bigQueryLabels data_class='reporting' for "
        "consumption_product asset, got 'transactional'." in joined
    )
    assert (
        "[wrong_dc_bdc_product/risk_view] bigQueryLabels data_class='transactional' is missing "
        "from dataformTags ['sap', 'sap_bdc', 'cortex_samples', 'consumption_product', 'sap_mm']."
        in joined
    )
    assert "wrong_dc_bdc_product/risk_view] Missing required dataformTags" not in joined
    assert "[no_manifest_bdc_product] Missing manifest.yaml" in joined
    assert (
        "[no_manifest_bdc_product/orphan_view] Missing required dataformTags "
        "['cortex_samples', 'sap', 'sap_bdc'] in "
        "['dataproduct', 'supply_chain', 'sap_mm', 'reporting']." in joined
    )
    assert "[empty_bdc_product] Missing manifest.yaml" in joined
    assert "[empty_bdc_product] Missing table_settings.default.yaml" in joined


def test_validate_sap_product_labels_and_tags_catches_invalid_configs(tmp_path: pathlib.Path):
    """Verifies negative cases for validate_sap_product_labels_and_tags."""
    sap_root = tmp_path / "sap"
    found_dir = sap_root / "foundations" / "sap"
    found_dir.mkdir(parents=True)
    (found_dir / "table_settings.default.yaml").write_text(
        "common:\n"
        "  - source:\n"
        "      tableName: bkpf\n"
        "    target:\n"
        "      dataformTags: [sap, foundation, finance, sap_fi, hourly]\n"
        "  - source:\n"
        "      tableName: bseg\n"
        "    target:\n"
        "      dataformTags: [sap, foundation, finance, sap_fi, hourly]\n"
        "  - source:\n"
        "      tableName: t881\n"
        "    target:\n"
        "      dataformTags: [sap, foundation, finance, sap_fi, once]\n",
        encoding="utf-8",
    )

    products_dir = sap_root / "products"
    valid_dir = products_dir / "accounting_documents"
    (valid_dir / "definitions" / "ecc").mkdir(parents=True)
    (valid_dir / "definitions" / "s4").mkdir(parents=True)
    (valid_dir / "manifest.yaml").write_text(
        "displayName: Accounting Documents\n"
        "description: Accounting Documents\n"
        "category: source_aligned_product\n"
        "builder: sap_product\n"
        "dependencies:\n"
        "  sapModule:\n"
        "    modulePath: cortex.sap.foundations.sap\n"
        "    supportedVersions: [ecc, s4]\n"
        "    tables:\n"
        "      ecc: [bkpf, bseg]\n"
        "      s4: [bkpf, bseg]\n"
        "labels:\n"
        "  line_of_business: finance\n"
        "  sap_module: sap_fi\n",
        encoding="utf-8",
    )
    for ver in ("ecc", "s4"):
        (valid_dir / "definitions" / ver / "accounting_documents_header.js").write_text(
            "// header\n",
            encoding="utf-8",
        )
        (valid_dir / "definitions" / ver / "accounting_documents_item.js").write_text(
            "// item\n",
            encoding="utf-8",
        )
    (valid_dir / "table_settings.default.yaml").write_text(
        "ecc:\n"
        "  accounting_documents_header:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [sap, finance, sap_fi, source_aligned_product, transactional, hourly]\n"
        "  accounting_documents_item:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [sap, finance, sap_fi, source_aligned_product, transactional, hourly]\n"
        "s4:\n"
        "  accounting_documents_header:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [sap, finance, sap_fi, source_aligned_product, transactional, hourly]\n"
        "  accounting_documents_item:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [sap, finance, sap_fi, source_aligned_product, transactional, hourly]\n",
        encoding="utf-8",
    )
    assert validate_sap_product_labels_and_tags(products_dir) == []

    (found_dir / "table_settings.default.yaml").write_text(
        (found_dir / "table_settings.default.yaml").read_text(encoding="utf-8")
        + "  - source:\n"
        + "      tableName: bad_found_tbl\n"
        + "    target:\n"
        + "      bigQueryLabels:\n"
        + "        - key: line_of_business\n"
        + "          value: bogus_lob\n"
        + "        - key: sap_module\n"
        + "          value: bogus_mod\n"
        + "        - key: data_class\n"
        + "          value: bogus_dc\n"
        + "      dataformTags: [sap, foundation, bogus_ftag, hourly, daily]\n",
        encoding="utf-8",
    )

    bad_dir = products_dir / "bad_sap_product"
    (bad_dir / "definitions" / "ecc").mkdir(parents=True)
    (bad_dir / "definitions" / "s4").mkdir(parents=True)
    (bad_dir / "manifest.yaml").write_text(
        "displayName: Bad SAP Product\n"
        "description: Bad SAP Product\n"
        "category: consumption_product\n"
        "builder: sap_product\n"
        "dependencies:\n"
        "  sapModule:\n"
        "    modulePath: cortex.sap.foundations.sap\n"
        "    supportedVersions: [ecc, s4]\n"
        "    tables:\n"
        "      ecc: [bkpf, bseg, t881]\n"
        "      s4: [bkpf, t881]\n"
        "labels:\n"
        "  line_of_business:\n"
        "    - finance\n"
        "    - sales\n"
        "  sap_module: sap_fi\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "ecc" / "doc_header.js").write_text(
        "// doc_header\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "ecc" / "doc_schedule_lines.js").write_text(
        "// doc_schedule_lines\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "ecc" / "no_cad_tx.js").write_text(
        "// no_cad_tx\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "ecc" / "org_master.js").write_text(
        "// org_master\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "s4" / "org_master.js").write_text(
        "// org_master\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "s4" / "s4_only_tx.js").write_text(
        "// s4_only_tx\n",
        encoding="utf-8",
    )
    (bad_dir / "definitions" / "s4" / "unlisted_s4_def.js").write_text(
        "// unlisted_s4_def\n",
        encoding="utf-8",
    )
    (bad_dir / "table_settings.default.yaml").write_text(
        "common:\n"
        "  legacy_common_asset:\n"
        "    materializationType: incremental\n"
        "ecc:\n"
        "  doc_header:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [sap, finance, sap_fi, source_aligned_product, transactional, "
        "hourly, weekly]\n"
        "  doc_schedule_lines:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: supply_chain\n"
        "      - key: sap_module\n"
        "        value: sap_mm\n"
        "      - key: data_class\n"
        "        value: masterdata\n"
        "    dataformTags: [sap, manufacturing, sap_mm, consumption_product, transactional, "
        "daily]\n"
        "  no_cad_tx:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [finance, sap_fi, consumption_product, transactional, masterdata]\n"
        "  org_master:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: masterdata\n"
        "    dataformTags: [sap, sales, finance, consumption_product, sap_fi, masterdata, "
        "hourly]\n"
        "s4:\n"
        "  org_master:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: masterdata\n"
        "    dataformTags: [sap, finance, sales, sap_fi, consumption_product, masterdata, "
        "daily]\n"
        "  s4_only_tx:\n"
        "    materializationType: incremental\n"
        "    bigQueryLabels:\n"
        "      - key: line_of_business\n"
        "        value: finance\n"
        "      - key: sap_module\n"
        "        value: sap_fi\n"
        "      - key: data_class\n"
        "        value: transactional\n"
        "    dataformTags: [sap, finance, sales, sap_fi, consumption_product, transactional, "
        "monthly]\n",
        encoding="utf-8",
    )

    dup_sap_dir = products_dir / "dup_tags_sap_product"
    dup_sap_dir.mkdir(parents=True)
    (dup_sap_dir / "manifest.yaml").write_text(
        "displayName: Dup Tags SAP Product\n"
        "description: Dup Tags SAP Product\n"
        "category: source_aligned_product\n"
        "builder: sap_product\n"
        "labels:\n"
        "  line_of_business: finance\n"
        "  sap_module: sap_fi\n",
        encoding="utf-8",
    )
    (dup_sap_dir / "table_settings.default.yaml").write_text(
        "ecc:\n"
        "  doc_header:\n"
        "    materializationType: incremental\n"
        "    dataformTags: [sap, sap, finance, sap_fi, source_aligned_product, transactional, "
        "hourly]\n",
        encoding="utf-8",
    )

    empty_sec_dir = products_dir / "empty_section_product"
    (empty_sec_dir / "definitions" / "ecc").mkdir(parents=True)
    (empty_sec_dir / "manifest.yaml").write_text(
        "displayName: Empty Section Product\n"
        "description: Empty Section Product\n"
        "category: source_aligned_product\n"
        "builder: sap_product\n"
        "dependencies:\n"
        "  sapModule:\n"
        "    modulePath: cortex.sap.foundations.sap\n"
        "    supportedVersions: [ecc, s4]\n"
        "    tables:\n"
        "      ecc: [bkpf]\n"
        "      s4: [bkpf]\n"
        "labels:\n"
        "  line_of_business:\n"
        "    - finance\n"
        "    - bogus_lob\n"
        "  sap_module:\n"
        "    - sap_fi\n"
        "    - bogus_mod\n",
        encoding="utf-8",
    )
    (empty_sec_dir / "table_settings.default.yaml").write_text(
        "ecc: {}\n",
        encoding="utf-8",
    )

    errors = validate_sap_product_labels_and_tags(products_dir)
    joined = "\n".join(errors)
    assert "Unrecognized foundation dataformTags ['bogus_ftag']" in joined
    assert "Unrecognized foundation line_of_business='bogus_lob'" in joined
    assert "Unrecognized foundation sap_module='bogus_mod'" in joined
    assert "Unrecognized foundation data_class='bogus_dc'" in joined
    assert "Expected exactly 1 foundation cadence tag" in joined
    assert "Unrecognized line_of_business ['bogus_lob']" in joined
    assert "Unrecognized sap_module ['bogus_mod']" in joined
    assert (
        "Shipped SAP products must declare assets under 'ecc' and/or 's4' rather than 'common'"
        in joined
    )
    assert "Shipped SAP product section(s) cannot be empty when specified: ['ecc']" in joined
    assert (
        "Shipped SAP products must specify at least one non-empty 'ecc' or 's4' section" in joined
    )
    assert (
        "manifest.yaml supportedVersions ['ecc', 's4'] do not match active table_settings "
        "sections []" in joined
    )
    assert (
        "table_settings assets ['org_master', 's4_only_tx'] do not match definition stems "
        "['org_master', 's4_only_tx', 'unlisted_s4_def']" in joined
    )
    assert "Duplicate entries found in dataformTags" in joined
    assert "Unrecognized tag(s) ['weekly']" in joined
    assert "Missing 'sap' tag" in joined
    assert "Missing bigQueryLabels 'sap_module'" in joined
    assert "Expected exactly 1 data_class tag" in joined
    assert "Expected exactly 1 cadence tag" in joined
    assert "Category tag 'source_aligned_product'" in joined
    assert "bigQueryLabels line_of_business='supply_chain' is missing from dataformTags" in joined
    assert (
        "[bad_sap_product/ecc/doc_schedule_lines] bigQueryLabels line_of_business='supply_chain' "
        "does not match manifest.yaml labels ['cross_domain', 'finance', 'sales']." in joined
    )
    assert (
        "[bad_sap_product/ecc/doc_schedule_lines] bigQueryLabels sap_module='sap_mm' "
        "does not match manifest.yaml labels ['sap_fi']." in joined
    )
    assert (
        "[bad_sap_product/ecc/doc_header] Expected bigQueryLabels data_class='reporting' for "
        "consumption_product asset, got 'transactional'." in joined
    )
    assert "does not match bigQueryLabels data_class" in joined
    assert "ECC and S4 label/tag mismatch on shared asset" in joined


def validate_sap_product_display_names(
    sap_products_dir: pathlib.Path,
    expected_prefix: str = "SAP ",
    forbidden_prefixes: Sequence[str] = (),
) -> list[str]:
    """Validates that shipped SAP data product manifests use the expected displayName prefix.

    Kept self-contained per source suite to avoid cross-suite test helper coupling.
    """
    errors: list[str] = []

    product_dirs = sorted(
        d for d in sap_products_dir.iterdir() if d.is_dir() and not d.name.startswith((".", "_"))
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

        matched_forbidden = next(
            (prefix for prefix in forbidden_prefixes if display_name.startswith(prefix)),
            None,
        )
        if matched_forbidden is not None:
            errors.append(
                f"[{product_dir.name}/manifest.yaml] displayName {display_name!r} "
                f"must not start with {matched_forbidden!r}."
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


def test_sap_product_manifest_display_name_prefixes(repo_root: pathlib.Path):
    """Validates all shipped SAP data product manifests start with the 'SAP ' prefix."""
    candidate_dirs = (
        repo_root / "src" / "data_modules" / "cortex" / "sap" / "products",
        repo_root / "src" / "data_modules" / "cortex_samples" / "sap" / "products",
    )
    missing = [d for d in candidate_dirs if not d.is_dir()]
    assert not missing, f"Missing expected SAP products directories: {missing}"

    errors: list[str] = []
    for sap_products_dir in candidate_dirs:
        errors.extend(
            validate_sap_product_display_names(
                sap_products_dir,
                expected_prefix="SAP ",
                forbidden_prefixes=("SAP BDC ",),
            )
        )
    if errors:
        pytest.fail("\n".join(["SAP displayName prefix validation errors:"] + errors))


def test_sap_bdc_sample_product_manifest_display_name_prefixes(repo_root: pathlib.Path):
    """Validates shipped SAP BDC sample manifests start with the 'SAP BDC ' prefix."""
    sap_bdc_products_dir = (
        repo_root / "src" / "data_modules" / "cortex_samples" / "sap_bdc" / "products"
    )
    assert sap_bdc_products_dir.is_dir(), (
        f"Missing expected SAP BDC products directory: {sap_bdc_products_dir}"
    )

    errors = validate_sap_product_display_names(sap_bdc_products_dir, expected_prefix="SAP BDC ")
    if errors:
        pytest.fail("\n".join(["SAP BDC displayName prefix validation errors:"] + errors))


def test_validate_sap_product_display_names_catches_invalid_prefixes(tmp_path: pathlib.Path):
    """Verifies positive and negative cases for validate_sap_product_display_names."""

    def _write_manifest(product_name: str, extra_lines: str) -> None:
        product_dir = tmp_path / product_name
        product_dir.mkdir(parents=True)
        (product_dir / "manifest.yaml").write_text(
            "description: Test SAP product\n"
            "category: consumption_product\n"
            "builder: sap_product\n" + extra_lines,
            encoding="utf-8",
        )

    _write_manifest("valid_product", "displayName: SAP Accounts Payable Insights\n")
    assert (
        validate_sap_product_display_names(
            tmp_path,
            expected_prefix="SAP ",
            forbidden_prefixes=("SAP BDC ",),
        )
        == []
    )

    (tmp_path / ".hidden").mkdir()
    (tmp_path / "__pycache__").mkdir()

    _write_manifest("missing_display_name", "")
    _write_manifest("empty_display_name", 'displayName: ""\n')
    _write_manifest("unprefixed", "displayName: Accounts Payable Insights\n")
    _write_manifest("forbidden_bdc_prefix", "displayName: SAP BDC Sales Performance\n")
    _write_manifest("bare_prefix", 'displayName: "SAP "\n')
    _write_manifest("bare_prefix_no_space", "displayName: SAP\n")
    _write_manifest("colon_prefix", 'displayName: "SAP: Accounts Payable"\n')
    _write_manifest("space_colon_prefix", 'displayName: "SAP : Accounts Payable"\n')
    _write_manifest("dash_prefix", "displayName: SAP - Accounts Payable\n")
    _write_manifest("slash_prefix", "displayName: SAP / Accounts Payable\n")
    _write_manifest("pipe_prefix", "displayName: SAP | Accounts Payable\n")
    _write_manifest("double_space_prefix", "displayName: SAP  Accounts Payable\n")
    _write_manifest("leading_whitespace", 'displayName: " SAP Accounts Payable"\n')
    _write_manifest("trailing_whitespace", 'displayName: "SAP Accounts Payable "\n')

    errors = validate_sap_product_display_names(
        tmp_path,
        expected_prefix="SAP ",
        forbidden_prefixes=("SAP BDC ",),
    )
    joined = "\n".join(errors)
    assert "valid_product" not in joined
    assert ".hidden" not in joined
    assert "__pycache__" not in joined
    assert "[missing_display_name/manifest.yaml] Missing or empty 'displayName'." in joined
    assert "[empty_display_name/manifest.yaml] Missing or empty 'displayName'." in joined
    assert (
        "[unprefixed/manifest.yaml] displayName 'Accounts Payable Insights' "
        "must start with 'SAP '." in joined
    )
    assert (
        "[forbidden_bdc_prefix/manifest.yaml] displayName 'SAP BDC Sales Performance' "
        "must not start with 'SAP BDC '." in joined
    )
    assert (
        "[bare_prefix/manifest.yaml] displayName 'SAP ' "
        "must not have leading or trailing whitespace." in joined
    )
    assert (
        "[bare_prefix_no_space/manifest.yaml] displayName 'SAP' must start with 'SAP '." in joined
    )
    assert (
        "[colon_prefix/manifest.yaml] displayName 'SAP: Accounts Payable' "
        "must start with 'SAP '." in joined
    )
    assert (
        "[space_colon_prefix/manifest.yaml] displayName 'SAP : Accounts Payable' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP '." in joined
    )
    assert (
        "[dash_prefix/manifest.yaml] displayName 'SAP - Accounts Payable' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP '." in joined
    )
    assert (
        "[slash_prefix/manifest.yaml] displayName 'SAP / Accounts Payable' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP '." in joined
    )
    assert (
        "[pipe_prefix/manifest.yaml] displayName 'SAP | Accounts Payable' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP '." in joined
    )
    assert (
        "[double_space_prefix/manifest.yaml] displayName 'SAP  Accounts Payable' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP '." in joined
    )
    assert (
        "[leading_whitespace/manifest.yaml] displayName ' SAP Accounts Payable' "
        "must not have leading or trailing whitespace." in joined
    )
    assert (
        "[trailing_whitespace/manifest.yaml] displayName 'SAP Accounts Payable ' "
        "must not have leading or trailing whitespace." in joined
    )


def test_validate_sap_bdc_product_display_names_catches_invalid_prefixes(tmp_path: pathlib.Path):
    """Verifies positive and negative cases for validate_sap_product_display_names with SAP BDC."""

    def _write_manifest(product_name: str, extra_lines: str) -> None:
        product_dir = tmp_path / product_name
        product_dir.mkdir(parents=True)
        (product_dir / "manifest.yaml").write_text(
            "description: Test SAP BDC product\n"
            "category: consumption_product\n"
            "builder: flat_product\n" + extra_lines,
            encoding="utf-8",
        )

    _write_manifest("valid_sales", "displayName: SAP BDC Sales Performance\n")
    _write_manifest(
        "valid_weather",
        "displayName: SAP BDC Supplier & Plant Weather Risk Insights\n",
    )
    assert validate_sap_product_display_names(tmp_path, expected_prefix="SAP BDC ") == []

    (tmp_path / ".hidden").mkdir()
    (tmp_path / "__pycache__").mkdir()

    _write_manifest("wrong_prefix", "displayName: SAP Sales Performance\n")
    _write_manifest("bare_prefix_no_space", "displayName: SAP BDC\n")
    _write_manifest("bare_prefix", 'displayName: "SAP BDC "\n')
    _write_manifest("colon_prefix", 'displayName: "SAP BDC: Sales"\n')
    _write_manifest("dash_prefix", "displayName: SAP BDC - Sales\n")
    _write_manifest("double_space_prefix", "displayName: SAP BDC  Sales\n")
    _write_manifest("leading_whitespace", 'displayName: " SAP BDC Sales"\n')
    _write_manifest("trailing_whitespace", 'displayName: "SAP BDC Sales "\n')

    errors = validate_sap_product_display_names(tmp_path, expected_prefix="SAP BDC ")
    joined = "\n".join(errors)
    assert "valid_sales" not in joined
    assert "valid_weather" not in joined
    assert ".hidden" not in joined
    assert "__pycache__" not in joined
    assert (
        "[wrong_prefix/manifest.yaml] displayName 'SAP Sales Performance' "
        "must start with 'SAP BDC '." in joined
    )
    assert (
        "[bare_prefix_no_space/manifest.yaml] displayName 'SAP BDC' "
        "must start with 'SAP BDC '." in joined
    )
    assert (
        "[bare_prefix/manifest.yaml] displayName 'SAP BDC ' "
        "must not have leading or trailing whitespace." in joined
    )
    assert (
        "[colon_prefix/manifest.yaml] displayName 'SAP BDC: Sales' "
        "must start with 'SAP BDC '." in joined
    )
    assert (
        "[dash_prefix/manifest.yaml] displayName 'SAP BDC - Sales' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP BDC '." in joined
    )
    assert (
        "[double_space_prefix/manifest.yaml] displayName 'SAP BDC  Sales' "
        "must have a non-empty product title without leading whitespace or separators "
        "after 'SAP BDC '." in joined
    )
    assert (
        "[leading_whitespace/manifest.yaml] displayName ' SAP BDC Sales' "
        "must not have leading or trailing whitespace." in joined
    )
    assert (
        "[trailing_whitespace/manifest.yaml] displayName 'SAP BDC Sales ' "
        "must not have leading or trailing whitespace." in joined
    )


def test_sap_hierarchy_foundation_and_product_settings(repo_root: pathlib.Path) -> None:
    """Verifies HRRP foundation classification and financial_hierarchies product settings."""
    sap_dir = repo_root / "src" / "data_modules" / "cortex" / "sap"
    found_dir = sap_dir / "foundations" / "sap"
    found_raw = yaml.safe_load(
        (found_dir / "table_settings.default.yaml").read_text(encoding="utf-8")
    )
    hrrp_expected_descs = {
        "hrrp_directory": "Hierarchy Directory",
        "hrrp_node": "Hierarchy Node",
        "hrrp_nodet": "Hierarchy Node Text",
    }
    expected_fnd_tags = {"sap", "foundation", "finance", "sap_fi", "monthly"}
    s4_found = {entry["source"]["tableName"]: entry["target"] for entry in found_raw["s4"]}
    for table_name, expected_desc in hrrp_expected_descs.items():
        target = s4_found[table_name]
        assert {lbl["key"]: lbl["value"] for lbl in target["bigQueryLabels"]} == {
            "line_of_business": "finance",
            "sap_module": "sap_fi",
        }
        assert len(target["dataformTags"]) == len(set(target["dataformTags"]))
        assert set(target["dataformTags"]) == expected_fnd_tags
        ann_raw = yaml.safe_load(
            (found_dir / "annotations" / f"{table_name}.yaml").read_text(encoding="utf-8")
        )
        assert ann_raw["description"] == expected_desc

    fh_dir = sap_dir / "products" / "financial_hierarchies"
    manifest_raw = yaml.safe_load((fh_dir / "manifest.yaml").read_text(encoding="utf-8"))
    manifest = ManifestConfig.model_validate(manifest_raw)
    assert manifest.description is not None
    assert "Hierarchy Runtime Representation Persistence (HRRP)" in manifest.description
    assert "HANA Runtime Replication" not in manifest.description
    common_tables = manifest_raw["dependencies"]["sapModule"]["tables"]["common"]
    s4_tables = manifest_raw["dependencies"]["sapModule"]["tables"]["s4"]
    assert common_tables == sorted(common_tables)
    assert s4_tables == sorted(s4_tables)

    settings_raw = yaml.safe_load(
        (fh_dir / "table_settings.default.yaml").read_text(encoding="utf-8")
    )
    parsed_settings = SapProductTableSettings.model_validate(settings_raw)
    expected_ecc_order = [
        "cost_center_group_hierarchy",
        "cost_center_hierarchy_flattened",
        "profit_center_group_hierarchy",
        "profit_center_hierarchy_flattened",
        "set_headers",
        "set_leaves",
        "set_nodes",
    ]
    expected_s4_order = [
        "cost_center_group_hierarchy",
        "cost_center_hierarchy_flattened",
        "financial_hierarchy_directories",
        "financial_hierarchy_nodes",
        "profit_center_group_hierarchy",
        "profit_center_hierarchy_flattened",
        "set_headers",
        "set_leaves",
        "set_nodes",
    ]
    assert list(settings_raw["ecc"].keys()) == expected_ecc_order
    assert list(settings_raw["s4"].keys()) == expected_s4_order

    builder = SapProductBuilder()
    hrrp_assets = {"financial_hierarchy_directories", "financial_hierarchy_nodes"}
    expected_fh_tags = {
        "sap",
        "finance",
        "sap_co",
        "sap_fi",
        "source_aligned_product",
        "masterdata",
        "monthly",
    }

    for section_name, section_map in (
        ("ecc", parsed_settings.ecc),
        ("s4", parsed_settings.s4),
    ):
        assert section_map is not None
        for asset_name, t_config in section_map.items():
            expected_module = "sap_fi" if asset_name in hrrp_assets else "sap_co"
            assert {lbl.key: lbl.value for lbl in t_config.big_query_labels} == {
                "line_of_business": "finance",
                "sap_module": expected_module,
                "data_class": "masterdata",
            }
            assert len(t_config.dataform_tags) == len(set(t_config.dataform_tags))
            assert set(t_config.dataform_tags) == expected_fh_tags
            assert t_config.cluster_details is None
            assert "fallback_language" not in (t_config.filters or {})

            table_cfg = builder.build_table_config(
                table_name=asset_name,
                t_config=t_config,
                module_id="financial_hierarchies",
                module_path="cortex.sap.products.financial_hierarchies",
                manifest=manifest,
            )
            assert set(table_cfg["tags"]) == expected_fh_tags
            assert table_cfg["labels"]["line_of_business"] == "finance"
            assert table_cfg["labels"]["sap_module"] == expected_module
            assert table_cfg["labels"]["data_class"] == "masterdata"
            assert table_cfg["bigquery"]["labels"] == table_cfg["labels"]
            assert "clusterBy" not in table_cfg["bigquery"]
            if section_name == "ecc":
                if asset_name.startswith("cost_center_"):
                    assert table_cfg["filters"]["set_classes"] == ["0101"]
                elif asset_name.startswith("profit_center_"):
                    assert table_cfg["filters"]["set_classes"] == ["0106"]
            if asset_name in {
                "cost_center_hierarchy_flattened",
                "profit_center_hierarchy_flattened",
            }:
                assert table_cfg["filters"]["languages"] == ["E", "D"]
                assert "fallback_language" not in table_cfg["filters"]

    fsv_readme = (
        sap_dir / "products" / "financial_statement_structure_versions" / "README.md"
    ).read_text(encoding="utf-8")
    assert "HR Object Hierarchy" not in fsv_readme
