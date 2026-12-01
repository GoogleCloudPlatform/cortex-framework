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

"""Unit tests for CatalogService single-instance memoization and schema resolution."""

from __future__ import annotations

import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from common.errors import CortexConfigError
from common.schemas.config_schema import AnalyticsHubCatalogConfig, LakehouseCatalogConfig
from common.services.catalog_service import CatalogService


def _make_lakehouse_catalog(
    catalog_id: str = "sap_bdc",
    *,
    shares: list[str] | None = None,
    binds_namespaces: list[str] | None = None,
) -> LakehouseCatalogConfig:
    return LakehouseCatalogConfig.model_validate(
        {
            "id": catalog_id,
            "type": "lakehouse_delta_share",
            "enabled": True,
            "bindsNamespaces": binds_namespaces or ["sap_bdc"],
            "connectionSettings": {
                "catalogId": "phys_bdc_cat",
                "projectId": "cat-proj",
                "location": "europe-west3",
                "shares": [{"shareId": s} for s in (shares or ["share_a", "share_b"])],
            },
        }
    )


def _make_analytics_hub_catalog(
    catalog_id: str = "ah_dnb",
    *,
    inline_tables: list[str] | None = None,
) -> AnalyticsHubCatalogConfig:
    raw: dict[str, object] = {
        "id": catalog_id,
        "type": "analytics_hub",
        "enabled": True,
        "bindsNamespaces": ["cortex.external.dnb"],
        "connectionSettings": {
            "projectId": "dnb-proj",
            "datasetId": "dnb_linked_ds",
        },
    }
    if inline_tables is not None:
        raw["inlineTableSettings"] = {"tables": inline_tables}
    return AnalyticsHubCatalogConfig.model_validate(raw)


def test_catalog_service_single_instance_memoization_and_schema_id_passthrough() -> None:
    """CatalogService fetches Lakehouse REST metadata at most once unless force_refresh=True
    and passes raw schema_id through to list_tables.
    """
    lakehouse_client = MagicMock()
    lakehouse_client.list_schemas.side_effect = lambda **kwargs: (
        [{"name": "projects/p/locations/l/catalogs/c/shares/share_a/schemas/SalesOrder"}]
        if kwargs["share"] == "share_a"
        else []
    )
    lakehouse_client.list_tables.return_value = [
        {"name": "projects/p/tables/OrderHeader"},
        {"name": "OrderItem"},
    ]

    cat = _make_lakehouse_catalog(shares=["share_a", "share_b"])
    svc = CatalogService([cat], lakehouse_client=lakehouse_client)

    records_1 = svc.fetch_all_metadata()
    records_2 = svc.fetch_all_metadata()
    assert records_1 is records_2
    assert len(records_1) == 2
    assert lakehouse_client.list_schemas.call_count == 2
    assert lakehouse_client.list_tables.call_count == 1

    # Verify raw schema_id was explicitly passed to list_tables
    _, tbl_kwargs = lakehouse_client.list_tables.call_args
    assert tbl_kwargs["schema_id"] == "SalesOrder"

    # Calling get_tables_for_module / resolve_catalog_schema reuses cache without extra RPCs
    assert svc.get_tables_for_module("sap_bdc.salesorder") == {"orderheader", "orderitem"}
    assert svc.get_tables_for_module("sap_bdc.share_a.salesorder") == {"orderheader", "orderitem"}
    assert lakehouse_client.list_schemas.call_count == 2

    # force_refresh=True re-queries
    svc.fetch_all_metadata(force_refresh=True)
    assert lakehouse_client.list_schemas.call_count == 4


