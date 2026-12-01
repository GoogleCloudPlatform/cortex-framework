# annotations.yaml Template

```yaml
description: "Detailed description of the business view, grain, and source tables."
fields:
  # One entry per projected column, in SELECT order. Only `name`, `description` and nested `fields` are allowed.
  # Do not append ", PK" to descriptions; keys are declared by `uniqueKeys` in the definition.
  # SAP products start with the client: - name: "client_mandt" / description: "Client (Mandant)"
  - name: "<business_pk_field>"
    description: "<Primary key description>"
  - name: "<business_attribute_field>"
    description: "<Attribute description>"
  # STRUCT / ARRAY<STRUCT> columns list every subfield under nested `fields:` (recursively, with descriptions):
  # - name: "<record_field>"
  #   description: "<Record description>"
  #   fields:
  #     - name: "<subfield>"
  #       description: "<Subfield description>"
  - name: "source_last_updated_at"
    description: "Timestamp when record was last modified in the source system"
  - name: "bq_loaded_at"
    description: "Timestamp when record was loaded into BigQuery"
```

