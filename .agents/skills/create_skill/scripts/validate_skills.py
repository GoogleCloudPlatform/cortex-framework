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

"""Validates every agent skill in the skills directory (default: the folder that contains create_skill).

Checks per skill: snake_case directory, frontmatter (name matches directory, description <= 1024 chars
and says when to use the skill), custom/.keep, mandatory Step 0 heading, SKILL.md links, TODO placeholders.
Cross-skill checks: links in nested markdown files, orphan files in assets/ references/ scripts/,
cortex-metadata calls that do not use --module-id / --table, AGENTS.md slash commands (one per skill,
named after the skill in kebab-case), and CLI drift: flags and subcommands documented for the
skills' own scripts must exist in those scripts.

Optional: --check-cortex-cli also runs `uv run cortex-<tool> [<subcommand>] --help` in the project
root and checks that every documented `--flag` of the core CLIs exists.

Usage:
    uv run python .agents/skills/create_skill/scripts/validate_skills.py [--skills-dir <path>]
        [--check-cortex-cli [--project-root <path>]]

Standard library only. Exit code 1 if any error is found.
"""

import argparse
import os
import re
import subprocess
import sys

# scripts/ -> create_skill/ -> skills/
SKILLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
MAX_DESCRIPTION_LENGTH = 1024
STEP_ZERO_HEADING = "Step 0: Check for Custom Organizational Overrides"
# Descriptions drive routing, so they must say when to use the skill (finding S-02).
WHEN_CLAUSE_RE = re.compile(r"\bUse (?:when|after|before|for|to)\b")

def parse_frontmatter(content):
    """Extract and parse YAML frontmatter block at the top of a markdown file."""
    match = re.match(r"^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*\r?\n", content)
    if not match:
        return None

    result = {}
    last_key = None
    for line in match.group(1).splitlines():
        if line[:1] in (' ', '\t') and last_key:  # folded continuation line
            result[last_key] = f"{result[last_key]} {line.strip()}".strip()
            continue
        if ':' not in line:
            continue
        key, val = line.split(':', 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        if key:
            result[key] = val
            last_key = key
    return result

def extract_markdown_links(content):
    """Extracts all relative markdown links (e.g., [text](path)) from content."""
    # Matches [text](path) where path does not start with http/https/ftp
    links = re.findall(r"\[[^\]]+\]\(((?!https?://|ftp://|mailto:)[^\)]+)\)", content)
    return [link.split('#')[0] for link in links if link] # Remove anchor hashes

def validate_skill(dir_name, known_skills):
    """Validates a single skill directory."""
    errors = []
    warnings = []

    skill_dir = os.path.join(SKILLS_DIR, dir_name)
    skill_md_path = os.path.join(skill_dir, 'SKILL.md')

    # 1. SKILL.md Existence
    if not os.path.exists(skill_md_path):
        errors.append("Missing SKILL.md")
        return errors, warnings

    with open(skill_md_path, encoding='utf-8') as f:
        content = f.read()

    # Anatomy: snake_case directory, custom/.keep, mandatory Step 0
    if dir_name != dir_name.lower().replace('-', '_'):
        errors.append(f"Directory name '{dir_name}' must be snake_case")
    if not os.path.isfile(os.path.join(skill_dir, 'custom', '.keep')):
        errors.append("Missing custom/.keep")
    if STEP_ZERO_HEADING not in content:
        errors.append(f"Missing mandatory heading '{STEP_ZERO_HEADING}'")
    else:
        # Section order (finding S-03): frontmatter -> H1 -> ## Overview -> ## Step 0 -> rest
        h1 = re.search(r"^# \S", content, re.M)
        overview = re.search(r"^## Overview\b", content, re.M)
        step0 = re.search(rf"^## {re.escape(STEP_ZERO_HEADING)}", content, re.M)
        if not (h1 and overview and step0 and h1.start() < overview.start() < step0.start()):
            errors.append("Section order must be: H1 title, '## Overview', then '## Step 0: ...' (as a level-2 heading)")

    # 2. YAML Frontmatter check
    fm = parse_frontmatter(content)
    if not fm:
        errors.append("Missing or malformed YAML frontmatter (expected --- block at the top of SKILL.md)")
        return errors, warnings

    # 3. Required name field
    name = fm.get('name')
    if not name:
        errors.append("Frontmatter missing required field: 'name'")
    else:
        if name != dir_name:
            errors.append(f"Frontmatter name '{name}' does not match directory name '{dir_name}'")

    # 4. Required description field and length check
    description = fm.get('description')
    if not description:
        errors.append("Frontmatter missing required field: 'description'")
    elif len(description) > MAX_DESCRIPTION_LENGTH:
        errors.append(
            f"Description is {len(description)} chars - exceeds the limit of {MAX_DESCRIPTION_LENGTH} chars"
        )
    elif not WHEN_CLAUSE_RE.search(description):
        errors.append("Description must say when to use the skill (e.g. 'Use when ...')")
    raw_desc = re.search(r"^description:[ \t]*(.*)$", content, re.M)
    if raw_desc and raw_desc.group(1)[:1] not in ('"', "'", '>', '|') and ': ' in raw_desc.group(1):
        errors.append("Unquoted description contains ': ', which is invalid YAML - rephrase or quote it")

    # 5. Placeholder check (TODOs)
    if 'TODO' in content:
        warnings.append("SKILL.md contains 'TODO' placeholder")

    # 6. Link and reference integrity checks
    # Find and check all files in references/
    references_dir = os.path.join(skill_dir, 'references')

    # Extract and validate links inside SKILL.md
    links = extract_markdown_links(content)
    for link in links:
        # Check if link is pointing to references/
        target_path = os.path.abspath(os.path.join(skill_dir, link))
        if not os.path.exists(target_path):
            errors.append(f"Broken reference link in SKILL.md: '{link}' (file not found)")
        elif os.path.isdir(target_path):
            errors.append(f"Link in SKILL.md: '{link}' points to a directory instead of a file")

    # Check reference files if references directory exists
    if os.path.exists(references_dir) and os.path.isdir(references_dir):
        for ref_file in os.listdir(references_dir):
            ref_path = os.path.join(references_dir, ref_file)
            if os.path.isfile(ref_path):
                with open(ref_path, encoding='utf-8') as rf:
                    ref_content = rf.read()

                if 'TODO' in ref_content:
                    warnings.append(f"Reference file '{ref_file}' contains 'TODO' placeholder")

                # Check links inside the reference file
                ref_links = extract_markdown_links(ref_content)
                for link in ref_links:
                    target_path = os.path.abspath(os.path.join(references_dir, link))
                    if not os.path.exists(target_path):
                        errors.append(f"Broken link in '{ref_file}': '{link}' (file not found)")

    return errors, warnings

SUPPORT_DIRS = ('assets', 'references', 'scripts')
IGNORED_NAMES = {'.keep', '.DS_Store'}


def _support_files():
    """Yields (skill, absolute path) for every file under a skill's assets/, references/ or scripts/."""
    for skill in sorted(os.listdir(SKILLS_DIR)):
        for sub in SUPPORT_DIRS:
            base = os.path.join(SKILLS_DIR, skill, sub)
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d != '__pycache__']
                for fn in filenames:
                    if fn in IGNORED_NAMES or fn.endswith('.pyc'):
                        continue
                    yield skill, os.path.abspath(os.path.join(dirpath, fn))