def test_catalog_service_2part_unambiguous_3part_disambiguation_and_ambiguity_error() -> None:
    """2-part binding raises CortexConfigError when schema exists in multiple shares,
    while 3-part binding disambiguates cleanly.
    """
    lakehouse_client = MagicMock()
    lakehouse_client.list_schemas.return_value = [{"name": "customer"}]
    lakehouse_client.list_tables.side_effect = lambda **kwargs: (
        [{"name": "cust_eu"}] if kwargs["share"] == "eu_share" else [{"name": "cust_us"}]
    )

    cat = _make_lakehouse_catalog(shares=["eu_share", "us_share"])
    svc = CatalogService([cat], lakehouse_client=lakehouse_client)

    with pytest.raises(CortexConfigError, match="ambiguous as it exists in multiple shares"):
        svc.resolve_catalog_schema("sap_bdc.customer")

    eu_schema = svc.resolve_catalog_schema("sap_bdc.eu_share.customer")
    us_schema = svc.resolve_catalog_schema("sap_bdc.us_share.customer")
    assert eu_schema is not None
    assert us_schema is not None
    assert eu_schema.physical_dataset_id == "phys_bdc_cat.eu_share.customer"
    assert us_schema.physical_dataset_id == "phys_bdc_cat.us_share.customer"
    assert svc.get_tables_for_module("sap_bdc.eu_share.customer") == {"cust_eu"}
    assert svc.get_tables_for_module("sap_bdc.us_share.customer") == {"cust_us"}


def test_catalog_service_analytics_hub_1part_2part_and_live_bq_fallback() -> None:
    """Analytics Hub supports 1-part catalog bindings, 2-part table/dataset bindings,
    and falls back to live BigQuery listing when inlineTableSettings is omitted.
    """
    inline_cat = _make_analytics_hub_catalog("ah_inline", inline_tables=["Company_Profile"])
    live_cat = SimpleNamespace(
        id="ah_live",
        type="analytics_hub",
        enabled=True,
        binds_namespaces=["cortex.external.dnb"],
        connection_settings=SimpleNamespace(project_id="dnb-proj", dataset_id="dnb_linked_ds"),
        inline_table_settings=None,
    )

    bq_client = MagicMock()
    bq_client.list_tables.return_value = [
        SimpleNamespace(table_id="Duns_Hierarchy"),
        SimpleNamespace(table_id="Risk_Score"),
    ]

    svc = CatalogService([inline_cat, live_cat], bq_client=bq_client)  # type: ignore[list-item]

    # Inline AH catalog resolves 1-part & 2-part without touching BigQuery
    s1 = svc.resolve_catalog_schema("ah_inline")
    s2 = svc.resolve_catalog_schema("ah_inline.company_profile")
    assert s1 is not None and s1 == s2
    assert s1.physical_dataset_id == "dnb_linked_ds"
    assert svc.get_tables_for_module("ah_inline") == {"company_profile"}
    assert svc.get_tables_for_module("ah_inline.company_profile") == {"company_profile"}
    assert svc.resolve_catalog_schema("ah_inline.nonexistent") is None

    # Live AH catalog queried bq_client once for dnb-proj.dnb_linked_ds
    bq_client.list_tables.assert_called_once_with("dnb-proj.dnb_linked_ds")
    assert svc.get_tables_for_module("ah_live") == {"duns_hierarchy", "risk_score"}


