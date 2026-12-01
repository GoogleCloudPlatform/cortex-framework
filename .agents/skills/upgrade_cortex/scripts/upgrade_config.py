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
upgrade_config.py
Plans and applies the upgrade of a Cortex Framework 7.0.x config file (7.0.0 / 7.0.1 / 7.0.2)
to 7.1.0, and compares a new build with the deployed Dataform workspace.

Run from the project root (the folder that contains config/ and src/):

    uv run python .agents/skills/upgrade_cortex/scripts/upgrade_config.py <action> [...]

Actions:
    plan                                   Print the upgrade ledger for the config (read-only)
    apply --output <new_config_path>       Write a migrated copy with every automatic change
                                           (never edits the input file; --output must be a different file)
    inspect-dataform [--output-dir dist]   Compare the local build output with the deployed Dataform
                                           workspace of every enabled dataform target (read-only)

All actions accept --config <path> (default: config/config.yaml).
The migration map behind the checks is in references/config_upgrade_7_0_to_7_1.md.
"""

import argparse
import copy
import os
import pathlib
import re
import sys
import tomllib

import yaml

BUILTIN_NAMESPACES = ("cortex", "cortex_samples", "cortex_v6_compatibility")
# Names the core rejects as namespaces besides stdlib modules (src/common/utils/id_utils.py).
RESERVED_NAMES = {"common", "tools", "data_modules", "dataform_includes", "tests"}
MODULE_GROUPS = (("foundations", "foundation"), ("products", "product"))
DATAFORM_TARGET_KEYS = {"type", "enabled", "targetSettings"}
# manifest.yaml root keys accepted by 7.1.0 (src/common/schemas/manifest_schema.py, extra="forbid").
MANIFEST_KEYS = {"category", "dependencies", "builder", "displayName", "description", "documentation", "labels"}
# Deprecated builder names and their 7.1.0 replacement (docs/plugin_sdk.md, builder syntax table).
LEGACY_BUILDER_ALIASES = {
    "sap_bdc_product": "flat_product",
    "generic_product": "flat_product",
    "composite_product": "flat_product",
    "generic_composite_product": "flat_product",
    "sfdc": "sfdc_foundation",
}
LEGACY_PARTITION_TYPES = {"DATE", "DATETIME", "TIMESTAMP"}
# 7.0.x getFilter(ctx, cols, "<targetColumn>"): 7.1.0 reads a string third argument as a source type.
GET_FILTER_CALL_RE = re.compile(r"\b(getFilter|getWhere)\(")
SOURCE_TYPES = {"sap", "sfdc", "salesforce"}


def _strip_js_comments(text):
    """Replaces JS // and /* ... */ comments outside string/template literals with spaces."""
    out = []
    i = 0
    quote = None
    escaped = False
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            i += 1
        elif ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.extend("  ")
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i < n:
                out.extend("  ")
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _single_string_literal(arg):
    """Returns the unquoted value if `arg` is a single JS string or uninterpolated template literal."""
    if len(arg) < 2 or arg[0] not in ("'", '"', "`"):
        return None
    q = arg[0]
    i = 1
    escaped = False
    while i < len(arg):
        ch = arg[i]
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == q:
            if i != len(arg) - 1:
                return None
            inner = arg[1:-1]
            if q == "`" and "${" in inner:
                return None
            return inner
        i += 1
    return None


def _find_legacy_get_filter_calls(text):
    """Yields (fn, target_col) for getFilter/getWhere calls with a non-source-type string 3rd arg."""
    clean = _strip_js_comments(text)
    for match in GET_FILTER_CALL_RE.finditer(clean):
        fn = match.group(1)
        i = match.end()
        args = []
        cur = []
        depth = 0
        quote = None
        escaped = False
        while i < len(clean):
            ch = clean[i]
            if quote:
                cur.append(ch)
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
            elif ch in ("'", '"', "`"):
                quote = ch
                cur.append(ch)
            elif ch in "([{":
                depth += 1
                cur.append(ch)
            elif ch in ")]}":
                if depth == 0:
                    if ch == ")":
                        args.append("".join(cur).strip())
                        break
                    cur.append(ch)
                else:
                    depth -= 1
                    cur.append(ch)
            elif ch == "," and depth == 0:
                args.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
            i += 1
        if len(args) >= 3:
            val = _single_string_literal(args[2])
            if val is not None and val.lower() not in SOURCE_TYPES:
                yield fn, val
