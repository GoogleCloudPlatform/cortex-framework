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

"""
test_data_product_models.py

This module contains unit tests to validate the naming conventions and structure
of data product models within the Cortex Framework V7. It ensures that fields
defined in Dataform JavaScript definitions and their corresponding YAML annotations
adhere to strict Cortex 7 snake_case naming conventions (e.g., `client_mandt`)
and that there is consistency between the explicit fields generated in JS
and the documentation provided in YAML. It also validates shipped data product
README.md documentation for canonical 5-section structure, Section 2 erDiagram
placement, and clean Markdown table-to-heading separation.
"""

import os
import pathlib
import re
from collections.abc import Sequence

import pytest
import yaml

from common.schemas.enums import ModuleCategory
from common.services.module_catalog import SKIP_DIRS, ModuleCatalog
from common.utils.file_utils import SafeLoader
from common.utils.id_utils import BUILTIN_CORTEX_NAMESPACES

CANONICAL_README_SECTIONS = [
    "## 1. Overview & Business Value",
    "## 2. Data Assets Catalog",
    "## 3. Data Foundation & Source Tables",
    "## 4. Transformations & Design Decisions",
    "## 5. Change Log",
]


def extract_explicit_aliases_from_js(js_content: str) -> set[str]:
    """
    Extracts explicit field aliases defined in the main SELECT block of a Dataform JS file.

    Dataform definitions often use `SELECT * EXCEPT(...)` along with explicitly declared
    fields and aliases (e.g., `AS FieldName`). This function uses regular expressions to
    parse out these explicit `AS` aliases, rather than attempting to securely parse
    the full JavaScript AST or execute the Dataform compilation step.

    Args:
        js_content (str): The raw string content of the Dataform .js file.

    Returns:
        set[str]: A set containing all explicit field names declared with an `AS` alias.
    """
    # Isolate the main SELECT block. We assume the main SELECT is the last one in the file.
    matches = re.findall(r"\bSELECT\b(.*?)\bFROM\b", js_content, re.IGNORECASE | re.DOTALL)
    if not matches:
        return set()

    select_block = matches[-1]
    fields = set()

    select_block = re.sub(r"##.*", "", select_block)
    select_block = re.sub(r"--.*", "", select_block)

    # Extract all identifiers immediately following an 'as' keyword.
    # The negative lookahead (?!\s*\)) ensures we don't capture types from CAST(... AS TYPE).
    aliases = re.findall(r"\bas\s+([A-Za-z0-9_]+)\b(?!\s*\))", select_block, re.IGNORECASE)
    fields.update(aliases)

    return fields


def validate_naming_convention(field_name: str) -> bool:
    """
    Validates whether a given field name adheres to the Cortex 7 naming conventions.

    Expected conventions include:
    - snake_case (e.g., `delivery_schedule_line_counter_etenr`)
    """
    technical_fields = {"recordstamp", "source_last_updated_at", "bq_loaded_at"}
    if field_name in technical_fields:
        return True

    # Expect snake_case (lowercase letters, numbers, and underscores).
    return bool(re.match(r"^[a-z0-9_]+$", field_name))


def _strip_fenced_code_blocks(text: str) -> str:
    """Removes Markdown fenced code blocks (``` or ~~~) while preserving line structure."""
    return re.sub(
        r"^(`{3,}|~{3,})[^\n]*\n.*?\n\1[ \t]*$",
        "",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )


