# Data Studio Reference

Data Studio (formerly Looker Studio) reference of `create_bi_report`, the only supported reporting tool for Cortex data. Link builder: `scripts/build_link.py` (new dashboard, or copy of a finished report). Source: [Linking API](https://developers.google.com/data-studio/integrate/linking-api).

---

## 1. The Link

```
https://datastudio.google.com/reporting/create?c.mode=edit&r.reportName=<name>&ds.connector=bigQuery&ds.type=TABLE&ds.projectId=<project>&ds.datasetId=<dataset>&ds.tableId=<table>&ds.refreshFields=true
```

| Parameter | Value | Meaning |
|:---|:---|:---|
| (no `c.reportId`) | – | Data Studio's **default starter report**: exactly **one** data source and a few auto-generated placeholder charts |
| `c.mode` | `edit` | Opens in the report editor |
| `r.reportName` | report name | Name of the new report |
| `ds.connector` / `ds.type` | `bigQuery` / `TABLE` | BigQuery table or view as data source |
| `ds.projectId` / `ds.datasetId` / `ds.tableId` | from `cortex-metadata show` | The product table |
| `ds.datasourceName` | optional | Name of the data source |
| `ds.billingProjectId` | optional | Project billed for the queries (default: the table's project; the user needs `bigquery.jobs.create` there) |
| `ds.refreshFields` | `true` | Fields are read from the table |
| `c.explain` | `true` (`--explain`) | Shows the debug dialog button; only for troubleshooting |

First steps for the user (give them with the link):
1. Open the link; the report editor shows the table as data source.
2. **Save the report first** (**Edit and share** / save). Data Studio AI needs a saved report to query the data source; on the unsaved `…/reporting/create` page it fails.
3. **Clear the placeholder charts**, by hand or by starting the Page 1 prompt with *"Remove any existing default charts on this page, then build ..."*.

---

## 2. What You Get (tell the user before and with the link)

| Automatic (1 click) | Not automatic |
|:---|:---|
| A new report in edit mode (Data Studio's starter report with placeholder charts), connected to **one** table | More data sources (tables), data-source calculated fields, extra pages, fixed report / page / chart filters, sharing: manual steps in the editor |
| Data Studio AI can build charts, tables and interactive controls from that table's fields on the current page | Changing an existing report: every link creates a new report |

After a multi-table dashboard was finished by hand once, a **copy link** (Section 3) gives colleagues or another environment the whole report in one click.

Several tables in one dashboard: prefer a BI-ready table or view or one report per table (SKILL.md Step 4). Adding a data source by hand: **Resource > Manage added data sources > Add a data source > BigQuery**.

---

## 3. Copy a Finished Report (Copy Link)

A saved report can serve as the template for a copy link: one click gives a full copy (all pages, charts, controls, calculated fields and parameters), with every data source bound to a BigQuery table of the user's choice. Typical uses: share a finished multi-table dashboard with colleagues, or move it from dev to prod data.

```
https://datastudio.google.com/reporting/create?c.reportId=<reportId>&c.mode=view&r.reportName=<name>&ds.<alias>.connector=bigQuery&ds.<alias>.type=TABLE&ds.<alias>.projectId=<project>&ds.<alias>.datasetId=<dataset>&ds.<alias>.tableId=<table>&ds.<alias>.refreshFields=false&...
```

| Parameter | Value | Meaning |
|:---|:---|:---|
| `c.reportId` | ID of the saved report | The part between `/reporting/` and `/page` in its URL |
| `c.mode` | `view` (default) or `edit` | Copies of a finished report open in view mode; the user saves the copy (**Edit and share** / save) |
| `ds.<alias>.*` | one block per data source | `connector=bigQuery`, `type=TABLE`, `projectId` / `datasetId` / `tableId` from `cortex-metadata show` |
| `ds.<alias>.refreshFields` | `false` | Keeps the report's field setup (types, names, aggregations) for tables with the same schema |
| `ds.<alias>.billingProjectId` | optional | Project billed for the queries |

**Aliases:** in the report editor, **Resource > Manage added data sources** shows each data source's *Alias* and *Connector Type*. Every data source must be a BigQuery table of a Cortex data product, and **every alias must get a `--source`**: a data source the link does not reference is copied as is and can keep its owner's credentials, so viewers of the copy would query with the owner's access.

**Same schema:** for another environment, the bound tables must be the same product tables (same columns); otherwise charts break. Check them with `cortex-metadata show` against that environment's config.

**Access:** people who open the copy link need **view access to the original report** (share it with named users or groups; never "anyone with the link"). Data sources are replaced, so they need no access to the original data sources, and the copy queries BigQuery with their own credentials.

---

## 4. Access and Governance

- The data source is created with the credentials of the user who opens the link, and by default a **shared** report queries BigQuery with the creator's access. Recommend switching the data source to **Viewer's credentials** before sharing (**Resource > Manage added data sources > Edit > Data credentials**): each viewer then needs read access to the product dataset (and `bigquery.jobs.create` on the billing project), and row-level security, column-level security and masking apply per viewer. The skill can only recommend this; the Linking API cannot set it.
- Share the saved report only with named users or groups that have BigQuery access. Never "anyone with the link".
- The Linking API does not change any existing sharing or data access.

---

## 5. Data Studio AI (Gemini in Data Studio)

The report editor can have an AI entry point ("What do you want to explore?") and a Gemini side panel ("Help me build a report using my data", "Tell me about my data", "I have a question about my data"). The names vary by release. Availability depends on the user's Data Studio edition and admin settings; if the user does not see it, give the manual steps instead.

- **Can:** create, change and delete charts, tables and interactive filter controls (drop-downs, date range pickers) on data sources already in the report.
- **Cannot** (seen in testing):
  - create, rename or delete **pages**: the user adds pages by hand (**Page > New page**);
  - create or change **fixed filters** on charts, pages or the report: guardrails such as `is_leaf_node = TRUE`, one language, soft deletes or a fixed scope go into a BI-ready table or view (SKILL.md Step 4) or are set by hand (report: **File > Report settings > Filter**; page: **Page > Current page settings > Filter**; chart: chart **Setup > Filter**);
  - add data sources, create data-source calculated fields, change sharing.
- **Works across pages** (seen in testing): its changes and deletions apply to components on the whole report, not only the active page. In one chat session, a prompt for page 2 can wipe page 1. For multi-page builds: save after each page, add and rename the next page by hand, start a **new** AI chat, and start the prompt with *"Add these components to the current page only; do not modify or delete any components on other pages."*
- **Works only on a saved report**; on the unsaved creation page it fails.

There is no link parameter to pre-fill a prompt, so the skill gives the user a prompt to paste ([gemini_starter_prompt_template.md](../assets/gemini_starter_prompt_template.md)). Good prompts:

- name the goal and audience in one sentence,
- use the exact field names of the linked table for measures, dimensions and the date field,
- state the aggregation rules the AI can apply (per-currency breakdowns, SUM / SUM for ratios, fiscal periods); fixed filters are set by hand (see above),
- describe the layout (scorecards on top, trend, breakdown, controls) and give every bar chart, table and pie an explicit row limit (Top 10 / Top 25; pie at most 10): the AI sets no limit by itself,
- set the **Date Range Dimension** of every component to the intended date field (Cortex tables have several date columns; otherwise the date range control filters the wrong field or none),
- start with a lean baseline (3-4 scorecards, 2-3 single-metric charts, 1 table of about 5-8 columns, 2-3 controls), then add complex visuals (combo, pivot, map, comparisons) in follow-ups of 1-2 visuals per turn,
- build one page per chat; refine with follow-up prompts on the same page.

---

## 6. Chart Limits

From the Data Studio chart references ([table](https://docs.cloud.google.com/data-studio/table-reference), [bar / column](https://docs.cloud.google.com/data-studio/bar-chart-and-column-chart-reference), [line / combo](https://docs.cloud.google.com/data-studio/line-chart-and-combo-chart-reference), [pie](https://docs.cloud.google.com/data-studio/pie-chart-reference), [pivot table](https://docs.cloud.google.com/data-studio/pivot-table-reference), [geo chart](https://docs.cloud.google.com/data-studio/geo-chart-reference), [Google Maps](https://docs.cloud.google.com/data-studio/google-maps-reference), [scatter](https://docs.cloud.google.com/data-studio/scatter-chart-reference), [Sankey](https://docs.cloud.google.com/data-studio/sankey-chart-reference), [time series](https://docs.cloud.google.com/data-studio/time-series-reference); other chart types: the chart references in the Data Studio guides). The limits are kept here because agents may have no web access; if you can read the page and it differs, the page wins.

| Topic | Limit / behaviour | Meaning for the dashboard and its prompts |
|:---|:---|:---|
| Mixed scales | Volume and average / rate in one chart | Use a combo chart with the rate on the right axis (dual axis); never two scales on one axis |
| Charts per page | Up to **50** charts per page | Keep pages focused (a few scorecards, 2-4 charts, one table); split by audience or topic |
| Dimensions and metrics per table chart | BigQuery (a "flexible schema" source): up to **100 dimensions and 100 metrics**. The 10 dimensions / 20 metrics limit applies only to "fixed schema" sources (Google Analytics, Google Ads, Display & Video 360), never to Cortex tables | No hard cap matters in practice; keep tables readable (a few dimensions, the KPIs needed) |
| Grouping | A table shows one row per unique combination of its dimensions; each metric is aggregated by its aggregation type (sum, average, count, ...) | Pick dimensions at the intended grain; set ratio KPIs as SUM / SUM, never AVG of a ratio column |
| Sorting | Up to **10** sort fields | Plan one primary and at most a few secondary sorts |
| Top N | Turning on Top N turns off pagination. Without **Group others**, the chart may not show all data; Group others cannot be combined with comparison metrics | "Top 10 customers" tables do not add up to the grand total unless Group others is on; use a scorecard or the summary row for totals |
| Summary row | Optional row that summarizes each metric column | Use it for totals in tables; validation compares it with the reference numbers |
| Bar / column, line / combo | Up to **20 metrics** with one dimension; with a breakdown dimension (2 dimensions) **only 1 metric**; optional "Group the rest as Others" | "Billing vs. collections by period" = 1 dimension, 2 metrics; adding company code as breakdown needs one chart per metric |
| Pie | **1–10 slices**; the rest is grouped into "Others" | Only for few categories (aging buckets, status); never for customers, vendors or materials |
| Pivot table | Up to **500,000 cells**, **5 pivot tables per page**; BigQuery: up to **10 row dimensions**, **2 column dimensions**, **20 metrics**; **no metric filters** (error) | Period × company code views fit; filter on dimensions, not on metrics |
| Geo chart | Only the **first 5,000 rows** (sorted by the metric); continent, subcontinent and market-area geo types work only with Google Analytics; **with geocoding off (data residency / regional endpoints) maps on city, address or country names fail**, latitude / longitude or GEOGRAPHY fields still work | Customer or plant maps can silently drop rows or fail for data-residency customers; prefer coordinates or GEOGRAPHY fields |
| Google Maps | **Filled map:** BigQuery GEOGRAPHY **polygons** in *Geospatial* plus a unique ID in *Location*; filled maps do not support latitude, longitude or address fields. **Bubble map:** *Location* must be a "lat,lon" field or place names Data Studio can geocode (geocoding on). Up to 1 million bubbles for latitude / longitude fields, 1 million polygon vertices for GEOGRAPHY fields, **3,500** bubbles or filled areas for other geo field types; filters on GEOGRAPHY fields up to 1 GB; no drill-down, no optional metrics | A GEOGRAPHY **point** in a bubble map's *Location* renders an empty map (seen in testing). If the table only has GEOGRAPHY points or separate numeric latitude / longitude columns, use a bar chart or table by location in the baseline, or expose a "lat,lon" text field via a BI-ready table or view (SKILL.md Step 4) |
| Scatter | At most **1,000 bubbles** | Customer- or material-level scatters get cut; filter or aggregate first |
| Sankey | Row limit up to **5,000**; at least 2 dimensions and 1 metric | Flows on line items get truncated; aggregate first |
| Time series vs. line | Time series need a date dimension and show all data of the date range; line charts can limit the points shown | Trends on fiscal periods stored as text: use a line or bar chart, or a date field (e.g. period start date) for a time series |
| Period rollups (quarter / month / year) | Asking Data Studio AI to change a DATE field's granularity only changes the axis label format: daily bars all labelled "Q1, 2026", while the AI reports success (seen in testing). A **chart-level calculated dimension** works: quarter `CONCAT(CAST(YEAR(<date_field>) AS TEXT), " Q", CAST(QUARTER(<date_field>) AS TEXT))`, month `FORMAT_DATETIME("%Y-%m", <date_field>)`, year `CAST(YEAR(<date_field>) AS TEXT)`; these sort correctly as text | If the table has a period column (e.g. `fiscal_year_period`), use it. Otherwise ask the AI for a chart-level calculated dimension (it can create chart-level, not data-source, calculated fields) and keep `<date_field>` as the chart's Date Range Dimension so the date range control still works |

---

## 7. Troubleshooting

| Symptom | Check |
|:---|:---|
| Error dialog on open | Re-build with `--explain`; read the interpreted configuration |
| "Access denied" / empty charts | User's BigQuery access to the dataset, billing project permissions, RLS filters |
| Copy: charts broken | A data source not bound to a table with the same columns, or an alias missing in `--source` |
| Charts on another page disappeared or changed after an AI prompt (seen in testing) | The AI works across the whole report: restore the previous version (**File > Version history**), then follow the multi-page steps in Section 5 (new chat, "current page only" prompt) |
| Placeholder charts still on page 1 | The starter report adds them: delete them by hand or ask the AI to "remove any existing default charts on this page" |
| Data Studio AI: "I encountered an error while processing your request" (seen in testing) | 1. The report is saved (not the `…/reporting/create` link). 2. Smaller request: fewer fields and charts per prompt, build page by page. 3. Single-account or Incognito browser window (multi-account sessions caused errors). 4. A slow `VIEW` as data source: materialize it (SKILL.md Step 4) |
| Slow charts | Data source is a `VIEW` or very wide: propose a slim materialized BI table (SKILL.md Step 4) |
| Fields look wrong | Table changed after deployment: refresh the data source fields in the editor (**Resource > Manage added data sources > Edit > Refresh fields**) |