# Dataform's global publish()/operate(), as opposed to publisher.publish()/publisher.operate().
BARE_PUBLISH_RE = re.compile(r"(?<![\w.$])(publish|operate)\(")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def load_yaml(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        print(f"[ERROR] Could not read '{path}': {e}", file=sys.stderr)
        return None


def _read_cortex_pyproject(config_dir=None):
    candidates = []
    if config_dir is not None:
        candidates.append(pathlib.Path(config_dir).resolve().parent / "pyproject.toml")
    candidates.append(pathlib.Path.cwd() / "pyproject.toml")
    for pyproject in candidates:
        try:
            with open(pyproject, "rb") as f:
                project = tomllib.load(f).get("project", {})
            if project.get("name") == "cortex":
                return project
        except (OSError, tomllib.TOMLDecodeError):
            continue
    return None


def installed_version(config_dir=None):
    """Version of the Cortex code in the project root (pyproject.toml), or None."""
    project = _read_cortex_pyproject(config_dir)
    return project.get("version") if project else None


def builtin_namespaces(config_dir=None):
    """Built-in namespaces from pyproject.toml entry points, falling back to BUILTIN_NAMESPACES."""
    project = _read_cortex_pyproject(config_dir)
    if project:
        eps = (project.get("entry-points") or {}).get("cortex.namespaces") or {}
        if eps:
            return tuple(eps.keys())
    return BUILTIN_NAMESPACES


def manifest_keys():
    """Allowed manifest.yaml root keys from core ManifestConfig when importable, else MANIFEST_KEYS."""
    try:
        from common.schemas.manifest_schema import ManifestConfig  # type: ignore
        return {(f.alias or name) for name, f in ManifestConfig.model_fields.items()}
    except ImportError:
        return MANIFEST_KEYS


def dataform_target_keys():
    """Allowed Dataform target keys from core DataformDeploymentTargetConfig, else DATAFORM_TARGET_KEYS."""
    try:
        from common.schemas.config_schema import DataformDeploymentTargetConfig  # type: ignore
        return {(f.alias or name) for name, f in DataformDeploymentTargetConfig.model_fields.items()}
    except ImportError:
        return DATAFORM_TARGET_KEYS


def is_from_7_0(from_version):
    """True when upgrading from the 7.0.x release line (7.0.0-7.0.6)."""
    return bool(re.match(r"^\s*v?7\.0(?:\.\d+)*(?:[.-].*)?$", str(from_version or "7.0")))


def is_supported_v7_version(version):
    """True when `version` is >= 7.0.0 (major version >= 7)."""
    m = re.match(r"^\s*v?(\d+)", str(version or ""))
    return bool(m and int(m.group(1)) >= 7)


def iter_modules(cfg):
    modules = ((cfg.get("data") or {}).get("modules")) or {}
    for keys in MODULE_GROUPS:
        for key in keys:
            for mod in modules.get(key) or []:
                if isinstance(mod, dict):
                    yield keys[0], mod


def namespace_name_problem(name):
    """Returns why `name` cannot be a namespace, or None. Uses the core check when importable."""
    try:
        from common.utils.id_utils import is_valid_namespace_name  # type: ignore
    except ImportError:
        is_valid_namespace_name = None
    if not isinstance(name, str) or not name.isidentifier():
        return "not a valid Python identifier"
    if name in RESERVED_NAMES or name in sys.stdlib_module_names:
        return "reserved (stdlib or Cortex package name)"
    if is_valid_namespace_name and not is_valid_namespace_name(name):
        return "collides with an installed Python package"
    return None


def is_legacy_builtin_path(name, raw_path):
    """True for the 7.0.x form `path: ../src/data_modules/<builtin>`."""
    parts = pathlib.PurePosixPath(str(raw_path).replace("\\", "/")).parts
    return name in builtin_namespaces() and len(parts) >= 2 and parts[-2:] == ("data_modules", name)


def find_example(config_dir):
    for candidate in (config_dir / "config.yaml.example", pathlib.Path.cwd() / "config" / "config.yaml.example"):
        if candidate.is_file():
            return candidate
    return None


class Ledger:
    """Collects findings; `fix` is a callable applied by `apply` (None = manual or info only)."""

    def __init__(self, target_label=None):
        self.rows = []
        self.target_label = target_label or installed_version() or "7.1.0"

    def add(self, area, key, current, target, action, risk="low", approval="no", fix=None):
        self.rows.append(dict(area=area, key=key, current=current, target=target, action=action,
                              risk=risk, approval=approval, fix=fix))

    def render(self):
        lines = [f"| # | Area | Key / object | Current | {self.target_label} | Action | Auto | Risk | Approval |",
                 "|:--|:--|:--|:--|:--|:--|:--|:--|:--|"]
        for i, r in enumerate(self.rows, 1):
            auto = "yes" if r["fix"] else "no"
            lines.append(f"| {i} | {r['area']} | `{r['key']}` | {r['current']} | {r['target']} | "
                         f"{r['action']} | {auto} | {r['risk']} | {r['approval']} |")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Checks (migration map: references/config_upgrade_7_0_to_7_1.md)
# --------------------------------------------------------------------------- #


def check_top_level(cfg, ledger):
    for key, skill in (("conversationalAnalytics", "deploy_conversational_agents"),
                       ("gemini", "deploy_conversational_agents")):
        if key not in cfg:
            ledger.add("Optional section", key, "absent", "optional new section",
                       f"Nothing to do. Opt in later with `{skill}`.")


def check_data_keys(data, ledger):
    if "assertionsEnabled" not in data:
        ledger.add("Data quality", "data.assertionsEnabled", "absent", "default `true`",
                   "Shipped products now emit Dataform assertions. Keep the default, or set `false` "
                   "to run without assertions.", risk="medium", approval="yes")
    if "defaultAssertionDataset" not in data:
        ledger.add("Data quality", "data.defaultAssertionDataset", "absent", "default `dataform_assertions`",
                   "Assertion views are written to this dataset in every project that hosts a target "
                   "dataset; it is created during environment setup. Set it only to use another name.",
                   risk="medium", approval="yes")
    if "assertionSeverities" not in data and "defaultAssertionSeverity" not in data:
        ledger.add("Data quality", "data.assertionSeverities", "absent", "optional (both keys or neither)",
                   "Severities stay disabled; any assertion rule that declares `severity` fails the build.")
    if "security" not in data:
        ledger.add("Security", "data.security", "absent", "optional (opt-in)",
                   "No row- or column-level security is applied. Opt in later (see config.yaml.example).")


def check_namespaces(cfg, config_dir, ledger, target="7.1.0"):
    data = cfg.get("data") or {}
    enabled_ns = sorted({
        m["modulePath"].split(".", 1)[0]
        for _, m in iter_modules(cfg)
        if m.get("enabled", True) and isinstance(m.get("modulePath"), str) and "." in m["modulePath"]
    })
    raw = data.get("namespaces")

    builtins = builtin_namespaces(config_dir)
    if "namespaces" not in data or raw in (None, []):
        proposed, missing = [], []
        for ns in enabled_ns:
            if ns in builtins:
                proposed.append({"name": ns})
            elif (config_dir / ".." / "src" / "data_modules" / ns).is_dir():
                proposed.append({"name": ns, "path": f"../src/data_modules/{ns}"})
            else:
                missing.append(ns)
        state = "absent" if "namespaces" not in data else f"`{raw!r}`"
        names = ", ".join(e["name"] for e in proposed) or "none"

        def fix(c, proposed=proposed):
            # Rebuilt so that `namespaces` sits before `datasets`, as in config.yaml.example.
            old = c.setdefault("data", {})
            new = {k: v for k, v in old.items() if k not in ("namespaces", "datasets", "modules")}
            new["namespaces"] = copy.deepcopy(proposed)
            new.update({k: old[k] for k in ("datasets", "modules") if k in old})
            c["data"] = new

        ledger.add("Namespaces", "data.namespaces", state,
                   "strict allowlist; custom namespaces need `path`",
                   f"Write an explicit list for the namespaces of enabled modules ({names}). Without it, "
                   "local namespaces under src/data_modules are no longer found.",
                   risk="high", approval="yes", fix=fix if proposed else None)
        for ns in missing:
            ledger.add("Namespaces", f"data.namespaces[{ns}]", "not found locally",
                       "installed package or `path`",
                       f"Install the package that provides `{ns}` or add `path` to its directory.",
                       risk="high", approval="yes")
        return

    if not isinstance(raw, list):
        ledger.add("Namespaces", "data.namespaces", f"`{raw!r}`", "list", "Make it a list.",
                   risk="high", approval="yes")
        return

    listed = {e.get("name") for e in raw if isinstance(e, dict)}
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        name, path = entry.get("name"), entry.get("path")
        problem = namespace_name_problem(name)
        if problem:
            ledger.add("Namespaces", f"data.namespaces[{idx}].name", f"`{name}`", "valid, unreserved name",
                       f"Rename the namespace ({problem}) and its directory and every `modulePath`.",
                       risk="high", approval="yes")
        if path is not None and is_legacy_builtin_path(name, path):
            def fix(c, idx=idx):
                c["data"]["namespaces"][idx].pop("path", None)
            ledger.add("Namespaces", f"data.namespaces[{name}].path", f"`{path}`", "omit for built-ins",
                       f"Drop `path` (`- name: {name}`); {target} resolves built-ins from the installed package.",
                       fix=fix)
        elif path is None and name not in builtins:
            local = config_dir / ".." / "src" / "data_modules" / str(name)
            ledger.add("Namespaces", f"data.namespaces[{name}].path", "absent",
                       "required unless an installed package provides it",
                       f"Set `path: ../src/data_modules/{name}`" if local.is_dir()
                       else "Install the package or set `path`.", risk="high", approval="yes")
        elif path is not None and not (config_dir / str(path)).resolve().is_dir():
            ledger.add("Namespaces", f"data.namespaces[{name}].path", f"`{path}`", "existing directory",
                       "Fix the path; a missing override directory is a configuration error.",
                       risk="high", approval="yes")
    for ns in enabled_ns:
        if ns not in listed:
            fix = None
            if ns in builtins:
                def fix(c, ns=ns):
                    c["data"]["namespaces"].append({"name": ns})
            ledger.add("Namespaces", f"data.namespaces[{ns}]", "not listed", "listed (strict allowlist)",
                       f"Add `- name: {ns}`" + ("" if ns in builtins else " with `path`") + ".",
                       risk="high", approval="yes", fix=fix)


def check_modules(cfg, config_dir, ledger, from_7_0=True):
    for group, mod in iter_modules(cfg):
        mid = mod.get("moduleId")
        for legacy in ("moduleType", "module_type"):
            if legacy in mod:
                def fix(c, mod_id=mid, legacy=legacy):
                    for _, m in iter_modules(c):
                        if m.get("moduleId") == mod_id:
                            m.pop(legacy, None)
                ledger.add("Modules", f"{group}[{mid}].{legacy}", f"`{mod[legacy]}`", "removed (ignored)",
                           "Remove it; the builder comes from the module's manifest.yaml.", fix=fix)
        ts = mod.get("tableSettings")
        if ts and from_7_0:
            exists = (config_dir / ts).is_file()
            if group == "foundations":
                ledger.add("Table settings", f"{group}[{mid}].tableSettings", f"`{ts}`" + ("" if exists else " (missing)"),
                           "replaces the 7.1.0 default",
                           "Three-way diff against the 7.0.x and 7.1.0 `table_settings.default.yaml`; foundation "
                           "`tableSettings` still replace the default (see T6 in the migration map).",
                           risk="medium" if exists else "high", approval="yes")
            else:
                ledger.add("Table settings", f"{group}[{mid}].tableSettings", f"`{ts}`" + ("" if exists else " (missing)"),
                           "merged per table onto the 7.1.0 default",
                           "Diff the file against the module's 7.1.0 `table_settings.default.yaml`; keep only "
                           "real overrides and migrate renamed keys (see T5 in the migration map).",
                           risk="medium" if exists else "high", approval="yes")
    catalogs = ((cfg.get("data") or {}).get("modules") or {}).get("catalogs") or []
    if from_7_0:
        for cat in catalogs:
            if isinstance(cat, dict) and cat.get("tableSettings"):
                ledger.add("Catalogs", f"catalogs[{cat.get('id')}].tableSettings", f"`{cat['tableSettings']}`",
                           "enforced whitelist `tables:` / `variants:`",
                           "Rewrite the file to `tables:` (and `variants:`); 7.0.x ignored it, 7.1.0 generates "
                           "sources only for the listed tables.", risk="medium", approval="yes")


def check_deployment(cfg, ledger, from_7_0=True):
    targets = (cfg.get("deployment") or {}).get("targets") or []
    allowed_keys = dataform_target_keys()
    for idx, tgt in enumerate(targets):
        if not isinstance(tgt, dict):
            continue
        ttype = tgt.get("type")
        if ttype == "generic":
            ledger.add("Deployment", f"deployment.targets[{idx}].type", "`generic`", "`dataform` or `git`",
                       "Remove the target or replace it with a `git` target.", risk="high", approval="yes")
        if ttype != "dataform":
            continue
        extra = sorted(set(tgt) - allowed_keys)
        if extra:
            def fix(c, idx=idx, extra=extra):
                for k in extra:
                    c["deployment"]["targets"][idx].pop(k, None)
            ledger.add("Deployment", f"deployment.targets[{idx}]", ", ".join(f"`{k}`" for k in extra),
                       "unknown keys rejected", "Remove them (7.0.x accepted and ignored them).", fix=fix)
        settings = tgt.get("targetSettings") or {}
        if from_7_0 and "ignoredPaths" not in settings:
            ledger.add("Deployment", f"deployment.targets[{idx}].targetSettings.ignoredPaths", "absent",
                       "default `[definitions/custom]`",
                       "Deploy deletes workspace files the build does not produce, except under ignoredPaths. "
                       "Run `inspect-dataform` before deploying.", risk="high", approval="yes")


def check_examples(cfg, config_dir, ledger):
    example = find_example(config_dir)
    ex_cfg = load_yaml(example) if example else None
    if not isinstance(ex_cfg, dict):
        return
    used = {m.get("modulePath") for _, m in iter_modules(cfg)}
    shipped = {m.get("modulePath"): m.get("moduleId") for _, m in iter_modules(ex_cfg)}
    new_ids = sorted(str(mid) for path, mid in shipped.items() if path and path not in used)
    if new_ids:
        ledger.add("New modules", "data.modules", f"{len(new_ids)} shipped modules not configured",
                   "available in config.yaml.example",
                   "Optional: copy the ones you need from config.yaml.example: " + ", ".join(new_ids) + ".")
    builtins = builtin_namespaces(config_dir)
    for group, mod in iter_modules(cfg):
        path = mod.get("modulePath")
        if isinstance(path, str) and path.split(".", 1)[0] in builtins and path not in shipped:
            ledger.add("Modules", f"{group}[{mod.get('moduleId')}].modulePath", f"`{path}`",
                       "not in config.yaml.example",
                       "Check whether the module was renamed or removed; `validate` reports unresolved paths.",
                       risk="medium", approval="yes")


def custom_namespace_roots(cfg, config_dir):
    """(name, directory) of local custom namespaces: listed with `path`, or found under src/data_modules."""
    roots = {}
    raw = (cfg.get("data") or {}).get("namespaces")
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict) and entry.get("path") and not is_legacy_builtin_path(entry.get("name"), entry["path"]):
            roots[entry.get("name")] = (config_dir / str(entry["path"])).resolve()
    builtins = builtin_namespaces(config_dir)
    for _, mod in iter_modules(cfg):
        path = mod.get("modulePath")
        ns = path.split(".", 1)[0] if isinstance(path, str) and "." in path else None
        local = (config_dir / ".." / "src" / "data_modules" / str(ns)).resolve()
        if ns and ns not in builtins and ns not in roots and local.is_dir():
            roots[ns] = local
    return [(n, d) for n, d in sorted(roots.items(), key=lambda kv: str(kv[0])) if d.is_dir()]