def validate_readme_structure(product_label: str, readme_path: pathlib.Path) -> list[str]:
    """
    Validates that a shipped data product README.md exists and conforms to the
    canonical 5-section layout (with Section 3 Markdown table, Section 4 A.-E.
    subsections, a Mermaid erDiagram block in Section 2, and no concatenated
    Markdown table-to-heading lines), ignoring headings/pipes inside fenced code blocks.
    """
    if not readme_path.exists():
        return [f"[{product_label}] Missing README.md documentation file."]

    errors: list[str] = []
    text = readme_path.read_text(encoding="utf-8")
    unfenced_text = _strip_fenced_code_blocks(text)

    concat_lines = re.findall(r"\|[ \t]*#{1,6}\s+.*", unfenced_text)
    if concat_lines:
        errors.append(
            f"[{product_label}/README.md] Concatenated table-to-heading lines: {concat_lines}"
        )

    headings = re.findall(r"^##\s+.*$", unfenced_text, flags=re.MULTILINE)
    if headings != CANONICAL_README_SECTIONS:
        errors.append(
            f"[{product_label}/README.md] Non-canonical section headings: "
            f"got {headings}, expected {CANONICAL_README_SECTIONS}"
        )

    sec3_unfenced = re.search(
        r"^## 3\.\s+Data Foundation & Source Tables\b.*?"
        r"(?=^## 4\.\s+Transformations & Design Decisions\b|\Z)",
        unfenced_text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if sec3_unfenced and not re.search(r"^\|.+\|", sec3_unfenced.group(0), flags=re.MULTILINE):
        errors.append(
            f"[{product_label}/README.md] Section 3 (## 3. Data Foundation & Source Tables) "
            "must include a Markdown source table."
        )

    sec4_unfenced = re.search(
        r"^## 4\.\s+Transformations & Design Decisions\b.*?(?=^## 5\.\s+Change Log\b|\Z)",
        unfenced_text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if sec4_unfenced:
        sec4_subheadings = re.findall(
            r"^###\s+([A-Z]\.)", sec4_unfenced.group(0), flags=re.MULTILINE
        )
        expected_prefixes = ["A.", "B.", "C.", "D.", "E."]
        if sec4_subheadings != expected_prefixes:
            errors.append(
                f"[{product_label}/README.md] Section 4 subheadings must use canonical "
                f"{expected_prefixes} prefixes; got {sec4_subheadings}"
            )

    sec2_match = re.search(
        r"^## 2\.\s+Data Assets Catalog\b.*?(?=^## 3\.\s+Data Foundation & Source Tables\b|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    sec3_match = re.search(
        r"^## 3\.\s+Data Foundation & Source Tables\b.*?"
        r"(?=^## 4\.\s+Transformations & Design Decisions\b|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )

    if not sec2_match or not re.search(r"```mermaid\s+erDiagram\b", sec2_match.group(0)):
        errors.append(
            f"[{product_label}/README.md] Missing ```mermaid erDiagram``` block in "
            "Section 2 (## 2. Data Assets Catalog)."
        )
    if sec2_match and "### Entity Relationship Diagram (ERD)" not in sec2_match.group(0):
        errors.append(
            f"[{product_label}/README.md] Missing '### Entity Relationship Diagram (ERD)' "
            "subheading in Section 2."
        )
    if sec3_match and "erDiagram" in sec3_match.group(0):
        errors.append(
            f"[{product_label}/README.md] Legacy erDiagram block found in Section 3 "
            "(## 3. Data Foundation & Source Tables); must be in Section 2."
        )

    for m in re.finditer(r"```mermaid(.*?)```", text, flags=re.DOTALL):
        cleaned = re.sub(r"[|}][o|][-.]{2}[o|][|{]", "", m.group(1))
        if cleaned.count("{") != cleaned.count("}"):
            errors.append(
                f"[{product_label}/README.md] Unbalanced braces in Mermaid erDiagram block."
            )

    return errors


def test_data_product_models(repo_root: pathlib.Path):
    """
    Validates data product annotations, definitions, and README.md files for naming
    convention compliance, JS-to-YAML field consistency, and canonical 5-section
    Section 2 erDiagram documentation structure across cortex and cortex_samples.
    """
    data_modules_dir = repo_root / "src" / "data_modules"
    active_namespaces = ("cortex", "cortex_samples")
    products_dirs = (
        sorted(
            d
            for ns in active_namespaces
            for d in (data_modules_dir / ns).glob("*/products")
            if d.is_dir()
        )
        if data_modules_dir.exists()
        else []
    )

    if not products_dirs:
        pytest.skip("No products directory found.")

    errors = []

    # These technical fields are often auto-generated or injected by framework templates,
    # so we do not strictly enforce their presence in the YAML annotations.
    exempt_missing_yaml_fields = {"recordstamp", "source_last_updated_at", "bq_loaded_at"}

    # Iterate through each data product directory across all namespaces and source systems.
    for product_dir in (d for src_dir in products_dirs for d in sorted(src_dir.iterdir())):
        if not product_dir.is_dir():
            continue

        annotations_dir = product_dir / "annotations"
        definitions_dir = product_dir / "definitions"

        # Skip directories that lack manifest.yaml, annotations, and definitions.
        if (
            not (product_dir / "manifest.yaml").exists()
            and not annotations_dir.exists()
            and not definitions_dir.exists()
        ):
            continue

        namespace_name = product_dir.parent.parent.parent.name
        source_name = product_dir.parent.parent.name
        product_label = f"{namespace_name}/{source_name}/{product_dir.name}"
        errors.extend(validate_readme_structure(product_label, product_dir / "README.md"))

        if not annotations_dir.exists() and not definitions_dir.exists():
            continue

        js_files = list(definitions_dir.rglob("*.js")) if definitions_dir.exists() else []
        yaml_files = list(annotations_dir.rglob("*.yaml")) if annotations_dir.exists() else []

        yaml_to_js_map: dict[pathlib.Path, list[pathlib.Path]] = {}
        # Pre-populate map with all existing YAML files
        for yaml_path in yaml_files:
            yaml_to_js_map[yaml_path] = []

        # Map each JS definition to its expected YAML annotation
        for js_path in js_files:
            rel_js_path = js_path.relative_to(definitions_dir)
            table_name = js_path.stem

            exact_yaml_path = annotations_dir / rel_js_path.with_suffix(".yaml")
            root_yaml_path = annotations_dir / f"{table_name}.yaml"

            matched_yaml_path: pathlib.Path | None = None
            if exact_yaml_path.exists():
                matched_yaml_path = exact_yaml_path
            elif root_yaml_path.exists():
                matched_yaml_path = root_yaml_path

            if not matched_yaml_path:
                errors.append(
                    f"[{product_dir.name}/{rel_js_path}] "
                    "Missing YAML annotation file for JS definition."
                )
                continue

            if matched_yaml_path not in yaml_to_js_map:
                yaml_to_js_map[matched_yaml_path] = []
            yaml_to_js_map[matched_yaml_path].append(js_path)

        # Check each YAML file and its mapped JS definitions
        for yaml_path, mapped_js_files in yaml_to_js_map.items():
            if not mapped_js_files:
                errors.append(
                    f"[{product_dir.name}/{yaml_path.relative_to(annotations_dir)}] "
                    "Missing JS definition for YAML annotation."
                )
                continue

            yaml_fields = set()
            try:
                with open(yaml_path, encoding="utf-8") as f:
                    data = yaml.load(f, Loader=SafeLoader)
                    if data and data.get("fields"):
                        for field in data["fields"]:
                            field_name = field["name"]
                            yaml_fields.add(field_name)

                            if not validate_naming_convention(field_name):
                                errors.append(
                                    f"[{product_dir.name}/"
                                    f"{yaml_path.relative_to(annotations_dir)}] "
                                    f"Invalid naming convention: '{field_name}'. "
                                    "Must be snake_case."
                                )
            except Exception as e:
                errors.append(f"Failed to parse {yaml_path.relative_to(repo_root)}: {e}")

            all_js_explicit_aliases = set()
            all_js_identifiers = set()

            for js_path in mapped_js_files:
                try:
                    js_content = js_path.read_text(encoding="utf-8")
                    js_explicit_aliases = extract_explicit_aliases_from_js(js_content)
                    all_js_explicit_aliases.update(js_explicit_aliases)

                    select_matches = re.findall(
                        r"\bSELECT\b(.*?)\bFROM\b", js_content, re.IGNORECASE | re.DOTALL
                    )
                    if select_matches:
                        select_block = select_matches[-1]
                        select_block = re.sub(r"##.*", "", select_block)
                        select_block = re.sub(r"--.*", "", select_block)
                        identifiers = re.findall(r"\b[A-Za-z0-9_]+\b", select_block)
                        all_js_identifiers.update(identifiers)

                    for field_name in js_explicit_aliases:
                        is_valid = validate_naming_convention(field_name)
                        if field_name not in exempt_missing_yaml_fields and not is_valid:
                            errors.append(
                                f"[{product_dir.name}/{js_path.relative_to(definitions_dir)}] "
                                f"Invalid naming convention for JS alias: '{field_name}'"
                            )

                    js_to_verify = js_explicit_aliases - exempt_missing_yaml_fields
                    yaml_fields_cleaned = yaml_fields - exempt_missing_yaml_fields

                    missing_in_yaml = js_to_verify - yaml_fields_cleaned
                    if missing_in_yaml:
                        missing_str = ", ".join(sorted(missing_in_yaml))
                        rel_js_path = js_path.relative_to(definitions_dir)
                        errors.append(
                            f"[{product_dir.name}/{rel_js_path}] Fields explicitly "
                            f"defined in JS but MISSING in YAML: {missing_str}"
                        )

                except Exception as e:
                    errors.append(f"Failed to process {js_path.relative_to(repo_root)}: {e}")

            yaml_fields_cleaned = yaml_fields - exempt_missing_yaml_fields
            all_js_to_verify = all_js_identifiers - exempt_missing_yaml_fields
            missing_in_all_js = yaml_fields_cleaned - all_js_to_verify
            if missing_in_all_js:
                missing_str = ", ".join(sorted(missing_in_all_js))
                errors.append(
                    f"[{product_dir.name}/{yaml_path.relative_to(annotations_dir)}] "
                    "Fields documented in "
                    f"YAML but MISSING in all JS definitions: {missing_str}"
                )

    # Fail the test if any violations were collected.
    if errors:
        error_msg = "\n".join(["Data Product Model violations found:"] + errors)
        pytest.fail(error_msg)


def test_validate_readme_structure_ignores_fenced_code_blocks(tmp_path: pathlib.Path):
    """Verifies fenced code block comments/pipes do not trigger false-positive heading errors."""
    readme = tmp_path / "README.md"
    readme.write_text(
        "\n".join(
            [
                "# Sample Data Product",
                "",
                "## 1. Overview & Business Value",
                "* Purpose",
                "",
                "## 2. Data Assets Catalog",
                "| Data Asset | Description | Source Systems |",
                "| :--- | :--- | :--- |",
                "| `sample` | Sample view | `SAP S/4HANA` |",
                "",
                "### Entity Relationship Diagram (ERD)",
                "```mermaid",
                "erDiagram",
                "    sample {",
                "        string id PK",
                "    }",
                "```",
                "",
                "## 3. Data Foundation & Source Tables",
                "| Source Table | Name / Description | System Source | Used by Asset(s) |",
                "| :--- | :--- | :--- | :--- |",
                "| `sample_src` | Sample Source | `Common` | `sample` |",
                "",
                "## 4. Transformations & Design Decisions",
                "### A. Granularity & Primary Keys",
                "### B. Joins & Relationship Logic",
                "```sql",
                "## SQL comment inside fenced block that looks like an H2 heading",
                "|# pipe hash inside code fence",
                "SELECT 1;",
                "```",
                "### C. Incremental Load Strategy",
                "### D. ERP Source System Differences (ECC vs. S/4HANA)",
                "### E. Field Conversions & Calculations",
                "",
                "## 5. Change Log",
                "| Date | Type of change | Change details |",
                "| :--- | :--- | :--- |",
                "| 09.10.2026 | Release | Initial creation. |",
            ]
        ),
        encoding="utf-8",
    )
    assert validate_readme_structure("cortex/sap/sample", readme) == []


def _has_reachable_manifest(root_dir: pathlib.Path) -> bool:
    """Returns True if ``root_dir`` or any unskipped descendant contains a ``manifest.yaml``."""
    for _, dirnames, filenames in os.walk(root_dir):
        if "manifest.yaml" in filenames:
            return True
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and not d.startswith((".", "_"))
        )
    return False


def _format_namespace_rel_path(
    ns_name: str,
    ns_root_resolved: pathlib.Path,
    path: pathlib.Path,
) -> str:
    """Formats ``path`` under ``ns_root_resolved`` as ``<ns_name>/<relative_posix_path>``."""
    rel = path.relative_to(ns_root_resolved).as_posix()
    return f"{ns_name}/{rel}"


def validate_unique_product_display_names(
    data_modules_dir: pathlib.Path,
    *,
    namespaces: Sequence[str] | None = None,
) -> list[str]:
    """Validates product manifest displayName uniqueness across namespaces under a root.

    Uses ``ModuleCatalog`` (with ``fallback_roots={}``) for layout-agnostic discovery so
    manifests at any nesting depth (0, 1, or 2+ organizational segments) are validated
    identically to Cortex V7 runtime discovery. Orphan missing-``manifest.yaml`` detection
    is scoped to ``products/`` subtrees (pruning ``SKIP_DIRS`` and hidden/underscore dirs).
    When ``namespaces`` is provided, only those namespaces are checked and any missing
    namespace directory fails closed; when ``None``, all non-hidden top-level namespace
    directories under ``data_modules_dir`` are checked.
    """
    if not data_modules_dir.is_dir():
        return [f"Missing data modules directory: {data_modules_dir}"]

    errors: list[str] = []
    namespace_dirs: list[pathlib.Path] = []
    if namespaces is None:
        namespace_dirs = sorted(
            d
            for d in data_modules_dir.iterdir()
            if d.is_dir() and not d.name.startswith((".", "_"))
        )
        if not namespace_dirs:
            return [f"No namespace directories found under {data_modules_dir}."]
    else:
        if not namespaces:
            return [f"No namespaces specified for {data_modules_dir}."]
        for ns_name in sorted(set(namespaces)):
            candidate = data_modules_dir / ns_name
            if not candidate.is_dir():
                errors.append(f"Missing expected namespace directory: {ns_name}")
            else:
                namespace_dirs.append(candidate)
        if not namespace_dirs:
            return errors

    ns_roots_resolved = {ns_dir.name: ns_dir.resolve() for ns_dir in namespace_dirs}
    catalog = ModuleCatalog(
        [(ns_name, ns_root) for ns_name, ns_root in ns_roots_resolved.items()],
        fallback_roots={},
    )

    errors.extend(
        f"[{mod_path}] Invalid manifest: {exc}"
        for mod_path, exc in sorted(catalog.manifest_errors.items())
    )

    for ns_name, ns_root_resolved in ns_roots_resolved.items():
        for current_root, dirnames, filenames in os.walk(ns_root_resolved):
            if "manifest.yaml" in filenames:
                dirnames.clear()
                continue
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith((".", "_"))
            )
            root_path = pathlib.Path(current_root)
            if "products" in root_path.relative_to(ns_root_resolved).parts:
                remaining_dirs: list[str] = []
                for dir_name in dirnames:
                    candidate_dir = root_path / dir_name
                    if _has_reachable_manifest(candidate_dir):
                        remaining_dirs.append(dir_name)
                    else:
                        rel_path = _format_namespace_rel_path(
                            ns_name, ns_root_resolved, candidate_dir / "manifest.yaml"
                        )
                        errors.append(f"[{rel_path}] Missing manifest.yaml")
                dirnames[:] = remaining_dirs

    product_blueprints = [
        bp
        for _, bp in sorted(catalog.blueprints.items())
        if bp.manifest.category != ModuleCategory.FOUNDATION
    ]
    if not product_blueprints and not errors:
        return [f"No product manifests found under {data_modules_dir}."]

    seen: dict[str, str] = {}
    for bp in product_blueprints:
        rel_path = _format_namespace_rel_path(
            bp.namespace,
            ns_roots_resolved[bp.namespace],
            bp.module_dir / "manifest.yaml",
        )
        display_name = bp.manifest.display_name
        if not isinstance(display_name, str) or not display_name.strip():
            errors.append(f"[{rel_path}] Missing or empty 'displayName'.")
            continue

        key = " ".join(display_name.split()).casefold()
        if key in seen:
            errors.append(f"Duplicate displayName {display_name!r} in {seen[key]} and {rel_path}.")
        else:
            seen[key] = rel_path

    return errors


def test_shipped_data_product_display_names_are_unique(repo_root: pathlib.Path) -> None:
    """Validates all shipped data product manifest displayName values are globally unique."""
    data_modules_dir = repo_root / "src" / "data_modules"
    errors = validate_unique_product_display_names(
        data_modules_dir,
        namespaces=sorted(BUILTIN_CORTEX_NAMESPACES),
    )
    if errors:
        pytest.fail("\n".join(["Duplicate or invalid shipped displayName errors:"] + errors))


def test_validate_unique_product_display_names_is_layout_agnostic_and_fail_closed(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies cross-namespace discovery, arbitrary nesting, and fail-closed errors."""
    data_modules_dir = tmp_path / "data_modules"
    assert validate_unique_product_display_names(data_modules_dir) == [
        f"Missing data modules directory: {data_modules_dir}"
    ]
    data_modules_dir.mkdir()
    assert validate_unique_product_display_names(data_modules_dir) == [
        f"No namespace directories found under {data_modules_dir}."
    ]
    assert validate_unique_product_display_names(data_modules_dir, namespaces=()) == [
        f"No namespaces specified for {data_modules_dir}."
    ]
    assert validate_unique_product_display_names(data_modules_dir, namespaces=("cortex",)) == [
        "Missing expected namespace directory: cortex"
    ]

    def _write_manifest(
        base_dir: pathlib.Path,
        rel_dir: str,
        display_name: str | None,
        *,
        category: str = "consumption_product",
    ) -> None:
        product_dir = base_dir / rel_dir
        product_dir.mkdir(parents=True, exist_ok=True)
        name_line = f"displayName: {display_name}\n" if display_name is not None else ""
        (product_dir / "manifest.yaml").write_text(
            f"{name_line}description: Test module\ncategory: {category}\nbuilder: flat_product\n",
            encoding="utf-8",
        )

    # Foundations alone do not satisfy product presence (fail-closed)
    _write_manifest(
        data_modules_dir,
        "cortex/sap/foundations/sap",
        "SAP Data Foundation",
        category="foundation",
    )
    assert validate_unique_product_display_names(data_modules_dir) == [
        f"No product manifests found under {data_modules_dir}."
    ]

    # Arbitrary nesting depths (0, 1, 2+ segments, grouped subdirs, and non-'products' folder)
    _write_manifest(
        data_modules_dir,
        "cortex_samples/sap/products/supplier_spend",
        "SAP Supplier Spend Analysis",
    )
    _write_manifest(
        data_modules_dir,
        "cortex_samples/sap_bdc/products/supplier_spend",
        "SAP BDC Supplier Spend Analysis",
    )
    _write_manifest(data_modules_dir, "custom_ns/products/flat_product", "Custom Flat Product")
    _write_manifest(
        data_modules_dir, "custom_ns/products/finance/grouped_product", "Custom Grouped Product"
    )
    _write_manifest(
        data_modules_dir, "custom_ns/erp/finance/products/deep_product", "Custom Deep Product"
    )
    _write_manifest(
        data_modules_dir, "custom_ns/erp/analytics/non_products_folder", "Custom Analytics Product"
    )
    # Symlinked namespace pointing outside data_modules_dir must resolve provenance cleanly
    external_ns = tmp_path / "external_symlink_ns"
    _write_manifest(external_ns, "products/symlinked_product", "Symlinked Product")
    (data_modules_dir / "symlink_ns").symlink_to(external_ns, target_is_directory=True)

    # Foundation sharing a displayName with another foundation is excluded from product uniqueness
    _write_manifest(
        data_modules_dir,
        "custom_ns/foundations/erp",
        "SAP Data Foundation",
        category="foundation",
    )
    (data_modules_dir / "cortex_samples" / "sap" / "products" / ".hidden").mkdir(
        parents=True, exist_ok=True
    )
    (data_modules_dir / "cortex_samples" / "sap_bdc" / "products" / "__pycache__").mkdir(
        parents=True, exist_ok=True
    )

    assert validate_unique_product_display_names(data_modules_dir) == []

    # Customer fork namespace omitting optional displayName is ignored when scoping namespaces
    _write_manifest(data_modules_dir, "customer_fork_ns/products/local_only", None)
    assert (
        validate_unique_product_display_names(
            data_modules_dir,
            namespaces=("cortex", "cortex_samples", "custom_ns", "symlink_ns"),
        )
        == []
    )

    # Cross-namespace, cross-depth duplicate (including symlinked namespace) + whitespace folding
    _write_manifest(
        data_modules_dir, "cortex_samples/sap/products/sales_performance", "SAP Sales Performance"
    )
    _write_manifest(
        data_modules_dir, "custom_ns/erp/finance/products/sales_dup", "sap   sales performance"
    )
    _write_manifest(external_ns, "products/symlink_dup", "Custom Flat Product")

    # Missing displayName, invalid manifest, top-level orphan, nested grouped orphan,
    # and orphan masked only by a misplaced manifest inside SKIP_DIRS / hidden dirs
    _write_manifest(data_modules_dir, "custom_ns/products/missing_name", None)
    bad_dir = data_modules_dir / "custom_ns" / "products" / "bad_manifest"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "manifest.yaml").write_text("category: not_a_valid_category\n", encoding="utf-8")
    (data_modules_dir / "custom_ns" / "products" / "no_manifest_product" / "empty_child").mkdir(
        parents=True, exist_ok=True
    )
    (data_modules_dir / "custom_ns" / "products" / "finance" / "orphan_grouped_product").mkdir(
        parents=True, exist_ok=True
    )
    _write_manifest(
        data_modules_dir,
        "custom_ns/products/masked_by_definitions/definitions",
        "Ignored Misplaced Manifest",
    )
    (external_ns / "products" / "symlink_orphan").mkdir(parents=True, exist_ok=True)

    errors = validate_unique_product_display_names(data_modules_dir)
    joined = "\n".join(errors)
    assert (
        "Duplicate displayName 'sap   sales performance' in "
        "cortex_samples/sap/products/sales_performance/manifest.yaml and "
        "custom_ns/erp/finance/products/sales_dup/manifest.yaml." in joined
    )
    assert (
        "Duplicate displayName 'Custom Flat Product' in "
        "custom_ns/products/flat_product/manifest.yaml and "
        "symlink_ns/products/symlink_dup/manifest.yaml." in joined
    )
    assert (
        "[custom_ns/products/missing_name/manifest.yaml] Missing or empty 'displayName'." in joined
    )
    assert (
        "[customer_fork_ns/products/local_only/manifest.yaml] Missing or empty 'displayName'."
        in joined
    )
    assert "[custom_ns.products.bad_manifest] Invalid manifest:" in joined
    assert "[custom_ns/products/no_manifest_product/manifest.yaml] Missing manifest.yaml" in joined
    assert "empty_child" not in joined
    assert (
        "[custom_ns/products/finance/orphan_grouped_product/manifest.yaml] Missing manifest.yaml"
        in joined
    )
    assert (
        "[custom_ns/products/masked_by_definitions/manifest.yaml] Missing manifest.yaml" in joined
    )
    assert "[symlink_ns/products/symlink_orphan/manifest.yaml] Missing manifest.yaml" in joined
