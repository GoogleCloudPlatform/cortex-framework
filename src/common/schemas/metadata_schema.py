# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Canonical metadata schema models for cached dataset tables and compiled models."""

import json
from typing import Annotated, Any

import pydantic
import yaml
from pydantic import StringConstraints, alias_generators

from common.schemas.table_settings_schema import BaseSchemaModel

NonEmptyString = Annotated[str, StringConstraints(min_length=1)]


class SapDomainValue(BaseSchemaModel):
    """A fixed value (or value range) of an SAP domain (DD07L/DD07T)."""

    value: str
    high: str | None = None
    text: str | None = None
    text_language: str | None = None


class SapFieldLabels(BaseSchemaModel):
    """Field labels of an SAP data element (DD04T scrtext_s/m/l, reptext)."""

    short: str | None = None
    medium: str | None = None
    long: str | None = None
    heading: str | None = None


class SapFieldInfo(BaseSchemaModel):
    """SAP Data Dictionary (DDIC) attributes of a raw SAP table field."""

    position: int | None = None
    abap_type: str | None = None
    length: int | None = None
    decimals: int | None = None
    data_element: str | None = None
    domain: str | None = None
    check_table: str | None = None
    ref_table: str | None = None
    ref_field: str | None = None
    conversion_exit: str | None = None
    text_source: str | None = None
    text_language: str | None = None
    labels: SapFieldLabels | None = None
    domain_values: list[SapDomainValue] | None = None
    domain_values_truncated: bool | None = None


class SapForeignKeyField(BaseSchemaModel):
    """How one key field of the check table is filled (DD05S row).

    Exactly one of ``field`` (a field of this table, or of ``from_table``), ``constant``,
    ``system_field`` (runtime value such as ``SY-LANGU``) or ``generic`` applies.
    """

    position: int | None = None
    check_field: str | None = None
    field: str | None = None
    column: str | None = None
    from_table: str | None = None
    constant: str | None = None
    system_field: str | None = None
    generic: bool | None = None


class SapForeignKey(BaseSchemaModel):
    """A foreign key declared in the SAP DDIC (DD08L header + DD05S field assignments)."""

    field: str
    column: str | None = None
    check_table: str
    cardinality: str | None = None
    fk_type: str | None = None
    fields: list[SapForeignKeyField] = pydantic.Field(default_factory=list)


class SapTableInfo(BaseSchemaModel):
    """SAP Data Dictionary (DDIC) attributes of a raw SAP table."""

    sap_table_name: str
    table_class: str | None = None
    delivery_class: str | None = None
    text_language: str | None = None
    ddic_synced_at: str | None = None
    missing_ddic_tables: list[str] | None = None
    foreign_keys: list[SapForeignKey] | None = None


class ColumnMetadata(BaseSchemaModel):
    """Specification model for a single column or field in a dataset table."""

    name: NonEmptyString
    data_type: NonEmptyString
    mode: str = "NULLABLE"
    nullable: bool = True
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    is_primary_key: bool = False
    is_unique_key: bool = False
    description: str | None = None
    date_grain: str | None = None
    labels: dict[str, str] = pydantic.Field(default_factory=dict)
    fields: list["ColumnMetadata"] = pydantic.Field(default_factory=list)
    sap: SapFieldInfo | None = None


class ExternalTableInfo(BaseSchemaModel):
    """Details for external and BigLake tables (Delta Lake, Parquet, Iceberg, CSV)."""

    source_format: str | None = None
    source_uris: list[str] = pydantic.Field(default_factory=list)
    connection_id: str | None = None
    is_biglake: bool = False
    table_format: str | None = None
    autodetect: bool = False


class LinkedDatasetInfo(BaseSchemaModel):
    """Details for linked datasets (Analytics Hub listings, external catalogs, delta shares)."""

    is_linked: bool = False
    link_type: str | None = None
    source_uri: str | None = None
    link_status: str | None = None
    external_source: str | None = None
    connection_id: str | None = None
    catalog_id: str | None = None
    share_id: str | None = None
    listing_id: str | None = None
    display_name: str | None = None
    summary: str | None = None
    data_provider: str | None = None
    publisher: str | None = None
    primary_contact: str | None = None
    documentation_url: str | None = None
    categories: list[str] = pydantic.Field(default_factory=list)


class SnapshotCloneInfo(BaseSchemaModel):
    """Details for BigQuery table snapshots and clones."""

    base_table: str | None = None
    snapshot_time: str | None = None


class DependencyReference(BaseSchemaModel):
    """Typed dependency mapping linking to an upstream table or raw source."""

    category: str = "foundations"
    module_id: str | None = None
    data_source_id: str | None = None
    table_name: str