def _legacy_partition_types(node, found):
    if isinstance(node, dict):
        ptype = node.get("partitionType")
        if isinstance(ptype, str) and ptype.upper() in LEGACY_PARTITION_TYPES:
            found.append(ptype)
        for value in node.values():
            _legacy_partition_types(value, found)
    elif isinstance(node, list):
        for value in node:
            _legacy_partition_types(value, found)
    return found


def check_table_settings_files(paths, ledger):
    """Legacy `partitionType: DATE|DATETIME|TIMESTAMP` in table settings files (auto-migrated with a warning)."""
    for path in paths:
        content = load_yaml(path) if path.is_file() else None
        legacy = _legacy_partition_types(content, [])
        if legacy:
            ledger.add("Table settings", os.path.relpath(path), f"{len(legacy)}x `partitionType: {legacy[0]}`",
                       "`partitionType: time` + `dataType`",
                       "Rewrite to `partitionType: time` with `dataType: DATE|DATETIME|TIMESTAMP` (the legacy "
                       "form still loads with a deprecation warning until 8.0).", risk="medium")


def check_custom_namespaces(cfg, config_dir, ledger):
    """Scans local custom namespaces for content that 7.1.0 rejects or deprecates."""
    ts_files = [(config_dir / m["tableSettings"]) for _, m in iter_modules(cfg) if m.get("tableSettings")]
    for ns, root in custom_namespace_roots(cfg, config_dir):
        def rel(p, root=root, ns=ns):
            return f"{ns}/{p.relative_to(root).as_posix()}"

        for manifest in sorted(root.rglob("manifest.yaml")):
            content = load_yaml(manifest)
            if not isinstance(content, dict):
                continue
            if "type" in content:
                ledger.add("Custom modules", rel(manifest), f"`type: {content['type']}`", "removed (ignored)",
                           "Delete `type:`; the module type comes from the folder name.")
            unknown = sorted(set(content) - manifest_keys() - {"type"})
            if unknown:
                ledger.add("Custom modules", rel(manifest), ", ".join(f"`{k}`" for k in unknown),
                           "unknown manifest keys rejected",
                           "Remove them; an invalid manifest is skipped and its module no longer resolves.",
                           risk="medium", approval="yes")
            builder = content.get("builder")
            if builder in LEGACY_BUILDER_ALIASES:
                ledger.add("Custom modules", rel(manifest), f"`builder: {builder}`",
                           f"`builder: {LEGACY_BUILDER_ALIASES[builder]}`",
                           "Switch the builder; for `flat_product` set `materializationType` on every table and "
                           "flatten its table settings (no `common`/`ecc`/`s4` wrapper).",
                           risk="medium", approval="yes")
            elif builder is None and (manifest.parent / "builder.py").is_file():
                ledger.add("Custom modules", rel(manifest.parent / "builder.py"), "local `builder.py`",
                           "`<ns>/builders/` + `builder: <plugin_id>`",
                           "Port the builder to the Plugin SDK (`from common.sdk import ...`); the local form is "
                           "deprecated.", risk="high", approval="yes")
            ts_files += sorted(manifest.parent.glob("table_settings*.yaml"))
        for py in sorted(root.rglob("*.py")):
            text = py.read_text(encoding="utf-8", errors="ignore")
            if py.name == "__init__.py":
                ledger.add("Custom modules", rel(py), "`__init__.py`", "no `__init__.py` in namespaces",
                           "Delete it (namespaces are PEP 420 packages that merge across roots).", risk="medium")
            if "common.registry" in text or "builder_registry" in text:
                ledger.add("Custom modules", rel(py), "`common.registry`", "removed",
                           "Port the builder to the Plugin SDK (`common.sdk`, `plugin_id`, `<ns>/builders/`).",
                           risk="high", approval="yes")
            elif re.search(r"^\s*(from|import)\s+common\.(builders|schemas)\b", text, re.M):
                ledger.add("Custom modules", rel(py), "internal `common.*` imports", "`from common.sdk import ...`",
                           "Import from `common.sdk` (stable Plugin SDK surface).", risk="medium")
        for src in sorted(p for ext in ("*.js", "*.sqlx") for p in root.rglob(ext)):
            text = src.read_text(encoding="utf-8", errors="ignore")
            bad = list(_find_legacy_get_filter_calls(text))
            if bad:
                fn, arg = bad[0]
                ledger.add("Custom modules", rel(src), f"`{fn}(ctx, cols, \"{arg}\")`",
                           "third argument = source type or options object",
                           f"Rewrite to `{fn}(ctx, cols, {{targetColumn: \"{arg}\"}})`; a string third argument "
                           "now throws unless it is `sap`, `sfdc` or `salesforce`.", risk="high", approval="yes")
            if src.suffix == ".js" and "definitions" in src.parts and BARE_PUBLISH_RE.search(text):
                ledger.add("Custom modules", rel(src), "bare `publish()` / `operate()`",
                           "`publisher.publish()` / `publisher.operate()`",
                           "Use `const publisher = require(\"includes/publisher.js\")`; bare calls compile but skip "
                           "blocking-assertion dependencies and Row-/Column-Level Security post-operations.",
                           risk="medium", approval="yes")
    check_table_settings_files(sorted(set(ts_files)), ledger)


