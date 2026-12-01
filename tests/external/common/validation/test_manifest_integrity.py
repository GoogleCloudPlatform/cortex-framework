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

import os
import pathlib
from typing import Any

import pytest
import yaml

from common.schemas.manifest_schema import ManifestConfig
from common.schemas.security_schema import IAM_GRANTEE_PREFIXES

EXCLUDED_SCAN_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "src",
        "config",
        "tests",
    }
)


_SHIPPED_NAMESPACES = ("cortex", "cortex_samples", "cortex_v6_compatibility")


def get_all_manifests(
    src_dir: pathlib.Path,
    *,
    namespaces: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Finds all manifest files and their module info within data_modules, keyed by module_path."""
    manifests: dict[str, Any] = {}
    if not src_dir.exists():
        return manifests

    scan_roots: list[pathlib.Path]
    if namespaces is None:
        scan_roots = [src_dir]
    else:
        scan_roots = [src_dir / ns for ns in namespaces if (src_dir / ns).is_dir()]

    for scan_root in scan_roots:
        for manifest_path in sorted(scan_root.rglob("manifest.yaml")):
            module_dir = manifest_path.parent
            with open(manifest_path, encoding="utf-8") as f:
                manifest_data = yaml.safe_load(f) or {}

            manifest_config = ManifestConfig(**manifest_data)
            module_path = ".".join(module_dir.relative_to(src_dir).parts)
            manifests[module_path] = {
                "module_path": module_path,
                "config": manifest_config,
                "path": manifest_path,
            }
    return manifests


def iter_candidate_config_files(repo_root: pathlib.Path) -> list[pathlib.Path]:
    """Discovers candidate Cortex configuration YAML files across the repository.

    Covers:
    1. Any *.yaml / *.yml under `config/` (e.g., `config/config.yaml`, `config/dev.yaml`,
       `config/<user>.local.yaml`, `config/custom_config_new.yaml`), excluding table settings.
    2. Top-level *.yaml / *.yml under `.cortex/` (e.g., `.cortex/<user>.local.yaml`).
    3. Any *.yaml / *.yml under `.vscode/local/configs/`.
    4. Any `*config*.yaml` / `*config*.yml` file elsewhere in `repo_root` (e.g., root-level
       `custom_config_new.yaml`), pruning dot-directories and `EXCLUDED_SCAN_DIRS`.
    """
    candidates: set[pathlib.Path] = set()

    # 1. All YAML files under config/ (including *.yaml.example, excluding table_settings files)
    config_dir = repo_root / "config"
    if config_dir.is_dir():
        for ext in ("*.yaml", "*.yml", "*.yaml.example", "*.yml.example"):
            for path in config_dir.rglob(ext):
                if path.is_file() and "table_settings" not in path.name.lower():
                    candidates.add(path.resolve())

    # 2. Top-level YAML files under .cortex/ (excluding metadata/cache subdirectories)
    dot_cortex_dir = repo_root / ".cortex"
    if dot_cortex_dir.is_dir():
        for ext in ("*.yaml", "*.yml"):
            for path in dot_cortex_dir.glob(ext):
                if path.is_file():
                    candidates.add(path.resolve())

    # 3. Local developer configs under .vscode/local/configs/
    vscode_configs_dir = repo_root / ".vscode" / "local" / "configs"
    if vscode_configs_dir.is_dir():
        for ext in ("*.yaml", "*.yml"):
            for path in vscode_configs_dir.rglob(ext):
                if path.is_file() and "table_settings" not in path.name.lower():
                    candidates.add(path.resolve())

    # 4. Any *config*.yaml / *config*.yml elsewhere in repo_root (with in-place dir pruning)
    for root_str, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in EXCLUDED_SCAN_DIRS]
        for filename in filenames:
            lower_name = filename.lower()
            if not (lower_name.endswith(".yaml") or lower_name.endswith(".yml")):
                continue
            if "config" not in lower_name or "table_settings" in lower_name:
                continue
            candidates.add((pathlib.Path(root_str) / filename).resolve())

    return sorted(candidates)


def discover_catalog_namespaces(repo_root: pathlib.Path) -> set[str]:
    """Extracts external catalog `bindsNamespaces` across all candidate config files."""
    catalog_namespaces: set[str] = {"sap_bdc"}

    for config_file in iter_candidate_config_files(repo_root):
        try:
            with open(config_file, encoding="utf-8") as f:
                cfg_data = yaml.safe_load(f)
            if not isinstance(cfg_data, dict):
                continue
            data_section = cfg_data.get("data")
            if not isinstance(data_section, dict):
                continue
            modules_section = data_section.get("modules")
            if not isinstance(modules_section, dict):
                continue
            catalogs = modules_section.get("catalogs")
            if not isinstance(catalogs, list):
                continue
            for cat in catalogs:
                if not isinstance(cat, dict):
                    continue
                raw_namespaces = (
                    cat.get("bindsNamespaces")
                    if "bindsNamespaces" in cat
                    else cat.get("binds_namespaces")
                )
                if isinstance(raw_namespaces, list):
                    for ns in raw_namespaces:
                        if isinstance(ns, str) and ns.strip():
                            catalog_namespaces.add(ns.strip())
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            pass

    return catalog_namespaces


def _validate_manifest_referential_integrity(
    repo_root: pathlib.Path,
    *,
    namespaces: tuple[str, ...] | None = None,
) -> None:
    """Validates every dependency modulePath declared in manifests."""
    src_dir = repo_root / "src" / "data_modules"
    all_manifests = get_all_manifests(src_dir, namespaces=namespaces)
    valid_paths = set(all_manifests.keys())

    # Discover external catalog namespaces (e.g. sap_bdc, Analytics Hub catalogs)
    catalog_namespaces = discover_catalog_namespaces(repo_root)

    errors = []

    for module_path, m_info in all_manifests.items():
        manifest_config: ManifestConfig = m_info["config"]
        path: pathlib.Path = m_info["path"]

        for _dep_name, dep_info in manifest_config.dependencies.items():
            declared_type = dep_info.module_path
            matches_catalog = any(
                declared_type == ns
                or (
                    declared_type.startswith(f"{ns}.")
                    and bool(declared_type[len(ns) + 1 :])
                    and "." not in declared_type[len(ns) + 1 :]
                )
                for ns in catalog_namespaces
            )
            if declared_type not in valid_paths and not matches_catalog:
                errors.append(
                    f"Invalid dependency modulePath '{declared_type}' declared in "
                    f"module '{module_path}' ({path}). "
                    f"Valid paths are: {', '.join(sorted(valid_paths | catalog_namespaces))}."
                )
    if errors:
        error_msg = "\n".join(["Referential integrity errors found in manifests:"] + errors)
        pytest.fail(error_msg)


def test_manifest_referential_integrity(repo_root: pathlib.Path) -> None:
    """
    Validates that every dependency modulePath declared in any shipped manifest
    resolves to a shipped module path or a configured catalog namespace.
    """
    _validate_manifest_referential_integrity(repo_root, namespaces=_SHIPPED_NAMESPACES)


@pytest.mark.parametrize(
    "config_rel_path,binds_key,expected_ns",
    [
        ("config/config.yaml.example", "bindsNamespaces", "cortex.external.example_catalog"),
        ("config/custom_config_new.yaml", "bindsNamespaces", "cortex.external.supplier_risk"),
        ("custom_config_new.yaml", "bindsNamespaces", "cortex.external.weather_forecast"),
        ("config/dev.yaml", "bindsNamespaces", "cortex.external.dev_catalog"),
        ("config/dev_user.local.yaml", "binds_namespaces", "cortex.external.local_catalog"),
        (".cortex/developer.local.yaml", "bindsNamespaces", "cortex.external.dot_cortex"),
        (".vscode/local/configs/custom_env.yaml", "bindsNamespaces", "cortex.external.vscode_cat"),
    ],
)
def test_discover_catalog_namespaces_supports_all_config_conventions(
    tmp_path: pathlib.Path,
    config_rel_path: str,
    binds_key: str,
    expected_ns: str,
):
    """Verifies that catalog namespaces are discovered regardless of config filename prefix."""
    cfg_file = tmp_path / config_rel_path
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [
                            {
                                "id": "test_cat",
                                "type": "analytics_hub",
                                binds_key: [expected_ns],
                            }
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # Excluded paths (.venv, .cortex/cache, tests, config/table_settings) must be ignored
    excluded_venv_cfg = tmp_path / ".venv" / "config.yaml"
    excluded_venv_cfg.parent.mkdir(parents=True, exist_ok=True)
    excluded_venv_cfg.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [{"id": "ignored_venv", "bindsNamespaces": ["ignored.venv"]}]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    dot_cortex_cache_cfg = tmp_path / ".cortex" / "cache" / "config.yaml"
    dot_cortex_cache_cfg.parent.mkdir(parents=True, exist_ok=True)
    dot_cortex_cache_cfg.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [{"id": "ignored_cache", "bindsNamespaces": ["ignored.cache"]}]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    tests_fixture_cfg = tmp_path / "tests" / "internal" / "e2e" / "config.yaml"
    tests_fixture_cfg.parent.mkdir(parents=True, exist_ok=True)
    tests_fixture_cfg.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [{"id": "ignored_tests", "bindsNamespaces": ["ignored.tests"]}]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    table_settings_cfg = tmp_path / "config" / "table_settings.default.yaml"
    table_settings_cfg.parent.mkdir(parents=True, exist_ok=True)
    table_settings_cfg.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [{"id": "ignored_ts", "bindsNamespaces": ["ignored.ts"]}]
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    discovered = discover_catalog_namespaces(tmp_path)
    assert expected_ns in discovered
    assert "sap_bdc" in discovered
    assert "ignored.venv" not in discovered
    assert "ignored.cache" not in discovered
    assert "ignored.tests" not in discovered
    assert "ignored.ts" not in discovered


def test_manifest_referential_integrity_accepts_non_config_prefix_catalog_deps(
    tmp_path: pathlib.Path,
):
    """Verifies supply_chain_resilience_insights with a non-config-prefixed YAML filename."""
    cfg_file = tmp_path / "config" / "custom_config_new.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [
                            {
                                "id": "supplier_shipping",
                                "type": "analytics_hub",
                                "bindsNamespaces": ["cortex.external.supplier_risk"],
                            },
                            {
                                "id": "weather_forecast",
                                "type": "analytics_hub",
                                "bindsNamespaces": ["cortex.external.weather_forecast"],
                            },
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    product_dir = (
        tmp_path
        / "src"
        / "data_modules"
        / "custom_scm"
        / "products"
        / "supply_chain_resilience_insights"
    )
    product_dir.mkdir(parents=True, exist_ok=True)
    (product_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "dependencies": {
                    "supplierRisk": {
                        "modulePath": "cortex.external.supplier_risk",
                        "tables": ["shipping_insights_sample"],
                    },
                    "weather": {
                        "modulePath": "cortex.external.weather_forecast.forecast_2_0_mean",
                        "tables": ["forecast_2_0_mean"],
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    # Should pass without raising pytest.fail
    _validate_manifest_referential_integrity(tmp_path)


@pytest.mark.parametrize(
    "invalid_module_path",
    [
        "cortex.external.unregistered_catalog",
        "cortex.external.supplier_risk.",
        "cortex.external.supplier_risk.sub.extra_segment",
        "cortex.nonexistent_ns.sap_bdc",
    ],
)
def test_manifest_referential_integrity_fails_on_unregistered_dependency(
    tmp_path: pathlib.Path,
    invalid_module_path: str,
):
    """Verifies that unregistered, trailing-dot, multi-segment, or leaf-colliding paths fail."""
    # Register cortex.external.supplier_risk so trailing-dot & multi-segment edge cases are tested
    cfg_file = tmp_path / "config" / "dev.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "modules": {
                        "catalogs": [
                            {
                                "id": "supplier_shipping",
                                "type": "analytics_hub",
                                "bindsNamespaces": ["cortex.external.supplier_risk"],
                            }
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    product_dir = tmp_path / "src" / "data_modules" / "custom_ns" / "products" / "bad_product"
    product_dir.mkdir(parents=True, exist_ok=True)
    (product_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "dependencies": {
                    "badDep": {
                        "modulePath": invalid_module_path,
                        "tables": ["some_table"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(pytest.fail.Exception, match=invalid_module_path):
        _validate_manifest_referential_integrity(tmp_path)


_PRINCIPAL_PREFIXES = tuple(p.lower() for p in (*IAM_GRANTEE_PREFIXES, "allAuthenticatedUsers"))


def _find_blueprint_security_violations(data_modules_dir: pathlib.Path) -> list[str]:
    """Scans shipped manifests and default table settings for hardcoded customer security data."""
    violations: list[str] = []

    def _walk_values(node: Any, path_label: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                key_str = str(k)
                child_label = f"{path_label}.{key_str}"
                if key_str == "security":
                    violations.append(
                        f"{child_label}: 'security' must be configured in config.yaml or "
                        "customer table_settings.yaml, never in shipped blueprint files."
                    )
                if key_str == "grantees" and isinstance(v, list) and v:
                    violations.append(
                        f"{child_label} must not hardcode customer IAM grantees in shipped files."
                    )
                _walk_values(v, child_label)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk_values(item, f"{path_label}[{idx}]")
        elif isinstance(node, str):
            stripped = node.strip()
            lower_val = stripped.lower()
            if any(lower_val.startswith(prefix) for prefix in _PRINCIPAL_PREFIXES):
                violations.append(
                    f"{path_label} embeds IAM principal '{stripped}' in a shipped blueprint file."
                )
            if "/taxonomies/" in stripped and "/policyTags/" in stripped:
                violations.append(
                    f"{path_label} embeds environment-specific Policy Tag URI '{stripped}' "
                    "in a shipped blueprint file."
                )

    for ns in _SHIPPED_NAMESPACES:
        ns_root = data_modules_dir / ns
        if not ns_root.is_dir():
            continue
        for manifest_path in sorted(ns_root.rglob("manifest.yaml")):
            raw_manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            _walk_values(raw_manifest, str(manifest_path))

        for ts_path in sorted(ns_root.rglob("table_settings.default.yaml")):
            raw_ts = yaml.safe_load(ts_path.read_text(encoding="utf-8")) or {}
            _walk_values(raw_ts, str(ts_path))

    return violations


def test_shipped_blueprints_do_not_embed_customer_security_principals() -> None:
    """Ensures shipped manifest.yaml and table_settings.default.yaml remain principal-free."""
    repo_root = pathlib.Path(__file__).resolve().parents[4]
    data_modules_dir = repo_root / "src" / "data_modules"
    violations = _find_blueprint_security_violations(data_modules_dir)
    if violations:
        pytest.fail(
            "Shipped blueprint security hygiene violations found:\n"
            + "\n".join(f"  - {v}" for v in violations)
        )


def test_shipped_blueprint_security_guard_rejects_principals_and_policy_tags(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies the blueprint security hygiene helper detects principals, grantees, and URIs."""
    mod_dir = tmp_path / "cortex" / "sap" / "products" / "bad_sec"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "source_aligned_product", "security": {"enabled": True}}),
        encoding="utf-8",
    )
    (mod_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump(
            {
                "s4": {
                    "orders": {
                        "security": {
                            "columnTags": {
                                "smtp_addr": {
                                    "policyTag": (
                                        "projects/p/locations/us/taxonomies/1/policyTags/2"
                                    )
                                }
                            },
                            "rowAccessPolicies": [
                                {
                                    "name": "emea",
                                    "grantees": [
                                        "group:emea@example.com",
                                        "principalSet://iam.googleapis.com/locations/global/workforcePools/p/group/g",
                                    ],
                                    "filterPredicate": "TRUE",
                                }
                            ],
                        }
                    },
                    "deliveries": {
                        "security": {
                            "enabled": False,
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    violations = _find_blueprint_security_violations(tmp_path)
    assert any("manifest.yaml.security" in v for v in violations)
    assert any("deliveries.security" in v for v in violations)
    assert any("Policy Tag URI" in v for v in violations)
    assert any("grantees" in v for v in violations)
    assert any("group:emea@example.com" in v for v in violations)
    assert any("principalSet://" in v for v in violations)
