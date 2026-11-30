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

"""Unit tests for common.utils.labels, BigQueryLabel validation, and Dataplex resolver parity."""

import hashlib
import json
import pathlib
import re
import subprocess
from unittest import mock

import pydantic
import pytest

from common.builders.generic_product_builder import GenericProductBuilder
from common.clients.bq.bigquery import BigQueryManager
from common.clients.bq.model import TableInfo
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.table_settings_schema import BigQueryLabel, ProductTableItem
from common.services.dataplex.bq_table_extractor import DataProductTableResolver
from common.utils import labels

_BQ_LABEL_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_BQ_LABEL_VALUE_RE = re.compile(r"^[a-z0-9_-]{0,63}$")


def _expected_clamped(sanitized_full: str) -> str:
    digest = hashlib.sha256(sanitized_full.encode("utf-8")).hexdigest()[:8]
    return f"{sanitized_full[:54]}_{digest}"


def test_sanitize_label_value_preserves_standard_modules():
    assert labels.sanitize_label_value("cortex.sap.products.plants") == "cortex_sap_products_plants"
    assert (
        labels.sanitize_label_value("cortex.sap.products.financial_statement_structure_versions")
        == "cortex_sap_products_financial_statement_structure_versions"
    )
    exact_63 = "a" * 63
    assert labels.sanitize_label_value(exact_63) == exact_63
    assert labels.sanitize_label_value("cc-100") == "cc-100"
    assert labels.sanitize_label_value("") == ""


def test_sanitize_label_value_clamps_with_sha256_suffix_and_is_idempotent():
    fqn_68 = "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights"
    fqn_79 = "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights"

    val_68 = labels.sanitize_label_value(fqn_68)
    val_79 = labels.sanitize_label_value(fqn_79)
    val_special = labels.sanitize_label_value("MyOrg.SAP-BDC/Products:Custom Order")

    assert val_68 == _expected_clamped(
        "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights"
    )
    assert len(val_68) == labels.MAX_LABEL_VALUE_LENGTH == 63
    assert _BQ_LABEL_VALUE_RE.match(val_68)
    assert labels.sanitize_label_value(val_68) == val_68

    assert val_79 == _expected_clamped(
        "cortex_samples_sap_bdc_products_advanced_inbound_delivery_weather_risk_insights"
    )
    assert len(val_79) == labels.MAX_LABEL_VALUE_LENGTH == 63
    assert _BQ_LABEL_VALUE_RE.match(val_79)
    assert labels.sanitize_label_value(val_79) == val_79

    assert val_special == "myorg_sap-bdc_products_custom_order"
    assert _BQ_LABEL_VALUE_RE.match(val_special)


def test_sanitize_labels_returns_sanitized_copy_and_validates_keys_and_count():
    original = {
        "env": "Prod.EU",
        "namespaced_module_type": (
            "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights"
        ),
    }
    sanitized = labels.sanitize_labels(original)
    assert sanitized == {
        "env": "prod_eu",
        "namespaced_module_type": _expected_clamped(
            "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights"
        ),
    }
    assert original["env"] == "Prod.EU"

    with pytest.raises(ValueError, match="Invalid BigQuery label key"):
        labels.sanitize_labels({"Invalid_Uppercase_Key": "val"})

    with pytest.raises(ValueError, match="Invalid BigQuery label key"):
        labels.sanitize_labels({"1starts_with_digit": "val"})

    with pytest.raises(ValueError, match="Invalid BigQuery label key"):
        labels.sanitize_labels({"key_with_backslash\\": "val"})

    with pytest.raises(ValueError, match="Too many BigQuery labels"):
        labels.sanitize_labels({f"key_{i}": "val" for i in range(65)})


def test_bigquery_label_pydantic_validation():
    valid = BigQueryLabel(key="data_class", value="master_data")
    assert valid.key == "data_class"
    assert valid.value == "master_data"

    empty_val = BigQueryLabel(key="empty_tag", value="")
    assert empty_val.value == ""

    with pytest.raises(pydantic.ValidationError, match="Invalid BigQuery label key"):
        BigQueryLabel(key="UppercaseKey", value="valid")

    with pytest.raises(pydantic.ValidationError, match="Invalid label value"):
        BigQueryLabel(key="env", value="<PROJECT_PLACEHOLDER>")

    with pytest.raises(pydantic.ValidationError, match="Invalid label value"):
        BigQueryLabel(key="env", value="a" * 64)


def test_product_builder_preserves_framework_module_labels_over_user_overrides():
    builder = GenericProductBuilder()
    mock_module_config = mock.MagicMock()
    mock_module_config.namespaced_type = "cortex.sfdc.products.accounts"
    manifest = ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT)
    t_config = ProductTableItem.model_validate(
        {
            "materializationType": "table",
            "bigQueryLabels": [
                {"key": "env", "value": "prod"},
                {"key": "module_type", "value": "user_override_attempt"},
            ],
            "bigquery": {
                "labels": {
                    "module_id": "extra_override_attempt",
                    "custom_extra": "retained",
                }
            },
        }
    )

    table_config = builder.build_table_config(
        table_name="accounts",
        t_config=t_config,
        module_id="sfdc_accounts",
        module_path="cortex.sfdc.products.accounts",
        manifest=manifest,
    )

    assert table_config["labels"]["env"] == "prod"
    assert table_config["labels"]["custom_extra"] == "retained"
    assert table_config["labels"]["module_type"] == "accounts"
    assert table_config["labels"]["module_id"] == "sfdc_accounts"
    assert table_config["labels"]["namespaced_module_type"] == "cortex_sfdc_products_accounts"
    assert table_config["bigquery"]["labels"] == table_config["labels"]