def build_ledger(cfg, config_dir, from_version="7.0", target_version=None):
    target = target_version or installed_version(config_dir) or "7.1.0"
    from_7_0 = is_from_7_0(from_version)
    ledger = Ledger(target_label=target)
    if from_7_0:
        check_top_level(cfg, ledger)
        check_data_keys(cfg.get("data") or {}, ledger)
    check_namespaces(cfg, config_dir, ledger, target=target)
    check_modules(cfg, config_dir, ledger, from_7_0=from_7_0)
    check_deployment(cfg, ledger, from_7_0=from_7_0)
    check_examples(cfg, config_dir, ledger)
    check_custom_namespaces(cfg, config_dir, ledger)
    return ledger


def migrate(cfg, ledger):
    migrated = copy.deepcopy(cfg)
    for row in ledger.rows:
        if row["fix"]:
            row["fix"](migrated)
    return migrated


def core_validation(cfg, config_dir):
    """Errors from the core config loader for the given dict, or None when cortex is not importable."""
    try:
        from common.services.config_loader import ConfigLoader  # type: ignore
    except ImportError:
        return None
    try:
        _, errors = ConfigLoader.load_and_validate_dict(copy.deepcopy(cfg), config_dir=config_dir)
    except Exception as e:  # surface unexpected loader failures as a validation error
        return [f"Core config loader failed: {e}"]
    return list(errors or [])


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #


