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

"""test_dataform_definition_integrity.py

Validates static JavaScript definition conventions across Cortex data modules:
- Validates that tables and operations in the namespaces shipped with the framework are
  declared through `publisher.publish(...)` / `publisher.operate(...)` from
  `includes/publisher.js` rather than Dataform's bare `publish(...)` / `operate(...)`,
  so blocking assertion dependencies are injected at compile time.
- Validates that shipped namespaces contain no `.sqlx` files, since SQLX files bypass
  `includes/publisher.js` compile-time hooks entirely.
- Validates that definitions pass the result of `publish_config.getPublishConfig(...)`
  unchanged and do not override its `name` (e.g. `{ ...publishConfig, name: "X" }`).
"""

import pathlib
import re

import pytest

# Namespaces under src/data_modules that ship with the framework. Customer namespaces are
# deliberately out of scope: what they publish in their own definitions is their concern.
_SHIPPED_NAMESPACES = ("cortex", "cortex_v6_compatibility", "cortex_samples")

# JavaScript comments and string/template literals. Strings are matched only so that a
# `//` or `/*` inside them (SQL hints, URLs) is not mistaken for a comment. Code inside a
# template interpolation `${...}` is treated as string content and therefore not linted.
_JS_COMMENT_OR_STRING = re.compile(
    r"""
    (?P<comment>/\*.*?\*/|//[^\n]*)
    |(?P<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)
    """,
    re.DOTALL | re.VERBOSE,
)

# Dataform's own publish(...) and operate(...), including global.publish(...) /
# global.operate(...) spellings, in any position (statement, return, assignment).
# A preceding identifier character or `.` means a member access such as
# publisher.publish(...) / publisher.operate(...) and is not a bare call.
_BARE_PUBLISH_CALL = re.compile(r"(?<![\w.$])(?:global(?:This)?\s*\.\s*)?publish\s*\(")
_BARE_OPERATE_CALL = re.compile(r"(?<![\w.$])(?:global(?:This)?\s*\.\s*)?operate\s*\(")
_PUBLISHER_PUBLISH_CALL = re.compile(r"(?<![\w.$])publisher\s*\.\s*publish\s*\(")
_PUBLISHER_OPERATE_CALL = re.compile(r"(?<![\w.$])publisher\s*\.\s*operate\s*\(")
# An object spread of publishConfig that also sets `name`, e.g.
# publisher.publish("x", { ...publishConfig, name: "X" }). getPublishConfig() derives the
# published name from tableConfig.tableName and registers declarative assertions against
# it, so overriding the name ignores user tableName settings and breaks assertion refs.
_PUBLISH_CONFIG_NAME_OVERRIDE = re.compile(
    r"\{\s*\.\.\.\s*publishConfig\b[^{}]*?(?<![\w$])name\s*:", re.DOTALL
)
_PUBLISHER_REQUIRE = re.compile(
    r"""^\s*const\s+publisher\s*=\s*require\(\s*["']includes/publisher\.js["']\s*\)\s*;?\s*$""",
    re.MULTILINE,
)


def _blank_js_comments(content: str) -> str:
    """Replaces JavaScript comments with newlines so line numbers are preserved.

    String and template literals are returned unchanged.
    """

    def _replace(match: re.Match[str]) -> str:
        if match.group("comment") is None:
            return match.group(0)
        return "\n" * match.group(0).count("\n")

    return _JS_COMMENT_OR_STRING.sub(_replace, content)


