# Row- and Column-Level Security (Optional)

Use this guide when the user asks for Row-Level Security (BigQuery Row Access Policies) or Column-Level Security (Data Catalog Policy Tags / dynamic data masking) on a data product. The authoritative, fully commented examples are the `BEGIN_SECURITY_*` blocks in `<config_path>.example` (`config/config.yaml.example`).

## Where security lives

| Tier | What | Where |
|:--|:--|:--|
| 1 — Workspace switch & aliases | `enabled`, `autoGrantDataformServiceAccount`, `pipelineServiceAccount`, `policyTags` | `data.security` in `<config_path>` |
| 2 — Domain rules | `domainRules[]` with `columnTags[]` and `mandatoryRowFilters[]`, scoped by `modulePaths` / `moduleIds` | `data.security.domainRules` in `<config_path>` |
| 3 — Table overrides | `security:` on one table | Product entry in `<config_path>`: `inlineTableSettings`, or a custom `tableSettings` file (path relative to the config directory) |

- **Never** put `security` blocks, Policy Tag URIs or IAM principals (`user:`, `group:`, `serviceAccount:`, `domain:`, `principal://`, `principalSet://`) in `manifest.yaml` or `table_settings.default.yaml`. They are environment-specific and belong to `<config_path>`.
- For products, an explicit `inlineTableSettings` / `tableSettings` entry is merged field by field over `table_settings.default.yaml`, so a Tier 3 override only needs the `security:` key of the table (`materializationType`, tags and labels keep their defaults).
- Product Tier 3 `security` sits at the **table item root** (`<table_name>.security`; for `sap_product` under `ecc:` / `s4:` / `common:`). A nested `target.security` is rejected on products, and a misspelled or wrongly cased `security` key fails validation. (Foundations use `target.security`; see `add_source_tables`.)

## Interview (ask before planning)

1. RLS, CLS or both? Which tables of the product?
2. **RLS:** the row predicate (column + allowed values, or an entitlements lookup table keyed by `SESSION_USER()`), and the grantees (prefer `group:` principals).
3. **CLS:** which columns, and which Policy Tags. Do aliases already exist under `data.security.policyTags`? If not, get the full URIs (`projects/<project>/locations/<location>/taxonomies/<taxonomy>/policyTags/<tag>`).
4. Domain-wide (Tier 2, reused by other products) or this product only (Tier 3)? If a Tier 2 rule already exists, check whether its `modulePaths` / `moduleIds` match the new product's `modulePath` / `moduleId`.

Record the answers in the plan (Step 3) under *Proposed Changes → Configuration*.

## Tier 1 & Tier 2 (`data.security`)

- A `data.security` block is required even for product-only (Tier 3) security: without it, or with `enabled: false`, every Tier 3 `security:` block is silently ignored.
- With `autoGrantDataformServiceAccount: true` (the default), the Dataform execution service account must be resolvable: set `deployment.targets[].targetSettings.serviceAccount` or `data.security.pipelineServiceAccount` (bare email or `serviceAccount:<email>`), or set `autoGrantDataformServiceAccount: false`; otherwise `cortex-build` fails once a Row Access Policy resolves.

```yaml
data:
  security:
    enabled: true                         # default true when the block exists; false = sandbox bypass (no security DDL, tags or Data Catalog checks)
    autoGrantDataformServiceAccount: true # default true: adds the reserved cortex_pipeline_sa_bypass policy (FILTER USING (TRUE)) so the Dataform service account reads all rows
    # pipelineServiceAccount: "dataform-runner@<repo_project>.iam.gserviceaccount.com"  # used when deployment.targets[].targetSettings.serviceAccount is not set (one of the two is required while autoGrantDataformServiceAccount is true)
    policyTags:                           # alias -> full Policy Tag URI
      pii_strict: "projects/<governance_project>/locations/us/taxonomies/<taxonomy_id>/policyTags/<tag_id>"
    domainRules:
      - name: <custom_namespace>_governance
        modulePaths: ["<custom_namespace>.*"]   # fnmatch globs on modulePath; and/or moduleIds: [...] (AND-ed when both are set)
        columnTags:
          - policyTag: pii_strict               # alias or full URI
            matchExact: ["email_address"]       # and/or matchSuffix: ["_email"]
            allowTableOverride: false           # default false: Tier 3 cannot replace, clear or opt out of this tag
        mandatoryRowFilters:
          - name: company_code_lock             # ^[A-Za-z_][A-Za-z0-9_]*$, unique per rule
            applyIfColumnsExist: ["company_code_bukrs"]  # required; applies only to materialized tables that have all these columns
            defaultGrantees: ["group:finance-analysts@example.com"]  # required when enabled
            filterPredicate: "company_code_bukrs IN ('1000', '2000')"  # required when enabled
            allowTableOverride: false
```

## Tier 3 (one product table)