def action_plan(config_path, from_version="7.0"):
    cfg = load_yaml(config_path)
    if not isinstance(cfg, dict):
        print(f"[ERROR] Config not found or empty at {config_path}")
        return 1
    config_dir = pathlib.Path(os.path.abspath(config_path)).parent
    version = installed_version(config_dir)
    print(f"# Config upgrade plan for `{config_path}`\n")
    print(f"- Installed Cortex code (pyproject.toml): `{version or 'unknown'}`")
    if version and version.startswith("7.0"):
        print("- [WARN] The project still runs 7.0.x code: upgrade the code first, then re-run `plan` "
              "(core validation below uses the installed code).")
    ledger = build_ledger(cfg, config_dir, from_version=from_version, target_version=version)
    print(f"- Findings: {len(ledger.rows)} ({sum(1 for r in ledger.rows if r['fix'])} automatic with `apply`)\n")
    print(ledger.render())
    errors = core_validation(migrate(cfg, ledger), config_dir)
    print("\n## Core validation of the migrated config\n")
    if errors is None:
        print("[WARN] Cortex core package not importable - run via 'uv run' from the project root.")
    elif errors:
        for err in errors:
            print(f"- [ERROR] {err}")
    else:
        print("[PASS] The migrated config passes the core config loader.")
    return 0


