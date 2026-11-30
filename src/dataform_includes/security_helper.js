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

const label_helper = require("./label_helper.js");
const sql_helper = require("./sql_helper.js");

const SAFE_IDENTIFIER_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;
const PREDICATE_REF_RE =
  /\$\{\s*ref\(\s*(?:"([^"]+)"|'([^']+)')\s*(?:,\s*(?:"([^"]+)"|'([^']+)')\s*)?(?:,\s*(?:"([^"]+)"|'([^']+)')\s*)?\)\s*\}/g;

/**
 * Validates that a BigQuery policy or column identifier is safe for backtick interpolation.
 * @param {string} identifier The identifier to validate.
 * @param {string} kind Label for error messages (e.g. "policy name" or "column name").
 * @returns {string} The validated identifier string.
 */
function assertSafeIdentifier(identifier, kind) {
  const str = String(identifier || "");
  if (!SAFE_IDENTIFIER_RE.test(str)) {
    throw new Error(`Invalid BigQuery ${kind}: '${str}'`);
  }
  return str;
}

/**
 * Scans a trimmed GoogleSQL string to find its last non-whitespace, non-comment code character
 * and whether the string ends inside an unclosed single-line comment (`--` or `#`).
 *
 * Handles `'...'`, `'''...'''`, `"..."`, `"""..."""`, raw/bytes string prefixes, backticked
 * identifiers `` `...` ``, block comments `/* ... *` + `/`, and line comments (`--`, `#`).
 *
 * @param {string} trimmedSql Trimmed SQL text.
 * @returns {{ lastCodeChar: string, lastCodeIndex: number, endsInLineComment: boolean }}
 */
function scanGoogleSqlTail(trimmedSql) {
  let lastCodeChar = "";
  let lastCodeIndex = -1;
  const len = trimmedSql.length;
  let i = 0;

  while (i < len) {
    const ch = trimmedSql[i];
    const next = i + 1 < len ? trimmedSql[i + 1] : "";

    if (ch === "'" && trimmedSql.startsWith("'''", i)) {
      i += 3;
      while (i < len) {
        if (trimmedSql[i] === "\\") {
          i += 2;
          continue;
        }
        if (trimmedSql.startsWith("'''", i)) {
          lastCodeChar = "'";
          lastCodeIndex = i + 2;
          i += 3;
          break;
        }
        i += 1;
      }
      continue;
    }

    if (ch === "'") {
      i += 1;
      while (i < len) {
        if (trimmedSql[i] === "\\") {
          i += 2;
          continue;
        }
        if (trimmedSql[i] === "'") {
          lastCodeChar = "'";
          lastCodeIndex = i;
          i += 1;
          break;
        }
        i += 1;
      }
      continue;
    }

    if (ch === '"' && trimmedSql.startsWith('"""', i)) {
      i += 3;
      while (i < len) {
        if (trimmedSql[i] === "\\") {
          i += 2;
          continue;
        }
        if (trimmedSql.startsWith('"""', i)) {
          lastCodeChar = '"';
          lastCodeIndex = i + 2;
          i += 3;
          break;
        }
        i += 1;
      }
      continue;
    }

    if (ch === '"') {
      i += 1;
      while (i < len) {
        if (trimmedSql[i] === "\\") {
          i += 2;
          continue;
        }
        if (trimmedSql[i] === '"') {
          lastCodeChar = '"';
          lastCodeIndex = i;
          i += 1;
          break;
        }
        i += 1;
      }
      continue;
    }

    if (ch === "`") {
      i += 1;
      while (i < len) {
        if (trimmedSql[i] === "\\") {
          i += 2;
          continue;
        }
        if (trimmedSql[i] === "`") {
          lastCodeChar = "`";
          lastCodeIndex = i;
          i += 1;
          break;
        }
        i += 1;
      }
      continue;
    }

    if (ch === "/" && next === "*") {
      i += 2;
      while (i < len) {
        if (trimmedSql[i] === "*" && i + 1 < len && trimmedSql[i + 1] === "/") {
          i += 2;
          break;
        }
        i += 1;
      }
      continue;
    }

    if ((ch === "-" && next === "-") || ch === "#") {
      const nlIdx = trimmedSql.indexOf("\n", i);
      if (nlIdx === -1) {
        return { lastCodeChar, lastCodeIndex, endsInLineComment: true };
      }
      i = nlIdx + 1;
      continue;
    }

    if (/\s/.test(ch)) {
      i += 1;
      continue;
    }

    lastCodeChar = ch;
    lastCodeIndex = i;
    i += 1;
  }

  return { lastCodeChar, lastCodeIndex, endsInLineComment: false };
}

/**
 * Ensures a non-empty SQL statement ends with a trailing semicolon so concatenated multi-statement
 * BigQuery scripts remain syntactically valid even when callers omit `;` or end with `--` comments
 * in `.preOps()`/`.postOps()`.
 * @param {*} sql Raw SQL statement.
 * @returns {string} Trimmed SQL statement ending in `;` (or comment with trailing `\n`, or `""`).
 */
function ensureSqlStatementTerminator(sql) {
  const trimmed = String(sql || "").trim();
  if (!trimmed) {
    return "";
  }
  const tail = scanGoogleSqlTail(trimmed);
  if (!tail.lastCodeChar || tail.lastCodeChar === ";") {
    return tail.endsInLineComment ? `${trimmed}\n` : trimmed;
  }
  return tail.endsInLineComment ? `${trimmed}\n;` : `${trimmed};`;
}

/**
 * Strips any trailing statement-level `;` from a `SELECT` / `WHERE` fragment while preserving
 * trailing `--` / `#` line comments with a terminating `\n` so surrounding `;` or `)` tokens are
 * never swallowed by a line comment.
 * @param {*} sql Raw SQL fragment.
 * @returns {string} Normalized SQL fragment safe for subquery/DML interpolation.
 */
function normalizeEmbeddedSelectSql(sql) {
  let cleaned = String(sql || "").trim();
  if (!cleaned) {
    return "";
  }
  let tail = scanGoogleSqlTail(cleaned);
  while (tail.lastCodeChar === ";" && tail.lastCodeIndex >= 0) {
    cleaned = (
      cleaned.slice(0, tail.lastCodeIndex) + cleaned.slice(tail.lastCodeIndex + 1)
    ).trim();
    tail = scanGoogleSqlTail(cleaned);
  }
  return tail.endsInLineComment ? `${cleaned}\n` : cleaned;
}

/**
 * Escapes backslashes and double quotes for safe embedding inside BigQuery `"""..."""` literals.
 * @param {string} str Raw string value.
 * @returns {string} Escaped string.
 */
