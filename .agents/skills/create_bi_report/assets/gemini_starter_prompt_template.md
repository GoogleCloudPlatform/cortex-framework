# Data Studio AI Prompt

Fill in from the interview (Step 1), the linked table's columns (`cortex-metadata show`, Step 2) and the build plan. Use exact field names in backticks. Show each filled-in prompt to the user in a code block so they can copy it into the Data Studio AI / Gemini panel of the **saved** report ("Help me build a report using my data").

Only ask for what Data Studio AI can do: charts, tables, interactive controls, aggregations, formats, sorting and row limits on the current page. Start lean and add complex visuals in follow-ups (1-2 per turn).

---

## Before the first prompt (user)

1. **Save the report** (**Edit and share** / save). Data Studio AI does not work on the unsaved creation page.
2. **Hard guardrails as fixed filters** (only if they are not already enforced by a BI-ready table or view): [e.g. `is_leaf_node` = TRUE, `language_key` = 'E', `is_deleted` = FALSE, `company_code` = '1000'] via **File > Report settings > Filter** (whole report) or **Page > Current page settings > Filter** (one page).

## Page 1 baseline prompt

```
Remove any existing default charts on this page, then build this page for [AUDIENCE] that answers: [BUSINESS QUESTION].

Data: the data source [DATA SOURCE NAME] has one row per [GRAIN, e.g. open vendor line item].

Layout:
1. Scorecards at the top (3-4): [MEASURE 1 as `field` with aggregation, e.g. sum of `open_amount_in_target_currency`], [MEASURE 2], [MEASURE 3].
2. A line chart of [MEASURE] by [`period_field`, e.g. `fiscal_year_period`], sorted ascending. [No period column: "by a chart-level calculated dimension Quarter = CONCAT(CAST(YEAR(`date_field`) AS TEXT), ' Q', CAST(QUARTER(`date_field`) AS TEXT)), sorted ascending; do not change the date field's granularity". Month: FORMAT_DATETIME('%Y-%m', `date_field`).]
3. A bar chart of [MEASURE] by [`dimension_field`], top [10] only.
4. A table with [5-8 columns: `dimension_1`, `dimension_2`, MEASURES], sorted by [MEASURE] descending, top [25] rows, with a summary row for totals.
5. Controls: date range control; drop-down controls for [`filter_field_1`], [`filter_field_2`].

Rules:
- Set the Date Range Dimension of every chart, scorecard and table to [`date_field`].
- [Amounts: break down by `currency_field`; never add up different currencies.]
- [Ratios: calculate as SUM(`numerator`) / SUM(`denominator`); never average `ratio_field`.]
- Use clear titles in [LANGUAGE] and the field descriptions as labels.
```

## Follow-up prompts on the same page (1-2 visuals per turn)

```
Add a combo chart of [VOLUME MEASURE] (bars, left axis) and [RATE / AVERAGE MEASURE] (line, right axis) by [`date_field`] per [period].
Add a pivot table with rows [`dimension_1`], columns [`dimension_2`] and [MEASURE] (sum), top [N] rows.
Add a comparison to the previous [period] on the scorecards.
Explain which fields you used for each chart.
```

Maps only as described in *Chart Limits* in `data_studio.md` (filled map: GEOGRAPHY polygons; bubble map: a "lat,lon" field or place names with geocoding on); otherwise use a bar chart or table by location.

## Further pages (optional)

Data Studio AI cannot create pages, and its changes apply across the whole report (seen in testing). For each further page:

1. **Save** the report now that the previous page is finished (keeps a clean version in **File > Version history**).
2. **Add and rename the page** by hand: **Page > New page**, then rename it. Make controls that should apply to all pages report-level (right-click the control → **Make report-level**).
3. **Start a new Data Studio AI chat** on that page.
4. Paste:

```
Add these components to the current page only; do not modify or delete any components on other pages.
1. [Chart / table with exact fields, aggregation and top N].
2. [Drop-down control for `field`].
Rules: set the Date Range Dimension of every component to [`date_field`]; [same aggregation rules as page 1].
```

Never start a prompt on page 2 or later with "Build a one-page report".

## Reminder for the user

Check that every chart uses the intended field and aggregation, that the fixed filters are in place, and that no other page changed before sharing the report. Data Studio AI output can be wrong.

## If Data Studio AI is not available

Add the components of the build plan by hand (**Add a chart** / **Add a control**), with the same fields, aggregations, row limits and Date Range Dimension, and set the fixed filters as above.
