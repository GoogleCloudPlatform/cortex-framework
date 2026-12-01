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

"""Combines build and deploy in one step using the orchestrator classes."""

from __future__ import annotations

import argparse
import logging
import os
import pathlib
import sys
from collections.abc import Sequence
from typing import Any

from common.deployers.actions import DataformDemoAction, PostDeploymentAction
from common.deployers.dataform.deployer import DataformDeployer
from common.errors import (
    CortexBuildError,
    CortexConfigError,
    CortexDeployError,
    CortexError,
)
from common.schemas.enums import DeploymentTargetType
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.config_loader import ConfigLoader
from common.services.config_preprocessor import ConfigPreprocessor
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.deployment_orchestrator import DeploymentOrchestrator
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.sample_data_seeder import SampleDataSeeder, SeedTarget
from common.services.telemetry.consent_manager import TelemetryConsentManager
from common.services.telemetry.telemetry_logger import EventLogger
from common.utils.logging import setup_logging

logger = logging.getLogger(__name__)


def _build_demo_seed_targets(workspace: ResolvedWorkspace) -> list[SeedTarget]:
    """Builds GCS sample data seed targets for enabled demo foundations."""
    targets: list[SeedTarget] = []
    for fnd in workspace.foundations:
        if not fnd.enabled or fnd.source_dataset is None:
            continue
        proj_id = fnd.source_dataset.project_id
        ds_id = fnd.source_dataset.dataset_id
        if fnd.module_path == "cortex.sap.foundations.sap":
            sap_ver = fnd.active_variant or "s4"
            targets.append(
                SeedTarget(
                    gcs_subpath=f"sap/{sap_ver}",
                    project_id=proj_id,
                    dataset_id=ds_id,
                    label="SAP",
                )
            )
        elif fnd.module_path == "cortex.sfdc.foundations.sfdc":
            targets.append(
                SeedTarget(
                    gcs_subpath="sfdc",
                    project_id=proj_id,
                    dataset_id=ds_id,
                    label="SFDC",
                )
            )
    return targets


def _add_argument_with_hidden_alias(
    parser: argparse.ArgumentParser,
    kebab_flag: str,
    snake_flag: str,
    **kwargs: Any,
) -> None:
    """Registers ``kebab_flag`` visibly in ``--help`` and ``snake_flag`` as a hidden alias."""
    parser.add_argument(kebab_flag, **kwargs)
    alias_kwargs = {k: v for k, v in kwargs.items() if k not in {"default", "help", "required"}}
    dest = kwargs.get("dest") or kebab_flag.lstrip("-").replace("-", "_")
    parser.add_argument(
        snake_flag,
        dest=dest,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
        **alias_kwargs,
    )


