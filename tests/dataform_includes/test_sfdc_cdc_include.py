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

"""Pytest wrapper for the direct Node.js test suite of sfdc_cdc.js."""

import pathlib
import subprocess

import pytest


def test_dataform_sfdc_cdc_node_suite() -> None:
    """Executes the Node.js test suite for sfdc_cdc.js."""
    current_file = pathlib.Path(__file__).resolve()
    js_test_path = current_file.parent / "test_sfdc_cdc.js"

    assert js_test_path.exists(), f"Could not find {js_test_path}"

    result = subprocess.run(
        ["node", "--test", str(js_test_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        error_output = f"{result.stdout}\n{result.stderr}"
        pytest.fail(f"Node.js sfdc_cdc test suite failed:\n{error_output}")
