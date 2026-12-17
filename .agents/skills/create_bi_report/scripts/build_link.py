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
build_link.py
Builds and URL-encodes Data Studio (formerly Looker Studio) Linking API links. Values come from
`cortex-metadata show`; the script does not read the Cortex config and never opens the link.

New dashboard (default): Data Studio's default starter report in edit mode with one BigQuery
table as data source (refreshFields=true):

    uv run python .agents/skills/create_bi_report/scripts/build_link.py \
        --project <projectId> --dataset <datasetId> --table <table> --report-name "<name>"

Copy a finished report: a full copy of a saved report (all pages, charts and calculated fields)
with every data source bound to a BigQuery table (refreshFields=false keeps the field setup):

    uv run python .agents/skills/create_bi_report/scripts/build_link.py \
        --report-id <reportId> --source <alias>=<projectId>.<datasetId>.<table> [--source ...]
"""

import argparse
import json
import re
import sys
import urllib.parse

BASE_URL = "https://datastudio.google.com/reporting/create"
PROJECT_RE = re.compile(r"[A-Za-z0-9_.:-]+")  # domain-scoped projects: example.com:proj
DATASET_RE = re.compile(r"[A-Za-z0-9_]+")  # BigQuery dataset IDs: letters, digits, underscores
ID_RE = re.compile(r"[A-Za-z0-9_-]+")  # tables (Cortex: snake_case), aliases, report IDs
URL_LENGTH_WARNING = 2000


def _check_id(flag, value, pattern=ID_RE):
    # fullmatch: no trailing newline or other characters may slip through.
    if not pattern.fullmatch(value) or value.startswith(("YOUR_", "REPLACE_")):
        raise ValueError(
            f"{flag}: '{value}' is not a real BigQuery ID (take it from cortex-metadata show)."
        )


def _parse_source(raw):
    """`<alias>=<project>.<dataset>.<table>` -> (alias, project, dataset, table)."""
    alias, sep, target = raw.partition("=")
    parts = target.rsplit(".", 2)
    if not sep or len(parts) != 3:
        raise ValueError(f"--source '{raw}': expected <alias>=<project>.<dataset>.<table>.")
    if not ID_RE.fullmatch(alias):
        raise ValueError(f"--source '{raw}': alias may only contain letters, digits, '_', '-'.")
    project, dataset, table = parts
    _check_id("--source project", project, PROJECT_RE)
    _check_id("--source dataset", dataset, DATASET_RE)
    _check_id("--source table", table)
    return alias, project, dataset, table


def _bigquery_source(prefix, project, dataset, table, refresh_fields, billing_project):
    params = [
        (prefix + "connector", "bigQuery"),
        (prefix + "type", "TABLE"),
        (prefix + "projectId", project),
        (prefix + "datasetId", dataset),
        (prefix + "tableId", table),
    ]
    if billing_project:
        params.append((prefix + "billingProjectId", billing_project))
    params.append((prefix + "refreshFields", refresh_fields))
    return params


def build(args):
    """Returns (url, params, warnings) for the parsed arguments."""
    if args.billing_project:
        _check_id("--billing-project", args.billing_project, PROJECT_RE)
    if args.report_id:
        if args.project or args.dataset or args.table or args.datasource_name:
            raise ValueError(
                "--report-id copies a report: bind its data sources with --source, "
                "not --project / --dataset / --table / --datasource-name."
            )
        if not ID_RE.fullmatch(args.report_id):
            raise ValueError(f"--report-id '{args.report_id}' is not a Data Studio report ID.")
        if not args.source:
            raise ValueError("--report-id needs one --source per data source of the report.")
        sources = [_parse_source(raw) for raw in args.source]
        aliases = [s[0] for s in sources]
        if len(set(aliases)) != len(aliases):
            raise ValueError(f"--source: duplicate alias in {aliases}.")
        params = [("c.reportId", args.report_id), ("c.mode", args.mode or "view")]
    else:
        if args.source:
            raise ValueError("--source needs --report-id (copy of a finished report).")
        missing = [
            f
            for f, v in (
                ("--project", args.project),
                ("--dataset", args.dataset),
                ("--table", args.table),
            )
            if not v
        ]
        if missing:
            raise ValueError(f"New dashboard needs {', '.join(missing)}.")
        _check_id("--project", args.project, PROJECT_RE)
        _check_id("--dataset", args.dataset, DATASET_RE)
        _check_id("--table", args.table)
        params = [("c.mode", args.mode or "edit")]

    if args.explain:
        params.append(("c.explain", "true"))
    if args.report_name:
        params.append(("r.reportName", args.report_name))

    if args.report_id:
        for alias, project, dataset, table in sources:
            params += _bigquery_source(
                f"ds.{alias}.", project, dataset, table, "false", args.billing_project
            )
    else:
        params += _bigquery_source(
            "ds.", args.project, args.dataset, args.table, "true", args.billing_project
        )
        if args.datasource_name:
            params.append(("ds.datasourceName", args.datasource_name))

    query = "&".join(f"{k}={urllib.parse.quote(v, safe='')}" for k, v in params)
    url = f"{BASE_URL}?{query}"
    warnings = []
    if len(url) > URL_LENGTH_WARNING:
        warnings.append(f"Link is {len(url)} characters; long links can be cut by mail or chat.")
    return url, params, warnings


def _md_cell(value):
    """Escapes a value for a Markdown table cell (pipes and backticks)."""
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build a Data Studio Linking API link.")
    parser.add_argument("--project", help="new dashboard: projectId of the table")
    parser.add_argument("--dataset", help="new dashboard: datasetId of the table")
    parser.add_argument("--table", help="new dashboard: table or view name")
    parser.add_argument("--datasource-name", help="new dashboard: name of the data source")
    parser.add_argument("--report-id", help="copy: ID of the finished report to copy")
    parser.add_argument(
        "--source",
        action="append",
        help="copy: <alias>=<project>.<dataset>.<table>, once per data source of the report",
    )
    parser.add_argument("--report-name", help="name of the new report")
    parser.add_argument("--billing-project", help="project billed for the report queries")
    parser.add_argument(
        "--mode",
        choices=["edit", "view"],
        help="initial mode (default: edit for a new dashboard, view for a copy)",
    )
    parser.add_argument("--explain", action="store_true", help="show the debug dialog button")
    parser.add_argument("--format", choices=["text", "json"], default="text", help="output format")
    args = parser.parse_args(argv)
    try:
        url, params, warnings = build(args)
    except ValueError as e:
        print(f"[ERROR] {e}")
        return 1
    if args.format == "json":
        print(json.dumps({"url": url, "params": params, "warnings": warnings}, indent=2))
        return 0
    print("| Parameter | Value |\n|:---|:---|")
    for k, v in params:
        print(f"| {_md_cell(k)} | {_md_cell(v)} |")
    for w in warnings:
        print(f"[WARN] {w}")
    print(f"\n[LINK] {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