def _lint_js_definition(rel_path: pathlib.Path | str, content: str) -> list[str]:
    """Lints a single JavaScript definition for bare publish/operate or missing require."""
    errors: list[str] = []
    code = _blank_js_comments(content)

    bare_publish_lines = [
        code.count("\n", 0, m.start()) + 1 for m in _BARE_PUBLISH_CALL.finditer(code)
    ]
    if bare_publish_lines:
        lines_str = ", ".join(str(line) for line in bare_publish_lines)
        errors.append(
            f"[{rel_path}] uses Dataform's bare publish(...) at line(s) [{lines_str}]. "
            'Use publisher.publish(...) from require("includes/publisher.js") instead.'
        )

    bare_operate_lines = [
        code.count("\n", 0, m.start()) + 1 for m in _BARE_OPERATE_CALL.finditer(code)
    ]
    if bare_operate_lines:
        lines_str = ", ".join(str(line) for line in bare_operate_lines)
        errors.append(
            f"[{rel_path}] uses Dataform's bare operate(...) at line(s) [{lines_str}]. "
            'Use publisher.operate(...) from require("includes/publisher.js") instead.'
        )

    if _PUBLISHER_PUBLISH_CALL.search(code) and not _PUBLISHER_REQUIRE.search(code):
        errors.append(
            f"[{rel_path}] calls publisher.publish(...) but is missing "
            '`const publisher = require("includes/publisher.js");`.'
        )

    if _PUBLISHER_OPERATE_CALL.search(code) and not _PUBLISHER_REQUIRE.search(code):
        errors.append(
            f"[{rel_path}] calls publisher.operate(...) but is missing "
            '`const publisher = require("includes/publisher.js");`.'
        )

    return errors


def _find_publish_config_name_overrides(content: str) -> list[int]:
    """Returns the line numbers where publishConfig is spread with an overriding `name`."""
    code = _blank_js_comments(content)
    return [
        code.count("\n", 0, m.start()) + 1 for m in _PUBLISH_CONFIG_NAME_OVERRIDE.finditer(code)
    ]


@pytest.fixture
def shipped_namespace_dirs(repo_root: pathlib.Path) -> list[pathlib.Path]:
    """Discovers shipped namespace directories under src/data_modules.

    A missing namespace directory is an error, not an empty result: a rename must be
    reflected in `_SHIPPED_NAMESPACES` rather than silently shrink the lint's coverage.
    """
    dirs: list[pathlib.Path] = []
    for namespace in _SHIPPED_NAMESPACES:
        namespace_dir = repo_root / "src" / "data_modules" / namespace
        if not namespace_dir.is_dir():
            pytest.fail(f"Shipped namespace directory not found: {namespace_dir}")
        dirs.append(namespace_dir)
    return dirs


@pytest.fixture
def shipped_namespace_js_files(shipped_namespace_dirs: list[pathlib.Path]) -> list[pathlib.Path]:
    """Discovers Dataform JavaScript files in the namespaces shipped with the framework."""
    files: list[pathlib.Path] = []
    for namespace_dir in shipped_namespace_dirs:
        files.extend(namespace_dir.rglob("*.js"))
    return sorted(files)


def test_definitions_use_cortex_publisher(
    shipped_namespace_js_files: list[pathlib.Path], repo_root: pathlib.Path
):
    """Validates that shipped definitions publish/operate via `includes/publisher.js`.

    `includes/publisher.js` wraps Dataform's `publish()` and `operate()` so that
    `ctx.ref()` to a table with blocking assertions also depends on those assertions.
    Dataform's bare `publish()` / `operate()` bypass this and would silently drop the
    blocking semantics. Only the namespaces in `_SHIPPED_NAMESPACES` are checked;
    customer namespaces are not.
    """
    errors: list[str] = []

    for js_file in shipped_namespace_js_files:
        try:
            content = js_file.read_text(encoding="utf-8")
        except Exception as e:
            errors.append(f"Failed to read '{js_file.relative_to(repo_root)}': {e}")
            continue

        rel_path = js_file.relative_to(repo_root)
        errors.extend(_lint_js_definition(rel_path, content))

    if errors:
        error_msg = (
            f"Definitions bypassing includes/publisher.js found in {len(errors)} violation(s):\n"
            + "\n\n".join(errors)
        )
        pytest.fail(error_msg)


