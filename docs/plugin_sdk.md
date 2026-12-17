# Cortex 7.1 Python Plugin SDK (`common.sdk`)

This guide documents the **Tier 3 Python Plugin SDK** (`common.sdk`) for building custom Data Foundations, Data Products, and External Catalogs in Cortex Framework 7.1.

---

## 1. Architectural Contract Surfaces & CI Enforcement

Cortex 7.1 separates core orchestration from vendor/domain content across four explicit contract surfaces:

| Contract Surface | Scope | Mechanism |
| :--- | :--- | :--- |
| **Tier 1 — Declarative YAML** | Workspace & module authors (no Python required) | `config.yaml`, `manifest.yaml`, `table_settings.yaml` / `table_settings.default.yaml`, and `annotations/<table>.yaml`. |
| **Tier 2 — Model Runtime JS** | Dataform SQLX/JS model definitions | Vendor-neutral Dataform runtime helpers in `includes/*.js` (`publisher.js`, `publish_config.js`, `security_helper.js`, `incremental.js`, `assertion_helper.js`, `blocking_assertions.js`, `sql_helper.js`, `label_helper.js`, `date.js`) plus injected `moduleContext` and `tableConfig`. |
| **Tier 3 — Python Plugin SDK (`common.sdk`)** | Custom builders, schemas, and metadata providers | Single public Python import surface (`from common.sdk import ...`) backed by strict protocols, Pydantic v2 models, and immutable `ResolvedWorkspace` IR nodes. |
| **Content ↔ Content Data Contract** | Cross-module BigQuery dependencies | Declared upstream `dependencies` in `manifest.yaml` bound via `dependencyBindings` in `config.yaml` (`ResolvedFoundationModule`, `ResolvedProductModule`, or `ResolvedCatalogBinding`). |

### Automated Boundary Enforcement (`test_architecture_boundaries.py`)

CI enforces architectural invariants across `src/`:

- **Zero Multi-Coordinate or Legacy Registry Imports**: Neither `common.registry` nor `data_modules.<ns>.*` imports are permitted anywhere. Content packages always import via `common.sdk` or single-coordinate `<namespace>.*` paths.
- **Rule 1 — Vendor-Free Kernel**: `src/common/**` never imports `tools.*` or any content `<namespace>.*`; kernel modules outside the first-party SDK domain plugin files and `common.sdk` remain 100% vendor-free; and `src/common/schemas/**` and `src/common/utils/**` never import `common.services.*`, `common.clients.*`, `common.deployers.*`, `common.builders.*`, `common.metadata.*`, or `common.sdk`.
- **Rule 2 — Isolated Thin CLIs**: `src/tools/*.py` entry points never import sibling `tools.*` modules or content `<namespace>.*` packages.
- **Rule 3 — `common.sdk` Firewall**: Content modules under `src/data_modules/<ns>/**` import from `common` **exclusively** via `common.sdk` (lazy runtime-only `common.clients.*` imports inside functions/methods are the sole permitted exception for live GCP execution).
- **Rule 4 — Offline Resolution Guarantee**: Importing builder classes and running `ModuleCatalog`, `BuilderResolver`, and `WorkspaceResolver.resolve(...)` never imports `google.cloud.bigquery` at module top-level. Live BigQuery/GCP clients and `metadata` modules must be imported lazily inside runtime methods.
- **Rule 5 — Root-Anchored Extension Layout, `<namespace>/includes/`, Two-Boundary `assertions/`, & Layer DAG**: Pure-content peer namespaces (`cortex_samples`, `cortex_v6_compatibility`) contain `0` `.py` files, while first-party `cortex` and custom extension namespaces keep all Python files strictly under `<namespace>/{builders,metadata,schemas}/` (`0` `.py` files in content blueprint directories and `0` `__init__.py` files anywhere under `<namespace>/`, preserving multi-root PEP 420 namespace merging); shared Dataform JS helpers live strictly at `<namespace>/includes/*.js` (`0` nested `<ns>/<seg>/includes/` or blueprint-local `<module_dir>/includes/` directories); and SQL `assertions/` directories live strictly at `<namespace>/assertions/` (reusable templates) or inside a leaf blueprint `<module_dir>/assertions/` (`0` intermediate `<ns>/<seg>/assertions/` directories). Internally, `<ns>/schemas/` never imports `<ns>.metadata.*`, `<ns>.builders.*`, `common.clients.*`, or `google.cloud.*`; `<ns>/metadata/` never imports `<ns>.builders.*`; `<ns>/builders/` imports `<ns>.metadata.*` strictly lazily inside factory methods; and connector modules (`sap_*` vs `sfdc_*`) remain horizontally isolated.
- **Rule 6 — Shipped Peer Namespace Isolation**: Shipped peer namespaces (`cortex`, `cortex_samples`, `cortex_v6_compatibility`) have zero cross-namespace Python imports and zero cross-namespace `builder:` references (`BuilderResolver` rejects cross-namespace `<other_ns>.<builder>` and `<other_ns>.*:<Class>` references). Pure-content peer namespaces compile standalone with `cortex` completely unmounted using built-in SDK product builders (`sap_product`, `versioned_product`, `flat_product`).

---

## 2. Namespace & Builder Discovery

### Single-Coordinate Namespace Imports (`LocalNamespaceFinder`)

Cortex resolves built-in PEP 420 native namespace packages directly and mounts workspace/entry-point overrides via `LocalNamespaceFinder` on `sys.meta_path` without mutating `sys.path`:

