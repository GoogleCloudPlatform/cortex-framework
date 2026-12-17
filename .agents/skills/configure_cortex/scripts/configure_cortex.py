#!/usr/bin/env python3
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
configure_cortex.py
Slot-filling and validation tool for the Cortex Framework config.yaml.

Run from the project root (the folder that contains config/ and src/):

    uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py <action> [...]

Actions:
    init                                   Create config/config.yaml from config/config.yaml.example
    show                                   Print the active config
    set <key.path> <value>                 Set a scalar value (e.g. buildEnvironment.buildProjectId)
    set-dataset <id> --project P --dataset D
                                           Add or update an entry in data.datasets (matched by id)
    set-module <moduleId> <key.path> <value>
                                           Set a value on a foundation/product module (matched by moduleId)
                                           or a catalog (matched by id)
    wizard                                 Interactive prompts for all project / dataset / module slots
    validate                               Validate the config (core schema when available + placeholder checks)

All actions accept --config <path> (default: config/config.yaml).
"""

import argparse
import io
import os
import pathlib
import re
import sys

import yaml


def _ensure_utf8_stdio():
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "buffer"):
            try:
                if (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
                    setattr(
                        sys,
                        stream_name,
                        io.TextIOWrapper(stream.buffer, encoding="utf-8", errors="replace"),
                    )
            except Exception:
                pass

# Keys accepted under data.modules for each module group. The plural is canonical; the
# singular forms are still accepted as input, as in the core config schema.
# Catalogs (data.modules.catalogs) are not modules: they are keyed by 'id' (not 'moduleId'),
# have no modulePath or datasets, and are handled by iter_catalogs().
MODULE_GROUP_KEYS = {
    "foundations": ("foundations", "foundation"),
    "products": ("products", "product"),
}
SAP_FOUNDATION_PATH = "cortex.sap.foundations.sap"

# --------------------------------------------------------------------------- #
# Value validators
# --------------------------------------------------------------------------- #


def validate_gcp_project_id(project_id):
    if not project_id:
        return False, "Value cannot be empty."
    project_id = str(project_id)
    if project_id.startswith("YOUR_") or "placeholder" in project_id.lower():
        return False, "Value must not be a placeholder."
    if not re.match(r"^[a-z][a-z0-9-]{4,29}$", project_id):
        return False, (
            "GCP Project ID must be 6-30 characters, start with a lowercase letter, "
            "and contain only lowercase letters, numbers, or hyphens."
        )
    if project_id.endswith("-"):
        return False, "GCP Project ID cannot end with a hyphen."
    return True, ""


def validate_dataset_id(dataset_id):
    if not dataset_id:
        return False, "Dataset ID cannot be empty."
    if str(dataset_id).startswith("YOUR_"):
        return False, "Value must not be a placeholder."
    if not re.match(r"^[a-zA-Z0-9_]{1,1024}$", str(dataset_id)):
        return False, "BigQuery Dataset ID must contain only letters, numbers or underscores."
    return True, ""


VALID_LOCATIONS = {
    loc.upper()
    for loc in [
        "US", "EU", "africa-south1",
        "asia-east1", "asia-east2", "asia-northeast1", "asia-northeast2", "asia-northeast3",
        "asia-south1", "asia-south2", "asia-southeast1", "asia-southeast2", "asia-southeast3",
        "australia-southeast1", "australia-southeast2",
        "europe-central2", "europe-north1", "europe-north2", "europe-southwest1",
        "europe-west1", "europe-west2", "europe-west3", "europe-west4", "europe-west6",
        "europe-west8", "europe-west9", "europe-west10", "europe-west12",
        "me-central1", "me-central2", "me-west1",
        "northamerica-northeast1", "northamerica-northeast2", "northamerica-south1",
        "southamerica-east1", "southamerica-west1",
        "us-central1", "us-east1", "us-east4", "us-east5", "us-south1",
        "us-west1", "us-west2", "us-west3", "us-west4",
    ]
}


def validate_location(location):
    if not location:
        return False, "Location cannot be empty."
    if str(location).upper() in VALID_LOCATIONS:
        return True, ""
    return True, f"Location '{location}' is not in the known BigQuery locations list, but it may be valid."


def normalize_location(location):
    """Multi-regions are upper case (US, EU); regions are lower case (europe-west4)."""
    return location.upper() if location.upper() in ("US", "EU") else location.lower()


# --------------------------------------------------------------------------- #
# YAML helpers
# --------------------------------------------------------------------------- #


def load_yaml_config(config_path):
    if not os.path.exists(config_path):
        return None
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        print(f"[ERROR] Could not parse '{config_path}': {e}", file=sys.stderr)
        return None


def save_yaml_config(config_path, data):
    try:
        os.makedirs(os.path.dirname(os.path.abspath(config_path)), exist_ok=True)
        with open(config_path, "w", encoding="utf-8", newline="\n") as f:
            yaml.dump(data, f, sort_keys=False, default_flow_style=False, allow_unicode=True)
        print(f"[OK] Configuration saved to: {config_path}")
        return True
    except OSError as e:
        print(f"[ERROR] Could not save configuration: {e}", file=sys.stderr)
        return False


def get_nested_val(data, path):
    curr = data
    for k in path.split("."):
        if isinstance(curr, dict) and k in curr:
            curr = curr[k]
        elif isinstance(curr, list) and k.isdigit() and int(k) < len(curr):
            curr = curr[int(k)]
        else:
            return None
    return curr


def set_nested_val(data, path, val):
    keys = path.split(".")
    curr = data
    for i, k in enumerate(keys[:-1]):
        if isinstance(curr, dict):
            if k not in curr or curr[k] is None:
                curr[k] = [] if keys[i + 1].isdigit() else {}
            curr = curr[k]
        elif isinstance(curr, list):
            idx = int(k)
            while len(curr) <= idx:
                curr.append({})
            curr = curr[idx]
    last_key = keys[-1]
    if isinstance(curr, dict):
        curr[last_key] = val
    elif isinstance(curr, list):
        idx = int(last_key)
        while len(curr) <= idx:
            curr.append(None)
        curr[idx] = val


def coerce_value(value):
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    return value  # keep strings (e.g. mandt "100") as strings


# --------------------------------------------------------------------------- #
# Template discovery
# --------------------------------------------------------------------------- #


def find_example_template(config_path):
    """Finds config.yaml.example next to the target config, in ./config, or relative to this script."""
    script_root = pathlib.Path(os.path.abspath(__file__)).parents[4]
    candidates = [
        pathlib.Path(os.path.dirname(os.path.abspath(config_path))) / "config.yaml.example",
        pathlib.Path.cwd() / "config" / "config.yaml.example",
        script_root / "config" / "config.yaml.example",
    ]
    return next((c for c in candidates if c.is_file()), None)


def get_default_template():
    """Minimal fallback that mirrors the structure of config/config.yaml.example."""
    return {
        "buildEnvironment": {"buildProjectId": "YOUR_BUILD_PROJECT_ID"},
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "cortex"}],
            "datasets": [
                {"id": "sap_raw", "projectId": "YOUR_SOURCE_PROJECT_ID", "datasetId": "cortex_sap_raw"},
                {"id": "sap_foundation", "projectId": "YOUR_TARGET_PROJECT_ID", "datasetId": "cortex7_sap_data_foundation"},
                {"id": "product_target", "projectId": "YOUR_TARGET_PROJECT_ID", "datasetId": "cortex7_data_products"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": SAP_FOUNDATION_PATH,
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "dataTargetId": "product_target",
                        "dependencyBindings": {"sapModule": "erp"},
                    }
                ],
            },
        },
        "deployment": {
            "targets": [
                {
                    "type": "dataform",
                    "enabled": True,
                    "targetSettings": {
                        "repositoryProjectId": "YOUR_REPO_PROJECT_ID",
                        "repositoryRegion": "us-central1",
                        "repositoryName": "cortex-repository",
                        "workspaceName": "dev",
                    },
                }
            ]
        },
    }


def load_or_init(config_path):
    config = load_yaml_config(config_path)
    if config:
        return config
    example = find_example_template(config_path)
    if example:
        print(f"[INFO] Initializing from example template: {example}")
        return load_yaml_config(str(example))
    print("[WARN] config/config.yaml.example not found. Initializing from the embedded minimal template.")
    return get_default_template()


# --------------------------------------------------------------------------- #
# Module helpers
# --------------------------------------------------------------------------- #


def iter_modules(config):
    """Yields (canonical group, module) for every foundation/product module, whichever accepted key lists it."""
    modules = get_nested_val(config, "data.modules") or {}
    for group, keys in MODULE_GROUP_KEYS.items():
        for key in keys:
            for mod in modules.get(key) or []:
                if isinstance(mod, dict):
                    yield group, mod


def iter_catalogs(config):
    """Yields every data.modules.catalogs entry (keyed by 'id')."""
    for cat in get_nested_val(config, "data.modules.catalogs") or []:
        if isinstance(cat, dict):
            yield cat


def _is_id(value):
    return isinstance(value, str) and bool(value.strip())


def match_catalog_binding(target, catalog_ids):
    """Returns the catalog id a binding targets ('<id>' or '<id>.<...>'), as in the core resolver."""
    if not isinstance(target, str):
        return None
    for cat_id in catalog_ids:
        if _is_id(cat_id) and (target == cat_id or target.startswith(f"{cat_id}.")):
            return cat_id
    return None


# Accepted dot-segment counts of a catalog binding, per catalog type (core ConfigValidator).
CATALOG_BINDING_SYNTAX = {
    "lakehouse_delta_share": ((2, 3), "'<catalog_id>.<share>[.<schema>]'"),
    "analytics_hub": ((1, 2), "'<catalog_id>[.<table>]'"),
}


def catalog_binding_error(target, catalog):
    """Returns why a binding to ``catalog`` is malformed (empty segments or wrong arity), or None."""
    parts = [p.strip() for p in target.split(".")]
    syntax = CATALOG_BINDING_SYNTAX.get(catalog.get("type", "lakehouse_delta_share"))
    if any(not p for p in parts) or (syntax and len(parts) not in syntax[0]):
        hint = f" Use {syntax[1]} for {catalog.get('type', 'lakehouse_delta_share')} catalogs." if syntax else ""
        return f"'{target}' is not a valid binding to catalog '{catalog.get('id')}'.{hint}"
    return None


def find_module(config, module_id):
    for _, mod in iter_modules(config):
        if mod.get("moduleId") == module_id:
            return mod
    for cat in iter_catalogs(config):
        if cat.get("id") == module_id:
            return cat
    return None


def upsert_dataset(config, ds_id, project_id, dataset_id):
    datasets = get_nested_val(config, "data.datasets")
    if not isinstance(datasets, list):
        datasets = []
        set_nested_val(config, "data.datasets", datasets)
    for ds in datasets:
        if ds.get("id") == ds_id:
            ds["projectId"] = project_id
            ds["datasetId"] = dataset_id
            return "updated"
    datasets.append({"id": ds_id, "projectId": project_id, "datasetId": dataset_id})
    return "added"


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def core_schema_errors(config_path):
    """Runs the framework's own ConfigLoader when the cortex package is importable (uv run from project root)."""
    try:
        from common.services.config_loader import ConfigLoader  # type: ignore
    except ImportError:
        return None
    try:
        _, errors = ConfigLoader.load_and_validate(pathlib.Path(config_path))
    except Exception as e:  # surface unexpected loader failures as a validation error
        return [f"Core config loader failed: {e}"]
    return list(errors or [])