def _text_files():
    """Yields every markdown / python file under .agents/ (custom/ folders excluded)."""
    agents_dir = os.path.dirname(SKILLS_DIR)
    for dirpath, dirnames, filenames in os.walk(agents_dir):
        dirnames[:] = [d for d in dirnames if d not in ('custom', '__pycache__')]
        for fn in filenames:
            if fn.endswith(('.md', '.py')):
                yield os.path.abspath(os.path.join(dirpath, fn))


def check_orphans_and_links():
    """Every support file must be referenced; relative links in nested markdown files must resolve."""
    errors = []
    referenced = set()
    corpus = []
    for path in _text_files():
        with open(path, encoding='utf-8') as f:
            content = f.read()
        corpus.append((path, content))
        if not path.endswith('.md'):
            continue
        is_skill_md = os.path.basename(path) == 'SKILL.md' and os.path.dirname(os.path.dirname(path)) == SKILLS_DIR
        for link in extract_markdown_links(content):
            link = link.strip()
            if not link or link.startswith('file:') or any(ch in link for ch in '<[ '):
                continue  # placeholders in templates, e.g. (<path>) or (file:///[PATH])
            target = os.path.abspath(os.path.join(os.path.dirname(path), link))
            if os.path.exists(target):
                referenced.add(target)
            elif not is_skill_md:  # SKILL.md links are reported per skill by validate_skill()
                errors.append(f"Broken link in '{os.path.relpath(path, SKILLS_DIR)}': '{link}'")

    # cortex-metadata IDs must be passed as --module-id / --table (decision D-04)
    cli_re = re.compile(r"cortex-metadata (?:show|erd|fetch|lineage|list|search|clear) --config [^\s`]+ (?!-)[^\s`\"]|cortex-metadata [^`\n]* -[mt] ")
    for path, content in corpus:
        if path.endswith('.md'):
            for i, line in enumerate(content.splitlines(), 1):
                if cli_re.search(line):
                    errors.append(f"Positional or short-flag cortex-metadata call in '{os.path.relpath(path, SKILLS_DIR)}:{i}' (use --module-id / --table)")

    for skill, path in _support_files():
        if path in referenced:
            continue
        skill_dir = os.path.join(SKILLS_DIR, skill)
        rel_in_skill = os.path.relpath(path, skill_dir)
        mentions = (f".agents/skills/{skill}/{rel_in_skill}", f"{skill}/{rel_in_skill}")
        if any(p != path and any(m in c for m in mentions) for p, c in corpus):
            continue
        # Relative mention inside its own skill, e.g. `scripts/foo.py` in the skill's SKILL.md
        if any(p != path and p.startswith(skill_dir + os.sep) and rel_in_skill in c for p, c in corpus):
            continue
        errors.append(f"Orphan file (not referenced anywhere): '{skill}/{rel_in_skill}'")
    return errors