def _parse_args(args: Sequence[str] | None = None) -> argparse.Namespace:
    """Parses CLI options for ``cortex-demo`` with kebab-case flags and hidden legacy aliases."""
    parser = argparse.ArgumentParser(description="Build and Deploy Cortex Data Foundation")
    _add_argument_with_hidden_alias(
        parser,
        "--project-id",
        "--project_id",
        type=str,
        default=None,
        help="Deployment project ID",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--dataform-region",
        "--dataform_region",
        type=str,
        default="us-central1",
        help="Dataform region",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--bigquery-location",
        "--bigquery_location",
        type=str,
        default="US",
        help="BigQuery location",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--service-account",
        "--service_account",
        type=str,
        default=None,
        help="Dataform execution service account email",
    )
    parser.add_argument(
        "--sources",
        type=str.lower,
        choices=["sap", "sfdc", "all"],
        default="all",
        help="Source systems to deploy (sap, sfdc, or all)",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--sap-version",
        "--sap_version",
        type=str.lower,
        choices=["ecc", "s4"],
        default="s4",
        help="SAP version (ecc or s4)",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--source-sap-raw-dataset-id",
        "--source_sap_raw_dataset_id",
        type=str,
        default=None,
        help="Source raw dataset ID. Defaults to cortex_demo_sap_<sap_version>_raw",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--target-sap-foundation-dataset-id",
        "--target_sap_foundation_dataset_id",
        type=str,
        default=None,
        help=(
            "Target foundation dataset ID. "
            "Defaults to cortex_demo_sap_<sap_version>_data_foundation"
        ),
    )
    _add_argument_with_hidden_alias(
        parser,
        "--source-sfdc-raw-dataset-id",
        "--source_sfdc_raw_dataset_id",
        type=str,
        default="cortex_demo_sfdc_raw",
        help="Source SFDC raw dataset ID. Defaults to cortex_demo_sfdc_raw",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--target-sfdc-foundation-dataset-id",
        "--target_sfdc_foundation_dataset_id",
        type=str,
        default="cortex_demo_sfdc_data_foundation",
        help="Target SFDC foundation dataset ID. Defaults to cortex_demo_sfdc_data_foundation",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--target-dp-dataset-id",
        "--target_dp_dataset_id",
        type=str,
        default=None,
        help="Target Data Product dataset ID. Defaults to cortex_demo_data_product",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--target-samples-dataset-id",
        "--target_samples_dataset_id",
        type=str,
        default="cortex_demo_samples",
        help="Target samples dataset ID",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--repository-name",
        "--repository_name",
        type=str,
        default="cortex-framework-demo",
        help="Dataform repository name",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--workspace-name",
        "--workspace_name",
        type=str,
        default="demo",
        help="Dataform workspace name",
    )
    _add_argument_with_hidden_alias(
        parser,
        "--create-workflow-configs",
        "--create_workflow_configs",
        action="store_true",
        help="Create a Dataform workflow configuration and trigger post-deployment steps",
    )
    parser.add_argument(
        "--enable-apis",
        action="store_true",
        help="Enable required APIs without prompting",
    )
    parser.add_argument(
        "--disable-telemetry",
        action="store_true",
        default=False,
        help="Disable telemetry event logging",
    )
    parser.add_argument(
        "--create-datasets",
        action="store_true",
        help="Create missing datasets without prompting",
    )
    return parser.parse_args(args)