def test_multi_domain_catalog_variants_and_consumer_variant_preservation() -> None:
    """Covers [H-02]: multi-domain catalog.variants, unrelated domain rejection,
    consumer_variant preservation when catalog.variants is empty, and _get_whitelisted_tables union.
    """
    from types import MappingProxyType

    from common.schemas.manifest_schema import VersionedDependencyInfo
    from common.schemas.table_settings_schema import CatalogTableSettings
    from common.schemas.workspace_schema import ResolvedCatalog, ResolvedCatalogBinding

    ah_cfg = _make_analytics_hub_catalog(
        "ah_erp",
        inline_tables=["t001", "bsid", "acdoca", "ap_invoices"],
    )
    svc = CatalogService([ah_cfg])
    sap_dep = VersionedDependencyInfo.model_validate(
        {
            "modulePath": "cortex.sap.foundations.sap",
            "supportedVersions": ["ecc", "s4"],
            "tables": {
                "common": ["t001"],
                "ecc": ["bsid"],
                "s4": ["acdoca"],
            },
        }
    )

    def _make_binding(
        variants: dict[str, str],
        dep_domain: str | None = "sap",
    ) -> ResolvedCatalogBinding:
        rc = ResolvedCatalog(
            id="ah_erp",
            catalog_type="analytics_hub",
            enabled=True,
            config=ah_cfg,
            builder_cls=object,
            table_settings=ah_cfg.inline_table_settings,
            variants=MappingProxyType(variants),
        )
        return ResolvedCatalogBinding(
            binding_str="ah_erp",
            catalog=rc,
            dependency_domain=dep_domain,
        )

    # 1. Multi-domain catalog {"sap": "s4", "oracle": "r12"} selects only common + s4 tables
    multi_bind = _make_binding({"sap": "s4", "oracle": "r12"}, dep_domain="sap")
    src_multi = multi_bind.build_source_config(
        dep_key="sapModule",
        dep_info=sap_dep,
        consumer_variant=lambda _dom: None,
        catalog_service=svc,
    )
    assert [v.value for v in src_multi["tables"]] == ["t001", "acdoca"]

    # 2. Unrelated single-domain {"oracle": "r12"} does NOT poison SAP dependency with "r12"
    unrelated_bind = _make_binding({"oracle": "r12"}, dep_domain="sap")
    src_unrelated = unrelated_bind.build_source_config(
        dep_key="sapModule",
        dep_info=sap_dep,
        consumer_variant=lambda dom: "s4" if dom == "sap" else None,
        catalog_service=svc,
    )
    assert [v.value for v in src_unrelated["tables"]] == ["t001", "acdoca"]

    # 3. Empty catalog.variants preserves consumer_variant("sap") -> "s4"
    empty_bind = _make_binding({}, dep_domain="sap")
    src_consumer_fb = empty_bind.build_source_config(
        dep_key="sapModule",
        dep_info=sap_dep,
        consumer_variant=lambda dom: "s4" if dom == "sap" else None,
        catalog_service=svc,
    )
    assert [v.value for v in src_consumer_fb["tables"]] == ["t001", "acdoca"]

    # 4. CatalogService._get_whitelisted_tables unions across all configured variants
    sectioned_ts = CatalogTableSettings.model_validate(
        {
            "tables": ["shared_t"],
            "variants": {
                "ecc": ["ecc_only"],
                "s4": ["s4_only"],
                "r12": ["ora_r12"],
            },
        }
    )
    multi_cat = ResolvedCatalog(
        id="lh_multi",
        catalog_type="lakehouse_delta_share",
        enabled=True,
        config=_make_lakehouse_catalog("lh_multi"),
        builder_cls=object,
        table_settings=sectioned_ts,
        variants=MappingProxyType({"sap": "s4", "oracle": "r12"}),
    )
    assert CatalogService._get_whitelisted_tables(multi_cat) == {
        "shared_t",
        "s4_only",
        "ora_r12",
    }


def test_get_namespace_error_is_offline_and_honors_binds_namespaces() -> None:
    """get_namespace_error makes zero GCP/HTTP calls offline and honors binds_namespaces."""
    from types import MappingProxyType

    from common.schemas.workspace_schema import ResolvedCatalog
    from common.services.module_catalog import ModuleCatalog

    lh_cfg = _make_lakehouse_catalog(
        "lh_cat",
        binds_namespaces=["cortex.external.dnb"],
    )
    ah_cfg = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_bdc",
            "type": "analytics_hub",
            "enabled": True,
            "bindsNamespaces": ["sap_bdc"],
            "connectionSettings": {
                "projectId": "nonexistent-offline-project",
                "datasetId": "bdc_linked_ds",
            },
            "inlineTableSettings": {"tables": ["customer"]},
        }
    )
    disabled_cfg = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_disabled",
            "type": "analytics_hub",
            "enabled": False,
            "bindsNamespaces": ["disabled_ns"],
            "connectionSettings": {
                "projectId": "nonexistent-offline-project",
                "datasetId": "disabled_ds",
            },
            "inlineTableSettings": {"tables": ["ignored_tbl"]},
        }
    )
    disabled_wrapped = ResolvedCatalog(
        id="ah_disabled",
        catalog_type="analytics_hub",
        enabled=False,
        config=disabled_cfg,
        builder_cls=object,
        table_settings=None,
        variants=MappingProxyType({}),
    )

    mod_catalog = ModuleCatalog(
        (),
        fallback_roots={},
        namespace_errors={
            "disabled_ns": CortexConfigError("broken disabled_ns entry point"),
            "broken_ns": CortexConfigError("broken_ns plugin error"),
        },
    )

    svc = CatalogService([lh_cfg, ah_cfg, disabled_wrapped])

    assert mod_catalog.get_namespace_error("cortex.external.dnb") is None
    assert mod_catalog.get_namespace_error("cortex.external.dnb.company_profile") is None

    disabled_err = mod_catalog.get_namespace_error("disabled_ns.mod")
    assert disabled_err is not None
    assert "broken disabled_ns entry point" in str(disabled_err)

    broken_err = mod_catalog.get_namespace_error("broken_ns.mod")
    assert broken_err is not None
    assert "broken_ns plugin error" in str(broken_err)

    # Zero network/GCP clients instantiated or metadata fetched during offline resolution
    assert svc._lakehouse_client is None
    assert svc._metadata_cache is None