- **Built-in & wheel-installed namespaces**: Shipped Cortex namespaces (`cortex`, `cortex_samples`, `cortex_v6_compatibility`) and installed `cortex.namespaces` extension wheels resolve natively via PEP 420 `PathFinder` (or `LocalNamespaceFinder` for multi-portion overlays).
- **Strict workspace allowlist (`config.yaml` `data.namespaces`)**: When `data.namespaces` is present in `config.yaml`, it acts as an explicit strict allowlist — only listed namespaces are indexed by `ModuleCatalog` and permitted for `<pkg.mod>:<Class>` builder imports (`namespaces: []` is a valid strict-empty allowlist, while omitting the `namespaces` key entirely enables auto-discovery of installed packages). Each entry takes an optional `path`:
  - Omit `path` (`- name: cortex`, `- name: partner_erp`) to resolve the namespace from an installed `cortex.namespaces` package (built-in or third-party wheel).
  - Set `path` (`- name: custom_domain` + `path: ../src/data_modules/custom_domain`) to mount a local directory relative to `config.yaml`. Only the shipped namespaces are built-in: a custom namespace needs `path` even when its directory sits next to them under `src/data_modules` in a source checkout, so the same `config.yaml` works against a wheel install.
  - A path-less entry is not an override. The namespace keeps resolving through package discovery, so a failing `cortex.namespaces` entry point for it is reported the same way as under auto-discovery. Only a namespace listed solely with `path` bypasses its entry point.
  - Combine a local override root with an installed package fallback by listing two entries for the same namespace in priority order (e.g., `[{name: cortex, path: ../override}, {name: cortex}]`).
- **Third-party Python wheels (`cortex.namespaces` entry points)**: Installed packages can expose namespaces via `pyproject.toml`:
  ```toml
  [project.entry-points."cortex.namespaces"]
  partner_erp = "partner_erp_pkg:get_namespace_root"
  ```
  The entry point may resolve to a `pathlib.Path` / `str` directory, a zero-arg callable returning a path, or an imported package with `__path__` (activate it in `config.yaml` with `- name: partner_erp`).
- **Reserved names**: Python keywords, standard-library module names, and Cortex internal packages (`common`, `tools`, `data_modules`, `dataform_includes`, `tests`) are rejected by `RESERVED_NAMESPACE_NAMES`.

### `manifest.yaml` `builder:` Syntax & Resolution Precedence

Every module directory contains a `manifest.yaml` validated by `ManifestConfig`. `BuilderResolver.resolve_module_builder` resolves `manifest.builder` deterministically without import-side-effect registries:

| Syntax in `manifest.yaml` | Meaning | Example |
| :--- | :--- | :--- |
| `<name>` | Unqualified `plugin_id` / `plugin_aliases` resolved across current namespace `<namespace>/builders/**/*.py`, built-in SDK builders (`flat_product`, `versioned_product`, `sap_product`), and `cortex.builders` entry points *(legacy aliases `sap_bdc_product`, `generic_product`, `composite_product`, `generic_composite_product`, `sfdc`, local `./builder.py`, and nested `<ns>/<seg>/builders/` emit `DeprecationWarning`)* | `builder: sap_product` or `builder: flat_product` |
| `<current_ns>.<name>` | Same-namespace shared builder lookup matching `plugin_id` / `plugin_aliases` in `<current_ns>/builders/` *(cross-namespace `<other_ns>.<name>` references are rejected)* | `builder: partner_erp.custom_product` |
| `<pkg.mod>:<Class>` | Explicit Python module and class FQN within the current namespace or a registered `cortex.builders` entry-point module *(cross-namespace `<other_ns>.*:<Class>` references are rejected)* | `builder: partner_erp.builders.custom_product:CustomProductBuilder` |
| *(omitted)* (`./builder.py`) | **Deprecated (7.1, removed in 8.0)**: Implicit blueprint-local `<module_dir>/builder.py` (emits `DeprecationWarning`; move to `<namespace>/builders/` and set `plugin_id`) | Legacy 7.0 foundation `builder.py` |

Third-party distributions can also register standalone `ModuleBuilder` or `CatalogBuilder` classes directly via the `cortex.builders` entry-point group:

```toml
[project.entry-points."cortex.builders"]
acme_product = "acme_cortex.builders:AcmeProductBuilder"
```

### In-Memory Testing & Embedding (`PluginOverrides`)

Tests and embedded callers can override module or catalog builders at highest precedence (Tier 1) without touching disk or entry points:

```python
from common.sdk import PluginOverrides

overrides = PluginOverrides(
    builders={"custom_product": MyCustomProductBuilder},
    catalog_builders={"custom_catalog": MyCustomCatalogBuilder},
)
```

---

## 3. Product & Catalog Builders

All builders inherit from `BaseBuilder[TNode]` and execute against an immutable semantic IR node (`ResolvedCatalog`, `ResolvedFoundationModule`, or `ResolvedProductModule`) plus a mutable `BuildContext`.

### Hierarchy Overview

- **`BaseBuilder[TNode]`**: Root abstract base class declaring `plugin_id`, `plugin_aliases`, `legacy_aliases`, `load_annotation_file(yaml_path)`, and abstract `build(node, ctx)`.
- **`CatalogBuilder(BaseBuilder[ResolvedCatalog])`**: Concrete base class for external catalog plugins (such as BigLake Delta Sharing and Analytics Hub) providing a shared `build(node, ctx)` implementation that discovers shared tables via `CatalogService`, formats source schemas via overridable `format_source_schema(record)`, and registers Dataform sources via `ctx.add_source(...)`.
- **`ModuleBuilder[TNode](BaseBuilder[TNode])`**: Shared base class for manifest-backed foundation and product builders.
- **`FlatProductBuilder(ModuleBuilder[ResolvedProductModule])`**: Compiles flat `definitions/*.js` and `definitions/*.sqlx` Data Product modules (`plugin_id = "flat_product"`, `legacy_aliases = ("sap_bdc_product",)`, `table_settings_schema = FlatProductTableSettings`).
- **`VersionedProductBuilder(FlatProductBuilder)`**: Variant-aware product builder (`plugin_id = "versioned_product"`, `table_settings_schema = VersionedProductTableSettings`) that merges `common` + `<active_variant>` table settings, overlays `definitions/<active_variant>/` atop `definitions/common/`, and automatically validates override sections and `active_variant` against blueprint-derived `known_variants` (inferred from `table_settings.default.yaml`, `definitions/` subdirectories, and `manifest.yaml` `dependencies` with zero extra manifest fields).
- **`SapProductBuilder(VersionedProductBuilder)`**: Built-in versioned product builder (`plugin_id = "sap_product"`, `table_settings_schema = SapProductTableSettings`) shared across SAP ECC and S/4HANA products in `cortex`, `cortex_samples`, `cortex_v6_compatibility`, and customer namespaces.