def test_shipped_namespaces_contain_no_sqlx_definitions(
    shipped_namespace_dirs: list[pathlib.Path], repo_root: pathlib.Path
):
    """Validates that no `.sqlx` definition files exist in shipped namespaces.

    SQLX files bypass `includes/publisher.js` entirely and cannot attach compile-time
    blocking assertion dependencies. All shipped Cortex models and operations must be
    authored as JavaScript definitions using `publisher.publish(...)` or
    `publisher.operate(...)`.
    """
    sqlx_files: list[str] = []
    for namespace_dir in shipped_namespace_dirs:
        for sqlx_file in sorted(namespace_dir.rglob("*.sqlx")):
            sqlx_files.append(str(sqlx_file.relative_to(repo_root)))

    if sqlx_files:
        pytest.fail(
            f"Found {len(sqlx_files)} disallowed .sqlx file(s) in shipped namespaces "
            "(use .js definitions with publisher.publish / publisher.operate instead):\n"
            + "\n".join(f"  - {path}" for path in sqlx_files)
        )


def test_lint_js_definition_catches_bare_operate_and_missing_require():
    """Unit-tests `_lint_js_definition` on bare operate(), global.operate(), and require checks."""
    valid_operate = (
        'const publisher = require("includes/publisher.js");\n'
        'publisher.operate("mara", { type: "operations", hasOutput: true }).queries("SELECT 1");\n'
    )
    assert _lint_js_definition("valid.js", valid_operate) == []

    # Comments mentioning bare publish/operate do not trigger false positives.
    commented = (
        "// Do not call publish('x') or operate('y') directly.\n"
        "/* global.operate('z'); */\n" + valid_operate
    )
    assert _lint_js_definition("commented.js", commented) == []

    bare_op_errors = _lint_js_definition(
        "bare_op.js",
        'operate("mara", { hasOutput: true });\nglobal.operate("kna1");\n',
    )
    assert len(bare_op_errors) == 1
    assert "bare operate(...) at line(s) [1, 2]" in bare_op_errors[0]

    missing_req_errors = _lint_js_definition(
        "no_require.js",
        'publisher.operate("mara", { type: "operations", hasOutput: true });\n',
    )
    assert len(missing_req_errors) == 1
    assert 'missing `const publisher = require("includes/publisher.js");`' in missing_req_errors[0]


def test_definitions_do_not_override_publish_config_name(
    shipped_namespace_js_files: list[pathlib.Path], repo_root: pathlib.Path
):
    """Validates that shipped definitions do not override the published name.

    `publish_config.getPublishConfig(...)` is the single source of truth for the published
    name (`tableConfig.tableName`) and registers declarative assertions against it. A
    definition that spreads publishConfig with its own `name` silently ignores customer
    `tableName` overrides and breaks assertion reference resolution.
    """
    errors: list[str] = []
    for js_file in shipped_namespace_js_files:
        lines = _find_publish_config_name_overrides(js_file.read_text(encoding="utf-8"))
        if lines:
            errors.append(
                f"[{js_file.relative_to(repo_root)}] overrides publishConfig.name at line(s) "
                f"{lines}. Pass publishConfig to publisher.publish(...) unchanged."
            )
    if errors:
        pytest.fail("\n".join(errors))


def test_find_publish_config_name_overrides():
    """Unit-tests `_find_publish_config_name_overrides`."""
    assert (
        _find_publish_config_name_overrides(
            'publisher.publish("x", publishConfig).query(() => "SELECT 1");\n'
        )
        == []
    )
    assert (
        _find_publish_config_name_overrides(
            'publisher.publish("x", { ...publishConfig, type: "view" });\n'
        )
        == []
    )
    # Comments do not count.
    assert (
        _find_publish_config_name_overrides(
            '// publisher.publish("x", { ...publishConfig, name: "X" });\n'
        )
        == []
    )
    assert _find_publish_config_name_overrides(
        "const a = 1;\n"
        'publisher.publish("x", { ...publishConfig, name: "AccountingDocumentsReceivable" });\n'
    ) == [2]
    assert _find_publish_config_name_overrides(
        'publisher.publish("x", {\n  ...publishConfig,\n  type: "table",\n  name: "X",\n});\n'
    ) == [1]