def test_lakehouse_sanitizes_mixed_case_and_special_chars_while_passing_raw_rest_ids() -> None:
    """Lakehouse REST calls use raw share/schema IDs while metadata and bindings are sanitized."""
    from common.services.catalog_service import CatalogTableMetadata

    lakehouse_client = MagicMock()
    lakehouse_client.list_schemas.return_value = [
        {"name": ("projects/p/locations/l/catalogs/c/shares/Partner-Share/schemas/Sales-Data$2026")}
    ]
    lakehouse_client.list_tables.return_value = [
        {
            "name": (
                "projects/p/locations/l/catalogs/c/shares/Partner-Share"
                "/schemas/Sales-Data$2026/tables/Cust_Orders"
            )
        }
    ]

    cat = _make_lakehouse_catalog("cat", shares=["Partner-Share"])
    svc = CatalogService([cat], lakehouse_client=lakehouse_client)

    records = svc.fetch_all_metadata()

    lakehouse_client.list_schemas.assert_called_once_with(
        project="cat-proj",
        catalog="phys_bdc_cat",
        share="Partner-Share",
    )
    lakehouse_client.list_tables.assert_called_once_with(
        project="cat-proj",
        catalog="phys_bdc_cat",
        share="Partner-Share",
        schema_id="Sales-Data$2026",
    )

    assert list(records) == [
        CatalogTableMetadata(
            catalog_project="cat-proj",
            internal_catalog_id="cat",
            physical_catalog_id="phys_bdc_cat",
            share_name="Partner_Share",
            schema_name="sales_data_2026",
            table_name="cust_orders",
        )
    ]

    resolved_exact = svc.resolve_catalog_schema("cat.Partner_Share.sales_data_2026")
    resolved_sanitized = svc.resolve_catalog_schema("cat.partner_share.sales_data_2026")
    assert resolved_sanitized is not None
    assert resolved_exact == resolved_sanitized
    assert resolved_sanitized.share_id == "Partner_Share"
    assert resolved_sanitized.schema_name == "sales_data_2026"
    assert resolved_sanitized.physical_dataset_id == "phys_bdc_cat.Partner_Share.sales_data_2026"

    resolved_raw_3part = svc.resolve_catalog_schema("cat.Partner-Share.Sales-Data$2026")
    assert resolved_raw_3part == resolved_sanitized

    resolved_2part = svc.resolve_catalog_schema("cat.sales_data_2026")
    assert resolved_2part == resolved_sanitized
    assert svc.get_tables_for_module("cat.partner_share.sales_data_2026") == {"cust_orders"}


def test_lakehouse_3part_sanitized_schema_collision_raises_config_error() -> None:
    """Two schemas in the same share mapping to the same sanitized name raise CortexConfigError."""
    lakehouse_client = MagicMock()
    lakehouse_client.list_schemas.return_value = [
        {"name": "Sales-Data"},
        {"name": "sales_data"},
    ]
    lakehouse_client.list_tables.return_value = [{"name": "orders"}]

    cat = _make_lakehouse_catalog("cat", shares=["share_a"])
    svc = CatalogService([cat], lakehouse_client=lakehouse_client)

    with pytest.raises(CortexConfigError, match="Identifier collision detected in catalog"):
        svc.fetch_all_metadata()


