# Dashboard Validation Report

**Report:** [`[REPORT NAME]`]([SAVED REPORT URL]) (report ID `[REPORT_ID]`)
**Result:** `[✅ All checks passed / ⚠️ Passed with warnings / ❌ [N] issues found]`
**Validated against:** `[project.dataset.table]` (`[moduleId]`), filters `[...]`, date range `[...]`

---

## 1. What Was Validated

| Input | Provided |
| :--- | :--- |
| Report URL | `[saved report / creation link only]` |
| Page screenshots | `[pages ...]` |
| Exported values | `[charts / tables ... or none]` |
| Data sources screenshot | `[yes / no]` |
| Reference queries (BigQuery) | `[N queries, ~X MB processed, approved by the user]` |

---

## 2. Checks

| ID | Check | Expected | Found | Status |
| :--- | :--- | :--- | :--- | :--- |
| F1 | Report saved | Saved report URL | `[...]` | `[PASS / FAIL / WARN / NOT CHECKED]` |
| F2 | Data source | `[project.dataset.table]` | `[...]` | `[...]` |
| N1 | `[Scorecard: total overdue (USD)]` | `[33,012,345,678 (reference query)]` | `[33.0 B]` | `[...]` |
| N3 | `[DSO aggregation]` | `[SUM / SUM]` | `[AVG of avg_collection_dso_days]` | `[FAIL]` |

*Not checked:* `[checks and the input that would allow them, e.g. "F8 sharing: screenshot of the Share dialog"]`

---

## 3. Issues

| # | Issue | Impact | Fix via |
| :--- | :--- | :--- | :--- |
| 1 | `[...]` | `[wrong number / misleading / cosmetic]` | `[Data Studio AI / manual / data product]` |

---

## 4. Fix Prompt for Data Studio AI

One prompt per page. Save the report first, open page **[PAGE NAME]**, start a **new** Data Studio AI chat and paste:

```
Change only the components on this page; do not modify or delete components on other pages.
1. [Chart or scorecard "[title]"]: [change, e.g. use metric `field` with aggregation SUM instead of AVG].
2. [Table "[title]"]: [e.g. show top 25 rows, sorted by `measure` descending, with a summary row].
Keep everything else unchanged.
```

## 5. Manual Fixes (Data Studio AI cannot do these)

1.  `[Guardrail filters, e.g. File > Report settings > Filter: is_leaf_node = TRUE]`
2.  `[Pages, e.g. Page > New page, rename to "..."]`
3.  `[Data source fields, e.g. Resource > Manage added data sources > Edit > Add a field: name = formula]`

---

## 6. Next Step
*   `[Apply the fixes, then paste the link again for a re-check of: ...]`