function escapeTripleQuotedString(str) {
  return String(str || "")
    .replace(/\\/g, "\\\\")
    .replace(/"/g, '\\"');
}

/**
 * Returns true when `security` has at least one active Row Access Policy.
 * @param {?Object} security The `tableConfig.security` object.
 * @returns {boolean}
 */
function hasActiveRls(security) {
  return Boolean(
    security &&
      typeof security === "object" &&
      security.enabled !== false &&
      Array.isArray(security.rowAccessPolicies) &&
      security.rowAccessPolicies.length > 0
  );
}

/**
 * Returns true when `security` has at least one active Column-Level Security policy tag.
 * @param {?Object} security The `tableConfig.security` object.
 * @returns {boolean}
 */
function hasActiveCls(security) {
  return Boolean(
    security &&
      typeof security === "object" &&
      security.enabled !== false &&
      security.columnTags &&
      typeof security.columnTags === "object" &&
      Object.keys(security.columnTags).length > 0
  );
}

/**
 * Returns true when `security` has active RLS or active CLS governance requiring zero-fail-open
 * refresh execution rather than destructive `CREATE OR REPLACE TABLE`.
 * @param {?Object} security The `tableConfig.security` object.
 * @returns {boolean}
 */
function hasActiveGovernance(security) {
  return hasActiveRls(security) || hasActiveCls(security);
}

/**
 * Returns true when `security` requires post-ops or table-refresh interception.
 * @param {?Object} security The `tableConfig.security` object.
 * @returns {boolean}
 */
function hasSecurityConfig(security) {
  if (!security || typeof security !== "object") {
    return false;
  }
  if (security.enabled === false) {
    return true;
  }
  const hasTags =
    security.columnTags &&
    typeof security.columnTags === "object" &&
    Object.keys(security.columnTags).length > 0;
  const hasClearedTags =
    Array.isArray(security.clearedColumnTags) && security.clearedColumnTags.length > 0;
  const hasPolicies =
    Array.isArray(security.rowAccessPolicies) && security.rowAccessPolicies.length > 0;
  const hasDroppedPolicies =
    Array.isArray(security.droppedRowAccessPolicies) &&
    security.droppedRowAccessPolicies.length > 0;
  return Boolean(hasTags || hasClearedTags || hasPolicies || hasDroppedPolicies);
}

/**
 * Returns true when `val` is a Dataform `IRecordDescriptor` object with nested `.columns`.
 * @param {*} val Column descriptor entry.
 * @returns {boolean}
 */
function isRecordDescriptor(val) {
  return Boolean(
    val &&
      typeof val === "object" &&
      !Array.isArray(val) &&
      val.columns &&
      typeof val.columns === "object" &&
      !Array.isArray(val.columns)
  );
}

/**
 * Resolves an object property key case-insensitively, falling back to `key` when absent.
 * @param {!Object} obj Target map.
 * @param {string} key Segment name.
 * @returns {string} Canonical existing key or `key`.
 */
function resolveKeyCaseInsensitive(obj, key) {
  const lower = key.toLowerCase();
  for (const existingKey of Object.keys(obj)) {
    if (existingKey.toLowerCase() === lower) {
      return existingKey;
    }
  }
  return key;
}

/**
 * Splits and validates every identifier segment of a column or nested subfield path.
 * @param {string} rawCol Top-level column name or dot-separated path.
 * @returns {!Array<string>} Validated identifier segments.
 */
function parseValidatedColumnSegments(rawCol) {
  const segments = String(rawCol || "").split(".");
  for (const seg of segments) {
    assertSafeIdentifier(seg, "column name");
  }
  return segments;
}

/**
 * Deep-clones a Dataform `columns` map (including nested `.columns` objects) while deduplicating
 * case-variant sibling keys, stripping any `bigqueryPolicyTags` from `RECORD` descriptors, and
 * optionally clearing policy tags (`bigqueryPolicyTags: []`) across all leaf columns.
 *
 * @param {?Object} columns Source `columns` map.
 * @param {boolean} clearLeaves Whether every leaf column should receive `bigqueryPolicyTags: []`.
 * @param {?Object=} initialCloned Optional existing map whose entries seed `cloned` first.
 * @returns {!Object} Deep-cloned `columns` map.
 */
function cloneColumnsMap(columns, clearLeaves, initialCloned = null) {
  const cloned = {};
  const lowerToKey = new Map();
  const sources = [];
  if (initialCloned && typeof initialCloned === "object" && !Array.isArray(initialCloned)) {
    sources.push(initialCloned);
  }
  if (columns && typeof columns === "object" && !Array.isArray(columns)) {
    sources.push(columns);
  }
  if (sources.length === 0) {
    return cloned;
  }
  for (const sourceMap of sources) {
    for (const [rawKey, rawVal] of Object.entries(sourceMap)) {
      const lowerKey = rawKey.toLowerCase();
      const targetKey = lowerToKey.get(lowerKey) || rawKey;
      lowerToKey.set(lowerKey, targetKey);
      const hasPrev = Object.prototype.hasOwnProperty.call(cloned, targetKey);
      const prev = hasPrev ? cloned[targetKey] : undefined;

      if (isRecordDescriptor(rawVal)) {
        if (hasPrev && isRecordDescriptor(prev)) {
          const nestedColumns = cloneColumnsMap(rawVal.columns, clearLeaves, prev.columns);
          const mergedRec = Object.assign({}, prev, rawVal, { columns: nestedColumns });
          delete mergedRec.bigqueryPolicyTags;
          cloned[targetKey] = mergedRec;
        } else {
          const nestedColumns = cloneColumnsMap(rawVal.columns, clearLeaves);
          const baseObj =
            hasPrev && typeof prev === "string"
              ? { description: prev }
              : hasPrev && prev && typeof prev === "object" && !Array.isArray(prev)
                ? Object.assign({}, prev)
                : {};
          const nextRec = Object.assign({}, baseObj, rawVal, { columns: nestedColumns });
          delete nextRec.bigqueryPolicyTags;
          cloned[targetKey] = nextRec;
        }
        continue;
      }

      if (hasPrev && isRecordDescriptor(prev)) {
        if (typeof rawVal === "string" && rawVal) {
          cloned[targetKey] = Object.assign({}, prev, { description: rawVal });
        } else if (rawVal && typeof rawVal === "object" && !Array.isArray(rawVal)) {
          const mergedRec = Object.assign({}, prev, rawVal, { columns: prev.columns });
          delete mergedRec.bigqueryPolicyTags;
          cloned[targetKey] = mergedRec;
        }
        continue;
      }

      if (clearLeaves) {
        if (typeof rawVal === "string") {
          const baseObj =
            hasPrev && prev && typeof prev === "object" && !Array.isArray(prev)
              ? Object.assign({}, prev)
              : {};
          cloned[targetKey] = Object.assign(baseObj, {
            description: rawVal,
            bigqueryPolicyTags: [],
          });
        } else if (rawVal && typeof rawVal === "object" && !Array.isArray(rawVal)) {
          const baseObj =
            hasPrev && typeof prev === "string"
              ? { description: prev }
              : hasPrev && prev && typeof prev === "object" && !Array.isArray(prev)
                ? prev
                : {};
          cloned[targetKey] = Object.assign({}, baseObj, rawVal, {
            bigqueryPolicyTags: [],
          });
        } else if (!hasPrev) {
          cloned[targetKey] = { description: "", bigqueryPolicyTags: [] };
        }
        continue;
      }

      if (!hasPrev) {
        if (rawVal && typeof rawVal === "object" && !Array.isArray(rawVal)) {
          const leafCopy = Object.assign({}, rawVal);
          if (Array.isArray(rawVal.bigqueryPolicyTags)) {
            leafCopy.bigqueryPolicyTags = [...rawVal.bigqueryPolicyTags];
          }
          cloned[targetKey] = leafCopy;
        } else {
          cloned[targetKey] = rawVal;
        }
      } else if (typeof rawVal === "string" && rawVal) {
        cloned[targetKey] =
          prev && typeof prev === "object" && !Array.isArray(prev)
            ? Object.assign({}, prev, { description: rawVal })
            : rawVal;
      } else if (rawVal && typeof rawVal === "object" && !Array.isArray(rawVal)) {
        const baseObj = typeof prev === "string" ? { description: prev } : prev || {};
        const leafCopy = Object.assign({}, baseObj, rawVal);
        if (Array.isArray(leafCopy.bigqueryPolicyTags)) {
          leafCopy.bigqueryPolicyTags = [...leafCopy.bigqueryPolicyTags];
        }
        cloned[targetKey] = leafCopy;
      }
    }
  }
  return cloned;
}

/**
 * Walks (case-insensitively) down `rootMap` / `.columns` along `segments` and applies `policyTags`
 * to the target leaf entry while never attaching `bigqueryPolicyTags` onto `RECORD` descriptors.
 *
 * @param {!Object} rootMap Mutable cloned root `columns` map.
 * @param {!Array<string>} segments Validated identifier path segments.
 * @param {!Array<string>} policyTags Policy tag URIs (or `[]` to clear).
 * @param {boolean} onlyIfAbsent When true, skips updating leaves that already exist in `rootMap`.
 */
function applyPolicyTagAtSegments(rootMap, segments, policyTags, onlyIfAbsent) {
  let curr = rootMap;
  for (let i = 0; i < segments.length - 1; i++) {
    const seg = segments[i];
    const segKey = resolveKeyCaseInsensitive(curr, seg);
    const hasSeg = Object.prototype.hasOwnProperty.call(curr, segKey);
    const existing = hasSeg ? curr[segKey] : undefined;
    if (typeof existing === "string") {
      curr[segKey] = { description: existing, columns: {} };
    } else if (existing && typeof existing === "object" && !Array.isArray(existing)) {
      const clonedParent = Object.assign({}, existing);
      delete clonedParent.bigqueryPolicyTags;
      if (
        !clonedParent.columns ||
        typeof clonedParent.columns !== "object" ||
        Array.isArray(clonedParent.columns)
      ) {
        clonedParent.columns = {};
      }
      curr[segKey] = clonedParent;
    } else {
      curr[segKey] = { columns: {} };
    }
    curr = curr[segKey].columns;
  }

  const leafSeg = segments[segments.length - 1];
  const leafKey = resolveKeyCaseInsensitive(curr, leafSeg);
  const hasLeaf = Object.prototype.hasOwnProperty.call(curr, leafKey);
  const existingLeaf = hasLeaf ? curr[leafKey] : undefined;

  if (isRecordDescriptor(existingLeaf)) {
    return;
  }
  if (onlyIfAbsent && hasLeaf) {
    return;
  }

  if (typeof existingLeaf === "string") {
    curr[leafKey] = {
      description: existingLeaf,
      bigqueryPolicyTags: [...policyTags],
    };
  } else if (existingLeaf && typeof existingLeaf === "object" && !Array.isArray(existingLeaf)) {
    curr[leafKey] = Object.assign({}, existingLeaf, {
      bigqueryPolicyTags: [...policyTags],
    });
  } else {
    curr[leafKey] = {
      description: "",
      bigqueryPolicyTags: [...policyTags],
    };
  }
}

/**
 * Merges resolved Column-Level Security policy tags into Dataform `config.columns`.
 * Preserves existing column descriptions when converting string descriptions into
 * `{ description, bigqueryPolicyTags }` objects, walks nested Dataform `IRecordDescriptor`
 * `.columns` maps recursively, and never attaches `bigqueryPolicyTags` onto `RECORD` columns.
 *
 * @param {?Object} columns Existing Dataform `columns` map (column -> description or descriptor).
 * @param {?Object} security The `tableConfig.security` object.
 * @returns {?Object} Updated `columns` map (or original `columns` when no CLS changes apply).
 */
function applyColumnPolicyTags(columns, security) {
  if (!security || typeof security !== "object") {
    return columns;
  }

  if (security.enabled === false) {
    const extraCleared = Array.isArray(security.clearedColumnTags)
      ? security.clearedColumnTags
      : [];
    const hasColsObj = Boolean(columns && typeof columns === "object" && !Array.isArray(columns));
    if (!hasColsObj && extraCleared.length === 0) {
      return columns;
    }
    const clearedAll = cloneColumnsMap(columns, true);
    for (const rawCol of extraCleared) {
      const segments = parseValidatedColumnSegments(rawCol);
      applyPolicyTagAtSegments(clearedAll, segments, [], true);
    }
    return clearedAll;
  }

  const columnTags =
    security.columnTags && typeof security.columnTags === "object" ? security.columnTags : {};
  const clearedCols = Array.isArray(security.clearedColumnTags) ? security.clearedColumnTags : [];

  if (Object.keys(columnTags).length === 0 && clearedCols.length === 0) {
    return columns;
  }

  const result = cloneColumnsMap(columns, false);
  const activeTaggedLower = new Set();

  for (const [rawCol, tagUri] of Object.entries(columnTags)) {
    if (!tagUri) {
      continue;
    }
    const segments = parseValidatedColumnSegments(rawCol);
    const lowerPath = segments.map(seg => seg.toLowerCase()).join(".");
    activeTaggedLower.add(lowerPath);
    applyPolicyTagAtSegments(result, segments, [String(tagUri)], false);
  }

  for (const rawClearedCol of clearedCols) {
    const segments = parseValidatedColumnSegments(rawClearedCol);
    const lowerPath = segments.map(seg => seg.toLowerCase()).join(".");
    if (activeTaggedLower.has(lowerPath)) {
      continue;
    }
    applyPolicyTagAtSegments(result, segments, [], false);
  }

  return result;
}

/**
 * Resolves `${ref("project", "dataset", "table")}` placeholders inside an RLS `filterPredicate`
 * using Dataform's `ctx.ref(...)` when available, or backtick-quoted identifiers as a fallback.
 *
 * @param {string} filterPredicate The resolved SQL predicate string.
 * @param {?Object} ctx Dataform execution context.
 * @returns {string} Predicate with `${ref(...)}` replaced.
 */
function resolvePredicateRefs(filterPredicate, ctx) {
  return String(filterPredicate || "").replace(
    PREDICATE_REF_RE,
    (_, d1, s1, d2, s2, d3, s3) => {
      const args = [d1 || s1, d2 || s2, d3 || s3].filter(Boolean);
      if (ctx && typeof ctx.ref === "function") {
        return ctx.ref(...args);
      }
      return args.map(part => `\`${part}\``).join(".");
    }
  );
}

/**
 * Builds an idempotent `CREATE OR REPLACE ROW ACCESS POLICY` DDL statement.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression (e.g. `ctx.self()`).
 * @param {!Object} policy Resolved row access policy (`{ name, grantees, filterPredicate }`).
 * @param {?Object} ctx Dataform execution context.
 * @returns {string} BigQuery DDL statement.
 */
function buildRowAccessPolicyDdl(targetTableExpr, policy, ctx) {
  const policyName = assertSafeIdentifier(policy && policy.name, "policy name");
  const grantees = Array.isArray(policy && policy.grantees) ? policy.grantees : [];
  if (grantees.length === 0) {
    throw new Error(
      `Row Access Policy '${policyName}' on ${targetTableExpr} must specify at least one grantee.`
    );
  }
  const formattedGrantees = grantees
    .map(g => `'${sql_helper.escapeSqlStringLiteral(String(g).trim())}'`)
    .join(", ");
  const resolvedPredicate = resolvePredicateRefs(policy.filterPredicate, ctx);
  return (
    `CREATE OR REPLACE ROW ACCESS POLICY \`${policyName}\` ` +
    `ON ${targetTableExpr} ` +
    `GRANT TO (${formattedGrantees}) ` +
    `FILTER USING (${resolvedPredicate});`
  );
}

/**
 * Builds an idempotent BigQuery procedural block that drops a single Row Access Policy
 * and falls back to `DROP ALL ROW ACCESS POLICIES ON` when BigQuery rejects dropping
 * the last remaining policy on the table.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {string} policyName Name of the Row Access Policy to drop.
 * @returns {string} BigQuery procedural DDL block.
 */
function buildDropRowAccessPolicyDdl(targetTableExpr, policyName) {
  const safeName = assertSafeIdentifier(policyName, "policy name");
  return [
    "BEGIN",
    `  DROP ROW ACCESS POLICY IF EXISTS \`${safeName}\` ON ${targetTableExpr};`,
    "EXCEPTION WHEN ERROR THEN",
    "  IF @@error.message LIKE '%DROP ALL%' THEN",
    `    DROP ALL ROW ACCESS POLICIES ON ${targetTableExpr};`,
    "  ELSE",
    "    RAISE USING MESSAGE = @@error.message;",
    "  END IF;",
    "END;",
  ].join("\n");
}

/**
 * Builds an idempotent BigQuery procedural block that drops all Row Access Policies on a table
 * (used when `tableConfig.security.enabled === false`).
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @returns {string} BigQuery procedural DDL block.
 */
function buildDropAllRowAccessPoliciesDdl(targetTableExpr) {
  return [
    "BEGIN",
    `  DROP ALL ROW ACCESS POLICIES ON ${targetTableExpr};`,
    "EXCEPTION WHEN ERROR THEN",
    "  IF @@error.message NOT LIKE '%Not found%' AND @@error.message NOT LIKE '%does not exist%' AND @@error.message NOT LIKE '%no row access policies%' THEN",
    "    RAISE USING MESSAGE = @@error.message;",
    "  END IF;",
    "END;",
  ].join("\n");
}

/**
 * Extracts known column names from either an array of column names/objects or a Dataform
 * `columns` dictionary.
 *
 * @param {?Array|?Object} columns Column list or map.
 * @returns {!Array<string>} Ordered list of column names.
 */
function extractColumnNames(columns) {
  if (!columns) {
    return [];
  }
  if (Array.isArray(columns)) {
    return columns
      .map(c => (typeof c === "string" ? c : c && c.name ? String(c.name) : ""))
      .filter(Boolean);
  }
  if (typeof columns === "object") {
    return Object.keys(columns);
  }
  return [];
}

/**
 * Builds ordered post-ops DDL statements for Row-Level Security:
 * 1. Active `CREATE OR REPLACE ROW ACCESS POLICY` statements run FIRST (zero fail-open window).
 * 2. Disabled policies in `droppedRowAccessPolicies` run `DROP ROW ACCESS POLICY IF EXISTS`
 *    with `%DROP ALL%` last-policy fallback (including `cortex_pipeline_sa_bypass` when no
 *    active policies remain on the table).
 *    - When `opts.coldStart === true`, drop statements are omitted because a newly created
 *      `WHERE FALSE` table has zero attached Row Access Policies (saving per-table metadata quota).
 *    - When `opts.gateDropsWithInfoSchema === true` and `targetTableExpr` resolves a dataset and
 *      table name, drop statements are gated behind a single `INFORMATION_SCHEMA.ROW_ACCESS_POLICIES`
 *      read so non-existent policies consume zero `table.write` quota tokens on Day-2 refreshes.
 * 3. When `security.enabled === false`, drops all row access policies on the table (omitted on
 *    cold start).
 *
 * Note: Data Catalog column policy tags (`TableFieldSchema.policyTags`) are applied and cleared
 * via the BigQuery `tables.patch` REST API (Dataform `setMetadata` and `SecuritySchemaReconciler`),
 * never via SQL `ALTER COLUMN ... SET OPTIONS`.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {?Object} security The `tableConfig.security` object.
 * @param {?Array|?Object} columns Known table columns (unused; retained for call-site parity).
 * @param {?Object} ctx Dataform execution context.
 * @param {?Object=} opts Optional `{ coldStart, gateDropsWithInfoSchema, config }` flags.
 * @returns {!Array<string>} Ordered SQL DDL statements.
 */
function buildSecurityPostOpsStatements(targetTableExpr, security, columns, ctx, opts) {
  void columns;
  if (!security || typeof security !== "object") {
    return [];
  }
  const options = opts && typeof opts === "object" ? opts : {};
  const isColdStart = options.coldStart === true;
  const gateDrops = options.gateDropsWithInfoSchema === true;
  const statements = [];

  const emitDropAllStatement = () => {
    if (gateDrops) {
      const parsed = parseTargetTableParts(targetTableExpr, options.config);
      if (parsed.schema && parsed.table) {
        const qualPrefix = parsed.database ? `${parsed.database}.${parsed.schema}` : parsed.schema;
        const escapedTableLit = escapeSingleQuotedLiteral(parsed.table);
        const dropAllLines = buildDropAllRowAccessPoliciesDdl(targetTableExpr)
          .split("\n")
          .map(line => `    ${line}`);
        return [
          "BEGIN",
          "  DECLARE _cortex_live_rls ARRAY<STRING> DEFAULT (",
          "    SELECT IFNULL(ARRAY_AGG(row_access_policy_name), [])",
          `    FROM \`${qualPrefix}.INFORMATION_SCHEMA.ROW_ACCESS_POLICIES\``,
          `    WHERE table_name = '${escapedTableLit}'`,
          "  );",
          "  IF ARRAY_LENGTH(_cortex_live_rls) > 0 THEN",
          ...dropAllLines,
          "  END IF;",
          "END;",
        ].join("\n");
      }
    }
    return buildDropAllRowAccessPoliciesDdl(targetTableExpr);
  };

  if (security.enabled === false) {
    if (!isColdStart) {
      statements.push(emitDropAllStatement());
    }
    return statements;
  }

  const activePolicies = Array.isArray(security.rowAccessPolicies)
    ? security.rowAccessPolicies
    : [];
  for (const policy of activePolicies) {
    statements.push(buildRowAccessPolicyDdl(targetTableExpr, policy, ctx));
  }

  if (isColdStart) {
    return statements;
  }

  const droppedPolicies = Array.isArray(security.droppedRowAccessPolicies)
    ? [...security.droppedRowAccessPolicies]
    : [];
  if (activePolicies.length === 0 && droppedPolicies.length > 0) {
    statements.push(emitDropAllStatement());
    return statements;
  }
  if (droppedPolicies.length === 0) {
    return statements;
  }

  if (gateDrops) {
    const parsed = parseTargetTableParts(targetTableExpr, options.config);
    if (parsed.schema && parsed.table) {
      const qualPrefix = parsed.database ? `${parsed.database}.${parsed.schema}` : parsed.schema;
      const escapedTableLit = escapeSingleQuotedLiteral(parsed.table);
      const gatedLines = [
        "BEGIN",
        "  DECLARE _cortex_live_rls ARRAY<STRING> DEFAULT (",
        "    SELECT IFNULL(ARRAY_AGG(row_access_policy_name), [])",
        `    FROM \`${qualPrefix}.INFORMATION_SCHEMA.ROW_ACCESS_POLICIES\``,
        `    WHERE table_name = '${escapedTableLit}'`,
        "  );",
      ];
      for (const policyName of droppedPolicies) {
        const safeName = assertSafeIdentifier(policyName, "policy name");
        const dropBlock = buildDropRowAccessPolicyDdl(targetTableExpr, safeName)
          .split("\n")
          .map(line => `    ${line}`);
        gatedLines.push(
          `  IF '${escapeSingleQuotedLiteral(safeName)}' IN UNNEST(_cortex_live_rls) THEN`,
          ...dropBlock,
          "  END IF;"
        );
      }
      gatedLines.push("END;");
      statements.push(gatedLines.join("\n"));
      return statements;
    }
  }

  for (const policyName of droppedPolicies) {
    statements.push(buildDropRowAccessPolicyDdl(targetTableExpr, policyName));
  }

  return statements;
}

/**
 * Builds `ALTER TABLE` / `ALTER COLUMN` description and label metadata statements for
 * `operate()`-based table refreshes and foundation CDC scripts.
 *
 * Column matching is case-insensitive (spanning SAP uppercase, Salesforce PascalCase, and
 * lowercase YAML keys), and dotted `STRUCT` subfield keys are skipped because BigQuery DDL
 * `ALTER COLUMN ... SET OPTIONS` only accepts top-level columns.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {!Object} options Metadata options:
 *   - `tableDescription`: string
 *   - `labels`: Object<string, string>
 *   - `columns`: Array<string> (optional whitelist of valid column names on the table)
 *   - `columnDescriptions`: Object<string, string|Object> (map of col -> description or `{description, bigqueryPolicyTags}`)
 * @returns {string} Joined SQL statements (or empty string).
 */
function buildAlterTableMetadataAndTagsSql(targetTableExpr, options) {
  const opts = options || {};
  const tableDescription = opts.tableDescription;
  const sanitizedLabels = label_helper.sanitizeLabels(opts.labels);
  const validColumns = Array.isArray(opts.columns) ? opts.columns : null;
  let validColumnsLowerMap = null;
  if (validColumns) {
    validColumnsLowerMap = new Map();
    for (const validCol of validColumns) {
      const colStr = String(validCol || "");
      if (colStr && !validColumnsLowerMap.has(colStr.toLowerCase())) {
        validColumnsLowerMap.set(colStr.toLowerCase(), colStr);
      }
    }
  }

  const rawColDescs =
    opts.columnDescriptions && typeof opts.columnDescriptions === "object"
      ? opts.columnDescriptions
      : {};

  const colOptionsMap = new Map();
  const ensureColEntry = (lowerKey, canonicalName) => {
    if (!colOptionsMap.has(lowerKey)) {
      colOptionsMap.set(lowerKey, { colName: canonicalName });
    }
    return colOptionsMap.get(lowerKey);
  };

  for (const [col, val] of Object.entries(rawColDescs)) {
    const colStr = String(col || "");
    if (!colStr) {
      continue;
    }
    if (colStr.includes(".")) {
      for (const seg of colStr.split(".")) {
        assertSafeIdentifier(seg, "nested column path segment");
      }
      continue;
    }
    const lowerCol = colStr.toLowerCase();
    if (validColumnsLowerMap && !validColumnsLowerMap.has(lowerCol)) {
      continue;
    }
    const canonicalCol = validColumnsLowerMap ? validColumnsLowerMap.get(lowerCol) : colStr;
    if (typeof val === "string") {
      ensureColEntry(lowerCol, canonicalCol).description = val;
    } else if (val && typeof val === "object") {
      if (val.description !== undefined && val.description !== "") {
        ensureColEntry(lowerCol, canonicalCol).description = String(val.description);
      }
    }
  }

  const alterColumnClauses = [];
  for (const spec of colOptionsMap.values()) {
    assertSafeIdentifier(spec.colName, "column name");
    const optionParts = [];
    if (spec.description !== undefined) {
      optionParts.push(`description="""${escapeTripleQuotedString(spec.description)}"""`);
    }
    if (optionParts.length > 0) {
      alterColumnClauses.push(
        `ALTER COLUMN \`${spec.colName}\` SET OPTIONS (${optionParts.join(", ")})`
      );
    }
  }

  const bqOpts = opts.bigquery && typeof opts.bigquery === "object" ? opts.bigquery : {};
  const partitionOptionParts = [];
  if (typeof bqOpts.requirePartitionFilter === "boolean") {
    partitionOptionParts.push(
      `require_partition_filter = ${bqOpts.requirePartitionFilter ? "TRUE" : "FALSE"}`
    );
  }
  if (
    typeof bqOpts.partitionExpirationDays === "number" &&
    Number.isFinite(bqOpts.partitionExpirationDays)
  ) {
    partitionOptionParts.push(`partition_expiration_days = ${bqOpts.partitionExpirationDays}`);
  }

  const tableOptionParts = [];
  if (tableDescription) {
    tableOptionParts.push(`description="""${escapeTripleQuotedString(tableDescription)}"""`);
  }
  tableOptionParts.push(...partitionOptionParts);
  if (Object.keys(sanitizedLabels).length > 0) {
    tableOptionParts.push(
      `labels=[${Object.entries(sanitizedLabels)
        .map(
          ([k, v]) => `("""${escapeTripleQuotedString(k)}""", """${escapeTripleQuotedString(v)}""")`
        )
        .join(", ")}]`
    );
  }

  const lines = [
    tableOptionParts.length > 0
      ? `ALTER TABLE ${targetTableExpr} SET OPTIONS (${tableOptionParts.join(", ")});`
      : "",
    alterColumnClauses.length > 0
      ? `ALTER TABLE ${targetTableExpr} ${alterColumnClauses.join(",\n      ")};`
      : "",
  ];

  return lines.filter(Boolean).join("\n").trim();
}

/**
 * Extracts the partition column SQL identifier (or ingestion pseudo-column) for partition-safe DML.
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @returns {string} Backticked column identifier, `_PARTITIONDATE`/`_PARTITIONTIME`, or `""`.
 */
function extractPartitionFilterColumn(bigqueryConfig, partitionDetails) {
  const bq = bigqueryConfig && typeof bigqueryConfig === "object" ? bigqueryConfig : {};
  const rawExpr = typeof bq.partitionBy === "string" ? bq.partitionBy.trim() : "";
  if (rawExpr) {
    const upperExpr = rawExpr.toUpperCase();
    if (upperExpr === "_PARTITIONDATE" || upperExpr === "_PARTITIONTIME") {
      return upperExpr;
    }
    const bareMatch = rawExpr.match(/^`?([A-Za-z_][A-Za-z0-9_]*)`?$/);
    if (bareMatch) {
      return `\`${bareMatch[1]}\``;
    }
    const fnMatch = rawExpr.match(
      /^(?:DATE|DATETIME|TIMESTAMP|DATE_TRUNC|DATETIME_TRUNC|TIMESTAMP_TRUNC|RANGE_BUCKET)\s*\(\s*(?:CAST\s*\(\s*)?`?([A-Za-z_][A-Za-z0-9_]*)`?/i
    );
    if (fnMatch) {
      const colToken = fnMatch[1];
      if (
        colToken.toUpperCase() === "_PARTITIONDATE" ||
        colToken.toUpperCase() === "_PARTITIONTIME"
      ) {
        return colToken.toUpperCase();
      }
      return `\`${colToken}\``;
    }
  }
  const pd = partitionDetails && typeof partitionDetails === "object" ? partitionDetails : null;
  if (pd) {
    const rawCol = pd.column || pd.field;
    if (typeof rawCol === "string" && SAFE_IDENTIFIER_RE.test(rawCol.trim())) {
      return `\`${rawCol.trim()}\``;
    }
    const rawType = String(pd.partitionType || pd.partition_type || pd.type || "").toLowerCase();
    if (rawType === "ingestion_time") {
      return "_PARTITIONTIME";
    }
  }
  return "";
}

/**
 * Builds an all-rows `WHERE` predicate that satisfies `require_partition_filter = TRUE` whenever
 * a partition column is configured.
 *
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @param {string=} tableAlias Optional table alias prefix (e.g. `"T"`).
 * @returns {string} SQL boolean predicate (`"<col> IS NOT NULL OR <col> IS NULL"` or `"TRUE"`).
 */
function buildAllRowsWherePredicate(bigqueryConfig, partitionDetails, tableAlias) {
  const bq = bigqueryConfig && typeof bigqueryConfig === "object" ? bigqueryConfig : {};
  const requireFilter = Boolean(
    bq.requirePartitionFilter ||
      (partitionDetails &&
        (partitionDetails.requirePartitionFilter || partitionDetails.require_partition_filter))
  );
  if (requireFilter) {
    const partCol = extractPartitionFilterColumn(bigqueryConfig, partitionDetails);
    if (partCol) {
      const qualCol =
        tableAlias && !partCol.startsWith("_PARTITION") ? `${tableAlias}.${partCol}` : partCol;
      return `${qualCol} IS NOT NULL OR ${qualCol} IS NULL`;
    }
  }
  return "TRUE";
}

/**
 * Builds a `DELETE FROM <target>` statement that clears all rows while satisfying
 * `require_partition_filter = TRUE` whenever a partition column is configured.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @returns {string} SQL `DELETE` statement ending with `;`.
 */
function buildDeleteAllRowsSql(targetTableExpr, bigqueryConfig, partitionDetails) {
  const wherePred = buildAllRowsWherePredicate(bigqueryConfig, partitionDetails, "");
  return `DELETE FROM ${targetTableExpr} WHERE ${wherePred};`;
}

/**
 * Formats Dataform `bigquery` partition, cluster, and table `OPTIONS` clauses for DDL `CREATE TABLE`.
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition` fallback.
 * @returns {{ partitionClause: string, clusterClause: string, optionsClause: string }}
 */
function formatBigQueryPartitionClusterClauses(bigqueryConfig, partitionDetails) {
  const bq = bigqueryConfig && typeof bigqueryConfig === "object" ? bigqueryConfig : {};
  const partitionExpr =
    bq.partitionBy ||
    (partitionDetails && typeof sql_helper.getPartitionExpression === "function"
      ? sql_helper.getPartitionExpression(partitionDetails)
      : "");
  const partitionClause = partitionExpr ? `PARTITION BY ${partitionExpr}` : "";
  const clusterClause =
    Array.isArray(bq.clusterBy) && bq.clusterBy.length > 0
      ? `CLUSTER BY ${bq.clusterBy
          .map(c => `\`${assertSafeIdentifier(c, "cluster column")}\``)
          .join(", ")}`
      : "";
  const optionParts = [];
  if (typeof bq.requirePartitionFilter === "boolean") {
    optionParts.push(`require_partition_filter = ${bq.requirePartitionFilter ? "TRUE" : "FALSE"}`);
  }
  if (
    typeof bq.partitionExpirationDays === "number" &&
    Number.isFinite(bq.partitionExpirationDays)
  ) {
    optionParts.push(`partition_expiration_days = ${bq.partitionExpirationDays}`);
  }
  const optionsClause = optionParts.length > 0 ? `OPTIONS (${optionParts.join(", ")})` : "";
  return { partitionClause, clusterClause, optionsClause };
}

/**
 * Escapes `%`, `\`, and `"` so a SQL fragment can be safely embedded inside a double-quoted
 * BigQuery `FORMAT("...", ...)` template string.
 * @param {string} str Raw SQL fragment.
 * @returns {string} Escaped template fragment.
 */
function escapeFormatTemplateLiteral(str) {
  return String(str || "")
    .replace(/\\/g, "\\\\")
    .replace(/"/g, '\\"')
    .replace(/%/g, "%%");
}

/**
 * Escapes single quotes for safe embedding inside a single-quoted BigQuery SQL string literal.
 * @param {string} str Raw string value.
 * @returns {string} Escaped string.
 */
function escapeSingleQuotedLiteral(str) {
  return String(str || "")
    .replace(/\\/g, "\\\\")
    .replace(/'/g, "\\'");
}

/**
 * Parses a BigQuery target expression (e.g. `` `proj.ds.tbl` `` or `` `ds`.`tbl` ``) and optional
 * publish config into `{ database, schema, table }`.
 *
 * @param {string} targetTableExpr Target table SQL expression.
 * @param {?Object=} config Optional Dataform publish config fallback.
 * @returns {{ database: string, schema: string, table: string }}
 */
function parseTargetTableParts(targetTableExpr, config) {
  const cleaned = String(targetTableExpr || "")
    .trim()
    .replace(/`/g, "");
  const parts = cleaned ? cleaned.split(".").map(p => p.trim()).filter(Boolean) : [];
  let database = (config && config.database) ? String(config.database).trim() : "";
  let schema = (config && config.schema) ? String(config.schema).trim() : "";
  let table = (config && config.name) ? String(config.name).trim() : "";

  if (parts.length >= 3) {
    table = parts[parts.length - 1];
    schema = parts[parts.length - 2];
    database = parts.slice(0, parts.length - 2).join(".");
  } else if (parts.length === 2) {
    table = parts[1];
    schema = parts[0];
  } else if (parts.length === 1) {
    table = parts[0];
  }

  return { database, schema, table };
}

/**
 * Builds the cold-start (`NOT _cortex_target_exists`) SQL lines that create an empty (`WHERE FALSE`)
 * physical table, attach Row Access Policies while the table has `0` rows, and then `INSERT` the
 * initial dataset without any fail-open window.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {string} cleanSelect Cleaned `SELECT` query without trailing `;`.
 * @param {string} partitionClause Optional `PARTITION BY ...` clause.
 * @param {string} clusterClause Optional `CLUSTER BY ...` clause.
 * @param {!Array<string>} securityPostOps Active/dropped RLS DDL statements.
 * @param {string} indent Leading indentation per line.
 * @returns {!Array<string>} Indented SQL lines.
 */
function buildColdStartZeroFailOpenLines(
  targetTableExpr,
  cleanSelect,
  partitionClause,
  clusterClause,
  securityPostOps,
  indent,
  optionsClause
) {
  const createEmptySpec = [
    `CREATE TABLE ${targetTableExpr}`,
    partitionClause,
    clusterClause,
    optionsClause || "",
    "AS",
    "SELECT * FROM (",
    `  ${cleanSelect}`,
    ") WHERE FALSE;",
  ].filter(Boolean);

  return [
    ...createEmptySpec.map(line => `${indent}${line}`),
    ...(securityPostOps || []).map(stmt => `${indent}${stmt}`),
    `${indent}INSERT INTO ${targetTableExpr}`,
    `${indent}${cleanSelect};`,
  ];
}

/**
 * Builds BigQuery scripting statements that inspect `INFORMATION_SCHEMA.TABLES.table_type`,
 * drop an existing `VIEW` or `MATERIALIZED VIEW` cleanly during a `view -> table/incremental`
 * upgrade, and set `_cortex_target_exists = TRUE` only for physical base tables.
 *
 * @param {string} infoSchemaTables Backticked `<dataset>.INFORMATION_SCHEMA.TABLES` identifier.
 * @param {string} escapedTableLit Single-quote-escaped target table name literal.
 * @param {string} targetTableExpr Fully-qualified target table SQL expression.
 * @param {string} indent Leading whitespace indentation.
 * @returns {!Array<string>} Indented BigQuery procedural SQL lines (with `DECLARE` statements first).
 */
function buildTargetExistenceCheckLines(
  infoSchemaTables,
  escapedTableLit,
  targetTableExpr,
  indent
) {
  return [
    `${indent}DECLARE _cortex_target_type STRING DEFAULT NULL;`,
    `${indent}DECLARE _cortex_target_exists BOOL DEFAULT FALSE;`,
    `${indent}SET _cortex_target_type = (`,
    `${indent}  SELECT table_type`,
    `${indent}  FROM ${infoSchemaTables}`,
    `${indent}  WHERE table_name = '${escapedTableLit}'`,
    `${indent}  LIMIT 1`,
    `${indent});`,
    `${indent}IF _cortex_target_type = 'VIEW' THEN`,
    `${indent}  DROP VIEW IF EXISTS ${targetTableExpr};`,
    `${indent}ELSEIF _cortex_target_type = 'MATERIALIZED VIEW' THEN`,
    `${indent}  DROP MATERIALIZED VIEW IF EXISTS ${targetTableExpr};`,
    `${indent}ELSEIF _cortex_target_type IS NOT NULL THEN`,
    `${indent}  SET _cortex_target_exists = TRUE;`,
    `${indent}END IF;`,
  ];
}

/**
 * Collects lowercase column names whose `DROP + ADD` recreation must be blocked on incompatible
 * Day-2 type drift (active CLS-tagged columns, partition column, and clustering columns).
 *
 * @param {?Object} config Dataform publish configuration.
 * @returns {!Array<string>} Deduplicated lowercase column names.
 */
function collectProtectedSchemaColumnsLower(config) {
  const protectedSet = new Set();
  const sec = config && config.security;
  if (sec && sec.enabled !== false && sec.columnTags && typeof sec.columnTags === "object") {
    for (const colKey of Object.keys(sec.columnTags)) {
      const topCol = String(colKey || "").split(".")[0].trim().toLowerCase();
      if (topCol) {
        protectedSet.add(topCol);
      }
    }
  }
  const bq = config && config.bigquery && typeof config.bigquery === "object" ? config.bigquery : {};
  const pd = config && (config.partitionDetails || config.partition);
  const partCol = extractPartitionFilterColumn(bq, pd).replace(/`/g, "").trim().toLowerCase();
  if (partCol && !partCol.startsWith("_partition")) {
    protectedSet.add(partCol);
  }
  if (Array.isArray(bq.clusterBy)) {
    for (const c of bq.clusterBy) {
      const cl = String(c || "").trim().toLowerCase();
      if (cl) {
        protectedSet.add(cl);
      }
    }
  }
  return [...protectedSet];
}

/**
 * Returns `true` when an incremental or foundation CDC `operate()` model (governed `type:
 * "incremental"` models as well as ungoverned/governed SAP foundation CDC tables in `sap_cdc.js`)
 * should execute a transactional full reload (`DELETE` + named-column `INSERT`, preserving any RLS
 * policies and column policy tags) — configured via `config.fullRefresh === true` or one-off CLI
 * compilation variable `--vars='cortex_full_refresh=<table>;<table2>'` (table names separated by
 * `;`, `|`, or whitespace, shell-quoted on the CLI because Dataform `--vars` splits pairs on `,`;
 * or `true`/`1`/`all`/`*` to reload every matching table in the run — do not persist `true` in
 * scheduled release/workflow configurations).
 *
 * @param {string} name Logical action name.
 * @param {string} targetName Published target table name.
 * @param {?Object} config Publish configuration.
 * @returns {boolean} True when full-refresh mode is requested for this table.
 */
function shouldForceGovernedFullRefresh(name, targetName, config) {
  if (config && config.fullRefresh === true) {
    return true;
  }
  const dfGlobal = typeof globalThis !== "undefined" ? globalThis.dataform : undefined;
  const vars =
    (dfGlobal && dfGlobal.projectConfig && dfGlobal.projectConfig.vars) ||
    (config && config.vars) ||
    null;
  if (!vars || typeof vars !== "object") {
    return false;
  }
  const rawFlag = vars.cortex_full_refresh;
  if (rawFlag === true) {
    return true;
  }
  if (typeof rawFlag !== "string") {
    return false;
  }
  const trimmed = rawFlag.trim().toLowerCase();
  if (!trimmed || trimmed === "false" || trimmed === "0") {
    return false;
  }
  if (trimmed === "true" || trimmed === "1" || trimmed === "all" || trimmed === "*") {
    return true;
  }
  const candidates = new Set(
    [
      String(name || "").trim().toLowerCase(),
      String(targetName || "").trim().toLowerCase(),
      config && config.schema
        ? `${String(config.schema).trim().toLowerCase()}.${String(targetName || "").trim().toLowerCase()}`
        : "",
    ].filter(Boolean)
  );
  return trimmed
    .split(/[,|;\s]+/)
    .map(tok => tok.trim().toLowerCase())
    .filter(Boolean)
    .some(tok => candidates.has(tok));
}

/**
 * Builds the zero-fail-open transactional refresh script for governed `type: "table"` models
 * intercepted via `operate(...).hasOutput(true)`.
 *
 * - **Cold start (`Day 0/1`)**: Drops any legacy `VIEW`/`MATERIALIZED VIEW`, creates an empty
 *   (`WHERE FALSE`) table with partitioning/clustering/options, attaches Row Access Policies while
 *   `0` rows exist, and runs `INSERT INTO`.
 * - **Day-2+ refresh**: Stages the query once in a session-private `TEMP` table, diffs a uniquely
 *   named `0`-row schema probe against `INFORMATION_SCHEMA.COLUMNS` (`ADD COLUMN IF NOT EXISTS` and
 *   coercible `SET DATA TYPE` before RLS DDL; `DROP COLUMN IF EXISTS` after stale RLS teardown),
 *   and executes a transactional `DELETE` + named-column `INSERT INTO target (col1, ...)` swap.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {string} selectQuery The table's `SELECT` query body.
 * @param {!Object} config The Dataform publish config object.
 * @param {?Object} ctx Dataform execution context.
 * @param {!Array<string>} preOpsSqlList SQL blocks registered via `.preOps()`.
 * @param {!Array<string>} postOpsSqlList SQL blocks registered via `.postOps()`.
 * @returns {string} Complete BigQuery script.
 */
function buildZeroFailOpenTableRefreshSql(
  targetTableExpr,
  selectQuery,
  config,
  ctx,
  preOpsSqlList,
  postOpsSqlList
) {
  const cleanSelect = normalizeEmbeddedSelectSql(selectQuery);
  const bqConfig = config && config.bigquery;
  const partDetails = config && (config.partitionDetails || config.partition);
  const { partitionClause, clusterClause, optionsClause } = formatBigQueryPartitionClusterClauses(
    bqConfig,
    partDetails
  );
  const deleteAllStmt = buildDeleteAllRowsSql(targetTableExpr, bqConfig, partDetails);
  const coldStartSecurityPostOps = buildSecurityPostOpsStatements(
    targetTableExpr,
    config && config.security,
    config && config.columns,
    ctx,
    { coldStart: true, config }
  );
  const securityPostOps = buildSecurityPostOpsStatements(
    targetTableExpr,
    config && config.security,
    config && config.columns,
    ctx,
    { gateDropsWithInfoSchema: true, config }
  );

  const { database, schema, table } = parseTargetTableParts(targetTableExpr, config);
  let mainScriptBlock = "";

  if (schema && table) {
    const qualPrefix = database ? `${database}.${schema}` : schema;
    const infoSchemaTables = `\`${qualPrefix}.INFORMATION_SCHEMA.TABLES\``;
    const infoSchemaColumns = `\`${qualPrefix}.INFORMATION_SCHEMA.COLUMNS\``;
    const probePrefixLit = escapeSingleQuotedLiteral(`${table}_cortex_schema_probe_`);
    const escapedQualPrefixFmt = escapeFormatTemplateLiteral(qualPrefix);
    const escapedTableLit = escapeSingleQuotedLiteral(table);
    const escapedTargetFmt = escapeFormatTemplateLiteral(targetTableExpr);
    const protectedColsJson = JSON.stringify(collectProtectedSchemaColumnsLower(config));

    const coldStartLines = buildColdStartZeroFailOpenLines(
      targetTableExpr,
      cleanSelect,
      partitionClause,
      clusterClause,
      coldStartSecurityPostOps,
      "    ",
      optionsClause
    );

    mainScriptBlock = [
      "BEGIN",
      ...buildTargetExistenceCheckLines(infoSchemaTables, escapedTableLit, targetTableExpr, "  "),
      "  IF NOT _cortex_target_exists THEN",
      ...coldStartLines,
      "  ELSE",
      "    BEGIN",
      `      DECLARE _cortex_probe_name STRING DEFAULT CONCAT('${probePrefixLit}', REPLACE(GENERATE_UUID(), '-', ''));`,
      "      DECLARE _cortex_orig_err STRING DEFAULT NULL;",
      "      BEGIN",
      "        DECLARE _cortex_probe_cols ARRAY<STRUCT<column_name STRING, data_type STRING>>;",
      "        DECLARE _cortex_target_schema ARRAY<STRUCT<column_name STRING, data_type STRING>>;",
      "        DECLARE _cortex_target_cols ARRAY<STRING>;",
      "        DECLARE _cortex_added_cols ARRAY<STRUCT<column_name STRING, data_type STRING>>;",
      "        DECLARE _cortex_type_changes ARRAY<STRUCT<column_name STRING, old_type STRING, new_type STRING>>;",
      "        DECLARE _cortex_recreate_cols ARRAY<STRUCT<column_name STRING, old_type STRING, new_type STRING>> DEFAULT [];",
      "        DECLARE _cortex_removed_cols ARRAY<STRING>;",
      "        DECLARE _cortex_col_list STRING;",
      "        CREATE TEMP TABLE _cortex_refresh_staging AS",
      `        ${cleanSelect};`,
      "        EXECUTE IMMEDIATE FORMAT(",
      `          "CREATE TABLE \`${escapedQualPrefixFmt}.%s\` OPTIONS (expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)) AS SELECT * FROM _cortex_refresh_staging WHERE FALSE",`,
      "          _cortex_probe_name",
      "        );",
      "        SET _cortex_probe_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(STRUCT(column_name, data_type) ORDER BY ordinal_position), [])",
      `          FROM ${infoSchemaColumns}`,
      "          WHERE table_name = _cortex_probe_name",
      "        );",
      "        SET _cortex_target_schema = (",
      "          SELECT IFNULL(ARRAY_AGG(STRUCT(column_name, data_type) ORDER BY ordinal_position), [])",
      `          FROM ${infoSchemaColumns}`,
      `          WHERE table_name = '${escapedTableLit}'`,
      "            AND NOT STARTS_WITH(LOWER(column_name), '_cortex_evol_')",
      "        );",
      "        SET _cortex_target_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(LOWER(t.column_name)), [])",
      "          FROM UNNEST(_cortex_target_schema) AS t",
      "        );",
      "        EXECUTE IMMEDIATE FORMAT(",
      `          "DROP TABLE IF EXISTS \`${escapedQualPrefixFmt}.%s\`",`,
      "          _cortex_probe_name",
      "        );",
      "        IF ARRAY_LENGTH(_cortex_probe_cols) = 0 THEN",
      '          RAISE USING MESSAGE = "Schema probe returned zero columns; aborting refresh to preserve target schema.";',
      "        END IF;",
      "        SET _cortex_added_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(c), [])",
      "          FROM UNNEST(_cortex_probe_cols) AS c",
      "          WHERE LOWER(c.column_name) NOT IN UNNEST(_cortex_target_cols)",
      "        );",
      "        IF ARRAY_LENGTH(_cortex_added_cols) > 0 THEN",
      "          EXECUTE IMMEDIATE (",
      `            "ALTER TABLE ${escapedTargetFmt} " ||`,
      "            (",
      '              SELECT STRING_AGG(FORMAT("ADD COLUMN IF NOT EXISTS `%s` %s", c.column_name, c.data_type), ", ")',
      "              FROM UNNEST(_cortex_added_cols) AS c",
      "            )",
      "          );",
      "        END IF;",
      "        SET _cortex_type_changes = (",
      "          SELECT IFNULL(ARRAY_AGG(STRUCT(t.column_name, t.data_type AS old_type, p.data_type AS new_type)), [])",
      "          FROM UNNEST(_cortex_target_schema) AS t",
      "          JOIN UNNEST(_cortex_probe_cols) AS p",
      "            ON LOWER(t.column_name) = LOWER(p.column_name)",
      "          WHERE UPPER(t.data_type) != UPPER(p.data_type)",
      "        );",
      "        FOR _cortex_tc IN (SELECT * FROM UNNEST(_cortex_type_changes)) DO",
      "          BEGIN",
      "            EXECUTE IMMEDIATE FORMAT(",
      `              "ALTER TABLE ${escapedTargetFmt} ALTER COLUMN \`%s\` SET DATA TYPE %s",`,
      "              _cortex_tc.column_name,",
      "              _cortex_tc.new_type",
      "            );",
      "          EXCEPTION WHEN ERROR THEN",
      `            IF LOWER(_cortex_tc.column_name) IN UNNEST(${protectedColsJson}) THEN`,
      '              RAISE USING MESSAGE = FORMAT("Incompatible column type change on governed/partitioned column `%s` (%s -> %s): %s", _cortex_tc.column_name, _cortex_tc.old_type, _cortex_tc.new_type, @@error.message);',
      "            END IF;",
      "            SET _cortex_recreate_cols = ARRAY_CONCAT(_cortex_recreate_cols, [STRUCT(_cortex_tc.column_name AS column_name, _cortex_tc.old_type AS old_type, _cortex_tc.new_type AS new_type)]);",
      "          END;",
      "        END FOR;",
      ...securityPostOps.map(stmt => `        ${stmt}`),
      "        FOR _cortex_rc IN (SELECT * FROM UNNEST(_cortex_recreate_cols)) DO",
      "          EXECUTE IMMEDIATE FORMAT(",
      `            "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
      "            _cortex_rc.column_name",
      "          );",
      "          EXECUTE IMMEDIATE FORMAT(",
      `            "ALTER TABLE ${escapedTargetFmt} ADD COLUMN \`%s\` %s",`,
      "            _cortex_rc.column_name,",
      "            _cortex_rc.new_type",
      "          );",
      "        END FOR;",
      "        SET _cortex_removed_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(column_name), [])",
      `          FROM ${infoSchemaColumns}`,
      `          WHERE table_name = '${escapedTableLit}'`,
      "            AND LOWER(column_name) NOT IN (SELECT LOWER(c.column_name) FROM UNNEST(_cortex_probe_cols) AS c)",
      "        );",
      "        IF ARRAY_LENGTH(_cortex_removed_cols) > 0 THEN",
      "          EXECUTE IMMEDIATE (",
      `            "ALTER TABLE ${escapedTargetFmt} " ||`,
      "            (",
      '              SELECT STRING_AGG(FORMAT("DROP COLUMN IF EXISTS `%s`", col), ", ")',
      "              FROM UNNEST(_cortex_removed_cols) AS col",
      "            )",
      "          );",
      "        END IF;",
      "        SET _cortex_col_list = (",
      '          SELECT STRING_AGG(FORMAT("`%s`", c.column_name), ", ")',
      "          FROM UNNEST(_cortex_probe_cols) AS c",
      "        );",
      "        BEGIN",
      "          BEGIN TRANSACTION;",
      `          ${deleteAllStmt}`,
      "          EXECUTE IMMEDIATE FORMAT(",
      `            "INSERT INTO ${escapedTargetFmt} (%s) SELECT %s FROM _cortex_refresh_staging",`,
      "            _cortex_col_list,",
      "            _cortex_col_list",
      "          );",
      "          COMMIT TRANSACTION;",
      "        EXCEPTION WHEN ERROR THEN",
      "          ROLLBACK TRANSACTION;",
      "          RAISE USING MESSAGE = @@error.message;",
      "        END;",
      "        DROP TABLE IF EXISTS _cortex_refresh_staging;",
      "      EXCEPTION WHEN ERROR THEN",
      "        SET _cortex_orig_err = @@error.message;",
      "        BEGIN",
      "          EXECUTE IMMEDIATE FORMAT(",
      `            "DROP TABLE IF EXISTS \`${escapedQualPrefixFmt}.%s\`",`,
      "            _cortex_probe_name",
      "          );",
      "        EXCEPTION WHEN ERROR THEN",
      "          SELECT 1;",
      "        END;",
      "        DROP TABLE IF EXISTS _cortex_refresh_staging;",
      "        RAISE USING MESSAGE = _cortex_orig_err;",
      "      END;",
      "    END;",
      "  END IF;",
      "END;",
    ].join("\n");
  } else {
    const topLevelCols =
      config && config.columns && typeof config.columns === "object" && !Array.isArray(config.columns)
        ? Object.keys(config.columns).filter(c => !c.includes("."))
        : [];
    const formattedCols = topLevelCols
      .map(c => `\`${assertSafeIdentifier(c, "column name")}\``)
      .join(", ");
    const day2InsertLines = formattedCols
      ? [
          `    INSERT INTO ${targetTableExpr} (${formattedCols})`,
          `    SELECT ${formattedCols} FROM (${cleanSelect}) AS _cortex_src;`,
        ]
      : [`    INSERT INTO ${targetTableExpr}`, `    ${cleanSelect};`];
    const coldStartLines = buildColdStartZeroFailOpenLines(
      targetTableExpr,
      cleanSelect,
      partitionClause,
      clusterClause,
      coldStartSecurityPostOps,
      "      ",
      optionsClause
    );
    mainScriptBlock = [
      "BEGIN",
      "  DECLARE target_exists BOOL DEFAULT FALSE;",
      "  DECLARE _cortex_in_tx BOOL DEFAULT FALSE;",
      "  BEGIN",
      ...securityPostOps.map(stmt => `    ${stmt}`),
      "    BEGIN TRANSACTION;",
      "    SET _cortex_in_tx = TRUE;",
      `    ${deleteAllStmt}`,
      "    SET target_exists = TRUE;",
      ...day2InsertLines,
      "    COMMIT TRANSACTION;",
      "    SET _cortex_in_tx = FALSE;",
      "  EXCEPTION WHEN ERROR THEN",
      "    IF _cortex_in_tx THEN",
      "      ROLLBACK TRANSACTION;",
      "    END IF;",
      "    IF NOT target_exists AND @@error.message LIKE '%Not found: Table%' THEN",
      ...coldStartLines,
      "    ELSE",
      "      RAISE USING MESSAGE = @@error.message;",
      "    END IF;",
      "  END;",
      "END;",
    ].join("\n");
  }

  const rawLabels =
    (config && config.bigquery && config.bigquery.labels) || (config && config.labels) || {};
  const alterOptionsSql = buildAlterTableMetadataAndTagsSql(targetTableExpr, {
    tableDescription: config && config.description,
    labels: rawLabels,
    columnDescriptions: config && config.columns,
    bigquery: bqConfig,
  });

  const normalizedPreOps = (preOpsSqlList || []).map(ensureSqlStatementTerminator).filter(Boolean);
  const normalizedPostOps = (postOpsSqlList || []).map(ensureSqlStatementTerminator).filter(Boolean);
  const postOpsBlock =
    normalizedPostOps.length === 0
      ? ""
      : normalizedPostOps.some(s => /\bDECLARE\b/i.test(s))
        ? ["BEGIN", ...normalizedPostOps.map(s => `  ${s}`), "END;"].join("\n")
        : normalizedPostOps.join("\n\n");

  return [...normalizedPreOps, mainScriptBlock, alterOptionsSql, postOpsBlock]
    .filter(Boolean)
    .join("\n\n");
}

/**
 * Builds BigQuery procedural lines that handle `ALTER COLUMN ... SET DATA TYPE` and data-preserving
 * nested `STRUCT` / `ARRAY<STRUCT>` subfield evolution (`EXTEND` / `SYNCHRONIZE`) on incremental
 * tables without `CREATE OR REPLACE TABLE` (preserving Row Access Policies and sibling CLS tags).
 *
 * @param {string} onSchemaChange Uppercase `EXTEND` or `SYNCHRONIZE`.
 * @param {string} infoSchemaFieldPaths Backticked `<dataset>.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS`.
 * @param {string} escapedTableLit Single-quote-escaped target table name literal.
 * @param {string} escapedTargetFmt Format-escaped target table SQL expression.
 * @param {string} protectedColsJson JSON array literal of protected lowercase column names.
 * @param {string} escapedAllRowsWhereFmt Format-escaped `WHERE` predicate for full-table `UPDATE`.
 * @returns {{ preRlsTypeLines: !Array<string>, postRlsStructLines: !Array<string> }}
 */
function buildIncrementalTypeAndStructEvolutionLines(
  onSchemaChange,
  infoSchemaFieldPaths,
  escapedTableLit,
  escapedTargetFmt,
  protectedColsJson,
  escapedAllRowsWhereFmt
) {
  const extendRemovalGuardLines =
    onSchemaChange === "EXTEND"
      ? [
          "            SET _cortex_removed_subfields = (",
          "              SELECT IFNULL(ARRAY_AGG(t_f.field_path), [])",
          "              FROM UNNEST(_cortex_target_fields) AS t_f",
          "              WHERE LOWER(t_f.field_path) NOT IN (",
          "                SELECT LOWER(p_f.field_path) FROM UNNEST(_cortex_probe_fields) AS p_f",
          "              )",
          "            );",
          "            IF ARRAY_LENGTH(_cortex_removed_subfields) > 0 THEN",
          '              RAISE USING MESSAGE = FORMAT("STRUCT subfield removals are not allowed when onSchemaChange = \'EXTEND\' on column `%s`. Removed: %T", _cortex_tc.column_name, _cortex_removed_subfields);',
          "            END IF;",
        ]
      : [];

  const preRlsTypeLines = [
    "      FOR _cortex_tc IN (SELECT * FROM UNNEST(_cortex_type_changes)) DO",
    "        BEGIN",
    "          DECLARE _cortex_tc_err STRING DEFAULT NULL;",
    "          DECLARE _cortex_is_array_struct BOOL DEFAULT (",
    "            STARTS_WITH(UPPER(_cortex_tc.old_type), 'ARRAY<STRUCT<')",
    "            AND STARTS_WITH(UPPER(_cortex_tc.new_type), 'ARRAY<STRUCT<')",
    "          );",
    "          DECLARE _cortex_is_plain_struct BOOL DEFAULT (",
    "            STARTS_WITH(UPPER(_cortex_tc.old_type), 'STRUCT<')",
    "            AND STARTS_WITH(UPPER(_cortex_tc.new_type), 'STRUCT<')",
    "          );",
    "          DECLARE _cortex_probe_fields ARRAY<STRUCT<field_path STRING, data_type STRING>>;",
    "          DECLARE _cortex_target_fields ARRAY<STRUCT<field_path STRING, data_type STRING, has_policy_tag BOOL>>;",
    "          DECLARE _cortex_removed_subfields ARRAY<STRING>;",
    "          DECLARE _cortex_deep_changes ARRAY<STRING>;",
    "          DECLARE _cortex_bad_subfields ARRAY<STRING>;",
    "          DECLARE _cortex_masked_struct_body STRING;",
    "          DECLARE _cortex_src_prefix STRING;",
    "          DECLARE _cortex_field_proj STRING;",
    "          DECLARE _cortex_backfill_expr STRING;",
    "          BEGIN",
    "            EXECUTE IMMEDIATE FORMAT(",
    `              "ALTER TABLE ${escapedTargetFmt} ALTER COLUMN \`%s\` SET DATA TYPE %s",`,
    "              _cortex_tc.column_name,",
    "              _cortex_tc.new_type",
    "            );",
    "          EXCEPTION WHEN ERROR THEN",
    "            SET _cortex_tc_err = @@error.message;",
    "            IF NOT (_cortex_is_array_struct OR _cortex_is_plain_struct) THEN",
    "              RAISE USING MESSAGE = _cortex_tc_err;",
    "            END IF;",
    "            SET _cortex_probe_fields = (",
    "              SELECT IFNULL(ARRAY_AGG(STRUCT(field_path, data_type)), [])",
    `              FROM ${infoSchemaFieldPaths}`,
    "              WHERE table_name = _cortex_probe_name",
    "                AND LOWER(column_name) = LOWER(_cortex_tc.column_name)",
    "                AND LOWER(field_path) != LOWER(column_name)",
    "            );",
    "            SET _cortex_target_fields = (",
    "              SELECT IFNULL(ARRAY_AGG(STRUCT(field_path, data_type, IFNULL(ARRAY_LENGTH(policy_tags), 0) > 0 AS has_policy_tag)), [])",
    `              FROM ${infoSchemaFieldPaths}`,
    `              WHERE table_name = '${escapedTableLit}'`,
    "                AND LOWER(column_name) = LOWER(_cortex_tc.column_name)",
    "                AND LOWER(field_path) != LOWER(column_name)",
    "            );",
    ...extendRemovalGuardLines,
    `            IF LOWER(_cortex_tc.column_name) IN UNNEST(${protectedColsJson}) OR EXISTS (SELECT 1 FROM UNNEST(_cortex_target_fields) AS tf WHERE tf.has_policy_tag) THEN`,
    '              RAISE USING MESSAGE = FORMAT("Cannot evolve governed/key STRUCT column `%s` (%s -> %s) in-place without dropping column metadata; run a full refresh (--vars=cortex_full_refresh=true) followed by cortex-apply-security.", _cortex_tc.column_name, _cortex_tc.old_type, _cortex_tc.new_type);',
    "            END IF;",
    "            IF _cortex_target_empty THEN",
    "              SET _cortex_struct_evolutions = ARRAY_CONCAT(",
    "                _cortex_struct_evolutions,",
    "                [STRUCT(_cortex_tc.column_name AS column_name, _cortex_tc.new_type AS new_type, CAST(NULL AS STRING) AS backfill_expr)]",
    "              );",
    "            ELSE",
    "              SET _cortex_deep_changes = (",
    "                SELECT IFNULL(ARRAY_AGG(diff_path), [])",
    "                FROM (",
    "                  SELECT p_f.field_path AS diff_path",
    "                  FROM UNNEST(_cortex_probe_fields) AS p_f",
    "                  LEFT JOIN UNNEST(_cortex_target_fields) AS t_f",
    "                    ON LOWER(t_f.field_path) = LOWER(p_f.field_path)",
    "                  WHERE ARRAY_LENGTH(SPLIT(p_f.field_path, '.')) >= 3",
    "                    AND (t_f.field_path IS NULL OR UPPER(t_f.data_type) != UPPER(p_f.data_type))",
    "                    AND EXISTS (",
    "                      SELECT 1",
    "                      FROM UNNEST(_cortex_target_fields) AS t_p",
    "                      WHERE LOWER(t_p.field_path) = LOWER(CONCAT(SPLIT(p_f.field_path, '.')[OFFSET(0)], '.', SPLIT(p_f.field_path, '.')[OFFSET(1)]))",
    "                    )",
    "                  UNION DISTINCT",
    "                  SELECT t_f.field_path AS diff_path",
    "                  FROM UNNEST(_cortex_target_fields) AS t_f",
    "                  LEFT JOIN UNNEST(_cortex_probe_fields) AS p_f",
    "                    ON LOWER(p_f.field_path) = LOWER(t_f.field_path)",
    "                  WHERE ARRAY_LENGTH(SPLIT(t_f.field_path, '.')) >= 3",
    "                    AND p_f.field_path IS NULL",
    "                    AND EXISTS (",
    "                      SELECT 1",
    "                      FROM UNNEST(_cortex_probe_fields) AS p_p",
    "                      WHERE LOWER(p_p.field_path) = LOWER(CONCAT(SPLIT(t_f.field_path, '.')[OFFSET(0)], '.', SPLIT(t_f.field_path, '.')[OFFSET(1)]))",
    "                    )",
    "                )",
    "              );",
    "              IF ARRAY_LENGTH(_cortex_deep_changes) > 0 THEN",
    '                RAISE USING MESSAGE = FORMAT("In-place STRUCT subfield evolution at nesting depth >= 3 is not supported on column `%s` (%T); run a full refresh (--vars=cortex_full_refresh=true).", _cortex_tc.column_name, _cortex_deep_changes);',
    "              END IF;",
    "              SET _cortex_bad_subfields = (",
    '                SELECT IFNULL(ARRAY_AGG(FORMAT("%s (%s -> %s)", p_f.field_path, t_f.data_type, p_f.data_type)), [])',
    "                FROM UNNEST(_cortex_probe_fields) AS p_f",
    "                JOIN UNNEST(_cortex_target_fields) AS t_f",
    "                  ON LOWER(t_f.field_path) = LOWER(p_f.field_path)",
    "                WHERE ARRAY_LENGTH(SPLIT(p_f.field_path, '.')) = 2",
    "                  AND UPPER(t_f.data_type) != UPPER(p_f.data_type)",
    "                  AND NOT (",
    "                    (UPPER(t_f.data_type) = 'INT64' AND UPPER(p_f.data_type) IN ('NUMERIC', 'BIGNUMERIC', 'FLOAT64'))",
    "                    OR (UPPER(t_f.data_type) = 'NUMERIC' AND UPPER(p_f.data_type) IN ('BIGNUMERIC', 'FLOAT64'))",
    "                  )",
    "              );",
    "              IF ARRAY_LENGTH(_cortex_bad_subfields) > 0 THEN",
    '                RAISE USING MESSAGE = FORMAT("Incompatible nested STRUCT subfield type change on column `%s`: %T. Run a full refresh (--vars=cortex_full_refresh=true) to rebuild nested types.", _cortex_tc.column_name, _cortex_bad_subfields);',
    "              END IF;",
    "              SET _cortex_masked_struct_body = IF(",
    "                _cortex_is_array_struct,",
    "                SUBSTR(_cortex_tc.new_type, 14, LENGTH(_cortex_tc.new_type) - 15),",
    "                SUBSTR(_cortex_tc.new_type, 8, LENGTH(_cortex_tc.new_type) - 8)",
    "              );",
    "              WHILE REGEXP_CONTAINS(_cortex_masked_struct_body, r'<[^<>]*>') DO",
    "                SET _cortex_masked_struct_body = REGEXP_REPLACE(_cortex_masked_struct_body, r'<[^<>]*>', '');",
    "              END WHILE;",
    "              SET _cortex_masked_struct_body = CONCAT('<', _cortex_masked_struct_body);",
    '              SET _cortex_src_prefix = IF(_cortex_is_array_struct, "_cortex_el", FORMAT("T.`%s`", _cortex_tc.column_name));',
    "              SET _cortex_field_proj = (",
    "                SELECT STRING_AGG(",
    "                  CASE",
    "                    WHEN t_f.field_path IS NULL THEN",
    "                      IF(",
    "                        STARTS_WITH(UPPER(p_f.data_type), 'ARRAY<'),",
    '                        FORMAT("%s[] AS `%s`", p_f.data_type, SPLIT(p_f.field_path, \'.\')[OFFSET(1)]),',
    '                        FORMAT("CAST(NULL AS %s) AS `%s`", p_f.data_type, SPLIT(p_f.field_path, \'.\')[OFFSET(1)])',
    "                      )",
    "                    WHEN UPPER(t_f.data_type) = UPPER(p_f.data_type) THEN",
    '                      FORMAT("%s.`%s` AS `%s`", _cortex_src_prefix, SPLIT(t_f.field_path, \'.\')[OFFSET(1)], SPLIT(p_f.field_path, \'.\')[OFFSET(1)])',
    "                    ELSE",
    '                      FORMAT("CAST(%s.`%s` AS %s) AS `%s`", _cortex_src_prefix, SPLIT(t_f.field_path, \'.\')[OFFSET(1)], p_f.data_type, SPLIT(p_f.field_path, \'.\')[OFFSET(1)])',
    "                  END,",
    '                  ", "',
    "                  ORDER BY REGEXP_INSTR(",
    "                    _cortex_masked_struct_body,",
    "                    CONCAT('(?i)(?:<|, )`?', SPLIT(p_f.field_path, '.')[OFFSET(1)], '`? ')",
    "                  ) ASC",
    "                )",
    "                FROM UNNEST(_cortex_probe_fields) AS p_f",
    "                LEFT JOIN UNNEST(_cortex_target_fields) AS t_f",
    "                  ON LOWER(t_f.field_path) = LOWER(p_f.field_path)",
    "                WHERE ARRAY_LENGTH(SPLIT(p_f.field_path, '.')) = 2",
    "              );",
    "              IF _cortex_field_proj IS NULL OR _cortex_field_proj = '' THEN",
    '                RAISE USING MESSAGE = FORMAT("Unable to project STRUCT subfields for column `%s` (%s -> %s).", _cortex_tc.column_name, _cortex_tc.old_type, _cortex_tc.new_type);',
    "              END IF;",
    "              SET _cortex_backfill_expr = IF(",
    "                _cortex_is_array_struct,",
    '                FORMAT("IF(T.`%s` IS NULL, [], ARRAY(SELECT AS STRUCT %s FROM UNNEST(T.`%s`) AS _cortex_el WITH OFFSET AS _cortex_off ORDER BY _cortex_off))", _cortex_tc.column_name, _cortex_field_proj, _cortex_tc.column_name),',
    '                FORMAT("IF(T.`%s` IS NULL, CAST(NULL AS %s), STRUCT(%s))", _cortex_tc.column_name, _cortex_tc.new_type, _cortex_field_proj)',
    "              );",
    "              SET _cortex_struct_evolutions = ARRAY_CONCAT(",
    "                _cortex_struct_evolutions,",
    "                [STRUCT(_cortex_tc.column_name AS column_name, _cortex_tc.new_type AS new_type, _cortex_backfill_expr AS backfill_expr)]",
    "              );",
    "            END IF;",
    "          END;",
    "        END;",
    "      END FOR;",
  ];

  const postRlsStructLines = [
    "      FOR _cortex_se IN (SELECT * FROM UNNEST(_cortex_struct_evolutions)) DO",
    "        IF _cortex_target_empty THEN",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
    "            _cortex_se.column_name",
    "          );",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "ALTER TABLE ${escapedTargetFmt} ADD COLUMN \`%s\` %s",`,
    "            _cortex_se.column_name,",
    "            _cortex_se.new_type",
    "          );",
    "        ELSE",
    "          SET _cortex_tmp_evol_col = CONCAT('_cortex_evol_', REPLACE(GENERATE_UUID(), '-', ''));",
    "          SET _cortex_orig_col_dropped = FALSE;",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "ALTER TABLE ${escapedTargetFmt} ADD COLUMN \`%s\` %s OPTIONS (description = %T)",`,
    "            _cortex_tmp_evol_col,",
    "            _cortex_se.new_type,",
    "            CONCAT('cortex_evol_backup_of:', _cortex_se.column_name)",
    "          );",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "UPDATE ${escapedTargetFmt} T SET \`%s\` = %s WHERE ${escapedAllRowsWhereFmt}",`,
    "            _cortex_tmp_evol_col,",
    "            _cortex_se.backfill_expr",
    "          );",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
    "            _cortex_se.column_name",
    "          );",
    "          SET _cortex_orig_col_dropped = TRUE;",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "ALTER TABLE ${escapedTargetFmt} ADD COLUMN \`%s\` %s",`,
    "            _cortex_se.column_name,",
    "            _cortex_se.new_type",
    "          );",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "UPDATE ${escapedTargetFmt} T SET \`%s\` = T.\`%s\` WHERE ${escapedAllRowsWhereFmt}",`,
    "            _cortex_se.column_name,",
    "            _cortex_tmp_evol_col",
    "          );",
    "          SET _cortex_orig_col_dropped = FALSE;",
    "          EXECUTE IMMEDIATE FORMAT(",
    `            "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
    "            _cortex_tmp_evol_col",
    "          );",
    "          SET _cortex_tmp_evol_col = NULL;",
    "        END IF;",
    "      END FOR;",
  ];

  return { preRlsTypeLines, postRlsStructLines };
}

/**
 * Builds the zero-fail-open script for governed `type: "incremental"` models intercepted via
 * `operate(...).hasOutput(true)`.
 *
 * - **Cold start (`Day 0/1`)**: Drops any legacy `VIEW`/`MATERIALIZED VIEW`, evaluates the
 *   `ctx.incremental() === false` query to create an empty (`WHERE FALSE`) table, attaches Row
 *   Access Policies while `0` rows exist, and runs `INSERT INTO`.
 * - **Day-2+ incremental & empty-target (`EXTEND` / `SYNCHRONIZE` / `FAIL` / `IGNORE`)**: Stages
 *   `cleanFullSelect` when the existing target table has `0` rows (`_cortex_target_empty`) or
 *   `cleanIncSelect` otherwise, syncs top-level and nested `STRUCT`/`ARRAY<STRUCT>` schema changes
 *   via a uniquely named `0`-row probe against `INFORMATION_SCHEMA.COLUMNS` and
 *   `INFORMATION_SCHEMA.COLUMN_FIELD_PATHS`, attaches/updates active Row Access Policies BEFORE
 *   any `MERGE`/named-column `INSERT` commits, drops obsolete columns (for `SYNCHRONIZE`) after
 *   RLS updates, and applies metadata `ALTER TABLE` statements.
 *
 * @param {string} targetTableExpr Fully-qualified target table expression.
 * @param {string} fullSelectQuery Query evaluated with `ctx.incremental() === false`.
 * @param {string} incSelectQuery Query evaluated with `ctx.incremental() === true`.
 * @param {!Object} config The Dataform publish config object.
 * @param {?Object} ctx Dataform execution context.
 * @param {?Array<string>|?Object} preOpsSpec Pre-ops array or `{ full: Array<string>, inc: Array<string> }`.
 * @param {?Array<string>|?Object} postOpsSpec Post-ops array or `{ full: Array<string>, inc: Array<string> }`.
 * @returns {string} Complete BigQuery script.
 */
function buildZeroFailOpenIncrementalRefreshSql(
  targetTableExpr,
  fullSelectQuery,
  incSelectQuery,
  config,
  ctx,
  preOpsSpec,
  postOpsSpec
) {
  const cleanFullSelect = normalizeEmbeddedSelectSql(fullSelectQuery);
  const rawIncSelect = normalizeEmbeddedSelectSql(incSelectQuery || fullSelectQuery);
  const rawWhere = config && typeof config.where === "string" ? config.where : "";
  const cleanWhere = normalizeEmbeddedSelectSql(rawWhere);
  const cleanIncSelect = cleanWhere
    ? `SELECT * FROM (\n${rawIncSelect}\n) AS _cortex_where_subquery\nWHERE ${cleanWhere}`
    : rawIncSelect;

  const normalizeOpsArray = arr =>
    Array.isArray(arr) ? arr.map(ensureSqlStatementTerminator).filter(Boolean) : [];
  const fullPreOps = Array.isArray(preOpsSpec)
    ? normalizeOpsArray(preOpsSpec)
    : normalizeOpsArray(preOpsSpec && preOpsSpec.full);
  const incPreOps = Array.isArray(preOpsSpec)
    ? normalizeOpsArray(preOpsSpec)
    : normalizeOpsArray(preOpsSpec && preOpsSpec.inc);
  const fullPostOps = Array.isArray(postOpsSpec)
    ? normalizeOpsArray(postOpsSpec)
    : normalizeOpsArray(postOpsSpec && postOpsSpec.full);
  const incPostOps = Array.isArray(postOpsSpec)
    ? normalizeOpsArray(postOpsSpec)
    : normalizeOpsArray(postOpsSpec && postOpsSpec.inc);

  const bqConfig = config && config.bigquery;
  const partDetails = config && (config.partitionDetails || config.partition);
  const { partitionClause, clusterClause, optionsClause } = formatBigQueryPartitionClusterClauses(
    bqConfig,
    partDetails
  );
  const coldStartSecurityPostOps = buildSecurityPostOpsStatements(
    targetTableExpr,
    config && config.security,
    config && config.columns,
    ctx,
    { coldStart: true, config }
  );
  const securityPostOps = buildSecurityPostOpsStatements(
    targetTableExpr,
    config && config.security,
    config && config.columns,
    ctx,
    { gateDropsWithInfoSchema: true, config }
  );

  const uniqueKeys = Array.isArray(config && config.uniqueKey)
    ? config.uniqueKey.map(k => assertSafeIdentifier(k, "uniqueKey column"))
    : [];
  const updatePartitionFilter =
    bqConfig && typeof bqConfig.updatePartitionFilter === "string"
      ? bqConfig.updatePartitionFilter.trim()
      : "";
  const onSchemaChange = String((config && config.onSchemaChange) || "IGNORE")
    .trim()
    .toUpperCase();

  const { database, schema, table } = parseTargetTableParts(targetTableExpr, config);
  if (!schema || !table) {
    throw new Error(
      `buildZeroFailOpenIncrementalRefreshSql requires a schema-qualified target table, got: '${targetTableExpr}'`
    );
  }

  const qualPrefix = database ? `${database}.${schema}` : schema;
  const infoSchemaTables = `\`${qualPrefix}.INFORMATION_SCHEMA.TABLES\``;
  const infoSchemaColumns = `\`${qualPrefix}.INFORMATION_SCHEMA.COLUMNS\``;
  const infoSchemaFieldPaths = `\`${qualPrefix}.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS\``;
  const probePrefixLit = escapeSingleQuotedLiteral(`${table}_cortex_schema_probe_`);
  const escapedQualPrefixFmt = escapeFormatTemplateLiteral(qualPrefix);
  const escapedTableLit = escapeSingleQuotedLiteral(table);
  const escapedTargetFmt = escapeFormatTemplateLiteral(targetTableExpr);
  const protectedColsLower = [
    ...new Set([
      ...collectProtectedSchemaColumnsLower(config),
      ...uniqueKeys.map(k => k.toLowerCase()),
    ]),
  ];
  const protectedColsJson = JSON.stringify(protectedColsLower);
  const escapedAllRowsWhereFmt = escapeFormatTemplateLiteral(
    buildAllRowsWherePredicate(bqConfig, partDetails, "T")
  );

  const opsContainDeclare = ops => ops.some(s => /\bDECLARE\b/i.test(s));
  const formatPostOpsLines = (ops, indent) => {
    if (ops.length === 0) {
      return [];
    }
    if (opsContainDeclare(ops)) {
      return [`${indent}BEGIN`, ...ops.map(s => `${indent}  ${s}`), `${indent}END;`];
    }
    return ops.map(s => `${indent}${s}`);
  };

  const coldStartIndent = fullPreOps.length > 0 || fullPostOps.length > 0 ? "      " : "    ";
  const rawColdStartLines = buildColdStartZeroFailOpenLines(
    targetTableExpr,
    cleanFullSelect,
    partitionClause,
    clusterClause,
    coldStartSecurityPostOps,
    coldStartIndent,
    optionsClause
  );
  const coldStartLines =
    fullPreOps.length > 0 || fullPostOps.length > 0
      ? [
          "    BEGIN",
          ...fullPreOps.map(s => `      ${s}`),
          ...rawColdStartLines,
          ...formatPostOpsLines(fullPostOps, "      "),
          "    END;",
        ]
      : rawColdStartLines;

  const schemaEvolutionPreRlsLines = [];
  const schemaEvolutionPostRlsLines = [];
  if (onSchemaChange === "FAIL") {
    schemaEvolutionPreRlsLines.push(
      "      IF ARRAY_LENGTH(_cortex_added_cols) > 0 OR ARRAY_LENGTH(_cortex_removed_cols) > 0 OR ARRAY_LENGTH(_cortex_type_changes) > 0 THEN",
      '        RAISE USING MESSAGE = FORMAT("Schema mismatch when onSchemaChange = \'FAIL\'. Added: %T, removed: %T, type changes: %T", _cortex_added_cols, _cortex_removed_cols, _cortex_type_changes);',
      "      END IF;"
    );
  } else if (onSchemaChange === "EXTEND" || onSchemaChange === "SYNCHRONIZE") {
    const { preRlsTypeLines, postRlsStructLines } = buildIncrementalTypeAndStructEvolutionLines(
      onSchemaChange,
      infoSchemaFieldPaths,
      escapedTableLit,
      escapedTargetFmt,
      protectedColsJson,
      escapedAllRowsWhereFmt
    );
    if (onSchemaChange === "EXTEND") {
      schemaEvolutionPreRlsLines.push(
        "      IF ARRAY_LENGTH(_cortex_removed_cols) > 0 THEN",
        '        RAISE USING MESSAGE = FORMAT("Column removals are not allowed when onSchemaChange = \'EXTEND\'. Removed: %T", _cortex_removed_cols);',
        "      END IF;"
      );
    } else {
      const ukListSql = JSON.stringify(uniqueKeys.map(k => k.toLowerCase()));
      schemaEvolutionPreRlsLines.push(
        `      IF EXISTS (SELECT 1 FROM UNNEST(_cortex_removed_cols) AS col WHERE LOWER(col) IN UNNEST(${ukListSql})) THEN`,
        '        RAISE USING MESSAGE = "Cannot drop uniqueKey columns during SYNCHRONIZE schema evolution.";',
        "      END IF;"
      );
    }
    schemaEvolutionPreRlsLines.push(
      "      IF ARRAY_LENGTH(_cortex_added_cols) > 0 THEN",
      "        EXECUTE IMMEDIATE (",
      `          "ALTER TABLE ${escapedTargetFmt} " ||`,
      "          (",
      '            SELECT STRING_AGG(FORMAT("ADD COLUMN IF NOT EXISTS `%s` %s", c.column_name, c.data_type), ", ")',
      "            FROM UNNEST(_cortex_added_cols) AS c",
      "          )",
      "        );",
      "      END IF;",
      ...preRlsTypeLines
    );
    schemaEvolutionPostRlsLines.push(...postRlsStructLines);
    if (onSchemaChange === "SYNCHRONIZE") {
      schemaEvolutionPostRlsLines.push(
        "      IF ARRAY_LENGTH(_cortex_removed_cols) > 0 THEN",
        "        EXECUTE IMMEDIATE (",
        `          "ALTER TABLE ${escapedTargetFmt} " ||`,
        "          (",
        '            SELECT STRING_AGG(FORMAT("DROP COLUMN IF EXISTS `%s`", col), ", ")',
        "            FROM UNNEST(_cortex_removed_cols) AS col",
        "          )",
        "        );",
        "      END IF;"
      );
    }
  }

  const ignoreTargetFilterLines =
    onSchemaChange === "IGNORE"
      ? ["        WHERE LOWER(c.column_name) IN UNNEST(_cortex_target_cols)"]
      : [];

  const namedInsertLines = [
    "      EXECUTE IMMEDIATE FORMAT(",
    `        "INSERT INTO ${escapedTargetFmt} (%s) SELECT %s FROM _cortex_refresh_staging",`,
    "        _cortex_col_list,",
    "        _cortex_col_list",
    "      );",
  ];

  const infoSchemaPartitions = `\`${qualPrefix}.INFORMATION_SCHEMA.PARTITIONS\``;
  const hasStructEvolution = onSchemaChange === "EXTEND" || onSchemaChange === "SYNCHRONIZE";
  const rawOnPredicates =
    uniqueKeys.length > 0
      ? uniqueKeys.map(k => `T.\`${k}\` = S.\`${k}\``).join(" AND ") +
        (updatePartitionFilter ? ` AND T.${updatePartitionFilter}` : "")
      : "";
  const escapedOnFmt = uniqueKeys.length > 0 ? escapeFormatTemplateLiteral(rawOnPredicates) : "";

  const buildMergeDmlLines = extraIndent => [
    `${extraIndent}      SET _cortex_update_list = (`,
    `${extraIndent}        SELECT STRING_AGG(FORMAT("\`%s\` = S.\`%s\`", c.column_name, c.column_name), ", ")`,
    `${extraIndent}        FROM UNNEST(_cortex_probe_cols) AS c`,
    ...ignoreTargetFilterLines.map(l => `${extraIndent}${l}`),
    `${extraIndent}      );`,
    `${extraIndent}      SET _cortex_src_col_list = (`,
    `${extraIndent}        SELECT STRING_AGG(FORMAT("S.\`%s\`", c.column_name), ", ")`,
    `${extraIndent}        FROM UNNEST(_cortex_probe_cols) AS c`,
    ...ignoreTargetFilterLines.map(l => `${extraIndent}${l}`),
    `${extraIndent}      );`,
    `${extraIndent}      EXECUTE IMMEDIATE FORMAT(`,
    `${extraIndent}        "MERGE ${escapedTargetFmt} T USING _cortex_refresh_staging S ON ${escapedOnFmt} WHEN MATCHED THEN UPDATE SET %s WHEN NOT MATCHED THEN INSERT (%s) VALUES (%s)",`,
    `${extraIndent}        _cortex_update_list,`,
    `${extraIndent}        _cortex_col_list,`,
    `${extraIndent}        _cortex_src_col_list`,
    `${extraIndent}      );`,
  ];

  const buildInnerDay2Lines = mode => {
    const needsMerge = uniqueKeys.length > 0 && mode !== "empty";
    let modeDmlLines = [];
    if (mode === "empty" || uniqueKeys.length === 0) {
      modeDmlLines = namedInsertLines;
    } else if (mode === "incremental") {
      modeDmlLines = buildMergeDmlLines("");
    } else {
      modeDmlLines = [
        "      IF _cortex_target_empty THEN",
        ...namedInsertLines.map(l => `  ${l}`),
        "      ELSE",
        ...buildMergeDmlLines("  "),
        "      END IF;",
      ];
    }

    let modeStagingLines = [];
    if (mode === "empty") {
      modeStagingLines = [
        "        CREATE TEMP TABLE _cortex_refresh_staging AS",
        `        ${cleanFullSelect};`,
      ];
    } else if (mode === "incremental" || cleanFullSelect === cleanIncSelect) {
      modeStagingLines = [
        "        CREATE TEMP TABLE _cortex_refresh_staging AS",
        `        ${cleanIncSelect};`,
      ];
    } else {
      modeStagingLines = [
        "        IF _cortex_target_empty THEN",
        "          CREATE TEMP TABLE _cortex_refresh_staging AS",
        `          ${cleanFullSelect};`,
        "        ELSE",
        "          CREATE TEMP TABLE _cortex_refresh_staging AS",
        `          ${cleanIncSelect};`,
        "        END IF;",
      ];
    }

    return [
      "    BEGIN",
      `      DECLARE _cortex_probe_name STRING DEFAULT CONCAT('${probePrefixLit}', REPLACE(GENERATE_UUID(), '-', ''));`,
      ...(hasStructEvolution
        ? [
            "      DECLARE _cortex_tmp_evol_col STRING DEFAULT NULL;",
            "      DECLARE _cortex_orig_col_dropped BOOL DEFAULT FALSE;",
          ]
        : []),
      "      DECLARE _cortex_orig_err STRING DEFAULT NULL;",
      "      BEGIN",
      "        DECLARE _cortex_probe_cols ARRAY<STRUCT<column_name STRING, data_type STRING>>;",
      "        DECLARE _cortex_target_schema ARRAY<STRUCT<column_name STRING, data_type STRING>>;",
      "        DECLARE _cortex_target_cols ARRAY<STRING>;",
      "        DECLARE _cortex_added_cols ARRAY<STRUCT<column_name STRING, data_type STRING>>;",
      "        DECLARE _cortex_type_changes ARRAY<STRUCT<column_name STRING, old_type STRING, new_type STRING>>;",
      "        DECLARE _cortex_removed_cols ARRAY<STRING>;",
      ...(hasStructEvolution
        ? [
            "        DECLARE _cortex_struct_evolutions ARRAY<STRUCT<column_name STRING, new_type STRING, backfill_expr STRING>> DEFAULT [];",
          ]
        : []),
      "        DECLARE _cortex_col_list STRING;",
      ...(needsMerge
        ? [
            "        DECLARE _cortex_update_list STRING;",
            "        DECLARE _cortex_src_col_list STRING;",
          ]
        : []),
      ...modeStagingLines,
      "        EXECUTE IMMEDIATE FORMAT(",
      `          "CREATE TABLE \`${escapedQualPrefixFmt}.%s\` OPTIONS (expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)) AS SELECT * FROM _cortex_refresh_staging WHERE FALSE",`,
      "          _cortex_probe_name",
      "        );",
      "        SET _cortex_probe_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(STRUCT(column_name, data_type) ORDER BY ordinal_position), [])",
      `          FROM ${infoSchemaColumns}`,
      "          WHERE table_name = _cortex_probe_name",
      "        );",
      "        FOR _cortex_rec IN (",
      "          SELECT",
      "            e.column_name AS evol_col,",
      "            e.data_type AS evol_type,",
      "            IFNULL(e.description, '') AS evol_desc,",
      "            o.column_name AS existing_orig_col,",
      "            o.data_type AS existing_orig_type",
      `          FROM ${infoSchemaFieldPaths} AS e`,
      `          LEFT JOIN ${infoSchemaFieldPaths} AS o`,
      "            ON o.table_name = e.table_name",
      "           AND o.column_name = o.field_path",
      "           AND STARTS_WITH(IFNULL(e.description, ''), 'cortex_evol_backup_of:')",
      "           AND LOWER(o.column_name) = LOWER(SUBSTR(e.description, 23))",
      `          WHERE e.table_name = '${escapedTableLit}'`,
      "            AND e.column_name = e.field_path",
      "            AND STARTS_WITH(LOWER(e.column_name), '_cortex_evol_')",
      "          ORDER BY e.column_name",
      "        ) DO",
      "          IF NOT STARTS_WITH(_cortex_rec.evol_desc, 'cortex_evol_backup_of:')",
      "             OR NOT REGEXP_CONTAINS(SUBSTR(_cortex_rec.evol_desc, 23), r'^[A-Za-z_][A-Za-z0-9_]*$') THEN",
      "            RAISE USING MESSAGE = FORMAT(",
      '              "Unrecovered STRUCT evolution backup column `%s` without valid backup metadata found on target table; restore manually or run a full refresh (--vars=cortex_full_refresh=true).",',
      "              _cortex_rec.evol_col",
      "            );",
      "          ELSEIF _cortex_rec.existing_orig_col IS NOT NULL",
      "                 AND UPPER(_cortex_rec.existing_orig_type) != UPPER(_cortex_rec.evol_type) THEN",
      "            EXECUTE IMMEDIATE FORMAT(",
      `              "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
      "              _cortex_rec.evol_col",
      "            );",
      "          ELSE",
      "            IF _cortex_rec.existing_orig_col IS NULL THEN",
      "              EXECUTE IMMEDIATE FORMAT(",
      `                "ALTER TABLE ${escapedTargetFmt} ADD COLUMN \`%s\` %s",`,
      "                SUBSTR(_cortex_rec.evol_desc, 23),",
      "                _cortex_rec.evol_type",
      "              );",
      "            END IF;",
      "            IF NOT _cortex_target_empty THEN",
      "              IF STARTS_WITH(UPPER(_cortex_rec.evol_type), 'ARRAY<') THEN",
      "                EXECUTE IMMEDIATE FORMAT(",
      `                  "UPDATE ${escapedTargetFmt} T SET \`%s\` = IF(ARRAY_LENGTH(T.\`%s\`) > 0, T.\`%s\`, T.\`%s\`) WHERE ${escapedAllRowsWhereFmt}",`,
      "                  IFNULL(_cortex_rec.existing_orig_col, SUBSTR(_cortex_rec.evol_desc, 23)),",
      "                  _cortex_rec.evol_col,",
      "                  _cortex_rec.evol_col,",
      "                  IFNULL(_cortex_rec.existing_orig_col, SUBSTR(_cortex_rec.evol_desc, 23))",
      "                );",
      "              ELSE",
      "                EXECUTE IMMEDIATE FORMAT(",
      `                  "UPDATE ${escapedTargetFmt} T SET \`%s\` = COALESCE(T.\`%s\`, T.\`%s\`) WHERE ${escapedAllRowsWhereFmt}",`,
      "                  IFNULL(_cortex_rec.existing_orig_col, SUBSTR(_cortex_rec.evol_desc, 23)),",
      "                  _cortex_rec.evol_col,",
      "                  IFNULL(_cortex_rec.existing_orig_col, SUBSTR(_cortex_rec.evol_desc, 23))",
      "                );",
      "              END IF;",
      "            END IF;",
      "            EXECUTE IMMEDIATE FORMAT(",
      `              "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
      "              _cortex_rec.evol_col",
      "            );",
      "          END IF;",
      "        END FOR;",
      "        SET _cortex_target_schema = (",
      "          SELECT IFNULL(ARRAY_AGG(STRUCT(column_name, data_type) ORDER BY ordinal_position), [])",
      `          FROM ${infoSchemaColumns}`,
      `          WHERE table_name = '${escapedTableLit}'`,
      "            AND NOT STARTS_WITH(LOWER(column_name), '_cortex_evol_')",
      "        );",
      "        SET _cortex_target_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(LOWER(t.column_name)), [])",
      "          FROM UNNEST(_cortex_target_schema) AS t",
      "        );",
      "        IF ARRAY_LENGTH(_cortex_probe_cols) = 0 THEN",
      '          RAISE USING MESSAGE = "Schema probe returned zero columns; aborting refresh to preserve target schema.";',
      "        END IF;",
      "        SET _cortex_added_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(c), [])",
      "          FROM UNNEST(_cortex_probe_cols) AS c",
      "          WHERE LOWER(c.column_name) NOT IN UNNEST(_cortex_target_cols)",
      "        );",
      "        SET _cortex_type_changes = (",
      "          SELECT IFNULL(ARRAY_AGG(STRUCT(t.column_name, t.data_type AS old_type, p.data_type AS new_type)), [])",
      "          FROM UNNEST(_cortex_target_schema) AS t",
      "          JOIN UNNEST(_cortex_probe_cols) AS p",
      "            ON LOWER(t.column_name) = LOWER(p.column_name)",
      "          WHERE UPPER(t.data_type) != UPPER(p.data_type)",
      "        );",
      "        SET _cortex_removed_cols = (",
      "          SELECT IFNULL(ARRAY_AGG(t.column_name), [])",
      "          FROM UNNEST(_cortex_target_schema) AS t",
      "          WHERE LOWER(t.column_name) NOT IN (SELECT LOWER(c.column_name) FROM UNNEST(_cortex_probe_cols) AS c)",
      "        );",
      ...schemaEvolutionPreRlsLines.map(l => `  ${l}`),
      "        EXECUTE IMMEDIATE FORMAT(",
      `          "DROP TABLE IF EXISTS \`${escapedQualPrefixFmt}.%s\`",`,
      "          _cortex_probe_name",
      "        );",
      ...securityPostOps.map(stmt => `        ${stmt}`),
      ...schemaEvolutionPostRlsLines.map(l => `  ${l}`),
      "        SET _cortex_col_list = (",
      '          SELECT STRING_AGG(FORMAT("`%s`", c.column_name), ", ")',
      "          FROM UNNEST(_cortex_probe_cols) AS c",
      ...ignoreTargetFilterLines.map(l => `  ${l}`),
      "        );",
      "        IF _cortex_col_list IS NULL OR _cortex_col_list = '' THEN",
      '          RAISE USING MESSAGE = "No matching columns between incremental query and target table.";',
      "        END IF;",
      ...modeDmlLines.map(l => `  ${l}`),
      "        DROP TABLE IF EXISTS _cortex_refresh_staging;",
      "      EXCEPTION WHEN ERROR THEN",
      "        SET _cortex_orig_err = @@error.message;",
      "        BEGIN",
      "          EXECUTE IMMEDIATE FORMAT(",
      `            "DROP TABLE IF EXISTS \`${escapedQualPrefixFmt}.%s\`",`,
      "            _cortex_probe_name",
      "          );",
      "        EXCEPTION WHEN ERROR THEN",
      "          SELECT 1;",
      "        END;",
      ...(hasStructEvolution
        ? [
            "        IF _cortex_tmp_evol_col IS NOT NULL THEN",
            "          IF NOT _cortex_orig_col_dropped THEN",
            "            BEGIN",
            "              EXECUTE IMMEDIATE FORMAT(",
            `                "ALTER TABLE ${escapedTargetFmt} DROP COLUMN IF EXISTS \`%s\`",`,
            "                _cortex_tmp_evol_col",
            "              );",
            "            EXCEPTION WHEN ERROR THEN",
            "              SELECT 1;",
            "            END;",
            "          ELSE",
            "            SET _cortex_orig_err = CONCAT(",
            "              _cortex_orig_err,",
            '              " (recovery backup column `",',
            "              _cortex_tmp_evol_col,",
            '              "` preserved on target table)"',
            "            );",
            "          END IF;",
            "        END IF;",
          ]
        : []),
      "        DROP TABLE IF EXISTS _cortex_refresh_staging;",
      "        RAISE USING MESSAGE = _cortex_orig_err;",
      "      END;",
      "    END;",
    ];
  };

  const buildBranchOpsLines = (fullOps, incOps, indent, isPost) => {
    if (fullOps.length === 0 && incOps.length === 0) {
      return [];
    }
    if (JSON.stringify(fullOps) === JSON.stringify(incOps)) {
      return isPost ? formatPostOpsLines(incOps, indent) : incOps.map(s => `${indent}${s}`);
    }
    const branch = [`${indent}IF _cortex_target_empty THEN`];
    if (fullOps.length > 0) {
      branch.push(
        ...(isPost ? formatPostOpsLines(fullOps, `${indent}  `) : fullOps.map(s => `${indent}  ${s}`))
      );
    } else {
      branch.push(`${indent}  -- No full-refresh ops.`);
    }
    branch.push(`${indent}ELSE`);
    if (incOps.length > 0) {
      branch.push(
        ...(isPost ? formatPostOpsLines(incOps, `${indent}  `) : incOps.map(s => `${indent}  ${s}`))
      );
    } else {
      branch.push(`${indent}  -- No incremental ops.`);
    }
    branch.push(`${indent}END IF;`);
    return branch;
  };

  const preOpsDiffer = JSON.stringify(fullPreOps) !== JSON.stringify(incPreOps);
  const splitDay2ForPreDeclare =
    preOpsDiffer && (opsContainDeclare(fullPreOps) || opsContainDeclare(incPreOps));

  const wrapModeDay2WithOps = (mode, preOps, postOps) => {
    const inner = buildInnerDay2Lines(mode);
    if (preOps.length === 0 && postOps.length === 0) {
      return inner;
    }
    return [
      "    BEGIN",
      ...preOps.map(s => `      ${s}`),
      ...inner.map(l => `  ${l}`),
      ...formatPostOpsLines(postOps, "      "),
      "    END;",
    ];
  };

  const day2PreOpsLines = splitDay2ForPreDeclare
    ? []
    : buildBranchOpsLines(fullPreOps, incPreOps, "      ", false);
  const day2PostOpsLines = splitDay2ForPreDeclare
    ? []
    : buildBranchOpsLines(fullPostOps, incPostOps, "      ", true);
  const sharedInnerDay2Lines = splitDay2ForPreDeclare ? [] : buildInnerDay2Lines("both");
  const day2BranchLines =
    day2PreOpsLines.length > 0 || day2PostOpsLines.length > 0
      ? [
          "    BEGIN",
          ...day2PreOpsLines,
          ...sharedInnerDay2Lines.map(l => `  ${l}`),
          ...day2PostOpsLines,
          "    END;",
        ]
      : sharedInnerDay2Lines;

  const targetExistenceLines = buildTargetExistenceCheckLines(
    infoSchemaTables,
    escapedTableLit,
    targetTableExpr,
    "  "
  );
  const mainScriptBlock = [
    "BEGIN",
    ...targetExistenceLines.slice(0, 2),
    "  DECLARE _cortex_target_empty BOOL DEFAULT FALSE;",
    ...targetExistenceLines.slice(2),
    "  IF _cortex_target_exists THEN",
    "    SET _cortex_target_empty = (",
    "      SELECT COALESCE(SUM(total_rows), 0) = 0",
    `      FROM ${infoSchemaPartitions}`,
    `      WHERE table_name = '${escapedTableLit}'`,
    "    );",
    "  END IF;",
    "  IF NOT _cortex_target_exists THEN",
    ...coldStartLines,
    ...(splitDay2ForPreDeclare
      ? [
          "  ELSEIF _cortex_target_empty THEN",
          ...wrapModeDay2WithOps("empty", fullPreOps, fullPostOps),
          "  ELSE",
          ...wrapModeDay2WithOps("incremental", incPreOps, incPostOps),
        ]
      : ["  ELSE", ...day2BranchLines]),
    "  END IF;",
    "END;",
  ].join("\n");

  const rawLabels =
    (config && config.bigquery && config.bigquery.labels) || (config && config.labels) || {};
  const alterOptionsSql = buildAlterTableMetadataAndTagsSql(targetTableExpr, {
    tableDescription: config && config.description,
    labels: rawLabels,
    columnDescriptions: config && config.columns,
    bigquery: bqConfig,
  });

  return [mainScriptBlock, alterOptionsSql].filter(Boolean).join("\n\n");
}

/**
 * Shared internal builder that adapts a Dataform `publish()` call into `operate(name).hasOutput(true)`
 * while preserving `.query()`, `.preOps()`, `.postOps()`, `OperationContext.incremental()`, and
 * deduplicated dependency registration.
 *
 * All action metadata (`columns`, `database`, `schema`, `description`, `disabled`, `tags`,
 * `dependencies`, `hasOutput`) is passed once via `opConfig` so `@dataform/core`
 * `Operation.verifyConfig()` converts legacy `{ col: desc | { description, bigqueryPolicyTags } }`
 * maps into `ColumnDescriptor[]` protos without throwing or duplicating dependencies.
 *
 * @param {string} name Action/table name.
 * @param {!Object} config Publish configuration with `security`.
 * @param {!Function} cortexOperate Dataform `operate` function.
 * @param {!Function} buildQueriesFn Callback building the final SQL script.
 * @returns {!Object} Fluent action adapter.
 */
function createBaseGovernedOperateAdapter(name, config, cortexOperate, buildQueriesFn) {
  const targetName =
    config && typeof config.name === "string" && config.name.trim() ? config.name.trim() : name;
  const updatedColumns = applyColumnPolicyTags(config && config.columns, config && config.security);
  const hasColumns =
    Boolean(updatedColumns) &&
    typeof updatedColumns === "object" &&
    !Array.isArray(updatedColumns) &&
    Object.keys(updatedColumns).length > 0;
  const opConfig = {
    type: "operations",
    hasOutput: true,
    name: targetName,
  };
  if (config.database) {
    opConfig.database = config.database;
  }
  if (config.schema) {
    opConfig.schema = config.schema;
  }
  if (config.description) {
    opConfig.description = config.description;
  }
  if (hasColumns) {
    opConfig.columns = updatedColumns;
  }
  if (typeof config.disabled === "boolean") {
    opConfig.disabled = config.disabled;
  }
  if (Array.isArray(config.tags) && config.tags.length > 0) {
    opConfig.tags = [...config.tags];
  }
  if (Array.isArray(config.dependencies) && config.dependencies.length > 0) {
    opConfig.dependencies = [...config.dependencies];
  }

  const op = cortexOperate(targetName, opConfig);
  if (op && typeof op.hasOutput === "function") {
    op.hasOutput(true);
  }

  let queryFn = typeof config.query === "function" ? config.query : null;
  const preOpsFns = [];
  const postOpsFns = [];

  const resolveSelfRef = ctx => {
    if (ctx && typeof ctx.self === "function") {
      return ctx.self();
    }
    if (ctx && typeof ctx.resolve === "function") {
      return ctx.resolve(targetName);
    }
    if (config.database && config.schema) {
      return `\`${config.database}.${config.schema}.${targetName}\``;
    }
    return config.schema ? `\`${config.schema}.${targetName}\`` : `\`${targetName}\``;
  };

  const flattenOps = (fns, ctx) => {
    const out = [];
    for (const fn of fns) {
      const val = typeof fn === "function" ? fn(ctx) : fn;
      if (Array.isArray(val)) {
        for (const item of val) {
          const stmt = ensureSqlStatementTerminator(item);
          if (stmt) {
            out.push(stmt);
          }
        }
      } else {
        const stmt = ensureSqlStatementTerminator(val);
        if (stmt) {
          out.push(stmt);
        }
      }
    }
    return out;
  };

  const wrapOperationContext = (ctx, isIncremental, refCache) => {
    if (!ctx || typeof ctx !== "object") {
      return {
        incremental: () => Boolean(isIncremental),
        when: (cond, trueCase, falseCase = "") => (cond ? trueCase : falseCase),
      };
    }
    const wrapped = Object.create(ctx);
    wrapped.incremental = () => Boolean(isIncremental);
    if (typeof wrapped.when !== "function") {
      wrapped.when = (cond, trueCase, falseCase = "") => (cond ? trueCase : falseCase);
    }
    if (refCache && typeof ctx.ref === "function") {
      wrapped.ref = (...args) => {
        const key = JSON.stringify(args);
        if (refCache.has(key)) {
          return refCache.get(key);
        }
        const resolved = ctx.ref(...args);
        refCache.set(key, resolved);
        return resolved;
      };
    }
    return wrapped;
  };

  const bindQueries = () => {
    if (!op || typeof op.queries !== "function") {
      return;
    }
    op.queries(ctx =>
      buildQueriesFn({
        ctx,
        targetName,
        queryFn,
        preOpsFns,
        postOpsFns,
        resolveSelfRef,
        flattenOps,
        wrapOperationContext,
      })
    );
  };

  if (queryFn) {
    bindQueries();
  }

  op.query = fn => {
    queryFn = typeof fn === "function" ? fn : () => fn;
    bindQueries();
    return op;
  };
  op.preOps = fn => {
    preOpsFns.push(fn);
    bindQueries();
    return op;
  };
  op.postOps = fn => {
    postOpsFns.push(fn);
    bindQueries();
    return op;
  };

  return op;
}

/**
 * Creates a Dataform `publish()`-compatible action adapter around `operate(name).hasOutput(true)`
 * for RLS/CLS-governed `type: "table"` models so refreshes execute transactionally without a
 * fail-open window.
 *
 * @param {string} name Action/table name.
 * @param {!Object} config Publish configuration with `security`.
 * @param {!Function} cortexOperate Dataform `operate` function.
 * @returns {!Object} Fluent action adapter supporting `.query()`, `.preOps()`, `.postOps()`, etc.
 */
function createRlsTableOperateAdapter(name, config, cortexOperate) {
  return createBaseGovernedOperateAdapter(
    name,
    config,
    cortexOperate,
    ({ ctx, queryFn, preOpsFns, postOpsFns, resolveSelfRef, flattenOps, wrapOperationContext }) => {
      const refCache = new Map();
      const wrappedCtx = wrapOperationContext(ctx, false, refCache);
      const targetExpr = resolveSelfRef(wrappedCtx);
      const selectSql = queryFn ? queryFn(wrappedCtx) : "";
      const preSqls = flattenOps(preOpsFns, wrappedCtx);
      const postSqls = flattenOps(postOpsFns, wrappedCtx);
      return buildZeroFailOpenTableRefreshSql(
        targetExpr,
        selectSql,
        config,
        wrappedCtx,
        preSqls,
        postSqls
      );
    }
  );
}

/**
 * Creates a Dataform `publish()`-compatible action adapter around `operate(name).hasOutput(true)`
 * for RLS/CLS-governed `type: "incremental"` models so Day-0 cold-start and full-refresh runs
 * never drop Row Access Policies or column policy tags via `CREATE OR REPLACE TABLE`.
 *
 * Passing one-off `--vars='cortex_full_refresh=<table>;<table2>'` (quote `;`, `|`, or whitespace
 * separators in the shell; or `--vars=cortex_full_refresh=true`) triggers a
 * zero-fail-open full rebuild from the `ctx.incremental() === false` query (purging hard-deleted
 * rows and dropping removed columns while keeping RLS policies and policy tags attached).
 *
 * @param {string} name Action/table name.
 * @param {!Object} config Publish configuration with `security`.
 * @param {!Function} cortexOperate Dataform `operate` function.
 * @returns {!Object} Fluent action adapter supporting `.query()`, `.preOps()`, `.postOps()`, etc.
 */
function createGovernedIncrementalOperateAdapter(name, config, cortexOperate) {
  return createBaseGovernedOperateAdapter(
    name,
    config,
    cortexOperate,
    ({
      ctx,
      targetName,
      queryFn,
      preOpsFns,
      postOpsFns,
      resolveSelfRef,
      flattenOps,
      wrapOperationContext,
    }) => {
      const refCache = new Map();
      const fullCtx = wrapOperationContext(ctx, false, refCache);
      const targetExpr = resolveSelfRef(fullCtx);
      const fullSelectSql = queryFn ? queryFn(fullCtx) : "";
      const fullPreSqls = flattenOps(preOpsFns, fullCtx);
      const fullPostSqls = flattenOps(postOpsFns, fullCtx);
      if (shouldForceGovernedFullRefresh(name, targetName, config)) {
        return buildZeroFailOpenTableRefreshSql(
          targetExpr,
          fullSelectSql,
          config,
          fullCtx,
          fullPreSqls,
          fullPostSqls
        );
      }
      const incCtx = wrapOperationContext(ctx, true, refCache);
      const incSelectSql = queryFn ? queryFn(incCtx) : "";
      const incPreSqls = flattenOps(preOpsFns, incCtx);
      const incPostSqls = flattenOps(postOpsFns, incCtx);
      return buildZeroFailOpenIncrementalRefreshSql(
        targetExpr,
        fullSelectSql,
        incSelectSql,
        config,
        fullCtx,
        { full: fullPreSqls, inc: incPreSqls },
        { full: fullPostSqls, inc: incPostSqls }
      );
    }
  );
}

/**
 * Attaches Row-Level Security `.postOps()` DDL to a published Dataform action while
 * preserving any subsequent `.postOps()` calls made by the definition file.
 *
 * @param {!Object} action The gated Dataform action returned by `publish()`.
 * @param {string} name Table/action name.
 * @param {!Object} config The Dataform publish configuration object.
 */
function attachSecurityPostOps(action, name, config) {
  if (!action || typeof action.postOps !== "function" || !config || !config.security) {
    return;
  }
  const security = config.security;
  const needsPostOps =
    security.enabled === false ||
    (Array.isArray(security.rowAccessPolicies) && security.rowAccessPolicies.length > 0) ||
    (Array.isArray(security.droppedRowAccessPolicies) &&
      security.droppedRowAccessPolicies.length > 0);

  if (!needsPostOps) {
    return;
  }

  const targetName =
    config && typeof config.name === "string" && config.name.trim() ? config.name.trim() : name;
  const originalPostOps = action.postOps.bind(action);
  const userPostOpsFns = [];

  originalPostOps(ctx => {
    const targetExpr =
      ctx && typeof ctx.self === "function"
        ? ctx.self()
        : config.schema
          ? `\`${config.schema}\`.\`${targetName}\``
          : `\`${targetName}\``;
    const secStatements = buildSecurityPostOpsStatements(
      targetExpr,
      security,
      config.columns,
      ctx
    );
    const userStatements = [];
    for (const userFn of userPostOpsFns) {
      const res = typeof userFn === "function" ? userFn(ctx) : userFn;
      if (Array.isArray(res)) {
        for (const item of res) {
          const stmt = ensureSqlStatementTerminator(item);
          if (stmt) {
            userStatements.push(stmt);
          }
        }
      } else {
        const stmt = ensureSqlStatementTerminator(res);
        if (stmt) {
          userStatements.push(stmt);
        }
      }
    }
    return [...secStatements.map(ensureSqlStatementTerminator), ...userStatements].filter(Boolean);
  });

  action.postOps = userFn => {
    userPostOpsFns.push(userFn);
    return action;
  };
}

/**
 * Builds the pre-DML Day-2 governance and additive schema sync block for foundation scripts
 * (`operate()`-based tables with explicit `columns` and optional `column_types`).
 *
 * All `DECLARE` statements are placed at the start of the `BEGIN` block, legacy `VIEW` /
 * `MATERIALIZED VIEW` objects are dropped before cold start, new columns are added via
 * `INFORMATION_SCHEMA.COLUMNS` diff, active Row Access Policies execute BEFORE any `MERGE` or
 * `DELETE + INSERT`, and removed non-key columns are dropped only when `onSchemaChange` is
 * explicitly `"SYNCHRONIZE"` (after obsolete RLS policies drop).
 *
 * @param {string} targetTableExpr Fully-qualified target table SQL expression.
 * @param {!Object} opts Options `{ columns, keys, columnTypes, onSchemaChange, securityPostOpsSql }`.
 * @returns {string} Procedural `BEGIN ... END;\n\n` block or `""`.
 */
function buildFoundationDay2GovernanceSql(targetTableExpr, opts) {
  const options = opts || {};
  const columns = Array.isArray(options.columns) ? options.columns : [];
  const keys = Array.isArray(options.keys) ? options.keys : [];
  const columnTypes =
    options.columnTypes && typeof options.columnTypes === "object" ? options.columnTypes : null;
  const securityPostOpsSql = String(options.securityPostOpsSql || "").trim();
  const onSchemaChange = String(options.onSchemaChange || "EXTEND")
    .trim()
    .toUpperCase();

  const colTypeStructs = [];
  const staticAdds = [];
  if (columnTypes && columns.length > 0) {
    for (const col of columns) {
      const rawType =
        columnTypes[col] ||
        columnTypes[String(col).toUpperCase()] ||
        columnTypes[String(col).toLowerCase()];
      if (!rawType) {
        continue;
      }
      assertSafeIdentifier(col, "foundation column name");
      const safeType = String(rawType).trim();
      if (!/^[A-Za-z0-9_<>,()\s]+$/.test(safeType)) {
        throw new Error(`Unsafe BigQuery column data type for '${col}': '${safeType}'`);
      }
      colTypeStructs.push(
        `STRUCT('${escapeSingleQuotedLiteral(col)}' AS col_name, '${escapeSingleQuotedLiteral(safeType)}' AS col_type)`
      );
      staticAdds.push(`ADD COLUMN IF NOT EXISTS \`${col}\` ${safeType}`);
    }
  }

  const canSyncDrop = onSchemaChange === "SYNCHRONIZE" && columns.length > keys.length;
  const parsedTarget = parseTargetTableParts(targetTableExpr, {});

  if (!parsedTarget.schema || !parsedTarget.table) {
    const fallbackLines = [];
    if (staticAdds.length > 0) {
      fallbackLines.push(`  ALTER TABLE ${targetTableExpr}\n    ${staticAdds.join(",\n    ")};`);
    }
    if (securityPostOpsSql) {
      fallbackLines.push(...securityPostOpsSql.split("\n").map(line => `  ${line}`));
    }
    if (fallbackLines.length === 0) {
      return "";
    }
    return [
      "BEGIN",
      ...fallbackLines,
      "EXCEPTION WHEN ERROR THEN",
      "  IF @@error.message NOT LIKE '%Not found: Table%' THEN",
      "    RAISE USING MESSAGE = @@error.message;",
      "  END IF;",
      "END;\n\n",
    ].join("\n");
  }

  if (colTypeStructs.length === 0 && !securityPostOpsSql && !canSyncDrop) {
    return "";
  }

  const qualPrefix = parsedTarget.database
    ? `${parsedTarget.database}.${parsedTarget.schema}`
    : parsedTarget.schema;
  const escapedTable = escapeSingleQuotedLiteral(parsedTarget.table);
  const escapedTargetFmt = escapeFormatTemplateLiteral(targetTableExpr);
  const retainedLowerJson = JSON.stringify([
    ...new Set([
      ...columns.map(c => String(c).toLowerCase()),
      ...keys.map(k => String(k).toLowerCase()),
    ]),
  ]);

  const declareLines = ["  DECLARE _fnd_target_type STRING DEFAULT NULL;"];
  if (colTypeStructs.length > 0) {
    declareLines.push("  DECLARE _fnd_existing_cols ARRAY<STRING>;");
    declareLines.push("  DECLARE _fnd_add_ddl STRING;");
  }
  if (canSyncDrop) {
    declareLines.push("  DECLARE _fnd_removed_cols ARRAY<STRING>;");
  }

  const bodyLines = [
    "  SET _fnd_target_type = (",
    "    SELECT table_type",
    `    FROM \`${qualPrefix}.INFORMATION_SCHEMA.TABLES\``,
    `    WHERE table_name = '${escapedTable}'`,
    "    LIMIT 1",
    "  );",
    "  IF _fnd_target_type = 'VIEW' THEN",
    `    DROP VIEW IF EXISTS ${targetTableExpr};`,
    "  ELSEIF _fnd_target_type = 'MATERIALIZED VIEW' THEN",
    `    DROP MATERIALIZED VIEW IF EXISTS ${targetTableExpr};`,
    "  ELSEIF _fnd_target_type IS NOT NULL THEN",
  ];

  if (colTypeStructs.length > 0) {
    bodyLines.push(
      "    SET _fnd_existing_cols = (",
      "      SELECT IFNULL(ARRAY_AGG(LOWER(column_name)), [])",
      `      FROM \`${qualPrefix}.INFORMATION_SCHEMA.COLUMNS\``,
      `      WHERE table_name = '${escapedTable}'`,
      "    );",
      "    SET _fnd_add_ddl = (",
      '      SELECT STRING_AGG(FORMAT("ADD COLUMN IF NOT EXISTS `%s` %s", c.col_name, c.col_type), ", ")',
      `      FROM UNNEST([${colTypeStructs.join(", ")}]) AS c`,
      "      WHERE LOWER(c.col_name) NOT IN UNNEST(_fnd_existing_cols)",
      "    );",
      "    IF _fnd_add_ddl IS NOT NULL AND _fnd_add_ddl != '' THEN",
      `      EXECUTE IMMEDIATE "ALTER TABLE ${escapedTargetFmt} " || _fnd_add_ddl;`,
      "    END IF;"
    );
  }

  if (securityPostOpsSql) {
    bodyLines.push(...securityPostOpsSql.split("\n").map(line => `    ${line}`));
  }

  if (canSyncDrop) {
    bodyLines.push(
      "    SET _fnd_removed_cols = (",
      "      SELECT IFNULL(ARRAY_AGG(column_name), [])",
      `      FROM \`${qualPrefix}.INFORMATION_SCHEMA.COLUMNS\``,
      `      WHERE table_name = '${escapedTable}'`,
      `        AND LOWER(column_name) NOT IN UNNEST(${retainedLowerJson})`,
      "    );",
      "    IF ARRAY_LENGTH(_fnd_removed_cols) > 0 THEN",
      "      EXECUTE IMMEDIATE (",
      `        "ALTER TABLE ${escapedTargetFmt} " ||`,
      '        (SELECT STRING_AGG(FORMAT("DROP COLUMN IF EXISTS `%s`", col), ", ") FROM UNNEST(_fnd_removed_cols) AS col)',
      "      );",
      "    END IF;"
    );
  }

  bodyLines.push("  END IF;");
  return ["BEGIN", ...declareLines, ...bodyLines, "END;\n\n"].join("\n");
}

module.exports = {
  SAFE_IDENTIFIER_RE,
  assertSafeIdentifier,
  ensureSqlStatementTerminator,
  normalizeEmbeddedSelectSql,
  escapeTripleQuotedString,
  hasActiveRls,
  hasActiveCls,
  hasActiveGovernance,
  hasSecurityConfig,
  applyColumnPolicyTags,
  resolvePredicateRefs,
  parseTargetTableParts,
  extractPartitionFilterColumn,
  buildDeleteAllRowsSql,
  buildFoundationDay2GovernanceSql,
  shouldForceGovernedFullRefresh,
  buildRowAccessPolicyDdl,
  buildDropRowAccessPolicyDdl,
  buildDropAllRowAccessPoliciesDdl,
  buildSecurityPostOpsStatements,
  buildAlterTableMetadataAndTagsSql,
  buildZeroFailOpenTableRefreshSql,
  buildZeroFailOpenIncrementalRefreshSql,
  createRlsTableOperateAdapter,
  createGovernedIncrementalOperateAdapter,
  attachSecurityPostOps,
};
