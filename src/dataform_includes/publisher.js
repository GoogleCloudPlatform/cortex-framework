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
 * Cortex publisher: the framework's entry point for publishing tables and operations.
 *
 * publisher.publish() and publisher.operate() are drop-in replacements for Dataform's
 * publish() and operate(): same arguments, same return value, same chaining. The
 * difference is that the functions later handed to .query(), .queries(), .preOps() and
 * .postOps() run against a gated context whose ctx.ref(...) additionally invokes the
 * framework's compile-time hooks.
 *
 * Why here and not in publish_config.getPublishConfig(): Dataform stores the function
 * passed to .query() / .queries() at file-load time and executes it later, in
 * session.compile(), after every definition file has been loaded. A hook on that
 * function therefore sees the complete project state regardless of file order;
 * getPublishConfig() runs at load time and does not.
 *
 * Current hooks (each implemented in its own module, see REF_HOOKS):
 *   - blocking_assertions.js: a ctx.ref() to a table that has `blocking: true`
 *     assertions makes the referencing action depend on those assertions.
 *   - incremental.js / sfdc_cdc.js: incremental actions attach read-only metadata
 *     (`selfPartitionFilter`, `tableLookbackMinutes`) via `sql_helper.attachIncrementalContext()`
 *     and enforce `vars.cortex_partition_filter_mode` suppression on `bigquery.updatePartitionFilter`.
 *
 * Only definitions that go through publisher.publish() or publisher.operate() are
 * hooked. A bare publish() or operate() still compiles and runs, but silently skips
 * every hook; SQLX files bypass includes/publisher.js entirely and cannot be hooked.
 * In this repository a lint test enforces the convention for every definition under
 * src/data_modules.
 */

const blocking_assertions = require("./blocking_assertions.js");
const security_helper = require("./security_helper.js");
const sql_helper = require("./sql_helper.js");

/**
 * Hooks executed, in order, after every ctx.ref(...) made inside a gated contextable.
 * Each receives (ctx, refArgs): the real Dataform context of the action being compiled
 * and the arguments of the ref call. Add new compile-time concerns here and implement
 * them in their own include; keep this module free of feature logic.
 * @type {!Array<function(!Object, !Array<*>): void>}
 */
const REF_HOOKS = [blocking_assertions.addDependencies];

/**
 * Wraps a contextable so that every ctx.ref(...) also runs REF_HOOKS. Non-function
 * inputs (plain SQL strings or arrays of SQL strings) are returned unchanged.
 *
 * The wrapped function receives a proxy created with Object.create(ctx): every other
 * context method (self, incremental, when, resolve, name, schema, ...) is inherited
 * and keeps running against the real context.
 *
 * @param {*} query Function (ctx) => string|Array<string>, or a static SQL value.
 * @param {?Object=} incrementalMeta Optional read-only incremental metadata attached to context.
 * @returns {*} Gated function, or the input when it is not a function.
 */
function gate(query, incrementalMeta = null) {
  if (typeof query !== "function") {
    return query;
  }
  return (ctx) => {
    const gated = Object.create(ctx);
    gated.ref = (...args) => {
      const sql = ctx.ref(...args);
      for (const hook of REF_HOOKS) {
        hook(ctx, args);
      }
      return sql;
    };
    if (incrementalMeta) {
      sql_helper.attachIncrementalContext(gated, incrementalMeta);
    }
    return query(gated);
  };
}

/**
 * Resolves Dataform's publish() action function. Includes are loaded before Dataform
 * binds its action functions to `global`, so this must be looked up at call time.
 * @returns {!Function}
 */
function getPublishFunction() {
  if (typeof publish === "function") {
    return publish;
  }
  if (typeof global !== "undefined" && typeof global.publish === "function") {
    return global.publish;
  }
  throw new Error(
    "publisher.publish: Dataform's publish() function is not available in this context."
  );
}

/**
 * Resolves Dataform's operate() action function. Includes are loaded before Dataform
 * binds its action functions to `global`, so this must be looked up at call time.
 * @returns {!Function}
 */
function getOperateFunction() {
  if (typeof operate === "function") {
    return operate;
  }
  if (typeof global !== "undefined" && typeof global.operate === "function") {
    return global.operate;
  }
  throw new Error(
    "publisher.operate: Dataform's operate() function is not available in this context."
  );
}

const GATED_METHODS = ["query", "queries", "preOps", "postOps"];

/**
 * Wraps every SQL contextable method on a Dataform action so functions handed to it
 * pass through gate().
 * @param {!Object} action Dataform action instance.
 * @param {?Object=} incrementalMeta Optional read-only incremental metadata attached to context.
 */
function gateActionMethods(action, incrementalMeta = null) {
  for (const method of GATED_METHODS) {
    if (typeof action[method] !== "function") {
      continue;
    }
    const original = action[method].bind(action);
    action[method] = (contextable) => original(gate(contextable, incrementalMeta));
  }
}

/**
 * Drop-in replacement for Dataform's publish(): same arguments and return value, but
 * the functions later passed to .query(), .preOps() and .postOps() are gated (see
 * gate()).
 *
 * @param {string} name Action name.
 * @param {(Object|Function)=} config Table config object, or a contextable query.
 * @returns {!Object} The Dataform action, for chaining.
 */