```yaml
data:
  modules:
    products:
      - moduleId: <unique_module_id>
        modulePath: <custom_namespace>.<source>.products.<data_product_name>
        dependencyBindings: { <dependency_key>: <module_id> }
        dataTargetId: <target_id>
        inlineTableSettings:          # sap_product: wrap the table under ecc: / s4: / common:
          <table_name>:
            security:
              enabled: true           # false = drop all Cortex policies and tags on this table (only if every in-scope Tier 2 rule allows it)
              columnTags:
                <column_alias>:
                  policyTag: pii_strict   # alias, full URI, or null to clear an overridable Tier 2 tag
              rowAccessPolicies:
                - name: <table_name>_scope
                  inheritDomainFilter: true   # default true: AND with matching Tier 2 filters
                  grantees: ["group:emea-controllers@example.com"]
                  filterPredicate: >-
                    company_code_bukrs IN (
                      SELECT company_code
                      FROM ${ref("<dependency_key_or_dataset_id>", "<entitlements_table>")}
                      WHERE user_email = SESSION_USER()
                    )
```

## Rules the build enforces

- Explicit `security` only on materialized `table` / `incremental` models. A `view` with `security` fails `cortex-build`; secure the underlying table instead. Governed `incremental` models compile as Dataform `operations` (`publisher.operate`); while Dataform Console **Run with full refresh** propagates automatically, CLI full reloads require `--full-refresh --vars=cortex_full_refresh=true` (or `--vars=cortex_full_refresh=<table>`) because `@dataform/cli` ignores `--full-refresh` on `operations`.
- `${ref("<dependency_key_or_dataset_id>", "<table>")}` (or the 3-argument `${ref("<project>", "<dataset>", "<table>")}`) in a `filterPredicate` must point to an enabled, materialized table (never a view) and cannot self-reference the protected table itself (`CortexConfigError`). A 2-argument ref is resolved through the product's `dependencyBindings` key first, then through a `data.datasets` id.
- Grantees must use `user:`, `group:`, `serviceAccount:`, `domain:`, `principal://`, `principalSet://` or the literal `allAuthenticatedUsers`. `cortex_pipeline_sa_bypass` is a reserved policy name.
- An enabled Tier 2 rule (or `mandatoryRowFilter`) that matches zero enabled materialized tables fails the build: fix its selectors or set `enabled: false`. When standalone Tier 2 `mandatoryRowFilters` are conjoined on a table without Tier 3 `rowAccessPolicies`, `cortex-build` intersects their `defaultGrantees` and fails if the intersection is empty.
- Replacing or clearing a Tier 2 tag, opting a table out (`security: { enabled: false }`) or `inheritDomainFilter: false` require the Tier 2 rule to set `allowTableOverride: true`; otherwise the build fails. When both `allowTableOverride: false` and `allowTableOverride: true` Tier 2 `mandatoryRowFilters` match a table, `inheritDomainFilter: false` drops **only** the `allowTableOverride: true` filters while non-overridable Tier 2 filters remain `AND`-conjoined into the Tier 3 predicate (the build fails only when zero overridable Tier 2 filters match).
- BigQuery evaluates multiple `rowAccessPolicies` on the same table via logical `OR` per principal, so adding a second permissive or `inheritDomainFilter: false` policy widens row visibility for overlapping grantees.
- Tier 2 column selectors (`matchExact`, `matchSuffix`, `applyIfColumnsExist`) are evaluated offline against the table's columns, so keep `annotations/<table_name>.yaml` complete (one entry per projected column).
- `cortex-build` warns when a materialized product table reads a governed upstream table but has no CLS/RLS of its own: BigQuery does not propagate Policy Tags or Row Access Policies to downstream materialized tables. Treat the warning as a finding and add a Tier 2 match or a Tier 3 override for the new table, or record the user's explicit decision to leave it ungoverned.

## Deploy order and Day-2 changes

`cortex-build` writes the resolved Row Access Policy DDL and column Policy Tags into the Dataform workflow, but on newly materialized tables and newly added columns the Policy Tags stay unattached until `cortex-apply-security` runs after the workflow (it also reconciles stale Row Access Policies; `cortex-deploy` prints a warning to that effect). On the first deployment and after adding governed columns:

1. Deploy and run the Dataform workflow (`build_and_deploy_data_product`).
2. Run `uv run cortex-apply-security --config <config_path>` (preview with `--dry-run`; `--enable-apis` enables missing APIs without prompting; the two flags cannot be combined).
3. Grant end users read access to the dataset only after step 2 has tagged the columns.

Teardown: set `enabled: false` on the Tier 2 rule, the `mandatoryRowFilter` or the Tier 3 policy (or `policyTag: null` on a column, or `security: { enabled: false }` on the table), then run the Dataform workflow and `cortex-apply-security` again before removing the YAML blocks:
- Deleting the top-level `data.security` block instead of disabling it makes `cortex-apply-security` exit immediately as a no-op (`0` tables updated), leaving **both** existing CLS Policy Tags and RLS Row Access Policies (including `cortex_pipeline_sa_bypass`) attached in BigQuery even when `autoGrantDataformServiceAccount: true`.
- Deleting a Tier 3 `columnTags` entry that specified a raw Policy Tag URI (rather than setting `policyTag: null` or keeping the URI in `data.security.policyTags`) drops that URI from the managed tag set, leaving the column tag attached in BigQuery regardless of `autoGrantDataformServiceAccount`.
