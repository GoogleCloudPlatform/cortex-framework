# Source System Reference: SAP S/4HANA (sap_s4)

## 1. Overview & Architecture
SAP S/4HANA foundation models replicate physical tables and CDS views from SAP S/4HANA ERP systems into BigQuery. Data products built on S/4HANA standard foundations join raw tables, apply business logic, and expose reporting entities.

---

## 2. Discovery & Metadata Tooling
- **Primary Tool:** `uv run cortex-metadata show --config <config_path> --module-id <sap_foundation_module_id> --table <table_name>` to inspect conformed foundation schemas and native types. Missing tables are auto-fetched on demand. Find `<sap_foundation_module_id>` under `data.modules.foundations` in `<config_path>` (the entry with `modulePath: cortex.sap.foundations.sap`).
- **DDIC Inspection:** `uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict`, then `show` with the same flags and `--format yaml` (keys, ABAP types, check tables, domain values from `DD03L`, `DD04T`, `DD03T`, `DD01L`, `DD07L`/`DD07T`, `DD02L`/`DD02T`, foreign keys from `DD08L`/`DD05S`; see `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`). `<sap_data_source_id>` is the SAP foundation's `dataSourceId`.
- **Field Search:** `uv run cortex-metadata search --config <config_path> "<term>" --module-id <sap_foundation_module_id> --format markdown` to locate fields across conformed foundation models.

---

## 3. Modeling Standards
Modeling rules are defined once in [data_modeling_standards](../../../data_modeling_standards/SKILL.md) and [sap_patterns](../../../data_modeling_standards/references/source_patterns/sap_patterns.md): traceability suffixes, customer-namespace fields (`ZZ*`/`YY*`, `Z*`/`Y*` tables), audit columns (`recordstamp`), `client_mandt` grain and joins, `tcurx` currency shift, native dates (never `'00000000'`), 14-digit validity timestamps, `includes/date.js` and FI sign handling. Apply them; this guide lists only version-specific points.

---

## 4. S/4HANA Quirks
- **CRITICAL - Exclude `_dataaging`:** The SAP S/4HANA internal system field `_dataaging` MUST NOT be included in Dataform `.js` definitions or `annotations/*.yaml`.
- **Contract-First Column Discovery:** in `acdoca` (Universal Journal) the client field is `rclnt` (maps to `client_mandt`), company code is `rbukrs` (maps to `company_code_bukrs`), line item is `docln`/`buzei`, and the document entry date `cpudt` must be joined from `bkpf.cpudt`.
- **Client field name varies:** `rclnt` in `acdoca` / `acdocu`; `client` in `adr6`, `adrc`, `adrct`, `adrt`, `but000`, `but020`. Map each to `client_mandt` (see *Client Joins* in [sap_patterns](../../../data_modeling_standards/references/source_patterns/sap_patterns.md)).
- **Net due date:** S/4 `bseg` persists `netdt`; ECC does not (see the sap_product definitions template).

---

## 5. Builder & Templates
- **Builder:** `builder: sap_product`. Use the templates in `create_data_product/assets/sap_product/`: [manifest](../../assets/sap_product/manifest.yaml.md), [table settings](../../assets/sap_product/table_settings.yaml.md), [definitions](../../assets/sap_product/definitions.js.md), and the shared [definition rules](../../assets/definitions_rules.md).
- **S/4-specific values for those templates:**
  - Dependency key `sapModule`; `modulePath: cortex.sap.foundations.sap`; S/4-only tables (e.g. `acdoca`) go under `tables.s4` in the manifest, and their definitions under `definitions/s4/`.
  - Table settings: separate `ecc:` and `s4:` sections, like the core products (a `common:` section is also merged, but core doesn't use it).
  - `uniqueKeys` are not configured in table settings. Pass them as the 4th argument of `publish_config.getPublishConfig(...)`.