def action_apply(config_path, output, force, from_version="7.0"):
    cfg = load_yaml(config_path)
    if not isinstance(cfg, dict):
        print(f"[ERROR] Config not found or empty at {config_path}")
        return 1
    out = pathlib.Path(output)
    # The input is the user's rollback point; replacing it is the user's decision, not the script's.
    if out.resolve() == pathlib.Path(config_path).resolve():
        print("[ERROR] --output must not be the --config file; write a new file and let the user replace it.")
        return 1
    if out.exists() and not force:
        print(f"[ERROR] {out} exists. Choose another --output or pass --force.")
        return 1
    config_dir = pathlib.Path(os.path.abspath(config_path)).parent
    if out.resolve().parent != config_dir:
        print("[WARN] --output is in another folder; relative paths (namespace `path`, `tableSettings`) "
              "resolve relative to the config file's folder.")
    ledger = build_ledger(cfg, config_dir, from_version=from_version)
    migrated = migrate(cfg, ledger)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        yaml.dump(migrated, f, sort_keys=False, default_flow_style=False, allow_unicode=True)
    applied = [r for r in ledger.rows if r["fix"]]
    print(f"[OK] Wrote {out} with {len(applied)} automatic change(s):")
    for r in applied:
        print(f"  - {r['key']}: {r['action']}")
    manual = [r for r in ledger.rows if not r["fix"] and r["approval"] == "yes"]
    for r in manual:
        print(f"  [TODO] {r['key']}: {r['action']}")
    return 0


