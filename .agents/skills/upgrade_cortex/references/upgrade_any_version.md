# Any-Version Upgrades: Deriving the Migration from Git History

[config_upgrade_7_0_to_7_1.md](config_upgrade_7_0_to_7_1.md) is a verified map for one hop (7.0.0 / 7.0.1 / 7.0.2 → 7.1.0). For every other pair of versions, derive the changes from the git history of the Cortex package and record them in the same upgrade ledger (area, key / object, current, target, action, auto, risk, approval). Run every command from the project root (the folder that contains `config/` and `src/`). Git pathspecs are relative to the current folder, so the commands work whether the package is the repository root or a subfolder of it; `git show <ref>:<file>` resolves from the repository root unless the path starts with `./`, so always write `git show <ref>:./<file>`.

## 1. Choose the Path

| Source | Target | Path |
|:--|:--|:--|
| `< 7.0.0` (e.g. `6.x`) | any | **Unsupported.** Stop — `upgrade_cortex` only supports Cortex 7 (`>= 7.0.0`). |
| 7.0.0, 7.0.1, 7.0.2 | 7.1.0 | Fast path: the map and `upgrade_config.py`. Nothing to derive. |
| 7.0.0, 7.0.1, 7.0.2 | later than 7.1.0 | Fast path up to 7.1.0, plus the git-derived delta from the 7.1.0 ref to the target. Without a 7.1.0 ref, derive source → target and use the map as a checklist. |
| 7.0.3 to 7.0.6 | 7.1.x | Git-derived delta, checked against the map (section 5). |
| 7.1.0 or later | any later version | Git-derived delta only. |
| `>= 7.0.0` | an older `>= 7.0.0` version | Downgrade (section 6). |

In every case `upgrade_config.py plan` (core validation of the migrated copy against the installed target code) and `inspect-dataform` (comparison of the new build with the deployed workspace) still apply, because both use the installed code. Pass `--from-version <source_version>` (e.g. `--from-version 7.1.0`) when the source is `7.1.0` or later so 7.0.x-only transition rows are skipped and only generic validation, namespace/manifest/SDK checks and `config.yaml.example` diffs run. The other `plan` rows encode the 7.0.x → 7.1.0 rules: treat them as valid only when upgrading from 7.0.x and as long as the derived delta does not change them.

## 2. Detect the Versions

**Source** (first match wins; confirm with the user):
1. `version` in `pyproject.toml` of the installation being upgraded (package name `cortex`). Read it before the new code replaces it, or later with `git show <from_ref>:./pyproject.toml`.
2. The git tag of the user's checkout: `git describe --tags --abbrev=0` (fails when no tag is an ancestor, e.g. a release cut from a side branch).
3. The deployed Dataform workspace: `upgrade_config.py inspect-dataform` tells 7.0.x from 7.1.x builds only.
4. Ask the user.

Version numbers are not unique during development (`pyproject.toml` said `7.0.0` months before the 7.0.0 release, and pre-releases read `7.1.0.devN`), so always confirm the resolved commit.

**Target:** the tag or branch the user names; by default the current checkout (`git rev-parse HEAD` and the `version` in its `pyproject.toml`).

## 3. Resolve Versions to Git Refs

```bash
git fetch --tags origin                       # only when a remote exists and the user agrees to network access
git tag --list
git branch -a --list '*release*'
git show <ref>:./pyproject.toml | grep '^version'
```
1. Use the exact version tag when it exists (e.g. `7.0.2`).
2. Otherwise use the release branch: `git log <release_branch> --format='%h %as %s' -G'^version = "<version>"' -- pyproject.toml` lists the commit that set the version and the commit that replaced it. The release state is the parent of the replacing commit (`<replacing_commit>^`), or the branch tip when the version is still current. In the Cortex repository, 7.0.1 resolves this way on `release/7.0.x` (the commit that replaced `7.0.1` has the 7.0.1 version commit as its parent) and 7.0.6 is the tip of `release/7.0.x`.
3. When the user's checkout carries its own commits, `git merge-base HEAD <to_ref>` returns the upstream commit it is based on. For a checkout of a release branch this is the branch point, not the release itself, so prefer the tag or release-branch ref when the version is known.

Record `<from_ref>` and `<to_ref>` in the ledger header.

## 4. Derive the Changes

Compare trees with `git diff <from_ref> <to_ref>`. A plain `git log <from_ref>..<to_ref>` can list changes the source already has, because releases may be cut from side branches (the `7.0.2` tag is not an ancestor of `main`); `--cherry-pick --right-only` drops commits whose patch is already on the source side:
```bash
git diff --stat <from_ref> <to_ref> -- <paths>
git diff <from_ref> <to_ref> -- <paths>
git log --cherry-pick --right-only --no-merges --format='%h %as %s' <from_ref>...<to_ref> -- <paths>
```

