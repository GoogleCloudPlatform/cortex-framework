/**
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

/**
 * Node.js module resolution hook for Dataform include unit tests.
 *
 * During `cortex-build`, global includes (`src/dataform_includes/*.js`) and namespace
 * includes (`src/data_modules/<ns>/includes/*.js`) are staged into a single
 * flat `dist/includes/` directory so files require siblings via `./<name>.js`.
 *
 * When running unit tests directly against `src/`, this hook resolves sibling `./<name>.js`
 * requires across the repository include directories without shipping repository-relative
 * fallback paths in production Dataform includes.
 */

const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const INCLUDE_DIRS = [
  path.join(REPO_ROOT, "src", "dataform_includes"),
  path.join(REPO_ROOT, "src", "data_modules", "cortex", "includes"),
  path.join(REPO_ROOT, "src", "data_modules", "cortex_samples", "includes"),
  path.join(REPO_ROOT, "src", "data_modules", "cortex_v6_compatibility", "includes"),
];

const originalResolveFilename = Module._resolveFilename;

Module._resolveFilename = function resolveFlatIncludes(request, parent, isMain, options) {
  try {
    return originalResolveFilename.call(this, request, parent, isMain, options);
  } catch (err) {
    if (
      parent &&
      parent.filename &&
      request.startsWith("./") &&
      INCLUDE_DIRS.some(dir => parent.filename.startsWith(dir + path.sep))
    ) {
      const targetName = request.slice(2);
      for (const candidateDir of INCLUDE_DIRS) {
        const candidatePath = path.join(candidateDir, targetName);
        if (fs.existsSync(candidatePath)) {
          return originalResolveFilename.call(this, candidatePath, parent, isMain, options);
        }
      }
    }
    throw err;
  }
};