def kebab(name):
    """snake_case skill name -> kebab-case slash command."""
    return name.replace('_', '-')


def _is_gated_skill(skill):
    """Returns True when a skill's SKILL.md frontmatter declares `gated: true`."""
    skill_md = os.path.join(SKILLS_DIR, skill, 'SKILL.md')
    if not os.path.isfile(skill_md):
        return False
    with open(skill_md, encoding='utf-8') as f:
        fm = parse_frontmatter(f.read()) or {}
    return str(fm.get('gated', '')).lower() == 'true'


def check_slash_commands(skill_dirs):
    """AGENTS.md must map exactly one `/kebab-name` command to every public skill (finding S-01).

    Reference skills (loaded by other skills, not run as a task) use `—` instead of a command.
    Gated skills (`gated: true` in frontmatter) must not be listed in public AGENTS.md.
    """
    agents_md = os.path.join(os.path.dirname(SKILLS_DIR), 'AGENTS.md')
    if not os.path.isfile(agents_md):
        return []
    with open(agents_md, encoding='utf-8') as f:
        content = f.read()
    gated_skills = {s for s in skill_dirs if _is_gated_skill(s)}
    errors = []
    rows = re.findall(
        r"^\|\s*(`/[^`]+`|—)\s*\|\s*\[[^\]]*\]\(skills/([^/)]+)/SKILL\.md\)", content, re.M
    )
    seen = {}
    for command, skill in rows:
        command = command.strip('`')
        if skill not in skill_dirs:
            errors.append(f"AGENTS.md command '{command}' links to unknown skill '{skill}'")
        elif skill in gated_skills:
            errors.append(f"AGENTS.md must not list gated skill '{skill}'")
        elif command != '—' and command != f"/{kebab(skill)}":
            errors.append(f"AGENTS.md command '{command}' must be '/{kebab(skill)}' (the skill name in kebab-case)")
        seen[skill] = seen.get(skill, 0) + 1
    for skill in skill_dirs:
        if skill in gated_skills:
            continue
        if seen.get(skill, 0) != 1:
            errors.append(
                f"AGENTS.md must have exactly one row (slash command or `—`) for '{skill}' "
                f"(found {seen.get(skill, 0)})"
            )
    return errors


SCRIPT_CALL_RE = re.compile(r"uv run python \.agents/skills/([a-z0-9_]+)/scripts/([a-z0-9_]+\.py)([^`\n|#]*)")
FLAG_RE = re.compile(r"(?<![\w<\[-])(--?[A-Za-z][\w-]*)")
BARE_WORD_RE = re.compile(r"^[a-z][a-z0-9-]*$")


def _script_interface(path):
    """Returns (flags, subcommands) declared in an argparse script (string literals, no import)."""
    with open(path, encoding='utf-8') as f:
        src = f.read()
    flags = set(re.findall(r"[\"'](--?[A-Za-z][\w-]*)[\"']", src)) | {'-h', '--help'}
    subcommands = set(re.findall(r"add_parser\(\s*[\"']([\w-]+)[\"']", src))
    return flags, subcommands


def _doc_calls(pattern):
    """Yields (relative doc path, line number, match) for a regex over all markdown files."""
    for path in _text_files():
        if not path.endswith('.md'):
            continue
        with open(path, encoding='utf-8') as f:
            for i, line in enumerate(f, 1):
                for m in pattern.finditer(line):
                    yield os.path.relpath(path, SKILLS_DIR), i, m