class TableOrigin(BaseSchemaModel):
    """Provenance information describing the source and derivation of metadata."""

    category: str = "foundations"
    entry_type: str = "module_table"
    module_path: str | None = None
    module_id: str | None = None
    data_source_id: str | None = None
    project_id: str | None = None
    dataset_id: str | None = None
    source_file: str | None = None
    target_dataset: str | None = None
    catalog_id: str | None = None
    share_id: str | None = None
    listing_id: str | None = None
    schema_name: str | None = None
    module_settings: dict[str, Any] = pydantic.Field(default_factory=dict)


class TableProperties(BaseSchemaModel):
    """Physical clustering, partitioning, and storage characteristics extracted from BigQuery."""

    table_type: str = "TABLE"
    primary_keys: list[str] = pydantic.Field(default_factory=list)
    unique_keys: list[str] = pydantic.Field(default_factory=list)
    partition_column: str | None = None
    partition_type: str | None = None
    cluster_columns: list[str] = pydantic.Field(default_factory=list)
    estimated_row_count: int | None = None
    size_bytes: int | None = None
    view_query: str | None = None
    description: str | None = None
    tags: list[str] = pydantic.Field(default_factory=list)
    dependencies: list[DependencyReference] = pydantic.Field(default_factory=list)
    external_table: ExternalTableInfo | None = None
    linked_dataset: LinkedDatasetInfo | None = None
    snapshot_clone: SnapshotCloneInfo | None = None
    sap: SapTableInfo | None = None


class _PrettyYamlDumper(yaml.SafeDumper):
    """Custom YAML SafeDumper to render multi-line strings cleanly using block scalars (|)."""

    pass