def test_get_module_labels_sanitizes_all_four_fields():
    result = labels.get_module_labels(
        module_id="Custom.Module/ID_" + ("X" * 60),
        namespaced_type="cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights",
        module_category="Consumption.Product",
        module_type="Advanced_Inbound_Delivery_Weather_Risk_Insights_" + ("Y" * 30),
    )

    assert set(result.keys()) == {
        labels.LABEL_MODULE_ID,
        labels.LABEL_NAMESPACED_MODULE_TYPE,
        labels.LABEL_MODULE_CATEGORY,
        labels.LABEL_MODULE_TYPE,
    }
    for key, val in result.items():
        assert _BQ_LABEL_KEY_RE.match(key)
        assert len(val) <= 63, f"Label '{key}' exceeded 63 chars: {len(val)}"
        assert _BQ_LABEL_VALUE_RE.match(val), f"Label '{key}' has invalid chars: {val!r}"


def test_with_framework_labels_and_canonical_module_type():
    assert labels.with_framework_labels({"env": "dev"}) == {
        "env": "dev",
        labels.CORTEX_FRAMEWORK_CREATED_LABEL: "true",
    }
    assert labels.merge_with_existing_labels(
        existing_labels={
            "custom_owner": "analytics",
            "cortex-framework-created": "true",
            "cortex_framework_version": "7.0",
        },
        managed_labels={"env": "prod"},
    ) == {
        "custom_owner": "analytics",
        "env": "prod",
        labels.CORTEX_FRAMEWORK_CREATED_LABEL: "true",
    }
    assert (
        labels.get_canonical_module_type(
            "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights"
        )
        == "supplier_plant_weather_risk_insights"
    )
    long_leaf_suffix = "Very_Long_Module_Type_" + ("Z" * 50)
    long_leaf = f"cortex.custom.products.{long_leaf_suffix}"
    canonical = labels.get_canonical_module_type(long_leaf)
    assert canonical == long_leaf_suffix


def test_dataplex_table_resolver_matches_clamped_long_module_labels_without_prefix_collision():
    # Two sibling products sharing an identical 79-char prefix and differing only after char 63:
    fqn_daily = (
        "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights_daily"
    )
    fqn_weekly = (
        "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights_weekly"
    )

    daily_labels = labels.get_module_labels(
        module_id="inbound_weather_risk_daily",
        namespaced_type=fqn_daily,
        module_category="consumption_product",
        module_type="advanced_inbound_delivery_weather_risk_insights_daily",
    )
    weekly_labels = labels.get_module_labels(
        module_id="inbound_weather_risk_weekly",
        namespaced_type=fqn_weekly,
        module_category="consumption_product",
        module_type="advanced_inbound_delivery_weather_risk_insights_weekly",
    )
    assert (
        daily_labels[labels.LABEL_NAMESPACED_MODULE_TYPE]
        != weekly_labels[labels.LABEL_NAMESPACED_MODULE_TYPE]
    )

    mock_bq = mock.MagicMock(spec=BigQueryManager)
    mock_bq.list_dataset_tables.return_value = [
        TableInfo(id="inbound_daily_table", dataset_id="sap_bdc_dp", labels=daily_labels),
        TableInfo(id="inbound_weekly_table", dataset_id="sap_bdc_dp", labels=weekly_labels),
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    assert resolver.resolve_data_product_tables(
        project_id="example-proj",
        dataset_id="sap_bdc_dp",
        data_product_type_fqn=fqn_daily,
    ) == ["inbound_daily_table"]

    assert resolver.resolve_data_product_tables(
        project_id="example-proj",
        dataset_id="sap_bdc_dp",
        data_product_type_fqn=fqn_weekly,
    ) == ["inbound_weekly_table"]


def test_python_and_js_label_helper_parity():
    label_helper_path = (
        pathlib.Path(__file__).parents[3] / "src" / "dataform_includes" / "label_helper.js"
    )
    samples = [
        "",
        "cc-100",
        "cortex.sap.products.plants",
        "a" * 63,
        "a" * 64,
        "MyOrg.SAP-BDC/Products:Custom Order",
        "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights",
        "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights",
        "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights_daily",
        "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights_weekly",
    ]
    node_script = f"""
    const label_helper = require({json.dumps(str(label_helper_path))});
    const samples = {json.dumps(samples)};
    const outValues = samples.map(s => label_helper.sanitizeLabelValue(s));
    const sampleDict = {{
      env: "Prod.EU",
      long_fqn: "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights",
      skipped_null: null,
    }};
    const outDict = label_helper.sanitizeLabels(sampleDict);
    console.log(JSON.stringify({{ outValues, outDict }}));
    """
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
    parsed = json.loads(res.stdout.strip())
    py_outputs = [labels.sanitize_label_value(s) for s in samples]
    py_dict = labels.sanitize_labels(
        {
            "env": "Prod.EU",
            "long_fqn": (
                "cortex_samples.sap_bdc.products.advanced_inbound_delivery_weather_risk_insights"
            ),
            "skipped_null": None,
        }
    )
    assert parsed["outValues"] == py_outputs
    assert parsed["outDict"] == py_dict
