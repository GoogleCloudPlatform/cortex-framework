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

"""Tests for src/dataform_includes/date.js (Node unit suite + ZetaSQL BigQuery semantics)."""

from __future__ import annotations

import json
import pathlib
import subprocess
from typing import Any

import pytest

EXPECTED_DATE_DIMENSION_COLUMNS: tuple[str, ...] = (
    "date",
    "date_int",
    "date_str",
    "date_str2",
    "cal_year",
    "cal_semester",
    "cal_quarter",
    "cal_month",
    "cal_week",
    "cal_year_str",
    "cal_semester_str",
    "cal_semester_str2",
    "cal_quarter_str",
    "cal_quarter_str2",
    "cal_month_long_str",
    "cal_month_short_str",
    "cal_week_str",
    "day_name_long",
    "day_name_short",
    "day_of_week",
    "day_of_month",
    "day_of_quarter",
    "day_of_semester",
    "day_of_year",
    "year_semester",
    "year_quarter",
    "year_month",
    "year_month2",
    "year_week",
    "is_first_day_of_year",
    "is_last_day_of_year",
    "is_first_day_of_semester",
    "is_last_day_of_semester",
    "is_first_day_of_quarter",
    "is_last_day_of_quarter",
    "is_first_day_of_month",
    "is_last_day_of_month",
    "is_first_day_of_week",
    "is_last_day_of_week",
    "is_leap_year",
    "is_week_day",
    "is_week_end",
    "week_start_date",
    "week_end_date",
    "month_start_date",
    "month_end_date",
    "has_53_weeks",
)


def _render_date_dimension_queries(
    spans: list[tuple[int, int]],
) -> dict[str, str]:
    """Renders date.getDateDimension(start, end) SQL strings in a single Node invocation."""
    core_dir = pathlib.Path(__file__).resolve().parents[2]
    date_js_path = core_dir / "src" / "dataform_includes" / "date.js"
    node_script = (
        "const dateInclude = require(process.argv[1]);\n"
        "const spans = JSON.parse(process.argv[2]);\n"
        "const out = {};\n"
        "for (const [past, future] of spans) {\n"
        "  out[`${past}_${future}`] = dateInclude.getDateDimension(past, future);\n"
        "}\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(
        ["node", "-e", node_script, str(date_js_path), json.dumps(spans)],
        capture_output=True,
        text=True,
        check=True,
    )
    rendered = json.loads(proc.stdout)
    assert isinstance(rendered, dict)
    return {str(k): str(v) for k, v in rendered.items()}


def _extract_cell_value(cell: Any) -> Any:
    """Extracts a Python primitive from a ZetaSQL proto Value cell."""
    proto_val = cell.to_proto()
    field_name = proto_val.WhichOneof("value")
    return getattr(proto_val, field_name) if field_name else None


def _anchor_current_date(sql: str, iso_date: str) -> str:
    """Replaces the two CURRENT_DATE() spine bounds with a deterministic DATE literal."""
    count = sql.count("CURRENT_DATE()")
    assert count == 2, f"Expected exactly 2 CURRENT_DATE() calls in date.js SQL, found {count}"
    return sql.replace("CURRENT_DATE()", f"DATE '{iso_date}'")


