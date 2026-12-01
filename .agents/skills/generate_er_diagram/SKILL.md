---
name: generate_er_diagram
description: Generates Entity-Relationship (ER) diagrams (keys, joins, cardinality, grain and fan-out warnings) for Cortex data products and foundation tables with the core `cortex-metadata erd` command, as Mermaid, Markdown, JSON or Graphviz DOT. Use when generating an ER diagram or checking model joins and grain.
---

# Generating Entity-Relationship (ER) Diagrams

## Overview
ER diagrams come from the framework's `cortex-metadata erd` command. It reads only the local metadata cache, so it works the same for every source (SAP, Salesforce, BDC, custom) and does not guess from naming conventions:

| Diagram element | Where it comes from |
|:---|:---|
| Entities | Tables referenced in the product's compiled SQL, matched to cached tables by project, dataset and table name (product tables by their published `tableName`) |
| Keys (`PK`) | Cached `uniqueKeys` / `primaryKeys` |
| Join columns (`FK`) and relationships | `JOIN ... ON`, `USING` and implicit `WHERE a.x = b.y` predicates, traced through CTEs, sub-queries and UNION branches |
| Cardinality | Join columns + constant filters compared with the joined table's key |
| Grain edges | Each product key column mapped back to its source column |
| Declared SAP foreign keys (foundation / raw mode) | `tableProperties.sap.foreignKeys` of the raw SAP tables (DDIC `DD08L` + `DD05S`), drawn as dotted `DDIC FK` lines. In product diagrams, a join that matches one lists `SAP DDIC FK <TABLE>-<FIELD> -> <CHECK_TABLE>` as evidence |

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/generate_er_diagram/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Workflow

1. **Identify the target.** A product module (all its tables), one product table, or a set of foundation/raw/catalog tables. Use `<config_path>` as described in AGENTS.md "Active Config File".
2. **Refresh the cache** for products that were just created or edited (the diagram is built from the cached compiled SQL):
   ```bash
   uv run cortex-metadata fetch --config <config_path> --module-id <product_module_id>
   ```
3. **Generate the diagram.** Ask for the format only if the user has not said; the default for documentation is `markdown`.
   ```bash
   # Product module or table
   uv run cortex-metadata erd --config <config_path> --module-id <product_module_id> [--table <table>] --format markdown --no-auto-fetch
   # Foundation / raw / catalog tables: joins used in the cached data products + declared SAP foreign keys
   uv run cortex-metadata erd --config <config_path> --module-id <foundation_module_id> --tables <t1>,<t2>,<t3>
   ```
   | Format | Use |
   |:---|:---|
   | `mermaid` (default) | `erDiagram` text. draw.io can import it (Arrange → Insert → Advanced → Mermaid) |
   | `markdown` | Mermaid block + relationship table + warnings |
   | `json` | Machine-readable entities, relationships, `warnings` and `notes` |
   | `dot` | Graphviz (`dot -Tsvg erd.dot -o erd.svg`) |

   Options: `--all-columns` (default: key and join columns only), `--output <file>`, `--no-auto-fetch`. For a whole module or `--all-columns`, write the diagram to a file with `--output <file>` instead of printing it, and open only the parts you need (e.g. the warnings).
4. **Review the findings** before presenting the diagram:
   - *Possible fan-out*: a join matches several rows and the missing key columns are not in the product's `uniqueKeys`. Report it; the authoring skill must fix the join, filters or keys.
   - *Not in the metadata cache*: fetch the dependency (`cortex-metadata fetch --config <config_path> --module-id <module_id>`) and re-run.
   - *No joins found* (foundation mode): no cached product joins these tables and no SAP foreign key links them. Fetch the products that use them.
   - *Declared SAP foreign key without field assignments*: `DD05S` is not replicated, so only the check table is known. The relationship is not drawn.
   - A declared `DDIC FK` line next to a product join between the same tables means the product joins on different columns than SAP declares (often a missing `mandt`). Check the join.
5. **Present** the diagram and the path of any written file (`--output`).

> [!NOTE]
> Join relationships are what the SQL actually does. For SAP foundation and raw tables, foreign keys declared in the DDIC are added as dotted `DDIC FK` lines (refresh the raw tables with `cortex-metadata fetch` so the cache has them). Other declared relationships (for example Salesforce lookup fields) are not shown.
