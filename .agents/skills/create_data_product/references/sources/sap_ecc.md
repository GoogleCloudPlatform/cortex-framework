# Source System Reference: SAP ECC (sap_ecc)

## 1. Overview & Architecture
SAP ECC 6.0 foundation models replicate classical SAP ECC tables (e.g., `VBAK`, `VBAP`, `BKPF`, `BSEG`, `KNA1`, `LFA1`, `MARA`) into BigQuery.

---

## 2. Discovery & Metadata Tooling
- **Primary Tool:** `uv run cortex-metadata show --config <config_path> --module-id <sap_foundation_module_id> --table <table_name>` to inspect conformed foundation schemas. Missing tables are auto-fetched on demand. Find `<sap_foundation_module_id>` under `data.modules.foundations` in `<config_path>` (the entry with `modulePath: cortex.sap.foundations.sap`).
- **DDIC Inspection:** `uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict`, then `show` with the same flags and `--format yaml` (keys, ABAP types, check tables, domain values; see `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`). `<sap_data_source_id>` is the SAP foundation's `dataSourceId`.

---

## 3. Modeling Standards
Modeling rules are defined once in [data_modeling_standards](../../../data_modeling_standards/SKILL.md) and [sap_patterns](../../../data_modeling_standards/references/source_patterns/sap_patterns.md): traceability suffixes, customer-namespace fields (`ZZ*`/`YY*`, `Z*`/`Y*` tables), audit columns (`recordstamp`), `client_mandt` grain and joins, `tcurx` currency shift, native dates (never `'00000000'`), 14-digit validity timestamps, `includes/date.js` and FI sign handling. Apply them; this guide lists only version-specific points.

---

## 4. ECC Quirks
- **Table Schema Differences vs S/4:**
  - ECC uses `BSEG` / `BSIS` / `BSAS` for financial documents, whereas S/4 introduces `ACDOCA`.
  - ECC material master fields in `MARA` / `MARC` vs S/4 extended material lengths (40-char `MATNR`).
- **No `NETDT`:** ECC `BSEG`/`BSIK`/`BSID` do not persist the net due date. Derive it from `ZFBDT` + `ZBD1T`/`ZBD2T`/`ZBD3T` (see Example A in the sap_product definitions template).

---

## 5. Builder & Templates
- **Builder:** `builder: sap_product`, the same templates as S/4: [manifest](../../assets/sap_product/manifest.yaml.md), [table settings](../../assets/sap_product/table_settings.yaml.md), [definitions](../../assets/sap_product/definitions.js.md), [definition rules](../../assets/definitions_rules.md).
- ECC-only tables go under `tables.ecc` in the manifest, their definitions under `definitions/ecc/`, and their settings under the `ecc:` key.