def test_disabled_catalogs_skip_all_lakehouse_and_bq_rpcs() -> None:
    """Disabled lakehouse_delta_share and analytics_hub entries make zero client RPCs."""
    lh_disabled = LakehouseCatalogConfig.model_validate(
        {
            "id": "lh_off",
            "type": "lakehouse_delta_share",
            "enabled": False,
            "bindsNamespaces": ["sap_bdc"],
            "connectionSettings": {
                "catalogId": "phys_bdc_cat",
                "projectId": "cat-proj",
                "location": "europe-west3",
                "shares": [{"shareId": "share_a"}],
            },
        }
    )
    ah_disabled = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_off",
            "type": "analytics_hub",
            "enabled": False,
            "bindsNamespaces": ["cortex.external.dnb"],
            "connectionSettings": {
                "projectId": "dnb-proj",
                "datasetId": "dnb_linked_ds",
            },
            "inlineTableSettings": {
                "tables": ["dnb_company"],
            },
        }
    )

    lakehouse_client = MagicMock()
    bq_client = MagicMock()
    svc = CatalogService(
        [lh_disabled, ah_disabled],
        lakehouse_client=lakehouse_client,
        bq_client=bq_client,
    )

    assert list(svc.fetch_all_metadata()) == []
    lakehouse_client.list_schemas.assert_not_called()
    lakehouse_client.list_tables.assert_not_called()
    bq_client.list_tables.assert_not_called()
    bq_client.get_client.assert_not_called()


def test_analytics_hub_get_enabled_tables_version_and_special_char_lakehouse_whitelist() -> None:
    """Covers AnalyticsHubCatalogConfig.get_enabled_tables(version=...) & Cust-Orders whitelist."""
    from common.schemas.config_schema import GlobalConfig
    from common.services.workspace_resolver import WorkspaceResolver

    ah_cfg = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_sap",
            "type": "analytics_hub",
            "variants": {"sap": "s4"},
            "connectionSettings": {
                "projectId": "ah-proj",
                "datasetId": "sap_linked_ds",
            },
            "inlineTableSettings": {
                "tables": ["T001"],
                "variants": {
                    "s4": ["ACDOCA"],
                    "ecc": ["BSEG"],
                },
            },
        }
    )
    assert ah_cfg.get_enabled_tables(version="s4") == {"t001", "acdoca"}
    assert ah_cfg.get_enabled_tables(version="s4", lowercase=False) == {"T001", "ACDOCA"}
    assert ah_cfg.get_enabled_tables(version="ecc") == {"t001", "bseg"}
    assert ah_cfg.get_enabled_tables(version=None) == {"t001", "acdoca", "bseg"}

    # Raw AnalyticsHubCatalogConfig with variants={"sap": "s4"} honors active variant in service
    # while preserving configured BigQuery table casing on CatalogTableMetadata.table_name
    ah_svc = CatalogService([ah_cfg])
    assert {r.table_name for r in ah_svc.fetch_all_metadata()} == {"T001", "ACDOCA"}
    assert ah_svc.get_tables_for_module("ah_sap") == {"t001", "acdoca"}

    # Lakehouse inlineTableSettings with special characters ("Cust-Orders") matches raw table
    lh_raw_cfg = LakehouseCatalogConfig.model_validate(
        {
            "id": "lh_special",
            "type": "lakehouse_delta_share",
            "variants": {"sap": "s4"},
            "connectionSettings": {
                "catalogId": "phys_bdc_cat",
                "projectId": "cat-proj",
                "location": "US",
                "shares": [{"shareId": "Partner-Share"}],
            },
            "inlineTableSettings": {
                "tables": ["Cust-Orders"],
                "variants": {
                    "s4": ["S4-Ledger"],
                    "ecc": ["ECC-Ledger"],
                },
            },
        }
    )
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {"catalogs": [lh_raw_cfg.model_dump(by_alias=True)]},
                }
            }
        )
    )
    lh_resolved = ws.catalogs[0]

    for entry in (lh_raw_cfg, lh_resolved):
        lakehouse_client = MagicMock()
        lakehouse_client.list_schemas.return_value = [{"name": "Sales-Data"}]
        lakehouse_client.list_tables.return_value = [
            {"name": "Cust-Orders"},
            {"name": "S4-Ledger"},
            {"name": "ECC-Ledger"},
            {"name": "Unlisted-Table"},
        ]
        svc = CatalogService([entry], lakehouse_client=lakehouse_client)
        records = svc.fetch_all_metadata()
        assert [r.table_name for r in records] == ["cust_orders", "s4_ledger"]