def _build_demo_global_config_template(sources: str, sap_version: str) -> dict[str, Any]:
    """Assembles the parameterized global configuration dictionary for the requested demo scope."""
    include_sap = sources in ("sap", "all")
    include_sfdc = sources in ("sfdc", "all")

    datasets_cfg: list[dict[str, str]] = [
        {
            "id": "product_target",
            "projectId": "${PROJECT_ID}",
            "datasetId": "${TARGET_DP_DATASET_ID}",
        },
    ]
    foundations_cfg: list[dict[str, object]] = []
    sap_products_cfg: list[dict[str, object]] = [
        {
            "moduleId": "sap_accounting_documents",
            "modulePath": "cortex.sap.products.accounting_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_accounts_payable",
            "modulePath": "cortex.sap.products.accounts_payable",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_accounts_payable_insights",
            "modulePath": "cortex.sap.products.accounts_payable_insights",
            "dependencyBindings": {
                "sapAccountingDocuments": "sap_accounting_documents",
                "sapAccountsPayable": "sap_accounts_payable",
                "sapCurrencyConversion": "sap_currency_conversion",
                "sapFiscalYearVariants": "sap_fiscal_year_variants",
                "sapGlobalSettings": "sap_global_settings",
                "sapPurchasingDocuments": "sap_purchasing_documents",
                "sapVendorInvoices": "sap_vendor_invoices",
                "sapVendors": "sap_vendors",
            },
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_accounts_receivable",
            "modulePath": "cortex.sap.products.accounts_receivable",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_addresses",
            "modulePath": "cortex.sap.products.addresses",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_agency_settlement_documents",
            "modulePath": "cortex.sap.products.agency_settlement_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_bill_of_materials",
            "modulePath": "cortex.sap.products.bill_of_materials",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_billing_documents",
            "modulePath": "cortex.sap.products.billing_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_treasury_positions",
            "modulePath": "cortex.sap.products.treasury_positions",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_business_partners",
            "modulePath": "cortex.sap.products.business_partners",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_condition_contracts",
            "modulePath": "cortex.sap.products.condition_contracts",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_controlling_areas_and_cost_elements",
            "modulePath": "cortex.sap.products.controlling_areas_and_cost_elements",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_controlling_documents",
            "modulePath": "cortex.sap.products.controlling_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_cash_and_liquidity_management",
            "modulePath": "cortex.sap.products.cash_and_liquidity_management",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_cost_and_profit_centers",
            "modulePath": "cortex.sap.products.cost_and_profit_centers",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_currency_conversion",
            "modulePath": "cortex.sap.products.currency_conversion",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_customers",
            "modulePath": "cortex.sap.products.customers",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_delivery_documents",
            "modulePath": "cortex.sap.products.delivery_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_financial_statement_structure_versions",
            "modulePath": "cortex.sap.products.financial_statement_structure_versions",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_financial_hierarchies",
            "modulePath": "cortex.sap.products.financial_hierarchies",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_fiscal_year_variants",
            "modulePath": "cortex.sap.products.fiscal_year_variants",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_fixed_assets",
            "modulePath": "cortex.sap.products.fixed_assets",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_asset_documents",
            "modulePath": "cortex.sap.products.asset_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_general_ledger_accounts",
            "modulePath": "cortex.sap.products.general_ledger_accounts",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_global_settings",
            "modulePath": "cortex.sap.products.global_settings",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_material_batches",
            "modulePath": "cortex.sap.products.material_batches",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_material_ledger",
            "modulePath": "cortex.sap.products.material_ledger",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_materials",
            "modulePath": "cortex.sap.products.materials",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_materials_movement",
            "modulePath": "cortex.sap.products.materials_movement",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_product_hierarchies",
            "modulePath": "cortex.sap.products.product_hierarchies",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_plants_and_storage",
            "modulePath": "cortex.sap.products.plants_and_storage",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_treasury_market_data",
            "modulePath": "cortex.sap.products.treasury_market_data",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_project_structure",
            "modulePath": "cortex.sap.products.project_structure",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_purchasing_documents",
            "modulePath": "cortex.sap.products.purchasing_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_purchasing_organizational_structure",
            "modulePath": "cortex.sap.products.purchasing_organizational_structure",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_sales_documents",
            "modulePath": "cortex.sap.products.sales_documents",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_sales_organizational_structure",
            "modulePath": "cortex.sap.products.sales_organizational_structure",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_units_of_measurement",
            "modulePath": "cortex.sap.products.units_of_measurement",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_vendor_invoices",
            "modulePath": "cortex.sap.products.vendor_invoices",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_vendors",
            "modulePath": "cortex.sap.products.vendors",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_object_statuses",
            "modulePath": "cortex.sap.products.object_statuses",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_budget_allocations",
            "modulePath": "cortex.sap.products.budget_allocations",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_ledger_master",
            "modulePath": "cortex.sap.products.ledger_master",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_order_master_data",
            "modulePath": "cortex.sap.products.order_master_data",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_production_orders",
            "modulePath": "cortex.sap.products.production_orders",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_sales_pricing_conditions",
            "modulePath": "cortex.sap.products.sales_pricing_conditions",
            "dependencyBindings": {"sapModule": "erp"},
            "dataTargetId": "product_target",
        },
        {
            "moduleId": "sap_sales_performance",
            "modulePath": "cortex_samples.sap.products.sales_performance",
            "dependencyBindings": {
                "sapCustomers": "sap_customers",
                "sapMaterials": "sap_materials",
                "sapSalesOrganizationalStructure": ("sap_sales_organizational_structure"),
                "sapSalesDocuments": "sap_sales_documents",
                "sapDeliveryDocuments": "sap_delivery_documents",
            },
            "dataTargetId": "samples_target",
        },
        {
            "moduleId": "sap_supplier_spend_analysis",
            "modulePath": "cortex_samples.sap.products.supplier_spend_analysis",
            "dependencyBindings": {
                "sapMaterials": "sap_materials",
                "sapPurchasingDocuments": "sap_purchasing_documents",
                "sapPurchasingOrganizationalStructure": ("sap_purchasing_organizational_structure"),
                "sapVendors": "sap_vendors",
            },
            "dataTargetId": "samples_target",
        },
    ]

    products_cfg: list[dict[str, object]] = []
    if include_sap:
        datasets_cfg.extend(
            [
                {
                    "id": "sap_raw",
                    "projectId": "${PROJECT_ID}",
                    "datasetId": "${SOURCE_SAP_RAW_DATASET_ID}",
                },
                {
                    "id": "sap_foundation",
                    "projectId": "${PROJECT_ID}",
                    "datasetId": "${TARGET_SAP_FOUNDATION_DATASET_ID}",
                },
                {
                    "id": "samples_target",
                    "projectId": "${PROJECT_ID}",
                    "datasetId": "${TARGET_SAMPLES_DATASET_ID}",
                },
            ]
        )
        foundations_cfg.append(
            {
                "moduleId": "erp",
                "modulePath": "cortex.sap.foundations.sap",
                "dataSourceId": "sap_raw",
                "dataTargetId": "sap_foundation",
                "moduleSettings": {"sapVersion": "${SAP_VERSION}", "mandt": "100"},
            }
        )
        products_cfg.extend(sap_products_cfg)
        if sap_version == "s4":
            products_cfg.extend(
                [
                    {
                        "moduleId": "sap_universal_journal",
                        "modulePath": "cortex.sap.products.universal_journal",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "cortex.sap.products.financial_statements",
                        "dependencyBindings": {
                            "sapCurrencyConversion": "sap_currency_conversion",
                            "sapFinancialStatementStructureVersions": (
                                "sap_financial_statement_structure_versions"
                            ),
                            "sapFiscalYearVariants": "sap_fiscal_year_variants",
                            "sapGeneralLedgerAccounts": "sap_general_ledger_accounts",
                            "sapGlobalSettings": "sap_global_settings",
                            "sapUniversalJournal": "sap_universal_journal",
                        },
                        "dataTargetId": "product_target",
                    },
                ]
            )
        if sap_version == "ecc":
            products_cfg.extend(
                [
                    {
                        "moduleId": "sap_general_ledger_items",
                        "modulePath": "cortex.sap.products.general_ledger_items",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "sap_inventory_and_special_stocks",
                        "modulePath": "cortex.sap.products.inventory_and_special_stocks",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "cortex.sap.products.financial_statements",
                        "dependencyBindings": {
                            "sapAccountingDocuments": "sap_accounting_documents",
                            "sapCurrencyConversion": "sap_currency_conversion",
                            "sapFinancialStatementStructureVersions": (
                                "sap_financial_statement_structure_versions"
                            ),
                            "sapFiscalYearVariants": "sap_fiscal_year_variants",
                            "sapGeneralLedgerAccounts": "sap_general_ledger_accounts",
                            "sapGeneralLedgerItems": "sap_general_ledger_items",
                            "sapGlobalSettings": "sap_global_settings",
                        },
                        "dataTargetId": "product_target",
                    },
                ]
            )

        # Consumption product with version-scoped dependencies (accounts_receivable on ECC
        # provides customer_open_items/customer_cleared_items, on S/4HANA accounts_receivable).
        products_cfg.append(
            {
                "moduleId": "sap_accounts_receivable_insights",
                "modulePath": "cortex.sap.products.accounts_receivable_insights",
                "dependencyBindings": {
                    "sapAccountingDocuments": "sap_accounting_documents",
                    (
                        "sapAccountsReceivableS4"
                        if sap_version == "s4"
                        else "sapAccountsReceivableEcc"
                    ): "sap_accounts_receivable",
                    "sapBillingDocuments": "sap_billing_documents",
                    "sapCurrencyConversion": "sap_currency_conversion",
                    "sapCustomers": "sap_customers",
                    "sapFiscalYearVariants": "sap_fiscal_year_variants",
                    "sapGlobalSettings": "sap_global_settings",
                },
                "dataTargetId": "product_target",
            }
        )

    if include_sfdc:
        datasets_cfg.extend(
            [
                {
                    "id": "sfdc_raw",
                    "projectId": "${PROJECT_ID}",
                    "datasetId": "${SOURCE_SFDC_RAW_DATASET_ID}",
                },
                {
                    "id": "sfdc_foundation",
                    "projectId": "${PROJECT_ID}",
                    "datasetId": "${TARGET_SFDC_FOUNDATION_DATASET_ID}",
                },
            ]
        )
        foundations_cfg.append(
            {
                "moduleId": "sfdc",
                "modulePath": "cortex.sfdc.foundations.sfdc",
                "dataSourceId": "sfdc_raw",
                "dataTargetId": "sfdc_foundation",
            }
        )
        products_cfg.extend(
            [
                {
                    "moduleId": "sfdc_accounts",
                    "modulePath": "cortex.sfdc.products.accounts",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_activities",
                    "modulePath": "cortex.sfdc.products.activities",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_assets",
                    "modulePath": "cortex.sfdc.products.assets",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_campaigns",
                    "modulePath": "cortex.sfdc.products.campaigns",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_case_management",
                    "modulePath": "cortex.sfdc.products.case_management",
                    "dependencyBindings": {
                        "sfdcAccounts": "sfdc_accounts",
                        "sfdcCases": "sfdc_cases",
                        "sfdcConfiguration": "sfdc_configuration",
                        "sfdcContacts": "sfdc_contacts",
                    },
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_cases",
                    "modulePath": "cortex.sfdc.products.cases",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_configuration",
                    "modulePath": "cortex.sfdc.products.configuration",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_contacts",
                    "modulePath": "cortex.sfdc.products.contacts",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_currency_and_conversion",
                    "modulePath": "cortex.sfdc.products.currency_and_conversion",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_leads",
                    "modulePath": "cortex.sfdc.products.leads",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_leads_capture_conversions",
                    "modulePath": "cortex.sfdc.products.leads_capture_conversions",
                    "dependencyBindings": {
                        "sfdcAccounts": "sfdc_accounts",
                        "sfdcActivities": "sfdc_activities",
                        "sfdcConfiguration": "sfdc_configuration",
                        "sfdcContacts": "sfdc_contacts",
                        "sfdcCurrencyAndConversion": "sfdc_currency_and_conversion",
                        "sfdcLeads": "sfdc_leads",
                        "sfdcOpportunities": "sfdc_opportunities",
                    },
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_opportunities",
                    "modulePath": "cortex.sfdc.products.opportunities",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_opportunity_pipeline",
                    "modulePath": "cortex.sfdc.products.opportunity_pipeline",
                    "dependencyBindings": {
                        "sfdcAccounts": "sfdc_accounts",
                        "sfdcConfiguration": "sfdc_configuration",
                        "sfdcCurrencyAndConversion": "sfdc_currency_and_conversion",
                        "sfdcOpportunities": "sfdc_opportunities",
                        "sfdcProductsAndPricing": "sfdc_products_and_pricing",
                    },
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_products_and_pricing",
                    "modulePath": "cortex.sfdc.products.products_and_pricing",
                    "dependencyBindings": {"sfdcModule": "sfdc"},
                    "dataTargetId": "product_target",
                },
                {
                    "moduleId": "sfdc_sales_activities",
                    "modulePath": "cortex.sfdc.products.sales_activities",
                    "dependencyBindings": {
                        "sfdcAccounts": "sfdc_accounts",
                        "sfdcActivities": "sfdc_activities",
                        "sfdcContacts": "sfdc_contacts",
                        "sfdcCurrencyAndConversion": "sfdc_currency_and_conversion",
                        "sfdcLeads": "sfdc_leads",
                        "sfdcOpportunities": "sfdc_opportunities",
                    },
                    "dataTargetId": "product_target",
                },
            ]
        )

    return {
        "buildEnvironment": {"buildProjectId": "${BUILD_PROJECT_ID}"},
        "data": {
            "bigQueryLocation": "${LOCATION}",
            "namespaces": [
                {"name": "cortex"},
                {"name": "cortex_samples"},
            ],
            "datasets": datasets_cfg,
            "modules": {
                "foundations": foundations_cfg,
                "products": products_cfg,
            },
        },
        "deployment": {
            "targets": [
                {
                    "type": "dataform",
                    "targetSettings": {
                        "repositoryProjectId": "${BUILD_PROJECT_ID}",
                        "repositoryRegion": "${BUILD_REGION}",
                        "repositoryName": "${DATAFORM_REPOSITORY}",
                        "workspaceName": "${DATAFORM_WORKSPACE}",
                        "serviceAccount": "${SERVICE_ACCOUNT}",
                    },
                }
            ],
        },
    }