### Key Class Attributes & Extension Hooks

| Attribute / Method | Defined On | Purpose |
| :--- | :--- | :--- |
| `plugin_id: ClassVar[str \| None]` | `BaseBuilder` | Primary identifier matched by `<name>` and `<ns>.<name>` in `manifest.yaml`. |
| `plugin_aliases: ClassVar[tuple[str, ...]]` | `BaseBuilder` | Active non-deprecated aliases for `plugin_id`. |
| `legacy_aliases: ClassVar[tuple[str, ...]]` | `BaseBuilder` | Backwards-compatible 7.0 aliases; resolving via `legacy_aliases` emits `DeprecationWarning`. |
| `module_settings_schema_cls: ClassVar[type[Any] \| None]` | `ModuleBuilder` | Optional Pydantic model class used by `WorkspaceResolver` to validate `moduleSettings` on foundation or product modules. When `None`, `moduleSettings` is preserved as an immutable `Mapping`. |
| `table_settings_schema: ClassVar[type[BaseModel] \| None]` | `ModuleBuilder` | Pydantic model class validating `table_settings.yaml` / `inlineTableSettings` (on `FlatProductBuilder` subclasses, must satisfy `ProductTableSettingsProtocol` via `FlatProductTableSettings`, `VersionedProductTableSettings`, or `ProductTableSettingsBase`; on `FoundationBuilder` subclasses, must satisfy `FoundationTableSettingsProtocol`; both enforced via `__init_subclass__`). |
| `variant_domain: ClassVar[str \| None]` | `ModuleBuilder` | Variant domain key (e.g., `"sap"`) propagated through `ResolvedWorkspace` dependency graphs. |
| `requires_variant: ClassVar[bool]` | `ModuleBuilder` | When `True` (default on `VersionedProductBuilder`), resolves `active_variant` from an unambiguous single-domain upstream variant even when `variant_domain` is `None`. |
| `get_module_variant(cls, module_settings)` | `ModuleBuilder` | Classmethod extracting a `ModuleVariant(domain=..., value=...)` from validated `module_settings` (requires declaring matching `variant_domain` on the builder class). |
| `get_includes_dirs(cls)` | `ModuleBuilder` | Classmethod returning shared Dataform JS `includes/` directories staged by this plugin (defaults to `cls.resolve_namespace_subdirs("includes", reverse=True)` across owning and inherited MRO namespaces). Directories returned by an explicit override are staged as-is: the `data.namespaces` allowlist governs what the framework discovers (blueprints, builders by name, and lineage-derived includes and assertions), not what builder code does. |
| `get_shared_assertion_dirs(cls)` | `ModuleBuilder` | Classmethod returning shared SQL assertion template directories searched for custom rules (defaults to `cls.resolve_namespace_subdirs("assertions", reverse=False)` across owning and inherited MRO namespaces). |
| `mro_namespaces(cls)` | `ModuleBuilder` | Classmethod returning the owning and inherited data namespaces of the builder in MRO order. Under a strict `data.namespaces` allowlist, every installed namespace returned here must be listed, otherwise resolution fails. |
| `resolve_namespace_subdirs(cls, subdir, *, reverse=False)` | `ModuleBuilder` | Classmethod resolving existing `<subdir>` directories across owning and inherited PEP 420 MRO namespaces without importing intermediate subpackages. |
| `resolve_package_subdirs(package_name, subdir, *, reverse=False)` | `ModuleBuilder` | Static helper resolving existing `<subdir>` directories across all mounted namespace roots of `package_name`. |
| `format_source_schema(self, record)` | `CatalogBuilder` | Formats a discovered `CatalogTableMetadata` record into the Dataform source `schema` string registered in `BuildContext`. |
| `build_module_context(self, resolved_module)` | `FlatProductBuilder` | Builds the JSON-serializable `moduleContext` object injected at `// ___MODULE_CONTEXT___` (defaulting to `{"moduleId": resolved_module.module_id}`; override to inject custom fields). |
| `build(self, node, ctx)` | `BaseBuilder` | Executes code generation for `node`, writing definitions under `ctx.module_output_dir(node)` and registering entries in `ctx`. |

### Example: Custom Product Builder in `<namespace>/builders/` with Typed `moduleSettings`

```python
# acme/builders/finance_product_builder.py (0 __init__.py files anywhere in acme/)
# Shared JS helpers in acme/includes/*.js and SQL templates in acme/assertions/*.sql
# are inherited automatically via ModuleBuilder.get_includes_dirs() and get_shared_assertion_dirs().
from typing import ClassVar
import pydantic

from common.sdk import CortexBaseModel, FlatProductBuilder, FlatProductTableSettings


class FinanceProductSettings(CortexBaseModel):
    reporting_currency: str = pydantic.Field(alias="reportingCurrency")
    fiscal_year_start_month: int = pydantic.Field(default=1, alias="fiscalYearStartMonth")


class AcmeFinanceProductBuilder(FlatProductBuilder):
    plugin_id: ClassVar[str | None] = "acme_finance_product"
    module_settings_schema_cls = FinanceProductSettings
    table_settings_schema = FlatProductTableSettings
```