def action_inspect_dataform(config_path, output_dir):
    try:
        from common.clients.dataform import DataformClient  # type: ignore
        from common.deployers.dataform.services.reconciler import DataformWorkspaceReconciler  # type: ignore
        from common.services.config_loader import ConfigLoader  # type: ignore
    except ImportError:
        print("[ERROR] Cortex core package not importable - run via 'uv run' from the project root.")
        return 1
    global_config, errors = ConfigLoader.load(pathlib.Path(config_path))
    if errors or global_config is None:
        print("[ERROR] The config does not load; run `plan` / `validate` first:")
        for err in errors:
            print(f"  - {err}")
        return 1
    out_dir = pathlib.Path(output_dir)
    if not out_dir.is_dir():
        print(f"[ERROR] Build output '{out_dir}' not found. Run `uv run cortex-build --config {config_path}` first.")
        return 1
    targets = [t for t in (global_config.deployment.targets if global_config.deployment else [])
               if t.enabled and t.type == "dataform"]
    if not targets:
        print("[INFO] No enabled dataform deployment target.")
        return 0
    client = DataformClient()
    for target in targets:
        s = target.target_settings
        print(f"\n# Dataform workspace {s.repository_project_id}/{s.repository_region}/"
              f"{s.repository_name}/{s.workspace_name}\n")
        if not client.has_workspace(project=s.repository_project_id, region=s.repository_region,
                                    repo=s.repository_name, workspace=s.workspace_name):
            print("[INFO] Workspace does not exist yet; deploy creates it. Nothing is deleted.")
            continue
        reconciler = DataformWorkspaceReconciler(client, ignored_paths=s.ignored_paths)
        remote_all, _ = reconciler.get_remote_files(
            project=s.repository_project_id, region=s.repository_region, repo=s.repository_name,
            workspace=s.workspace_name, ignored_paths=[])
        preserved = {f for f in remote_all if reconciler.is_ignored_path(f, s.ignored_paths)}
        remote = remote_all - preserved
        local = reconciler.discover_local_files(out_dir, ignored_paths=s.ignored_paths)
        settings_bytes = client.read_file(project=s.repository_project_id, region=s.repository_region,
                                          repo=s.repository_name, workspace=s.workspace_name,
                                          rel_path="workflow_settings.yaml") or b""
        built_by = "7.1.x" if b"defaultAssertionDataset" in settings_bytes else "7.0.x (or not built by Cortex)"
        print(f"- Deployed workspace was built by Cortex: {built_by}")
        print(f"- ignoredPaths: {list(s.ignored_paths)}\n")
        print("| Group | Files | Effect of `cortex-deploy` | Risk |")
        print("|:--|:--|:--|:--|")
        print(f"| Only in new build | {len(local - remote)} | uploaded | low |")
        print(f"| In both | {len(local & remote)} | overwritten when content differs | medium |")
        print(f"| Only in workspace | {len(remote - local)} | DELETED | high |")
        print(f"| Under ignoredPaths | {len(preserved)} | kept | low |")
        if remote - local:
            print("\nFiles deleted on deploy (move hand-written ones under ignoredPaths or into a custom namespace first):")
            for f in sorted(remote - local):
                print(f"  - {f}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Plan and apply a Cortex config upgrade (7.0.x -> 7.1.0 rules + generic checks).")
    parser.add_argument("--config", default="config/config.yaml",
                        help="Path to the active config file (default: config/config.yaml)")
    parser.add_argument("--from-version", default="7.0",
                        help="Source Cortex version (default: 7.0; 7.0.x runs 7.0->7.1 transition rules, >=7.1 runs generic checks only)")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("plan", help="Print the upgrade ledger (read-only)")
    p_apply = sub.add_parser("apply", help="Write a migrated copy of the config")
    p_apply.add_argument("--output", required=True, help="Path of the migrated config file")
    p_apply.add_argument("--force", action="store_true", help="Overwrite --output if it exists")
    p_insp = sub.add_parser("inspect-dataform", help="Compare the build output with the deployed workspace")
    p_insp.add_argument("--output-dir", default="dist", help="cortex-build output directory (default: dist)")

    # Accept --config and --from-version before or after the action, as configure_cortex.py does.
    args, extra = parser.parse_known_args()
    if extra:
        extra_parser = argparse.ArgumentParser(add_help=False)
        extra_parser.add_argument("--config")
        extra_parser.add_argument("--from-version")
        extra_args, unknown = extra_parser.parse_known_args(extra)
        if unknown:
            parser.error(f"unrecognized arguments: {' '.join(unknown)}")
        if extra_args.config is not None:
            args.config = extra_args.config
        if extra_args.from_version is not None:
            args.from_version = extra_args.from_version

    if args.action in ("plan", "apply") and not is_supported_v7_version(args.from_version):
        print(f"[ERROR] Unsupported --from-version '{args.from_version}': upgrade_cortex only supports Cortex >= 7.0.0.",
              file=sys.stderr)
        return 1
    if args.action == "plan":
        return action_plan(args.config, from_version=args.from_version)
    if args.action == "apply":
        return action_apply(args.config, args.output, args.force, from_version=args.from_version)
    return action_inspect_dataform(args.config, args.output_dir)


if __name__ == "__main__":
    sys.exit(main())