def _multiline_str_representer(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_PrettyYamlDumper.add_representer(str, _multiline_str_representer)


class TableMetadata(BaseSchemaModel):
    """Root canonical metadata model for a single cached table."""

    model_config = pydantic.ConfigDict(
        extra="ignore",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )

    category: str = "foundations"
    entry_type: str = "module_table"
    module_id: str | None = None
    data_source_id: str | None = None
    project_id: str | None = None
    dataset_id: str | None = None
    table_name: str
    source_type: str = "bigquery_table"
    last_synced_at: str | None = None
    sync_method: str = "bigquery_api"
    schema_version: str | None = None
    origin: TableOrigin = pydantic.Field(default_factory=TableOrigin)
    description: str | None = None
    labels: dict[str, str] = pydantic.Field(default_factory=dict)
    table_properties: TableProperties = pydantic.Field(default_factory=TableProperties)
    columns: list[ColumnMetadata] = pydantic.Field(default_factory=list)
    compiled_query: str | None = None

    @property
    def identifier(self) -> str:
        """Returns the module ID, data source ID, or dataset ID as identifier."""
        return self.module_id or self.data_source_id or self.dataset_id or ""

    @property
    def column_count(self) -> int:
        """Returns total number of columns."""
        return len(self.columns)

    @property
    def primary_keys(self) -> list[str]:
        """Returns primary key column names."""
        return self.table_properties.primary_keys

    @property
    def unique_keys(self) -> list[str]:
        """Returns unique key column names."""
        return self.table_properties.unique_keys

    def get_column(self, column_name: str) -> ColumnMetadata | None:
        """Finds a column by case-insensitive name."""
        col_lower = column_name.lower().strip()
        for col in self.columns:
            if col.name.lower() == col_lower:
                return col
        return None

    def to_yaml(self) -> str:
        """Serializes the metadata model into formatted YAML with clean block formatting.

        Returns:
            Formatted YAML string representation.
        """
        dump_dict = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        return yaml.dump(
            dump_dict,
            Dumper=_PrettyYamlDumper,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
            indent=2,
        )

    def to_json(self, indent: int = 2) -> str:
        """Serializes the metadata model into formatted JSON.

        Args:
            indent: Indentation spaces for the JSON output.

        Returns:
            Formatted JSON string representation.
        """
        dump_dict = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        return json.dumps(dump_dict, indent=indent)

    def to_markdown(self) -> str:
        """Generates a clean Markdown summary table representing table structure.

        Returns:
            Markdown formatted string.
        """
        id_str = self.identifier
        project_ds = (
            f"`{self.project_id}.{self.dataset_id}`"
            if self.project_id and self.dataset_id
            else "N/A"
        )
        desc = self.description or self.table_properties.description or "No description provided."
        lines = [
            f"### 📊 Table: `{self.table_name}` ({self.category.capitalize()}: `{id_str}`)",
            f"**Category / Entry Type:** `{self.category}` (`{self.entry_type}`)",
            f"**Project / Dataset:** {project_ds}",
            f"**Table Type:** `{self.table_properties.table_type}`",
            f"**Description:** {desc}",
        ]

        if self.origin:
            if self.origin.source_file:
                lines.append(f"**Source File:** `{self.origin.source_file}`")
            if self.origin.module_settings:
                settings_str = ", ".join(
                    f"`{k}={v}`" for k, v in self.origin.module_settings.items()
                )
                lines.append(f"**Module Settings:** {settings_str}")

        if self.labels:
            labels_str = ", ".join(f"`{k}: {v}`" for k, v in self.labels.items())
            lines.append(f"**Labels:** {labels_str}")

        if self.table_properties.tags:
            tags_str = ", ".join(f"`{t}`" for t in self.table_properties.tags)
            lines.append(f"**Tags:** {tags_str}")

        if self.table_properties.primary_keys:
            pks = ", ".join(f"`{pk}`" for pk in self.table_properties.primary_keys)
            lines.append(f"**Primary Key(s):** {pks}")
        if self.table_properties.unique_keys:
            uks = ", ".join(f"`{uk}`" for uk in self.table_properties.unique_keys)
            lines.append(f"**Unique Key(s):** {uks}")
        if not self.table_properties.primary_keys and not self.table_properties.unique_keys:
            lines.append("**Primary Key(s):** None")

        if self.table_properties.partition_column:
            p_col = self.table_properties.partition_column
            p_type = self.table_properties.partition_type or "DATE"
            lines.append(f"**Partitioning:** `{p_type}({p_col})`")
        if self.table_properties.cluster_columns:
            clusters = ", ".join(f"`{c}`" for c in self.table_properties.cluster_columns)
            lines.append(f"**Clustering:** {clusters}")

        if self.table_properties.estimated_row_count is not None:
            lines.append(f"**Estimated Row Count:** {self.table_properties.estimated_row_count:,}")
        if self.table_properties.size_bytes is not None:
            size_b = self.table_properties.size_bytes
            size_str = (
                f"{size_b / (1024 * 1024 * 1024):.2f} GB"
                if size_b >= 1024 * 1024 * 1024
                else f"{size_b / (1024 * 1024):.2f} MB"
                if size_b >= 1024 * 1024
                else f"{size_b / 1024:.2f} KB"
                if size_b >= 1024
                else f"{size_b} B"
            )
            lines.append(f"**Storage Size:** {size_str}")

        if (
            self.table_properties.external_table
            and self.table_properties.external_table.source_format
        ):
            ext = self.table_properties.external_table
            uris = ", ".join(f"`{u}`" for u in (ext.source_uris or []))
            uris_info = f" (URIs: {uris})" if uris else ""
            ext_fmt = ext.source_format
            lines.append(
                f"**External Storage:** `{ext_fmt}` (BigLake: `{ext.is_biglake}`){uris_info}"
            )

        if self.table_properties.linked_dataset and self.table_properties.linked_dataset.is_linked:
            lnk = self.table_properties.linked_dataset
            link_target = (
                lnk.display_name
                or lnk.source_uri
                or lnk.share_id
                or (lnk.listing_id.split("/")[-1] if lnk.listing_id else None)
                or "External"
            )
            lines.append(f"**Linked Source:** `{lnk.link_type}` ({link_target})")
            if lnk.data_provider:
                lines.append(f"**Data Provider:** {lnk.data_provider}")
            if lnk.categories:
                cats_str = ", ".join(f"`{c}`" for c in lnk.categories)
                lines.append(f"**Listing Categories:** {cats_str}")
            if lnk.documentation_url:
                lines.append(f"**Documentation:** {lnk.documentation_url}")

        if self.table_properties.snapshot_clone and self.table_properties.snapshot_clone.base_table:
            snp = self.table_properties.snapshot_clone
            time_str = f" (Snapshot Time: `{snp.snapshot_time}`)" if snp.snapshot_time else ""
            lines.append(f"**Snapshot Clone Of:** `{snp.base_table}`{time_str}")

        if self.table_properties.dependencies:
            deps_str = ", ".join(
                f"`{d.module_id or d.data_source_id or ''}.{d.table_name}`"
                for d in self.table_properties.dependencies
            )
            lines.append(f"**Dependencies:** {deps_str}")

        lines.extend(
            [
                "",
                "| Column | Type | Mode | Primary Key | Description |",
                "|---|---|---|---|---|",
            ]
        )

        for col in self.columns:
            if col.is_primary_key and col.is_unique_key:
                pk_str = "🔑 Yes (PK, Unique)"
            elif col.is_primary_key:
                pk_str = "🔑 Yes"
            elif col.is_unique_key:
                pk_str = "🔑 Yes (Unique)"
            else:
                pk_str = "No"

            type_parts = [col.data_type]
            if col.precision is not None and col.scale is not None:
                type_parts = [f"{col.data_type}({col.precision}, {col.scale})"]
            elif col.precision is not None:
                type_parts = [f"{col.data_type}({col.precision})"]
            elif col.length is not None:
                type_parts = [f"{col.data_type}({col.length})"]

            type_str = f"`{''.join(type_parts)}`"
            if col.date_grain:
                type_str += f" ({col.date_grain})"

            desc_str = col.description or "-"
            lines.append(f"| `{col.name}` | {type_str} | {col.mode} | {pk_str} | {desc_str} |")

        lines.extend(self._sap_markdown())
        return "\n".join(lines)

    def _sap_markdown(self) -> list[str]:
        """Markdown sections for SAP DDIC attributes (empty when there are none)."""
        sap_cols = [c for c in self.columns if c.sap is not None]
        tbl = self.table_properties.sap
        if not sap_cols and tbl is None:
            return []

        def cell(value: object) -> str:
            return str(value).replace("|", "\\|") if value not in (None, "") else "-"

        lines = ["", "#### SAP Data Dictionary (DDIC)"]
        if tbl is not None:
            parts = [f"**SAP Table:** `{tbl.sap_table_name}`"]
            if tbl.table_class:
                parts.append(f"**Table Class:** `{tbl.table_class}`")
            if tbl.delivery_class:
                parts.append(f"**Delivery Class:** `{tbl.delivery_class}`")
            lines.append(" | ".join(parts))
            if tbl.missing_ddic_tables:
                lines.append(f"**Missing DDIC Tables:** {', '.join(tbl.missing_ddic_tables)}")
        lines.extend(
            [
                "",
                "| Column | Data Element | Domain | ABAP Type | Check Table | Reference | "
                "Conv. Exit | Text Source |",
                "|---|---|---|---|---|---|---|---|",
            ]
        )
        for col in sap_cols:
            sap = col.sap
            if sap is None:
                continue
            abap = sap.abap_type or "-"
            if sap.length is not None:
                abap += f"({sap.length}" + (f",{sap.decimals})" if sap.decimals else ")")
            ref = f"{sap.ref_table}-{sap.ref_field}" if sap.ref_table and sap.ref_field else None
            text = f"{sap.text_source} ({sap.text_language})" if sap.text_source else None
            lines.append(
                f"| `{col.name}` | {cell(sap.data_element)} | {cell(sap.domain)} | {cell(abap)} | "
                f"{cell(sap.check_table)} | {cell(ref)} | {cell(sap.conversion_exit)} | "
                f"{cell(text)} |"
            )
        value_cols = [c for c in sap_cols if c.sap and c.sap.domain_values]
        if value_cols:
            lines.extend(["", "#### Domain Values", ""])
            for col in value_cols:
                sap = col.sap
                if sap is None or not sap.domain_values:
                    continue
                values = ", ".join(
                    f"`{v.value}{'..' + v.high if v.high else ''}`"
                    + (f" {cell(v.text)}" if v.text else "")
                    for v in sap.domain_values
                )
                more = " (truncated)" if sap.domain_values_truncated else ""
                lines.append(f"- `{col.name}` ({sap.domain}): {values}{more}")
        if tbl is not None and tbl.foreign_keys:
            lines.extend(["", "#### Foreign Keys (DDIC)", ""])
            for fk in tbl.foreign_keys:
                card = f" [{fk.cardinality}]" if fk.cardinality else ""
                conds = []
                for f in fk.fields:
                    target = f"{fk.check_table}.{f.check_field or f'#{f.position}'}"
                    if f.constant is not None:
                        conds.append(f"{target} = '{cell(f.constant)}'")
                    elif f.system_field:
                        conds.append(f"{target} = {f.system_field}")
                    elif f.generic:
                        conds.append(f"{target} (generic)")
                    elif f.field:
                        src = f.column or f.field
                        src = f"{f.from_table}.{src}" if f.from_table else src
                        conds.append(f"{target} = {cell(src)}")
                on = (
                    ", ".join(f"`{c}`" for c in conds)
                    if conds
                    else "field assignments unknown (no DD05S rows)"
                )
                lines.append(f"- `{fk.column or fk.field}` → `{fk.check_table}`{card}: {on}")
        return lines
