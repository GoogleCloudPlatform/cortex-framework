---
name: <skill_name_snake_case_matching_directory>
description: <What the skill accomplishes, under 1024 characters, ending with a 'Use when ...' clause that says when an agent should invoke it.>
---

# <Skill Title>

## Overview
<Brief 1-2 sentence summary of what this skill accomplishes and its role in the overall development workflow.>

**CRITICAL OPERATIONAL RULE:** <State any mandatory constraints, zero-trust boundaries, or mandatory execution requirements.>

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/<skill_name_snake_case_matching_directory>/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Workflow Steps

### Step 1: Planning and Requirements Gathering

1. **Understand Intent:** Clarify the user request and confirm requirements before making modifications.
2. **Surface Assumptions:** Explicitly list any assumptions regarding inputs, configurations, dependencies, or environment targets.
3. **Propose Plan:** Detail the intended changes, files to modify/create, and validation checks.

### Step 2: Implementation / Execution

1. **Execute Task:** Follow the defined procedure and domain styling guidelines.
2. **Isolate Changes:** Respect module boundaries and project isolation rules.

### Step 3: Automated Validation & Quality Gate

1. **Verify Integrity:** Run automated validation suites, linters, and verification checks.
2. **Status Reporting:** Record validation outcomes into a Pass/Fail ledger.

---

## References & Assets

- Refer to [<guidelines>.md](references/<guidelines>.md) for conventions, specifications, and rules.
- Use template [<report_template>.md](assets/<report_template>.md) for generating summary reports.