def test_b5_analytics_hub_2part_dataset_binding_and_live_table_case_preservation(
    tmp_path: pathlib.Path,
) -> None:
    """B5 regression: 2-part <catalog>.<dataset> returns all enabled tables while nonexistent
    2-part table returns set(), and live BQ table discovery preserves physical table_id casing.
    """
    from common.builders.analytics_hub_catalog_builder import AnalyticsHubCatalogBuilder
    from common.builders.base import BuildContext
    from common.schemas.config_schema import GlobalConfig
    from common.schemas.workspace_schema import ResolvedCatalog
    from common.services.workspace_resolver import WorkspaceResolver

    ah_inline = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_inline",
            "type": "analytics_hub",
            "enabled": True,
            "bindsNamespaces": ["cortex.external.dnb"],
            "connectionSettings": {
                "projectId": "dnb-proj",
                "datasetId": "dnb_linked_ds",
            },
            "inlineTableSettings": {
                "tables": ["Company_Profile", "Site_Locations"],
            },
        }
    )
    ah_live = AnalyticsHubCatalogConfig.model_construct(
        id="ah_live",
        type="analytics_hub",
        enabled=True,
        binds_namespaces=["cortex.external.dnb"],
        connection_settings=ah_inline.connection_settings.model_copy(
            update={"dataset_id": "dnb_live_ds"}
        ),
        inline_table_settings=None,  # type: ignore[arg-type]
    )

    bq_client = MagicMock()
    bq_client.list_tables.return_value = [
        SimpleNamespace(table_id="Duns_Hierarchy"),
        SimpleNamespace(table_id="Risk_Score"),
    ]

    svc = CatalogService([ah_inline, ah_live], bq_client=bq_client)

    # 1. 2-part <catalog_id>.<dataset_id> returns ALL enabled tables in that catalog
    assert svc.get_tables_for_module("ah_inline.dnb_linked_ds") == {
        "company_profile",
        "site_locations",
    }
    assert svc.get_tables_for_module("ah_live.dnb_live_ds") == {
        "duns_hierarchy",
        "risk_score",
    }

    # 2. 2-part <catalog_id>.<existing_table> (case-insensitive) returns single lowercase table
    assert svc.get_tables_for_module("ah_inline") == {"company_profile", "site_locations"}
    assert svc.get_tables_for_module("ah_inline.Company_Profile") == {"company_profile"}
    assert svc.get_tables_for_module("ah_inline.company_profile") == {"company_profile"}
    assert svc.get_tables_for_module("ah_live.Duns_Hierarchy") == {"duns_hierarchy"}
    assert svc.get_tables_for_module("ah_live.duns_hierarchy") == {"duns_hierarchy"}

    # 3. 2-part <catalog_id>.<nonexistent_table> returns set()
    assert svc.get_tables_for_module("ah_inline.nonexistent_table") == set()
    assert svc.get_tables_for_module("ah_live.nonexistent_table") == set()

    # 4. Both validated inlineTableSettings AND live Analytics Hub discovery preserve physical
    #    BigQuery table_id casing on CatalogTableMetadata.table_name and declare(...) sources!
    inline_records = svc.get_records_for_catalog("ah_inline")
    assert [r.table_name for r in inline_records] == ["Company_Profile", "Site_Locations"]
    live_records = svc.get_records_for_catalog("ah_live")
    assert [r.table_name for r in live_records] == ["Duns_Hierarchy", "Risk_Score"]

    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate({"data": {"bigQueryLocation": "US", "modules": {}}})
    )
    inline_node = ResolvedCatalog(
        id="ah_inline",
        catalog_type="analytics_hub",
        enabled=True,
        config=ah_inline,
        builder_cls=AnalyticsHubCatalogBuilder,
        table_settings=ah_inline.inline_table_settings,
    )
    ctx_inline = BuildContext(workspace=ws, output_dir=tmp_path / "inline_out", catalog_service=svc)
    AnalyticsHubCatalogBuilder().build(inline_node, ctx_inline)
    assert {s.table for s in ctx_inline.sources} == {"Company_Profile", "Site_Locations"}

    live_node = ResolvedCatalog(
        id="ah_live",
        catalog_type="analytics_hub",
        enabled=True,
        config=ah_live,
        builder_cls=AnalyticsHubCatalogBuilder,
        table_settings=None,
    )
    ctx = BuildContext(workspace=ws, output_dir=tmp_path, catalog_service=svc)
    AnalyticsHubCatalogBuilder().build(live_node, ctx)
    assert {s.table for s in ctx.sources} == {"Duns_Hierarchy", "Risk_Score"}
