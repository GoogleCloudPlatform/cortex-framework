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

"""Unit tests for Dataform JS variable serialization helpers."""

from common.utils.dataform_js import RESERVED_RUNTIME_VARS, DataformVar, dict_to_js_with_vars


def test_dict_to_js_with_vars_skips_reserved_runtime_var_fallbacks() -> None:
    """Auto-generated leaf fallbacks must never populate reserved global runtime vars."""
    collected: dict[str, object] = {}
    js = dict_to_js_with_vars(
        {
            "product": {
                "sales": {
                    "watermark_override": "2025-01-01T00:00:00Z",
                    "lookback_minutes": 45,
                    "full_refresh": True,
                    "partition_filter_mode": "disabled",
                    "custom_flag": "enabled",
                }
            }
        },
        [],
        collected,
    )

    assert "cortex_partition_filter_mode" in RESERVED_RUNTIME_VARS
    for reserved in RESERVED_RUNTIME_VARS:
        assert reserved not in collected
        assert f'vars["{reserved}"]' not in js

    assert collected["cortex_product_sales_watermark_override"] == "2025-01-01T00:00:00Z"
    assert collected["cortex_product_watermark_override"] == "2025-01-01T00:00:00Z"
    assert collected["cortex_product_sales_lookback_minutes"] == 45
    assert collected["cortex_product_lookback_minutes"] == 45
    assert collected["cortex_product_sales_full_refresh"] is True
    assert collected["cortex_product_full_refresh"] is True
    assert collected["cortex_product_sales_partition_filter_mode"] == "disabled"
    assert collected["cortex_product_partition_filter_mode"] == "disabled"
    assert collected["cortex_custom_flag"] == "enabled"


def test_dict_to_js_with_vars_top_level_reserved_key_emits_literal() -> None:
    """Top-level keys colliding with reserved runtime vars serialize as literals."""
    collected: dict[str, object] = {}
    js = dict_to_js_with_vars(
        {
            "watermark_override": "2025-01-01",
            "lookback_minutes": 15,
            "full_refresh": False,
            "partition_filter_mode": "disabled",
        },
        [],
        collected,
    )

    assert collected == {}
    assert '"watermark_override": "2025-01-01"' in js
    assert '"lookback_minutes": 15' in js
    assert '"full_refresh": false' in js
    assert '"partition_filter_mode": "disabled"' in js


def test_dict_to_js_with_vars_preserves_explicit_dataform_var() -> None:
    """Explicit DataformVar wrappers retain their declared fallback keys."""
    collected: dict[str, object] = {}
    js = dict_to_js_with_vars(
        {"setting": DataformVar("value", ["explicit_var"])},
        [],
        collected,
    )

    assert collected == {"explicit_var": "value"}
    assert 'vars["explicit_var"]' in js