def check_script_cli_drift():
    """Flags and subcommands documented for the skills' own scripts must exist in the script."""
    errors = []
    cache = {}
    for rel, line_no, m in _doc_calls(SCRIPT_CALL_RE):
        skill, script, args = m.group(1), m.group(2), m.group(3)
        path = os.path.join(SKILLS_DIR, skill, 'scripts', script)
        where = f"'{rel}:{line_no}'"
        if not os.path.isfile(path):
            errors.append(f"Documented script not found in {where}: {skill}/scripts/{script}")
            continue
        if path not in cache:
            cache[path] = _script_interface(path)
        flags, subcommands = cache[path]
        for flag in FLAG_RE.findall(args):
            if flag not in flags:
                errors.append(f"Unknown flag '{flag}' for {script} in {where}")
        if subcommands:
            words = [t for t in args.split() if BARE_WORD_RE.match(t)]
            if words and not any(w in subcommands for w in words):
                errors.append(f"No known subcommand ({', '.join(sorted(subcommands))}) for {script} in {where}")
    return errors


CORTEX_CALL_RE = re.compile(r"uv run (cortex-[a-z-]+)((?: [^`\n|#]*)?)")


def check_cortex_cli_drift(project_root):
    """Documented `--flags` of the core cortex-* CLIs must appear in their --help output."""
    errors = []
    help_cache = {}
    for rel, line_no, m in _doc_calls(CORTEX_CALL_RE):
        tool, args = m.group(1), m.group(2)
        tokens = args.split()
        sub = tokens[0] if tool == 'cortex-metadata' and tokens and BARE_WORD_RE.match(tokens[0]) else None
        key = (tool, sub)
        if key not in help_cache:
            cmd = ['uv', 'run', tool] + ([sub] if sub else []) + ['--help']
            try:
                proc = subprocess.run(cmd, cwd=project_root, capture_output=True, text=True, timeout=120)
                help_cache[key] = proc.stdout if proc.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired):
                help_cache[key] = None
            if help_cache[key] is None:
                errors.append(f"Could not run '{' '.join(cmd)}' in {project_root} (documented in '{rel}:{line_no}')")
        help_text = help_cache[key]
        if help_text is None:
            continue
        for flag in FLAG_RE.findall(args):
            if not re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text):
                errors.append(f"Unknown flag '{flag}' for '{tool}{' ' + sub if sub else ''}' in '{rel}:{line_no}'")
    return errors


def main():
    global SKILLS_DIR
    parser = argparse.ArgumentParser(description="Validate agent skills.")
    parser.add_argument("--skills-dir", default=SKILLS_DIR,
                        help="Skills directory to validate (default: %(default)s)")
    parser.add_argument("--check-cortex-cli", action="store_true",
                        help="Also check documented cortex-* CLI flags against their --help output")
    parser.add_argument("--project-root", default=None,
                        help="Where to run the cortex-* CLIs (default: the folder that contains .agents/)")
    args = parser.parse_args()
    SKILLS_DIR = os.path.abspath(args.skills_dir)
    if not os.path.exists(SKILLS_DIR):
        print(f"[ERROR] Skills directory not found at {SKILLS_DIR}", file=sys.stderr)
        sys.exit(1)

    skill_dirs = sorted([
        d for d in os.listdir(SKILLS_DIR)
        if os.path.isdir(os.path.join(SKILLS_DIR, d))
    ])

    known_skills = set(skill_dirs)

    total_errors = 0
    total_warnings = 0

    print(f"Validating {len(skill_dirs)} skills in {SKILLS_DIR}\n")

    for dir_name in skill_dirs:
        errors, warnings = validate_skill(dir_name, known_skills)
        total_errors += len(errors)
        total_warnings += len(warnings)

        if not errors and not warnings:
            print(f"  [OK]    {dir_name}")
        else:
            print(f"  {'[ERROR]' if errors else '[WARN] '} {dir_name}")
            for msg in errors:
                print(f"          [ERROR] {msg}")
            for msg in warnings:
                print(f"          [WARN]  {msg}")

    checks = [
        ("cross-skill checks (nested links, orphan files, cortex-metadata flags)", check_orphans_and_links),
        ("slash commands in AGENTS.md", lambda: check_slash_commands(known_skills)),
        ("CLI drift (skill scripts)", check_script_cli_drift),
    ]
    if args.check_cortex_cli:
        project_root = os.path.abspath(args.project_root or os.path.dirname(os.path.dirname(SKILLS_DIR)))
        checks.append(("CLI drift (cortex-* core CLIs)", lambda: check_cortex_cli_drift(project_root)))
    for label, check in checks:
        global_errors = check()
        if global_errors:
            print(f"\n  [ERROR] {label}")
            for msg in global_errors:
                print(f"          [ERROR] {msg}")
        else:
            print(f"\n  [OK]    {label}")
        total_errors += len(global_errors)

    status = "FAILED" if total_errors > 0 else "PASSED WITH WARNINGS" if total_warnings > 0 else "PASSED"
    print(f"\n{len(skill_dirs)} skills checked - {total_errors} error(s), {total_warnings} warning(s) - {status}")

    if total_errors > 0:
        sys.exit(1)

if __name__ == '__main__':
    main()