def test_dataform_date_node_suite() -> None:
    """Executes the Node.js unit test suite for date.js."""
    js_test_path = pathlib.Path(__file__).resolve().parent / "test_date.js"
    assert js_test_path.exists(), f"Could not find {js_test_path}"

    result = subprocess.run(
        ["node", "--test", str(js_test_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        error_output = f"{result.stdout}\n{result.stderr}"
        pytest.fail(f"Node.js date.js test suite failed:\n{error_output}")


def test_date_dimension_sql_semantics_zetasql() -> None:
    """Verifies compiled date.js SQL semantics and schema via ZetaSQL PRODUCT_EXTERNAL."""
    pytest.importorskip("zetasql")
    from zetasql import api as zapi  # type: ignore[import-untyped]
    from zetasql import types as zt  # type: ignore[import-untyped]
    from zetasql.core.local_service import ZetaSqlLocalService  # type: ignore[import-untyped]

    lang = zt.LanguageOptions()
    lang.enable_maximum_language_features()
    lang.product_mode = zt.ProductMode.PRODUCT_EXTERNAL
    analyzer_options = zt.AnalyzerOptions(language_options=lang)
    catalog = (
        zapi.CatalogBuilder("bigquery")
        .with_builtin_functions(zt.ZetaSQLBuiltinFunctionOptions(language_options=lang))
        .build()
    )
    svc = ZetaSqlLocalService.get_instance()
    analyzer = zapi.Analyzer(analyzer_options, catalog)

    def _eval_rows(query: str) -> list[list[Any]]:
        res = svc.evaluate_query(
            sql=query,
            options=analyzer_options,
            simple_catalog=catalog,
        )
        return [
            [_extract_cell_value(cell) for cell in row.cell] for row in res.content.table_data.row
        ]

    rendered = _render_date_dimension_queries(
        [(0, 0), (0, 1), (6, 1), (11, 4), (20, 20), (1000, 1000)]
    )

    # 1. Spine bounds for Jan-Nov deployment dates, zero offset, and leap day CURRENT_DATE().
    spine_cases = [
        ("0_0", "2026-03-15", "2026-01-01", "2026-12-31", 365),
        ("0_1", "2024-02-29", "2024-01-01", "2025-12-31", 731),
        ("6_1", "2026-03-15", "2020-01-01", "2027-12-31", 2922),
        ("11_4", "2026-03-15", "2015-01-01", "2030-12-31", 5844),
    ]
    for key, anchor, expected_min, expected_max, expected_count in spine_cases:
        anchored_sql = _anchor_current_date(rendered[key], anchor)
        rows = _eval_rows(
            f"WITH d AS ({anchored_sql}) "
            "SELECT CAST(MIN(date) AS STRING), CAST(MAX(date) AS STRING), COUNT(*) FROM d"
        )
        assert rows == [[expected_min, expected_max, expected_count]], (
            f"Spine mismatch for span={key} anchor={anchor}: {rows}"
        )

    # 2. Full-span invariants across 2015-01-01..2030-12-31 (5,844 rows <= 16,000 WASM cap).
    full_span_sql = _anchor_current_date(rendered["11_4"], "2026-03-15")

    invariants = _eval_rows(
        f"""
        WITH d AS ({full_span_sql}),
        ordered_semesters AS (
          SELECT
            day_of_semester,
            ROW_NUMBER() OVER (
              PARTITION BY cal_year, cal_semester
              ORDER BY date
            ) AS expected_day_of_semester
          FROM d
        ),
        iso_year_stats AS (
          SELECT
            EXTRACT(ISOYEAR FROM date) AS iso_year,
            COUNT(*) AS iso_year_days,
            MIN(has_53_weeks) AS min_has_53,
            MAX(has_53_weeks) AS max_has_53
          FROM d
          GROUP BY iso_year
          -- Complete ISO years inside 2015-01-01..2030-12-31 (2015 and 2031 are partial).
          HAVING iso_year BETWEEN 2016 AND 2030
        )
        SELECT
          (SELECT COUNTIF(LENGTH(cal_week_str) != 2) FROM d) AS bad_week_len,
          (SELECT COUNTIF(cal_week_str != FORMAT_DATE('%U', date)) FROM d) AS bad_week_parity,
          (
            SELECT COUNTIF(day_of_semester != expected_day_of_semester)
            FROM ordered_semesters
          ) AS bad_semester_order,
          (
            SELECT COUNTIF(
              min_has_53 != max_has_53
              OR min_has_53 != (iso_year_days = 371)
              OR iso_year_days NOT IN (364, 371)
            )
            FROM iso_year_stats
          ) AS bad_iso_years,
          (SELECT COUNT(*) FROM iso_year_stats) AS complete_iso_year_count
        """
    )
    assert invariants == [[0, 0, 0, 0, 15]], f"Full-span invariants failed: {invariants}"

    # 3. Concrete boundary dates for cal_week_str, day_of_semester, and has_53_weeks.
    expected_rows: dict[str, tuple[str, int, bool]] = {
        # ISO 53-week years (2015 spillover, 2020, 2020 spillover, 2026) and leap/Q3/Q4 transitions.
        "2016-01-03": ("01", 3, True),
        "2017-12-31": ("53", 184, False),
        "2020-01-01": ("00", 1, True),
        "2020-12-31": ("52", 184, True),
        "2021-01-03": ("01", 3, True),
        "2021-01-04": ("01", 4, False),
        "2023-06-01": ("22", 152, False),
        "2023-12-30": ("52", 183, False),
        "2023-12-31": ("53", 184, False),
        "2024-02-29": ("08", 60, False),
        "2024-06-30": ("26", 182, False),
        "2024-07-01": ("26", 1, False),
        "2024-09-30": ("39", 92, False),
        "2024-10-01": ("39", 93, False),
        "2024-12-30": ("52", 183, False),
        "2024-12-31": ("52", 184, False),
        "2025-01-01": ("00", 1, False),
        "2025-03-02": ("09", 61, False),
        "2025-03-09": ("10", 68, False),
        "2025-06-01": ("22", 152, False),
        "2025-06-30": ("26", 181, False),
        "2025-07-01": ("26", 1, False),
        "2025-09-30": ("39", 92, False),
        "2025-10-01": ("39", 93, False),
        "2025-12-28": ("52", 181, False),  # Last day of ISO year 2025 (52 ISO weeks)
        "2025-12-31": ("52", 184, True),  # ISO 2026-W01-3 (ISO year 2026 has 53 ISO weeks)
        "2026-01-01": ("00", 1, True),
        "2026-12-31": ("52", 184, True),
        "2027-06-01": ("22", 152, False),
    }
    date_list_sql = ", ".join(f"DATE '{d}'" for d in sorted(expected_rows))
    spot_rows = _eval_rows(
        f"""
        WITH d AS ({full_span_sql})
        SELECT CAST(date AS STRING), cal_week_str, day_of_semester, has_53_weeks
        FROM d
        WHERE date IN ({date_list_sql})
        ORDER BY date
        """
    )
    actual_rows = {row[0]: (row[1], row[2], row[3]) for row in spot_rows}
    assert actual_rows == expected_rows

    # 4. Static 47-column schema and output-type analysis for default (20, 20) and max (1000, 1000).
    for key in ("20_20", "1000_1000"):
        stmt = analyzer.analyze_statement(rendered[key])
        actual_names = tuple(col.name for col in stmt.output_column_list)
        assert actual_names == EXPECTED_DATE_DIMENSION_COLUMNS
        out_cols = {col.name: col.column.type.type_kind for col in stmt.output_column_list}
        assert out_cols["date"] == zt.TypeKind.TYPE_DATE
        assert out_cols["cal_week_str"] == zt.TypeKind.TYPE_STRING
        assert out_cols["day_of_semester"] == zt.TypeKind.TYPE_INT64
        assert out_cols["has_53_weeks"] == zt.TypeKind.TYPE_BOOL