def main(args: Sequence[str] | None = None) -> None:
    """Entry point for the ``cortex-demo`` CLI command.

    Args:
        args: Optional command-line argument sequence (defaults to ``sys.argv[1:]``).

    Raises:
        SystemExit: Exits with status code 1 if argument validation, GCP preflight checks,
            sample data seeding, Dataform compilation, or deployment fails.
    """
    setup_logging()
    parsed_args = _parse_args(args)

    # Dynamically resolve dataset defaults based on sap_version if not provided
    if parsed_args.source_sap_raw_dataset_id is None:
        parsed_args.source_sap_raw_dataset_id = f"cortex_demo_sap_{parsed_args.sap_version}_raw"
    if parsed_args.target_sap_foundation_dataset_id is None:
        parsed_args.target_sap_foundation_dataset_id = (
            f"cortex_demo_sap_{parsed_args.sap_version}_data_foundation"
        )
    if parsed_args.target_dp_dataset_id is None:
        parsed_args.target_dp_dataset_id = "cortex_demo_data_product"

    try:
        TelemetryConsentManager.setup(parsed_args.disable_telemetry)

        resolved_project_id = (parsed_args.project_id or os.getenv("PROJECT_ID") or "").strip()
        if not resolved_project_id:
            raise CortexConfigError(
                "Required argument --project-id or environment variable PROJECT_ID is missing.",
                hint=(
                    "Pass '--project-id <GCP_PROJECT_ID>' or set the PROJECT_ID "
                    "environment variable."
                ),
            )

        sa_to_use = (parsed_args.service_account or "").strip()
        if parsed_args.create_workflow_configs and not sa_to_use:
            raise CortexConfigError(
                "--service-account is required when --create-workflow-configs is set.",
                hint=(
                    "Pass '--service-account <SERVICE_ACCOUNT_EMAIL>' when enabling "
                    "'--create-workflow-configs'."
                ),
            )

        global_config_dict = _build_demo_global_config_template(
            sources=parsed_args.sources,
            sap_version=parsed_args.sap_version,
        )
        context = {
            "PROJECT_ID": resolved_project_id,
            "REGION": parsed_args.dataform_region,
            "LOCATION": parsed_args.bigquery_location,
            "BUILD_PROJECT_ID": resolved_project_id,
            "BUILD_REGION": parsed_args.dataform_region,
            "BUILD_LOCATION": parsed_args.bigquery_location,
            "SERVICE_ACCOUNT": sa_to_use,
            "SOURCE_SAP_RAW_DATASET_ID": parsed_args.source_sap_raw_dataset_id,
            "TARGET_SAP_FOUNDATION_DATASET_ID": parsed_args.target_sap_foundation_dataset_id,
            "SOURCE_SFDC_RAW_DATASET_ID": parsed_args.source_sfdc_raw_dataset_id,
            "TARGET_SFDC_FOUNDATION_DATASET_ID": parsed_args.target_sfdc_foundation_dataset_id,
            "TARGET_DP_DATASET_ID": parsed_args.target_dp_dataset_id,
            "TARGET_SAMPLES_DATASET_ID": parsed_args.target_samples_dataset_id,
            "DATAFORM_REPOSITORY": parsed_args.repository_name,
            "DATAFORM_WORKSPACE": parsed_args.workspace_name,
            "SAP_VERSION": parsed_args.sap_version,
        }
        demo_config_dict = ConfigPreprocessor(context).process(global_config_dict)

        workspace, errors = ConfigLoader.load_and_resolve_dict(
            demo_config_dict,
            config_dir=pathlib.Path.cwd(),
        )
        if errors or workspace is None:
            errors_str = "\n".join(f"  - {err}" for err in errors)
            raise CortexConfigError(
                f"Demo configuration validation failed:\n{errors_str}",
                hint="Verify the dataset, project, and service account CLI arguments.",
            )

        demo_config = workspace.global_config
        seed_targets = _build_demo_seed_targets(workspace)
        dist_dir = pathlib.Path.cwd() / "dist"
        demo_actions: list[PostDeploymentAction] = (
            [DataformDemoAction()] if parsed_args.create_workflow_configs else []
        )
        checker = GcpEnvironmentChecker(
            demo_config,
            enable_apis=parsed_args.enable_apis,
            create_datasets=parsed_args.create_datasets,
            workspace=workspace,
        )
        # The Dataform deployer runs its target checks on this checker, which carries the
        # provisioning flags, so it does not repeat checks the demo has already passed.
        orchestrator = DeploymentOrchestrator(
            workspace=workspace,
            output_dir=dist_dir,
            deployer_factories={
                DeploymentTargetType.DATAFORM.value: lambda: DataformDeployer(env_checker=checker),
            },
            post_actions=demo_actions,
        )

        # The seeder loads its datasets from Cloud Storage, so they need not exist yet.
        checker.validate_all(
            additional_apis={
                target.project_id: {"storage.googleapis.com"} for target in seed_targets
            },
            provisionable_datasets={
                (target.project_id, target.dataset_id) for target in seed_targets
            },
        )
        orchestrator.preflight_deployments()

        # Seed sample data
        logger.info("Running sample data seeding...")
        sample_data_seeder = SampleDataSeeder(
            bq_location=demo_config.data.big_query_location,
            targets=seed_targets,
        )
        if not sample_data_seeder.seed_sample_data():
            raise CortexDeployError("Sample data seeding failed.")

        # Build Dataform
        logger.info("Running Dataform build...")
        builder = DataformWorkspaceBuilder(workspace=workspace, output_dir=dist_dir)
        if not builder.build():
            raise CortexBuildError("Dataform build failed.")

        # Deploy
        logger.info("Running deployment...")
        if not orchestrator.execute_deployments():
            raise CortexDeployError("Deployment failed.")

        logger.info("All workflow steps completed successfully.")
    except CortexError as e:
        logger.error(str(e))
        sys.exit(1)
    except Exception:
        # Top-level CLI boundary: log unexpected unhandled exceptions with traceback and exit 1.
        logger.exception("An unexpected error occurred:")
        sys.exit(1)
    finally:
        EventLogger.wait_for_telemetry()


if __name__ == "__main__":
    main()