function cortexPublish(name, config) {
  const isConfigObject =
    config !== null &&
    typeof config === "object" &&
    typeof config !== "function" &&
    !Array.isArray(config);

  let effectiveConfig = config;
  const isIncremental = isConfigObject && config.type === "incremental";
  const isGovernedIncremental = Boolean(
    isIncremental &&
      security_helper.hasSecurityConfig(config.security) &&
      security_helper.hasActiveGovernance(config.security)
  );
  const partDetails = isConfigObject ? config.partitionDetails || config.partition || null : null;
  const rawUpf =
    isIncremental &&
    config.bigquery &&
    typeof config.bigquery.updatePartitionFilter === "string"
      ? config.bigquery.updatePartitionFilter.trim()
      : "";

  if (isIncremental) {
    const hasActiveUpf = Boolean(rawUpf && !sql_helper.isPartitionFilterDisabled());
    const allPartitionsUpdateFilter =
      !isGovernedIncremental && !hasActiveUpf
        ? sql_helper.buildDataformAllPartitionsUpdateFilter(config.bigquery, partDetails)
        : "";

    if (rawUpf && !hasActiveUpf) {
      const nextBq = Object.assign({}, config.bigquery);
      if (allPartitionsUpdateFilter) {
        nextBq.updatePartitionFilter = allPartitionsUpdateFilter;
      } else {
        delete nextBq.updatePartitionFilter;
      }
      effectiveConfig = Object.assign({}, config);
      if (Object.keys(nextBq).length > 0) {
        effectiveConfig.bigquery = nextBq;
      } else {
        delete effectiveConfig.bigquery;
      }
    } else if (!rawUpf && allPartitionsUpdateFilter) {
      const nextBq = Object.assign({}, config.bigquery, {
        updatePartitionFilter: allPartitionsUpdateFilter,
      });
      effectiveConfig = Object.assign({}, config, { bigquery: nextBq });
    }
  }

  const hasOwnLookback =
    isConfigObject && Object.prototype.hasOwnProperty.call(effectiveConfig, "lookbackMinutes");
  const tableLookbackMinutes =
    isIncremental &&
    hasOwnLookback &&
    effectiveConfig.lookbackMinutes !== undefined &&
    effectiveConfig.lookbackMinutes !== null
      ? Number(
          sql_helper.parseLookbackMinutes(
            `publisher.publish('${name}')`,
            "'tableConfig.lookbackMinutes'",
            effectiveConfig.lookbackMinutes
          )
        )
      : undefined;
  const selfPartitionFilter = isIncremental
    ? sql_helper.buildAllPartitionsWherePredicate(effectiveConfig.bigquery, partDetails, "")
    : null;
  const incrementalMeta =
    selfPartitionFilter || tableLookbackMinutes !== undefined
      ? {
          ...(selfPartitionFilter ? { selfPartitionFilter } : {}),
          ...(tableLookbackMinutes !== undefined ? { tableLookbackMinutes } : {}),
        }
      : null;

  if (isConfigObject && security_helper.hasSecurityConfig(effectiveConfig.security)) {
    const isView = !effectiveConfig.type || effectiveConfig.type === "view";
    if (!isView) {
      if (
        effectiveConfig.type === "table" &&
        security_helper.hasActiveGovernance(effectiveConfig.security)
      ) {
        return security_helper.createRlsTableOperateAdapter(name, effectiveConfig, cortexOperate);
      }
      if (isGovernedIncremental) {
        return security_helper.createGovernedIncrementalOperateAdapter(
          name,
          effectiveConfig,
          (opName, opCfg) => operateWithContext(opName, opCfg, incrementalMeta)
        );
      }

      const updatedColumns = security_helper.applyColumnPolicyTags(
        effectiveConfig.columns,
        effectiveConfig.security
      );
      const dataformConfig = Object.assign({}, effectiveConfig);
      delete dataformConfig.security;
      delete dataformConfig.lookbackMinutes;
      if (updatedColumns !== undefined) {
        dataformConfig.columns = updatedColumns;
      }
      const postOpsConfig = Object.assign({}, dataformConfig, {
        security: effectiveConfig.security,
      });
      const dataformPublish = getPublishFunction();
      const action = dataformPublish(name, dataformConfig);
      gateActionMethods(action, incrementalMeta);
      security_helper.attachSecurityPostOps(action, name, postOpsConfig);
      return action;
    }
  }

  let dataformConfig = effectiveConfig;
  if (
    isConfigObject &&
    (Object.prototype.hasOwnProperty.call(effectiveConfig, "security") || hasOwnLookback)
  ) {
    dataformConfig = Object.assign({}, effectiveConfig);
    delete dataformConfig.security;
    delete dataformConfig.lookbackMinutes;
  }
  const dataformPublish = getPublishFunction();
  const action = typeof config === "function" || config === undefined
    ? dataformPublish(name)
    : dataformPublish(name, dataformConfig);

  gateActionMethods(action, incrementalMeta);

  if (typeof config === "function") {
    action.query(config);
  }
  return action;
}

function operateWithContext(name, config, incrementalMeta = null) {
  const dataformOperate = getOperateFunction();
  const isConfigObject =
    config !== null && typeof config === "object" && !Array.isArray(config);
  const action = isConfigObject
    ? dataformOperate(name, config)
    : dataformOperate(name);

  if (isConfigObject && action && typeof action.config === "function") {
    action.config(
      Object.prototype.hasOwnProperty.call(config, "type")
        ? config
        : Object.assign({ type: "operations" }, config)
    );
  }

  gateActionMethods(action, incrementalMeta);

  if (!isConfigObject && config !== undefined) {
    action.queries(config);
  }
  return action;
}

/**
 * Drop-in replacement for Dataform's operate(): same arguments and return value, but
 * the function passed to .queries() (or directly as the second argument) is gated
 * (see gate()).
 *
 * @param {string} name Action name.
 * @param {(Object|Function|string|!Array<string>)=} config Operation config object, or
 *     contextable/static SQL queries.
 * @returns {!Object} The Dataform operation action, for chaining.
 */
function cortexOperate(name, config) {
  return operateWithContext(name, config);
}

module.exports = {
  publish: cortexPublish,
  operate: cortexOperate,
  gate,
};