When a product declares `moduleSettings` in `config.yaml`, `FlatProductBuilder` (and subclasses such as `VersionedProductBuilder` and `SapProductBuilder`) serializes the validated payload and emits it as a literal JSON object at `config.product[<moduleId>].moduleSettings` inside the generated Dataform `includes/config.js` (using Pydantic field aliases when `module_settings_schema_cls` is set). Because the payload is registered as a literal value rather than `workflow_settings.yaml` `vars`, falsy and null values (`0`, `false`, `""`, `null`) and nested arrays/objects are preserved intact without colliding variable names. Non-finite numbers (`NaN`, `Infinity`) and non-JSON-serializable values (e.g., `bytes` or arbitrary Python objects) are rejected at build time with `CortexConfigError`. Dataform JS definitions can read `const moduleConfig = config.product[moduleContext.moduleId];` and access `moduleConfig.moduleSettings?.reportingCurrency`.

---

## 4. Foundation Builder

`FoundationBuilder` (`ModuleBuilder[ResolvedFoundationModule]`) is the concrete template-method base class for Data Foundation plugins. Its `build(node, ctx)` lifecycle automatically registers `config.foundation[node.module_id]` (when non-external with a target dataset), runs `validate_foundation_node(node)`, filters `get_typed_table_items(node)` via `filter_required_tables(...)`, prepares runtime metadata via `prepare_metadata(...)`, registers raw sources via `register_table_sources(..., provider=...)` (for `external: true` foundations it registers the sources without a provider and stops there), resolves per-table columns (`get_table_columns(...)`), 3-tier security (`resolve_table_security_for_item(...)`), annotations, assertions, clustering, and labels, emits `.js` definitions via `render_table_js(...)`, and records blocking assertions.