| Ledger area | `<paths>` | What to look for | Map section |
|:--|:--|:--|:--|
| Config keys | `config/config.yaml.example` `src/common/schemas/config_schema.py` `src/common/schemas/security_schema.py` `src/common/schemas/gemini_schema.py` `src/common/schemas/agent_settings_schema.py` `src/common/services/config_loader.py` `src/common/services/config_validator.py` | Added, renamed or removed fields; changed defaults (`= <default>`); new validators; `extra=` changes; `warn_deprecated(` calls. The example keeps optional sections commented out, so read the text diff, not only the parsed YAML. | 2 |
| Namespaces | `src/common/utils/namespace_discovery.py` `src/common/utils/id_utils.py` `pyproject.toml` (`cortex.namespaces` entry points) | Resolution and allowlist rules, reserved names, built-in namespace list. | 2 |
| Table settings | `src/common/schemas/table_settings_schema.py` `src/common/schemas/partitioning.py` `src/common/schemas/clustering.py` `src/common/schemas/assertion_schema.py` `src/common/schemas/sap_schemas.py` `src/data_modules/cortex/schemas/` | New strictness, renamed keys, merge or replace semantics, partition and cluster rules. | 3 |
| Custom modules and SDK | `src/common/schemas/manifest_schema.py` `src/common/schemas/annotation_schema.py` `src/common/sdk.py` `docs/plugin_sdk.md` `src/common/services/builder_resolver.py` `src/dataform_includes/` `src/data_modules/cortex/includes/` | Manifest keys, builder names and aliases, SDK imports, include signatures. | 4 |
| Shipped modules | `'src/data_modules/*manifest.yaml'` with `git diff --name-status -M --diff-filter=ADR` (A = added, D = removed, R = renamed); `'src/data_modules/*table_settings.default.yaml'`; the `annotations/*.yaml` of every enabled shipped product | Removed or renamed modules; new defaults and assertions; paired `-`/`+` `- name:` lines in annotations are renamed or removed columns (breaking for downstream views and BI models). | 5 |
| Deployed artefacts and CLIs | `pyproject.toml` (`[project.scripts]`) `src/tools/` `src/common/deployers/` `src/common/services/gcp_environment_checker.py` `src/common/services/dataform_workspace_builder.py` | Renamed or removed CLIs and flags, new datasets, workspace reconciliation, generated files. | 5 |

Turn each finding into one ledger row and put the commit hash (or `file:line` at the target) in the action text. Read the release notes for context (`CHANGELOG.md` links to them). Then check the derived rows against the target code: apply them to a copy of the config and run `upgrade_config.py plan` and `configure_cortex.py validate` on it.

## 5. Combine with the 7.0.x → 7.1.0 Map

- **Source 7.0.3 to 7.0.6, target 7.1.x:** start from the map and drop every row whose change the source already has: `git show <from_ref>:./<file>` already contains it, or `git diff <from_ref> <to_ref> -- <file>` no longer shows it. The known case is the table settings schema of 7.0.3 to 7.0.6 (flat BDC product settings, `source.sapTableName`, optional `target`). Add the derived rows the map does not list.
- **Target later than 7.1.0:** the map for the first hop, then the delta `<7.1.0_ref>` → `<to_ref>` as extra rows. Where the delta changes a rule the map or `upgrade_config.py plan` relies on, the delta wins; note it in the row.
- **Source 7.1.0 or later:** derived rows only.

## 6. Downgrades

A downgrade is a target version lower than the source, or `git merge-base --is-ancestor <to_ref> <from_ref>` succeeding. Warn the user and require explicit approval for the downgrade itself and for every row.
- Remove the config keys and sections the target does not know (the target rejects unknown keys); the derived diff read in reverse lists them.
- Older code does not remove what newer code deployed: list datasets (e.g. `dataform_assertions`), Row Access Policies, Policy Tags and Conversational Analytics agents as manual cleanup rows.
- `cortex-deploy` of the older build deletes the workspace files that build does not produce: run `inspect-dataform` with the older build output.
- Do not use `upgrade_config.py apply`: its automatic changes move a config towards 7.1.0.

## 7. No Git History

For installs without the Cortex git history (e.g. an unpacked release):
- Before the new code replaces the old one, keep a copy of the old `config/config.yaml.example` and `src/common/schemas/`, then compare: `diff -u <old_copy>/config/config.yaml.example config/config.yaml.example` and `diff -ru <old_copy>/src/common/schemas src/common/schemas`.
- When the old code is gone: release notes, the target's core validation (`upgrade_config.py plan`, `configure_cortex.py validate`) and `inspect-dataform`.
- Write the evidence into each row (`example diff`, `schema diff`, `release notes`, `validator`) and state in the ledger header that git history was not available, so the user knows the ledger may be incomplete.
