# Template: Foundation Schema Annotations

Use this template when creating `annotations/<table_name>.yaml` under your foundation module:

```yaml
description: "[BUSINESS_DESCRIPTION_OF_THE_FOUNDATION_TABLE]"
fields:
  - name: "[CLIENT_OR_PRIMARY_KEY_1]"
    description: "[COLUMN_DESCRIPTION_FROM_DDIC_OR_DATA_DICTIONARY]"
  - name: "[PRIMARY_KEY_2]"
    description: "[COLUMN_DESCRIPTION]"
  - name: "[BUSINESS_FIELD_1]"
    description: "[COLUMN_DESCRIPTION]"
  - name: "[BUSINESS_FIELD_2]"
    description: "[COLUMN_DESCRIPTION]"
  - name: "[AUDIT_FIELD_RECORDSTAMP]"
    description: "Replicated source modification timestamp"
```