- **Injecting a metadata provider:** The framework calls `build(node, ctx)`, which runs `build_foundation(node, ctx)`. Offline builds and tests call `build_foundation(node, ctx, provider=my_provider)`; `provider` (and any further keyword arguments) is passed to `prepare_metadata(node, tables_to_process, ctx, **kwargs)`, whose result `render_table_js(...)` receives as `provider`. An override of `prepare_metadata` returns `kwargs.get("provider")` when it is set and creates its own provider otherwise. A builder that wants `build` itself to accept `provider` overrides it to forward to `build_foundation`, as the SAP and Salesforce builders do.
- **Row- and Column-Level Security (`supports_table_security`, `get_table_columns`, `security`):** `FoundationBuilder.get_table_columns(node=..., table_config=..., provider=...)` returns physical column names (`Sequence[str] | None`) used to evaluate Tier 2/Tier 3 column tags and row-level security before rendering (defaulting to looking up `table_config.resolved_source_table_name` when `provider` is a `Mapping`). Subclasses that emit resolved table security into their generated `.js` files set `supports_table_security: ClassVar[bool] = True`, accept `security: dict[str, Any] | None = None` in `render_table_js(...)`, and serialize `security` into the table configuration. When active security resolves for a table on a builder with `supports_table_security = False` (or when `render_table_js` fails to consume/serialize a non-`None` `security` payload), `build_foundation` fails closed with `CortexConfigError`.
- **Partition settings:** `FoundationBuilder.resolve_partition_details(table_config, column_types, target_name)` returns the table's `partitionDetails` plus the column's physical `dataType`. When `column_types` has the partition column it raises `CortexConfigError` for settings BigQuery would reject for that column (unpartitionable column type, `integer` declared for a non-`INT64` column or the reverse, a `timeGrain` the column's type does not support) and logs a warning when a stated `dataType` differs from the column's type; when it does not, the settings are checked against the type they state (`INT64` for `integer`, otherwise the `dataType` fallback) and a warning is logged; `partitionType: time` without a `dataType` fallback states no type, so the details are returned without `dataType` and `sql_helper.getPartitionExpression` assumes a `DATE` column (`TIMESTAMP` for the `hour` grain). Settings that no column could satisfy (incomplete or invalid integer range, `timeGrain` or `dataType` on `integer`, range settings on `time`, unknown `timeGrain`) are rejected earlier by `PartitionDetails`, when the table settings are loaded.
- **Target partition pruning (`resolve_partition_pruning`, `resolve_lookback_minutes`):** `FoundationBuilder.resolve_partition_pruning(table_config, target_name, *, column_types=None, default_lookback_minutes=0)` compiles declarative `target.partitionPruning` (`PartitionPruning`: mutually exclusive positive `lookbackDays` / `lookbackHours` (`>= 1`), or static `minValue`, plus optional IANA `timeZone` defaulting to `"UTC"` for rolling `DATE`/`DATETIME` bounds) into a BigQuery `MERGE ON` predicate (or `None` when unset) for CDC foundation builders (`source.isCdc: true`). Opting into `partitionPruning` requires `partitionDetails` with an explicit column type (`dataType` on `partitionType: time`, or `partitionType: integer` for `INT64`), rejects rolling windows that do not strictly exceed the table's effective steady-state `lookbackMinutes`, and fails closed with `CortexConfigError` when `source` is missing, `source.is_cdc` is not `True`, or `column_types` reveals a physical type mismatch. Rolling lookbacks (`lookbackDays` / `lookbackHours`) automatically snap down to the configured `partitionDetails.timeGrain` boundary (`DATE_TRUNC` / `DATETIME_TRUNC` / `TIMESTAMP_TRUNC(..., 'UTC')`) so BigQuery never skips matching rows inside an already-scanned partition; static `minValue` floors are emitted unsnapped. BigQuery's `__NULL__` partition does not match range predicates (tables that update rows across `NULL` partitions are excluded from opt-in pruning). Active `unique_key` assertions with `prunePartition: true` on the same table are rejected so cross-partition duplicates cannot escape detection, and an opt-in build-time warning reports the effective steady-state `lookbackMinutes` (and notes when rolling `DATE`/`DATETIME` bounds default to `timeZone='UTC'`), reminding operators that the partition column must remain immutable and that any rolling window must exceed the business update horizon plus effective steady-state `lookbackMinutes`. On products, legacy raw `bigquery.updatePartitionFilter` is deprecated for removal in Cortex 8.0 and cannot be combined with `partitionPruning`. Runtime partition filter suppression is governed in one place per execution path (`publisher.js` for `publish()`, `sap_cdc.js` for SAP `operate()`) by the 3-state Dataform variable `vars.cortex_partition_filter_mode` (`auto` [default when unset or empty], `disabled`, `force_enabled`; invalid values fail closed on opted-in incremental/CDC tables): `auto` suppresses the compiled `updatePartitionFilter` automatically when a runtime replay variable (`--vars=cortex_watermark_override=2025-01-01T00:00:00Z` — strict ISO-8601/RFC 3339 with explicit `Z` or `±HH[:MM]` offset within `±14:00`, strictly after `1900-01-01 00:00:00+00`, and not in the future — or `--vars=cortex_lookback_minutes=<N>` with `0 < N <= 5259600`) is active while preserving pruning under declarative steady-state `lookbackMinutes` (and Salesforce's default 10-minute lookback); `disabled` always suppresses `updatePartitionFilter`; `force_enabled` keeps `updatePartitionFilter` active even during runtime replays. Declarative YAML `bigquery.requirePartitionFilter: true` is supported on products only; foundation `requirePartitionFilter` handling applies only to custom JS configurations (`publish_config.js` and `sfdc_cdc.js` propagate `requirePartitionFilter: true` to table creation options, whereas `sap_cdc.js` guards DML/MERGE predicates without emitting `OPTIONS(require_partition_filter=true)` in cold-start `CREATE TABLE` DDL). Whenever `requirePartitionFilter: true` is active on an incremental/CDC table and no rolling `updatePartitionFilter` remains (whether suppressed or unconfigured), `publisher.js`, `security_helper.js`, and `sap_cdc.js` emit an all-partitions predicate so BI consumer guardrails do not block ETL merges. `FoundationBuilder.resolve_lookback_minutes(table_config, target_name)` validates and returns declarative steady-state `target.lookbackMinutes` (`0..5259600`, up to 10 years, shared with JS `sql_helper.parseLookbackMinutes`) for CDC foundation tables.
- **Cluster settings:** `FoundationBuilder.resolve_cluster_details(table_config, column_types, target_name)` returns the table's `clusterDetails`, or `None` when there are none or the column list is empty. With `column_types` it raises `CortexConfigError` for a cluster column of a type BigQuery cannot cluster by (`FLOAT64`, `BYTES`, `JSON`, `TIME`, `INTERVAL`, `STRUCT`, `ARRAY`) and logs one warning naming the cluster columns `column_types` does not have; without it nothing is checked. `ClusterDetails` itself rejects more than four columns and a column listed twice when the table settings are loaded. The base lifecycle calls it without `column_types`, so a builder that knows the table's schema passes it from `render_table_js`.
- **Shared Dataform helpers for foundation scripts** (core includes, staged into every build): `sql_helper.getPartitionExpression(partition)` renders the partition expression for those partition details; foundation merge scripts preserve `NULL` composite key values (using null-safe `MERGE ON` equality rather than `WHERE <key> IS NOT NULL` source pre-filtering), enforce non-nullability solely through `assertion_helper.getBlockingAssertionQueries(...)` and `assertion_helper.buildBlockingChecksSql(checks, dropOnFailureTargetRef)`, and check `security_helper.shouldForceGovernedFullRefresh(name, targetName, config)` to honor one-off `--vars='cortex_full_refresh=<table>;<table2>'` (shell-quoted `;`, `|`, or whitespace list, or `true` across all matching tables — never persisted in scheduled release configs) on `operate(..., { hasOutput: true })` CDC actions where Dataform `--full-refresh` is a no-op.

---

## 5. Metadata Provider & Schema Models

- **`MetadataProvider`**: Abstract runtime interface (`get_schema_and_keys(project_id, dataset_id, table, is_cdc=True, **kwargs)`) retrieving `(columns, primary_keys, column_types)` for foundation compilation. Keep `google.cloud.bigquery` imports lazy inside runtime methods or provider modules.
- **Metadata Schema Models**: `TableMetadata` (with `TableOrigin` and `TableProperties`) and `ColumnMetadata` represent canonical table/column metadata records persisted in `.cortex/cache/`.

---

## 6. Complete `common.sdk.__all__` Symbol Reference

Every public symbol exported by `common.sdk` (84 total, sorted alphabetically inside `__all__`) is listed below by category. Content plugins under `src/data_modules/<ns>/**` must import Cortex kernel symbols exclusively from `common.sdk`.

### Builders & Build Context (13)

| Symbol | Kind | Summary |
| :--- | :--- | :--- |
| `AssertionBuildContext` | Dataclass | Module-level search paths, severity policy, and blocking assertion accumulator for table assertions. |
| `BaseBuilder` | ABC | Abstract root base class for all module and catalog builders. |
| `BuildContext` | Dataclass | Mutable workspace build accumulator (`sources`, `config_entries`, `blocking_assertions`, output dir). |
| `CatalogBuilder` | Class | Concrete base class for external catalog builders (`ResolvedCatalog`) with overridable `format_source_schema`. |
| `FlatProductBuilder` | Class | Builder for flat (`definitions/*.js`, `*.sqlx`) Data Product modules (`plugin_id = "flat_product"`). |
| `FoundationBuilder` | Class | Concrete template-method base class for Data Foundation builders (`ResolvedFoundationModule`). |
| `ModuleBuilder` | ABC | Shared base class for manifest-backed foundation and product builders (including `resolve_namespace_subdirs` and `resolve_package_subdirs`). |
| `PluginOverrides` | Dataclass | Immutable highest-precedence in-memory builder overrides (`builders`, `catalog_builders`). |
| `ProductBuilder` | Class | Backward-compatible alias for `FlatProductBuilder`. |
| `SapProductBuilder` | Class | Built-in versioned Data Product builder for SAP ECC and S/4HANA (`plugin_id = "sap_product"`). |
| `SecurityBuildContext` | Dataclass | Module-level inputs (`module_id`, `module_config`, `global_config`, `workspace`, `sources_registry`, `tracker`, `catalog_service`) for resolving 3-tier security. |
| `Source` | NamedTuple | Centralized Dataform source coordinate `(project, dataset, table)`. |
| `VersionedProductBuilder` | Class | Builder for variant-sectioned (`common` + `<variant>`) Data Product modules. |

### Resolved Workspace IR (`workspace_schema`) (7)

| Symbol | Kind | Summary |
| :--- | :--- | :--- |
| `BuildStage` | Dataclass | Topological DAG execution stage grouping independent build nodes. |
| `ResolvedCatalog` | Dataclass | Resolved external catalog node (`lakehouse_delta_share` or `analytics_hub`). |
| `ResolvedCatalogBinding` | Dataclass | Polymorphic upstream binding for catalog references in `dependencyBindings`. |
| `ResolvedFoundationModule` | Dataclass | Immutable semantic IR node for a resolved Data Foundation module. |
| `ResolvedModule` | Dataclass | Shared semantic IR base fields for resolved foundation and product modules. |
| `ResolvedProductModule` | Dataclass | Immutable semantic IR node for a resolved Data Product module. |
| `ResolvedWorkspace` | Dataclass | Complete offline-resolved workspace DAG, catalogs, modules, agents, and `resolution_errors`. |

### Protocols & Structural Contracts (`protocols`) (8)

| Symbol | Kind | Summary |
| :--- | :--- | :--- |
| `BuildNodeProtocol` | Protocol | Structural protocol implemented by buildable workspace DAG nodes. |
| `FoundationTableItemProtocol` | Protocol | Structural protocol for a single foundation table entry (`source`, `target`, `assertions`). |
| `FoundationTableSettingsProtocol` | Protocol | Structural protocol for foundation `table_settings.yaml` models. |
| `ModuleBuilderProtocol` | Protocol | Structural protocol for `ModuleBuilder` classes stored on `ResolvedModule`. |
| `ModuleVariant` | Dataclass | Domain-scoped variant pair `(domain, value)` (for example, `ModuleVariant("sap", "s4")`). |
| `ProductTableSettingsProtocol` | Protocol | Structural protocol for product `table_settings.yaml` models. |
| `TableSettingsProtocol` | Protocol | Base protocol satisfied by foundation, product, and catalog table settings. |
| `UpstreamSourceBindingProtocol` | Protocol | Polymorphic protocol for upstream module and catalog dependency bindings. |

### Configuration, Manifest, Annotation & Table Settings Schemas (40)

| Symbol | Kind | Summary |
| :--- | :--- | :--- |
| `AllowedValue` | Type Alias | Strict scalar literal type (`StrictStr \| StrictInt \| StrictFiniteFloat`) accepted in assertion value lists and filters. |
| `BaseFoundationTableItem` | Pydantic Model | Base foundation table mapping item (`source`, `target`, `deployAlways`, `assertions`) for foundation `table_settings.yaml` schemas. |
| `BaseFoundationTarget` | Pydantic Model | Base target configuration (`tableName`, `partitionDetails`, `partitionPruning`, `lookbackMinutes`, `clusterDetails`, `bigQueryLabels`, `dataformTags`, `assertions`) for foundation items. |
| `BaseSchemaModel` | Pydantic Model | CamelCase-aliased Pydantic base model (`extra="ignore"`) for `table_settings.yaml` schemas (`StrictAssertionSchemaModel` enforces `extra="forbid"`). |
| `BigQueryLabel` | Pydantic Model | Validated BigQuery label key/value model (`key`, `value`; rejects unknown keys with `extra="forbid"`). |
| `CatalogTableSettings` | Pydantic Model | Canonical table whitelist (`tables`, `variants`) for external catalogs (`lakehouse_delta_share` and `analytics_hub`). |
| `ClusterDetails` | Pydantic Model | BigQuery clustering column list (`columns`, at most four unique columns; rejects unknown keys with `extra="forbid"`). |
| `ConfigModuleCategory` | StrEnum | Configuration category enum (`foundation`, `product`). |
| `CortexBaseModel` | Pydantic Model | Strict camelCase-only base model (`extra="forbid"`, `populate_by_name=False`) for `config.yaml` and `moduleSettings` schemas. |
| `CustomRuleConfig` | Pydantic Model | Custom SQL template assertion rule configuration. |
| `DataFoundationModuleConfig` | Pydantic Model | `config.yaml` entry for a Data Foundation module. |
| `DataProductModuleConfig` | Pydantic Model | `config.yaml` entry for a Data Product module. |
| `DatasetConfig` | Pydantic Model | `config.yaml` dataset entry (`id`, `projectId`, `datasetId`). |
| `FieldAnnotation` | Pydantic Model | Column/STRUCT field description annotation in `annotations/<table>.yaml`. |
| `FlatProductTableSettings` | Pydantic Model | Root mapping `table_key -> ProductTableItem` for flat Data Products. |
| `GlobalConfig` | Pydantic Model | Top-level validated `config.yaml` model. |
| `ManifestConfig` | Pydantic Model | Validated `manifest.yaml` schema (`category`, `builder`, `dependencies`, `displayName`, `description`, `documentation`, `labels`; rejects unknown keys with `extra="forbid"`, while stripping deprecated `type` with a warning). |
| `MaterializationType` | StrEnum | Table materialization enum (`table`, `view`, `incremental`). |
| `ModuleCategory` | StrEnum | Blueprint manifest category enum (`foundation`, `source_aligned_product`, `consumption_product`). |
| `ModuleDependencyInfo` | Pydantic Model | Unversioned upstream dependency entry in `manifest.yaml` (rejects unknown keys with `extra="forbid"`). |
| `NonEmptyString` | Type Alias | Annotated stripped non-empty `str` type for schema fields. |
| `ParityConversion` | StrEnum | Enumeration of metric conversions applied before `cross_layer_parity` comparisons. |
| `ParityMetricConfig` | Pydantic Model | Metric specification (`name`, `column`, `parentColumn`, `conversion`, `currencyColumn`, `parentCurrencyColumn`) for `cross_layer_parity` assertions. |
| `PartitionDataType` | StrEnum | Column data type enum (`DATE`, `DATETIME`, `TIMESTAMP`) for time-partitioned tables. |
| `PartitionDetails` | Pydantic Model | Declarative BigQuery time/integer-range partition settings (`column`, `partitionType`, `dataType`, `timeGrain`, `rangeStart`, `rangeEnd`, `rangeInterval`; rejects unknown keys with `extra="forbid"`). |
| `PartitionPruning` | Pydantic Model | Declarative target partition pruning policy (`lookbackDays`, `lookbackHours`, or `minValue`, plus optional IANA `timeZone`; rejects unknown keys with `extra="forbid"`). |
| `PartitionType` | StrEnum | Partitioning strategy enum (`time`, `integer`). |
| `ProductTableItem` | Pydantic Model | Per-table product settings (`enabled`, `tableName`, `materializationType`, `partitionDetails`, `partitionPruning`, `lookbackMinutes`, `clusterDetails`, `bigQueryLabels`, `dataformTags`, `assertions`, `bigquery`, `filters`). |
| `ProductTableSettingsBase` | Pydantic Model | Immutable abstract base model (`frozen=True`, `extra="forbid"`, `populate_by_name=True`) accepting both camelCase YAML aliases and snake_case Python field names for custom non-`RootModel` product `table_settings_schema` classes; requires implementing `get_table_map(version)`. |
| `SapProductTableSettings` | Pydantic Model | Versioned product table settings schema restricted to `common`, `ecc`, and `s4` sections. |
| `SapVersion` | StrEnum | Supported SAP ERP variant enum (`ecc`, `s4`). |
| `StandardRuleConfig` | Pydantic Model | Built-in declarative assertion rule configuration (`non_null`, `unique_key`, `range`, `foreign_key`, `accepted_values`, `cross_layer_parity`). |
| `StandardRuleType` | StrEnum | Enumeration of standard assertion rule types. |
| `StrictAssertionSchemaModel` | Pydantic Model | Strict camelCase-aliased base model (`extra="forbid"`) for assertion rule, label, partition, and cluster configurations. |
| `StrictFiniteFloat` | Type Alias | Strict finite `float` type rejecting `NaN` and `Inf` in assertion thresholds and tolerances. |
| `TableAnnotation` | Pydantic Model | Validated `annotations/<table>.yaml` model (`description`, `fields`). |
| `TableAssertionsConfig` | Pydantic Model | Per-table assertion block (`enabled`, `standardRules`, `customRules`). |
| `VersionedDependencyInfo` | Pydantic Model | Variant-scoped upstream dependency entry (`supportedVersions`, `tables`) in `manifest.yaml` (rejects unknown keys with `extra="forbid"`). |
| `VersionedProductTableSettings` | Pydantic Model | Variant-sectioned (`common` + `<variant>`) product table settings schema. |
| `flatten_field_annotations` | Function | Flattens nested `FieldAnnotation` trees into dot-delimited column description maps. |

### Metadata & Provider Interfaces (5)

| Symbol | Kind | Summary |
| :--- | :--- | :--- |
| `ColumnMetadata` | Pydantic Model | Cached column metadata record (`dataType`, `description`, `isPrimaryKey`, `isUniqueKey`). |
| `MetadataProvider` | ABC | Runtime interface retrieving `(columns, primary_keys, column_types)` for foundation compilation. |
| `TableMetadata` | Pydantic Model | Canonical table metadata model persisted by `MetadataManager`. |
| `TableOrigin` | Pydantic Model | Provenance record on `TableMetadata` (`category`, `entryType`, `modulePath`, `moduleId`, `dataSourceId`, `projectId`, `datasetId`, ...). |
| `TableProperties` | Pydantic Model | Physical table properties (`tableType`, `primaryKeys`, `partitionColumn`, `clusterColumns`, `estimatedRowCount`, `tags`) on `TableMetadata`. |

### Errors & Utilities (11)

| Symbol | Kind | Summary |
| :--- | :--- | :--- |
| `CortexBuildError` | Exception | Raised when Dataform compilation or builder execution fails (`CortexError` subclass). |
| `CortexConfigError` | Exception | Raised on invalid configuration, manifest, schema, or builder resolution (`CortexError` subclass). |
| `CortexError` | Exception | Base exception class for all structured Cortex errors (carries optional actionable `hint`). |
| `DataformVar` | Class | Wrapper emitting runtime Dataform variable lookup expressions in generated `includes/config.js`. |
| `get_module_labels` | Function | Computes merged global, module, and table BigQuery labels for a module action. |
| `pascal_to_snake` | Function | Converts `PascalCase` / `camelCase` identifiers to `snake_case`. |
| `sanitize_labels` | Function | Normalizes keys/values to BigQuery label character and length constraints. |
| `validate_column_path` | Function | Validates dot-delimited BigQuery column/STRUCT field paths against identifier rules. |
| `validate_identifier` | Function | Validates SQL/BigQuery identifier strings against injection-safe character rules. |
| `validate_lookback_days` | Function | Validates strictly positive integer `lookbackDays` values (rejecting booleans and non-positive values). |
| `validate_qualified_name` | Function | Validates 1-, 2-, or 3-part BigQuery table references (`table`, `dataset.table`, `project.dataset.table`). |

---

## 7. Migrating 7.0 Custom Python Plugins to 7.1

Custom Python builders written against internal Cortex 7.0 modules require three targeted updates for 7.1:

### 1. Import Firewall (`common.sdk`)

Import core builder base classes, protocols, build context types, and schemas from `common.sdk` (`FlatProductBuilder`, `ProductBuilder`, `VersionedProductBuilder`, `SapProductBuilder`, `FoundationBuilder`, `CatalogBuilder`, `ProductTableSettingsBase`, `BuildContext`, etc.) rather than internal `common.builders.*` or `common.schemas.*` modules. Legacy product builder aliases (`generic_product`, `composite_product`, `generic_composite_product`, `sap_bdc_product`) are deprecated in favor of `flat_product` (specify `materializationType` explicitly on each table in `table_settings.yaml`). The legacy import-side-effect `common.registry` module has been removed; declare builders via `manifest.yaml` `builder:` (`<name>`, `<ns>.<name>`, `<pkg.mod>:<Class>`, or co-located `./builder.py`) or `cortex.builders` package entry points instead.

### 2. Concrete Non-Generic Builders & `build(node, ctx)` Signature

`FlatProductBuilder` (aliased as `ProductBuilder` in `common.sdk`) and `FoundationBuilder` are concrete non-generic base classes in 7.1 (`class MyBuilder(FlatProductBuilder):`, not `ProductBuilder[DataProductModuleConfig]`). The `build(self, node, ctx)` entrypoint receives `(ResolvedModule, BuildContext)` (specifically `ResolvedProductModule` or `ResolvedFoundationModule`) rather than raw 7.0 config models:

```python
# 7.0 (removed)
from common.builders.base import ProductBuilder
from common.schemas.config_schema import DataProductModuleConfig

class CustomProductBuilder(ProductBuilder[DataProductModuleConfig]):
    ...

# 7.1 (canonical)
from common.sdk import BuildContext, FlatProductBuilder, ResolvedProductModule

class CustomProductBuilder(FlatProductBuilder):
    plugin_id = "custom_product"

    def build(self, node: ResolvedProductModule, ctx: BuildContext) -> None:
        super().build(node, ctx)
```

- **Table settings requirement (`table_settings_schema = None`)**: `FlatProductBuilder` inherits `table_settings_schema = FlatProductTableSettings` and requires either a module-level `table_settings.default.yaml` or configured `tableSettings`/`inlineTableSettings` (otherwise `get_effective_table_settings()` raises `CortexConfigError: No table settings found for module '...'`). Custom builders that generate definitions programmatically without a table settings YAML file must explicitly set `table_settings_schema = None` on the builder class.

### 3. Root-Anchored `<namespace>/{builders,metadata,schemas}/` Layout & Relocated Schemas

All namespace Python extensions live directly under `<namespace>/{builders,metadata,schemas}/` with **zero `__init__.py` files** anywhere in the namespace:

- **Blueprint-local `./builder.py` & nested `<ns>/<source>/builders/` are deprecated**: Move custom builders to `<namespace>/builders/<connector>_*_builder.py`, metadata providers to `<namespace>/metadata/`, and Pydantic schemas to `<namespace>/schemas/`, referencing `builder: <plugin_id>` in `manifest.yaml`. Note that while deprecated blueprint-local `./builder.py` modules remain temporarily supported, namespaces mount directly at `<namespace>` (not `data_modules.<namespace>`), so their Python import path is `<module_path>.builder`.
- **Pure-content namespaces (`cortex_samples`, `cortex_v6_compatibility`, customer content forks)**: Require zero Python code and reference built-in SDK product builders (`sap_product`, `versioned_product`, `flat_product`) directly.
- **SAP (`common.sdk` & `cortex.*`)**: `SapProductBuilder`, `SapVersion`, and `SapProductTableSettings` are exported by `common.sdk`; first-party SAP foundation extensions (`SapDataFoundationBuilder`, `SapModule`, `SapLineOfBusiness`, `SapFoundationTableSettings`, `SAPModuleSettings`, `BigQueryMetadataProvider`) live under `cortex.{builders,metadata,schemas}.*`.
- **Salesforce (`cortex.*`)**: First-party Salesforce plugins (`SfdcProductBuilder`, `SfdcFoundationBuilder`, `SfdcFoundationTableSettings`, `SfdcProductTableSettings`, `SfdcMetadataProvider`) live under `cortex.{builders,metadata,schemas}.*`; custom-namespace Salesforce or flat products use `builder: flat_product`.
- **Blueprint & Config Categories (`common.sdk`)**: Obsolete `ModuleType` and `Category` enums were replaced by `ModuleCategory` (`foundation`, `source_aligned_product`, `consumption_product`), `ConfigModuleCategory` (`foundation`, `product`), and `manifest.yaml` `builder:` resolution.
