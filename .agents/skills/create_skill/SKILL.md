---
name: create_skill
description: Scaffolds new Cortex agent skills or custom organizational overrides in a skill's custom/ folder, and validates all skills with the shipped validator. Use when the user wants to add a skill, add company-specific rules to an existing skill, or check skill consistency.
---

# Create Cortex Developer Skill

## Overview
This skill provides the workflow for scaffolding net-new custom skills or authoring custom organizational override rules in `custom/`.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/create_skill/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Scaffolding Workflow

### Step 1: Overlap & Need Evaluation
Evaluate if existing skills cover the task before creating a new skill. Prefer a `custom/` override of an existing skill when only conventions differ. See [authoring_best_practices.md](references/authoring_best_practices.md).

### Step 2: Scaffold Skill Structure
Use the scaffolding script:
```bash
# Scaffold a new skill (creates SKILL.md, custom/.keep, assets/ and references/ by default)
uv run python .agents/skills/create_skill/scripts/scaffold_skill.py <new_skill_name> --description "<what the skill does and when to use it>"

# Or scaffold a custom instruction override for an existing skill (written to .agents/skills/<existing_skill_name>/custom/)
uv run python .agents/skills/create_skill/scripts/scaffold_skill.py --custom-for <existing_skill_name> [--custom-filename <file_name>.md]
```

| Flag | Purpose |
| :--- | :--- |
| `--description`, `-d` | Frontmatter description (under 1024 characters). |
| `--with-scripts` | Also create a `scripts/` directory. |
| `--no-assets` | Skip creating `assets/`. |
| `--no-references` | Skip creating `references/`. |
| `--target-dir`, `-t` | Base skills directory (defaults to `.agents/skills`). |
| `--custom-for <skill>` | Create a custom override file for an existing skill instead of a new skill. |
| `--custom-filename <file>` | Override file name (default `custom_instructions.md`; used with `--custom-for`). |

### Step 3: Author Mandatory Instructions & Templates
When authoring the new skill, you MUST follow [skill_template.md](assets/skill_template.md), the layout in [skill_anatomy_guide.md](references/skill_anatomy_guide.md) and [authoring_best_practices.md](references/authoring_best_practices.md):
* Enforce frontmatter with `name: <snake_case_name>` matching directory.
* Include mandatory `Step 0: Check for Custom Organizational Overrides`.
* Ensure every directory has `custom/.keep`.

### Step 4: Validate Anatomy
Run the validator shipped with this skill. It checks every skill, including the new one, and must end with `PASSED`:
```bash
uv run python .agents/skills/create_skill/scripts/validate_skills.py
```
It checks:
* **Per skill:** snake_case folder, frontmatter (`name` matches the folder, `description` of at most 1024 characters with a "Use when ..." clause, valid YAML), `custom/.keep`, the Step 0 heading, SKILL.md links, and leftover placeholder markers.
* **Across skills:** links in nested files, orphan files in `assets/`, `references/` and `scripts/`, `cortex-metadata` calls without `--module-id` / `--table`, one `.agents/AGENTS.md` slash command per skill named `/<skill-name-in-kebab-case>`, and CLI drift (every documented flag and subcommand of a skill script exists in that script).
* **Optional:** `--check-cortex-cli` also checks the documented flags of the `cortex-*` core CLIs against their `--help` output (runs `uv run cortex-... --help` in the project root).

Fix every `[ERROR]` and re-run until it passes.

### Step 5: Creation Report (MANDATORY)
Produce a structured creation report following [skill_creation_report_template.md](assets/skill_creation_report_template.md).
