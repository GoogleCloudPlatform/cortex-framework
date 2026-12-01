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
 * Blocking assertions: the compile-time lookup behind `blocking: true`.
 *
 * Nothing in a Dataform project ever ref()s an assertion, so assertions are leaves in
 * the dependency graph and a failing one stops nothing downstream. This module makes
 * the `blocking` rule setting mean what it says:
 *
 *   1. The Python build resolves every assertion name and writes the blocking ones per
 *      module and table into includes/config.js (`config.blockingAssertions`). That file
 *      is the single, inspectable source of which assertions block which table.
 *   2. publisher.js calls addDependencies() for every ctx.ref(...) made inside a
 *      gated contextable (query/preOps/postOps), which turns those assertion names
 *      into ctx.dependencies(...) calls on the referencing action.
 *
 * Nothing is registered at compile time, so load order between files plays no role.
 *
 * Lookup semantics mirror Dataform's own ResolvableMap: keys are matched exactly and
 * case-sensitively, and a name-only ref is resolved only when exactly one listed
 * dataset contains a table of that name.
 */

/**
 * Map<"<dataset>.<table>", Array<string>> built once from config.js. Module scope is
 * enough: Dataform gives every require() of an include the same module instance.
 * @type {?Map<string, !Array<string>>}
 */
let entries = null;

/**
 * Builds the lookup map from a config.js object.
 *
 * `config.blockingAssertions` is written by the Python build as one record per table:
 * { category, moduleId, tableName, assertionNames }, where `category` is "foundation" or
 * "product". Each table is keyed under the dataset its module publishes to, taken from
 * config.<category>.<moduleId>.targetDatasetId, so a key always matches what
 * ctx.ref(datasetId, table) resolves.
 *
 * @param {!Object} config The config.js export (or a test double shaped like it).
 * @returns {!Map<string, !Array<string>>}
 * @throws {Error} If a record names a module that config.js does not define.
 */
function buildEntries(config) {
  const map = new Map();
  for (const record of (config && config.blockingAssertions) || []) {
    const moduleConfig = config[record.category] && config[record.category][record.moduleId];
    if (!moduleConfig || !moduleConfig.targetDatasetId) {
      throw new Error(
        `config.blockingAssertions lists ${record.category}.${record.moduleId}.${record.tableName}, ` +
        `but config.${record.category}.${record.moduleId}.targetDatasetId is not defined.`
      );
    }
    map.set(toKey(moduleConfig.targetDatasetId, record.tableName), [...record.assertionNames]);
  }
  return map;
}

/**
 * Replaces the lookup map with one built from `config`. Dataform never calls this:
 * the map is loaded lazily from includes/config.js. Tests use it to inject a config.
 * @param {!Object} config
 */
function load(config) {
  entries = buildEntries(config);
}

/** Drops the loaded map so the next lookup rebuilds it. Intended for tests only. */
function reset() {
  entries = null;
}

/**
 * Returns the lookup map, loading it from includes/config.js on first use.
 * @returns {!Map<string, !Array<string>>}
 */
function registry() {
  if (entries === null) {
    // config.js is generated into the same includes/ directory by the build.
    load(require("./config.js"));
  }
  return entries;
}

/**
 * Builds the registry key for a table.
 * @param {string} datasetId Dataset (Dataform "schema") the table is published to.
 * @param {string} tableName Table name as Dataform knows it.
 * @returns {string}
 */
function toKey(datasetId, tableName) {
  return `${datasetId}.${tableName}`;
}

/**
 * Normalises the argument list of a ctx.ref(...) call into {schema, name}.
 *
 * Mirrors Dataform's toResolvable()/resolvableAsTarget(): accepts (name),
 * (schema, name), (database, schema, name), a single array of those parts, or a
 * single object with name and schema/dataset.
 *
 * @param {!Array<*>} args Arguments as passed to ctx.ref().
 * @returns {?{schema: (string|undefined), name: string}} Null when not interpretable.
 */
function refTarget(args) {
  if (!args || args.length === 0) {
    return null;
  }
  let parts;
  const first = args[0];
  if (args.length === 1 && first && typeof first === "object" && !Array.isArray(first)) {
    if (typeof first.name !== "string") {
      return null;
    }
    return { schema: first.schema || first.dataset || undefined, name: first.name };
  }
  if (args.length === 1 && Array.isArray(first)) {
    parts = first;
  } else {
    parts = args;
  }
  if (parts.length < 1 || parts.length > 3 || parts.some((p) => typeof p !== "string")) {
    return null;
  }
  const reversed = [...parts].reverse();
  return { schema: reversed[1], name: reversed[0] };
}

/**
 * Returns the blocking assertions listed for the table a ctx.ref(...) call points at.
 *
 * A name-only ref matches only when exactly one listed dataset contains that
 * table name. For the ambiguous case Dataform raises its own "Ambiguous Action name"
 * error on the ref, so nothing is added here.
 *
 * @param {!Array<*>} args Arguments as passed to ctx.ref().
 * @returns {!Array<string>} Assertion action names (possibly empty).
 */
function forRef(args) {
  const target = refTarget(args);
  if (!target) {
    return [];
  }
  const reg = registry();
  if (target.schema) {
    return [...(reg.get(toKey(target.schema, target.name)) || [])];
  }
  const suffix = `.${target.name}`;
  const matches = [];
  for (const [key, names] of reg) {
    if (key.endsWith(suffix)) {
      matches.push(names);
    }
  }
  return matches.length === 1 ? [...matches[0]] : [];
}

/**
 * publisher.js ref hook: makes the current action depend on every blocking assertion
 * listed for the table that a ctx.ref(...) call points at.
 *
 * @param {!Object} ctx The real Dataform context of the action being compiled.
 * @param {!Array<*>} refArgs Arguments as passed to ctx.ref().
 */
function addDependencies(ctx, refArgs) {
  for (const assertionName of forRef(refArgs)) {
    ctx.dependencies(assertionName);
  }
}

module.exports = {
  load,
  forRef,
  addDependencies,
  reset,
};
