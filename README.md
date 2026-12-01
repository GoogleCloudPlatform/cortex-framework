# Google Cloud Cortex Framework

## Overview

Google Cloud Cortex Framework provides packaged developer tooling, an enterprise orchestration framework, and ready-to-deploy solution content to help you build, validate, and govern your [Agentic Data Cloud](https://cloud.google.com/data-cloud) with best practices when working with [BigQuery](https://docs.cloud.google.com/bigquery/docs), [Knowledge Catalog](https://docs.cloud.google.com/dataplex/docs), and [Gemini](https://docs.cloud.google.com/gemini/enterprise/docs).

The framework executes and deploys inside your own Google Cloud environment as customizable modules, letting your engineering teams standardize, extend, and combine data across enterprise sources without building pipelines and foundations from scratch. It provides deployable [data products](https://docs.cloud.google.com/cortex/docs/data-product), [skills to build and customize data products](https://docs.cloud.google.com/cortex/docs/agentic-skills-for-data-product-building), and pre-built [data agent templates](https://docs.cloud.google.com/cortex/docs/conversational-analytics).

Please refer to the [public documentation](https://docs.cloud.google.com/cortex/docs/overview) for more information.

## Key solution features

Cortex Framework provides both an orchestration framework for managing build, deployment, and extensions as well as deployable solution content.

- **Orchestration framework:**
  - **Build and deployment:** The build and deployment framework translates declarative YAML configurations (`config.yaml` and `table_settings.yaml`) into executable Dataform pipelines and active BigQuery datasets through Python [CLI tools](https://docs.cloud.google.com/cortex/docs/deployment#command-line-options) managed with `uv`. You can run these CLI tools from local development environments or automated CI/CD pipelines. During compilation, the framework validates source schemas and module metadata, generates Dataform JavaScript and SQLX models alongside declarative [data quality assertions](https://docs.cloud.google.com/cortex/docs/data-quality-assertions) and [security policies](https://docs.cloud.google.com/cortex/docs/row-and-column-security), and deploys the compiled workspace to one or more targets:
    - [**Dataform workspaces**](https://docs.cloud.google.com/dataform/docs/create-repository): Syncs compiled assets directly to Dataform for immediate execution.
    - [**Git repositories**](https://docs.cloud.google.com/cortex/docs/deployment#deployment-targets): Commits and pushes compiled Dataform workspaces over SSH, HTTPS, or local protocols so GitOps and enterprise CI/CD pipelines control downstream promotion.
  - **Extensions:** The extensibility framework is the structured architecture for customizing Cortex Framework's data foundation and building your own BigQuery/Dataform analytical data products while keeping custom code cleanly isolated from the core `cortex` namespace so upstream framework updates don't overwrite or break your work.

  Refer to the [public documentation](https://docs.cloud.google.com/cortex/docs/extensibility-guide) for more information.

- **Solution content:**
  - **Data products:** Data products in Cortex Framework represent the curated, logical packaging of data assets engineered to solve specific business problems. They serve as the business-facing layer that powers business intelligence (BI) dashboards, reporting tools, machine learning models, and autonomous agents. Dataform pipelines transform data from the standardized [data foundation layer](https://docs.cloud.google.com/cortex/docs/overview#data-foundation-layer), external zero-copy catalogs, and upstream models into [available data products](https://docs.cloud.google.com/cortex/docs/data-product#available-data-products) that can be registered directly in Knowledge Catalog.
  - **Agentic skills and templates:** To help developers and business analysts extend the framework, Cortex Framework provides [packaged skills](https://docs.cloud.google.com/cortex/docs/agentic-skills-for-data-product-building#agent-skills) to guide AI coding assistants (such as [Antigravity](https://antigravity.dev/) paired with Gemini) to:
    - **Inspect schemas and lineage:** Retrieve accurate column names, types, descriptions and relationships across data and deployed data products without hallucination.
    - **Generate custom data products:** Automatically scaffold namespaces, manifests, table settings, SQLX/JS models, and annotations.
    - **Validate changes:** Run linting rules, metadata checks, and offline Dataform compilation checks before deployment.
    - **Deploy conversational agents:** Provision pre-built and custom BigQuery [data agent templates](https://docs.cloud.google.com/cortex/docs/conversational-analytics#prebuilt-agent-templates) and publish them to Gemini.

  Refer to the [public documentation](https://docs.cloud.google.com/cortex/docs/agentic-skills-for-data-product-building) for more information.

---

## Accelerated data sources

Cortex Framework provides pre-configured content and/or native integration for the following data sources:

- [SAP ECC](https://docs.cloud.google.com/cortex/docs/source-system-integration/sap-erp)
- [SAP S/4HANA](https://docs.cloud.google.com/cortex/docs/source-system-integration/sap-erp)
- [SAP Business Data Cloud](https://docs.cloud.google.com/cortex/docs/source-system-integration/sap-bdc)
- [Salesforce Sales Cloud and Service Cloud](https://docs.cloud.google.com/cortex/docs/source-system-integration/salesforce)
- [Salesforce Data 360](https://docs.cloud.google.com/cortex/docs/source-system-integration/salesforce-data-cloud)
- [BigQuery sharing](https://docs.cloud.google.com/cortex/docs/source-system-integration/analytics-hub)

Find all available [data products](https://docs.cloud.google.com/cortex/docs/data-product), [solution samples](https://docs.cloud.google.com/cortex/docs/solution-samples/overview), [data agents](https://docs.cloud.google.com/cortex/docs/conversational-analytics#prebuilt-agent-templates) and [skills](https://docs.cloud.google.com/cortex/docs/agentic-skills-for-data-product-building#agent-skills) on the public documentation site.

---

## Getting started

### Demo deployment

To quickly spin up a demo deployment with raw sample data for evaluations:

```bash
uv run cortex-demo --project-id=<PROJECT_ID> --dataform-region=<REGION> --bigquery-location=<LOCATION>
```

For detailed instructions on deployment and configuration, please refer to our [public documentation](https://docs.cloud.google.com/cortex/docs/overview).

## Telemetry

Cortex Framework gathers anonymized usage statistics during deployment to help us analyze and improve the overall framework experience.

When telemetry is active, a specialized metadata usage header is transmitted with [Dataform](https://cloud.google.com/dataform) and [BigQuery](https://cloud.google.com/bigquery) API requests. This metadata is managed within Google Cloud's internal analytics platform in strict accordance with established data privacy and governance standards, and contains the following information:

- Cloud project number
- Deployment region
- Framework version
- Specific module configurations

For more information on how data is handled, please consult the [Google Privacy Policy](https://policies.google.com/privacy).

### Opting out

Telemetry is **active by default**. You can disable this feature per invocation by passing `--disable-telemetry` when running any Cortex CLI tool:

```bash
uv run cortex-build-and-deploy --config "config/config.yaml" --disable-telemetry
```

To opt out globally, run:

```bash
uv run cortex-config telemetry disable
```

For detailed information on Telemetry, please refer to our [public documentation](https://docs.cloud.google.com/cortex/docs/telemetry).