def find_placeholders(node, path=""):
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            found += find_placeholders(v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found += find_placeholders(v, f"{path}.{i}")
    elif isinstance(node, str) and node.startswith("YOUR_"):
        found.append(f"{path}: placeholder value '{node}'")
    return found


def value_checks(config):
    """Offline placeholder and GCP ID-format checks. Always run, also on top of the core validator,
    which accepts any non-empty string (including 'YOUR_*' placeholders) for these values."""
    errors, warnings = [], []

    ok, msg = validate_gcp_project_id(get_nested_val(config, "buildEnvironment.buildProjectId"))
    if not ok:
        errors.append(f"buildEnvironment.buildProjectId: {msg}")

    ok, msg = validate_location(get_nested_val(config, "data.bigQueryLocation"))
    if not ok:
        errors.append(f"data.bigQueryLocation: {msg}")
    elif msg:
        warnings.append(f"data.bigQueryLocation: {msg}")

    for d in get_nested_val(config, "data.datasets") or []:
        if not isinstance(d, dict):
            continue
        ok, msg = validate_gcp_project_id(d.get("projectId"))
        if not ok:
            errors.append(f"data.datasets[{d.get('id')}].projectId: {msg}")
        ok, msg = validate_dataset_id(d.get("datasetId"))
        if not ok:
            errors.append(f"data.datasets[{d.get('id')}].datasetId: {msg}")

    # Disabled catalogs (as shipped in config.yaml.example) may keep their placeholders.
    for idx, cat in enumerate(iter_catalogs(config)):
        conn = cat.get("connectionSettings")
        if not cat.get("enabled", True) or not isinstance(conn, dict):
            continue
        label = f"data.modules.catalogs[{cat.get('id') or idx}].connectionSettings"
        ok, msg = validate_gcp_project_id(conn.get("projectId"))
        if not ok:
            errors.append(f"{label}.projectId: {msg}")
        if cat.get("type") == "analytics_hub" or "datasetId" in conn:
            ok, msg = validate_dataset_id(conn.get("datasetId"))
            if not ok:
                errors.append(f"{label}.datasetId: {msg}")
        if cat.get("type", "lakehouse_delta_share") == "lakehouse_delta_share" or "location" in conn:
            ok, msg = validate_location(conn.get("location"))
            if not ok:
                errors.append(f"{label}.location: {msg}")
            elif msg:
                warnings.append(f"{label}.location: {msg}")

    for idx, tgt in enumerate(get_nested_val(config, "deployment.targets") or []):
        if isinstance(tgt, dict) and tgt.get("type") == "dataform":
            settings = tgt.get("targetSettings") or {}
            ok, msg = validate_gcp_project_id(settings.get("repositoryProjectId"))
            if not ok:
                errors.append(f"deployment.targets[{idx}].targetSettings.repositoryProjectId: {msg}")
            for key in ("repositoryRegion", "repositoryName", "workspaceName"):
                val = settings.get(key)
                if not val or str(val).startswith("YOUR_"):
                    errors.append(f"deployment.targets[{idx}].targetSettings.{key} is missing or a placeholder.")
    return errors, warnings


def structural_checks(config, config_dir):
    """Fallback subset of the core ConfigValidator, used only when the cortex core package is not
    importable. When it is, validate_config() relies on core instead, so these cannot drift from it."""
    errors, warnings = [], []

    for legacy in ("sources", "targets"):
        if get_nested_val(config, f"data.{legacy}") is not None:
            errors.append(f"data.{legacy} is not supported; move entries to data.datasets.")

    datasets = get_nested_val(config, "data.datasets") or []
    ids = [d.get("id") for d in datasets if isinstance(d, dict) and _is_id(d.get("id"))]
    if not datasets:
        errors.append("data.datasets must contain at least one entry.")
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(f"data.datasets: duplicate id '{dup}'.")

    # None means "no allowlist" (key absent: auto-discovery); a set is the strict allowlist.
    listed_namespaces = None
    data_dict = config.get("data") if isinstance(config, dict) else None
    if isinstance(data_dict, dict) and "namespaces" in data_dict:
        raw_namespaces = data_dict["namespaces"]
        if not isinstance(raw_namespaces, list):
            errors.append(
                "data.namespaces must be a list (use 'namespaces: []' for an empty allowlist)."
            )
        else:
            listed_namespaces = {
                ns["name"]
                for ns in raw_namespaces
                if isinstance(ns, dict) and isinstance(ns.get("name"), str)
            }
            for idx, ns in enumerate(raw_namespaces):
                if not isinstance(ns, dict):
                    errors.append(
                        f"data.namespaces[{idx}]: entry must be a mapping with 'name' "
                        "(e.g. '- name: cortex')."
                    )
                    continue
                ns_name = ns.get("name")
                if not isinstance(ns_name, str) or not ns_name.strip():
                    errors.append(
                        f"data.namespaces[{idx}]: 'name' is required and must not be empty."
                    )
                raw_ns_path = ns.get("path")
                if raw_ns_path is None:
                    continue
                if not isinstance(raw_ns_path, str) or not raw_ns_path.strip():
                    errors.append(f"data.namespaces[{ns_name or idx}]: path must not be empty.")
                    continue
                ns_path = (config_dir / raw_ns_path).resolve()
                if not ns_path.is_dir():
                    warnings.append(
                        f"data.namespaces[{ns_name or idx}]: path '{raw_ns_path}' does not exist "
                        f"(resolved: {ns_path})."
                    )

    module_ids = [m.get("moduleId") for _, m in iter_modules(config) if _is_id(m.get("moduleId"))]
    catalogs = list(iter_catalogs(config))
    catalogs_by_id = {c["id"]: c for c in catalogs if _is_id(c.get("id"))}
    for idx, cat in enumerate(catalogs):
        if not _is_id(cat.get("id")):
            errors.append(f"data.modules.catalogs[{idx}]: 'id' is required and must not be empty.")
    # As in the core schema, dataset, module and catalog IDs share one namespace. Duplicates
    # within data.datasets are already reported above.
    sections = {}
    for section, values in (("data.datasets", ids), ("data.modules", module_ids),
                            ("data.modules.catalogs", [c.get("id") for c in catalogs if _is_id(c.get("id"))])):
        for value in values:
            sections.setdefault(value, []).append(section)
    for dup, where in sorted(sections.items()):
        if len(where) > 1 and set(where) != {"data.datasets"}:
            errors.append(f"Duplicate id '{dup}' in {', '.join(where)}; dataset, module and catalog IDs must be unique.")

    for group, mod in iter_modules(config):
        mid = mod.get("moduleId")
        for key in ("dataSourceId", "dataTargetId"):
            ref = mod.get(key)
            if ref and ref not in ids:
                errors.append(f"data.modules.{group}[{mid}].{key}: '{ref}' is not an id in data.datasets.")
        module_path = mod.get("modulePath")
        if (
            listed_namespaces is not None
            and mod.get("enabled", True)
            and isinstance(module_path, str)
            and "." in module_path
        ):
            module_ns = module_path.split(".", 1)[0]
            if module_ns not in listed_namespaces:
                errors.append(
                    f"data.modules.{group}[{mid}].modulePath: namespace '{module_ns}' is not "
                    f"listed in data.namespaces, which is a strict allowlist. Add "
                    f"'- name: {module_ns}' "
                    "(with 'path' for a local namespace)."
                )
        if group == "foundations" and mod.get("external") and mod.get("dataTargetId"):
            errors.append(f"data.modules.foundations[{mid}]: external foundations must not set dataTargetId.")
        for binding, target in (mod.get("dependencyBindings") or {}).items():
            label = f"data.modules.{group}[{mid}].dependencyBindings.{binding}"
            if target in module_ids:
                continue
            cat_id = match_catalog_binding(target, catalogs_by_id)
            if cat_id is None:
                errors.append(f"{label}: '{target}' is not a known moduleId or catalog id.")
            elif (problem := catalog_binding_error(target, catalogs_by_id[cat_id])):
                errors.append(f"{label}: {problem}")
        if mod.get("modulePath") == SAP_FOUNDATION_PATH:
            settings = mod.get("moduleSettings") or {}
            if str(settings.get("sapVersion", "")).lower() not in ("ecc", "s4"):
                errors.append(f"data.modules.foundations[{mid}].moduleSettings.sapVersion must be 'ecc' or 's4'.")
            if not settings.get("mandt"):
                errors.append(f"data.modules.foundations[{mid}].moduleSettings.mandt is required.")
    return errors, warnings


def validate_config(config_path, verbose=True):
    config = load_yaml_config(config_path)
    if not config:
        print(f"[ERROR] Configuration file '{config_path}' not found or empty.")
        return False

    config_dir = pathlib.Path(os.path.abspath(config_path)).parent
    errors, warnings = value_checks(config)
    # Placeholders in keys that value_checks validates are reported there (projectId/datasetId of
    # disabled catalogs are exempt on purpose).
    checked_keys = ("projectId", "buildProjectId", "repositoryProjectId", "datasetId",
                    "repositoryRegion", "repositoryName", "workspaceName")
    errors += [e for e in find_placeholders(config) if not e.split(":")[0].endswith(checked_keys)]

    # The core validator is authoritative; the standalone structural checks are only a fallback.
    core_errors = core_schema_errors(config_path)
    if core_errors is None:
        warnings.append("Cortex core package not importable - run via 'uv run' from the project root for full schema validation.")
        fallback_errors, fallback_warnings = structural_checks(config, config_dir)
        errors += fallback_errors
        warnings += fallback_warnings
    else:
        errors += [f"[core schema] {e}" for e in core_errors]

    if verbose:
        print(f"\n--- Configuration validation for '{config_path}' ---")
        if errors:
            print(f"\n[FAIL] {len(errors)} error(s):")
            for err in errors:
                print(f"  [ERROR] {err}")
        else:
            print("\n[PASS] Configuration is valid.")
        for wrn in warnings:
            print(f"  [WARN] {wrn}")
    return not errors


# --------------------------------------------------------------------------- #
# Wizard
# --------------------------------------------------------------------------- #


def prompt(label, current, validator=None):
    while True:
        val = input(f"{label} [{current}]: ").strip() or (str(current) if current is not None else "")
        if validator is None:
            if val and not val.startswith("YOUR_"):
                return val
            print("   [ERROR] Value cannot be empty or a placeholder.")
            continue
        ok, msg = validator(val)
        if ok:
            if msg:
                print(f"   [WARN] {msg}")
            return val
        print(f"   [ERROR] {msg}")


def run_wizard(config_path):
    print("\nCORTEX CONFIGURATION WIZARD")
    print("Press Enter to keep the value shown in brackets [].\n")
    config = load_or_init(config_path)

    set_nested_val(config, "buildEnvironment.buildProjectId", prompt(
        "GCP build project ID", get_nested_val(config, "buildEnvironment.buildProjectId"), validate_gcp_project_id))
    set_nested_val(config, "data.bigQueryLocation", normalize_location(prompt(
        "BigQuery location (US, EU or a region)", get_nested_val(config, "data.bigQueryLocation") or "US", validate_location)))

    # Only ask for datasets that an enabled module actually uses.
    used = set()
    for _, mod in iter_modules(config):
        if mod.get("enabled", True):
            used.update(filter(None, (mod.get("dataSourceId"), mod.get("dataTargetId"))))
    for ds in get_nested_val(config, "data.datasets") or []:
        if ds.get("id") not in used:
            continue
        print(f"\nDataset '{ds.get('id')}'")
        ds["projectId"] = prompt("  GCP project ID", ds.get("projectId"), validate_gcp_project_id)
        ds["datasetId"] = prompt("  BigQuery dataset ID", ds.get("datasetId"), validate_dataset_id)

    for _, mod in iter_modules(config):
        if mod.get("modulePath") == SAP_FOUNDATION_PATH and mod.get("enabled", True):
            settings = mod.setdefault("moduleSettings", {})
            print(f"\nSAP foundation '{mod.get('moduleId')}'")
            settings["sapVersion"] = prompt(
                "  SAP version (ecc or s4)", settings.get("sapVersion", "s4"),
                lambda v: (v.lower() in ("ecc", "s4"), "Enter 'ecc' or 's4'.")).lower()
            settings["mandt"] = prompt(
                "  SAP client (mandt)", settings.get("mandt", "100"),
                lambda v: (bool(re.match(r"^\d{3}$", v)), "mandt is a 3-digit client number."))

    for idx, tgt in enumerate(get_nested_val(config, "deployment.targets") or []):
        if tgt.get("type") != "dataform":
            continue
        s = tgt.setdefault("targetSettings", {})
        print(f"\nDataform deployment target #{idx}")
        s["repositoryProjectId"] = prompt("  Repository project ID", s.get("repositoryProjectId"), validate_gcp_project_id)
        s["repositoryRegion"] = prompt("  Repository region", s.get("repositoryRegion", "us-central1"))
        s["repositoryName"] = prompt("  Repository name", s.get("repositoryName", "cortex-repository"))
        s["workspaceName"] = prompt("  Workspace name", s.get("workspaceName", "dev"))

    if save_yaml_config(config_path, config):
        validate_config(config_path, verbose=True)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def main():
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Cortex configuration manager tool.")
    parser.add_argument("--config", default="config/config.yaml", help="Path to the active config file (default: config/config.yaml)")
    sub = parser.add_subparsers(dest="action", required=True)

    p_init = sub.add_parser("init", help="Create the config from config.yaml.example if it does not exist")
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing config")
    sub.add_parser("show", help="Print the active config")
    p_set = sub.add_parser("set", help="Set a scalar value by dotted path")
    p_set.add_argument("key")
    p_set.add_argument("value")
    p_ds = sub.add_parser("set-dataset", help="Add or update a data.datasets entry")
    p_ds.add_argument("id")
    p_ds.add_argument("--project", required=True)
    p_ds.add_argument("--dataset", required=True)
    p_mod = sub.add_parser("set-module", help="Set a value on a module found by moduleId")
    p_mod.add_argument("module_id")
    p_mod.add_argument("key")
    p_mod.add_argument("value")
    sub.add_parser("wizard", help="Interactive prompts for all slots")
    sub.add_parser("validate", help="Validate the config")

    # Allow --config before or after the action.
    args, extra = parser.parse_known_args()
    if extra:
        extra_parser = argparse.ArgumentParser(add_help=False)
        extra_parser.add_argument("--config")
        extra_args, unknown = extra_parser.parse_known_args(extra)
        if unknown:
            parser.error(f"unrecognized arguments: {' '.join(unknown)}")
        if extra_args.config:
            args.config = extra_args.config

    if args.action == "init":
        if os.path.exists(args.config) and not args.force:
            print(f"[INFO] '{args.config}' already exists. Use --force to overwrite.")
            return 0
        example = find_example_template(args.config)
        if example:
            print(f"[INFO] Initializing from example template: {example}")
            config = load_yaml_config(str(example))
        else:
            print("[WARN] config/config.yaml.example not found. Using the embedded minimal template.")
            config = get_default_template()
        return 0 if save_yaml_config(args.config, config) else 1

    if args.action == "show":
        config = load_yaml_config(args.config)
        if not config:
            print(f"[ERROR] Config not found or empty at {args.config}")
            return 1
        print(yaml.dump(config, sort_keys=False, default_flow_style=False, allow_unicode=True))
        return 0

    if args.action == "wizard":
        run_wizard(args.config)
        return 0

    if args.action == "validate":
        return 0 if validate_config(args.config, verbose=True) else 1

    config = load_or_init(args.config)
    if args.action == "set":
        set_nested_val(config, args.key, coerce_value(args.value))
        print(f"[OK] Set '{args.key}' = '{args.value}'")
    elif args.action == "set-dataset":
        ok, msg = validate_gcp_project_id(args.project)
        if not ok:
            parser.error(f"--project: {msg}")
        ok, msg = validate_dataset_id(args.dataset)
        if not ok:
            parser.error(f"--dataset: {msg}")
        print(f"[OK] Dataset '{args.id}' {upsert_dataset(config, args.id, args.project, args.dataset)}.")
    elif args.action == "set-module":
        mod = find_module(config, args.module_id)
        if mod is None:
            print(f"[ERROR] No module with moduleId '{args.module_id}' in data.modules.")
            return 1
        set_nested_val(mod, args.key, coerce_value(args.value))
        print(f"[OK] Set '{args.key}' = '{args.value}' on module '{args.module_id}'")
    return 0 if save_yaml_config(args.config, config) else 1


if __name__ == "__main__":
    sys.exit(main())
