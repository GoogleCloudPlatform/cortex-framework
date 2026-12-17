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
 * Shared BigQuery label validation, sanitization, and 63-character clamping helper.
 *
 * Implements deterministic 54-char prefix + "_" + 8-char SHA-256 hex digest clamping
 * for label values exceeding 63 characters in pure JavaScript (zero external or Node
 * built-in module dependencies so it executes inside Dataform's vm2 sandbox).
 */

const MAX_LABEL_VALUE_LENGTH = 63;
const MAX_LABELS_PER_RESOURCE = 64;
const LABEL_HASH_SUFFIX_LENGTH = 8;
const LABEL_KEY_RE = /^[a-z][a-z0-9_-]{0,62}$/;
const INVALID_LABEL_VALUE_CHARS_RE = /[^a-z0-9_-]/g;

const SHA256_K = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

function rotr(x, n) {
  return (x >>> n) | (x << (32 - n));
}

function utf8Bytes(str) {
  const bytes = [];
  for (let i = 0; i < str.length; i++) {
    let code = str.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < str.length) {
      const low = str.charCodeAt(i + 1);
      if (low >= 0xdc00 && low <= 0xdfff) {
        code = ((code - 0xd800) << 10) + (low - 0xdc00) + 0x10000;
        i++;
      }
    }
    if (code < 0x80) {
      bytes.push(code);
    } else if (code < 0x800) {
      bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
    } else if (code < 0x10000) {
      bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
    } else {
      bytes.push(
        0xf0 | (code >> 18),
        0x80 | ((code >> 12) & 0x3f),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f)
      );
    }
  }
  return bytes;
}

function sha256Hex(str) {
  const bytes = utf8Bytes(str);
  const bitLen = bytes.length * 8;
  bytes.push(0x80);
  while (bytes.length % 64 !== 56) {
    bytes.push(0x00);
  }
  const hiLen = Math.floor(bitLen / 0x100000000);
  const loLen = bitLen >>> 0;
  bytes.push(
    (hiLen >>> 24) & 0xff,
    (hiLen >>> 16) & 0xff,
    (hiLen >>> 8) & 0xff,
    hiLen & 0xff,
    (loLen >>> 24) & 0xff,
    (loLen >>> 16) & 0xff,
    (loLen >>> 8) & 0xff,
    loLen & 0xff
  );

  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;

  const w = new Array(64);
  for (let offset = 0; offset < bytes.length; offset += 64) {
    for (let i = 0; i < 16; i++) {
      const j = offset + i * 4;
      w[i] =
        ((bytes[j] << 24) | (bytes[j + 1] << 16) | (bytes[j + 2] << 8) | bytes[j + 3]) >>> 0;
    }
    for (let i = 16; i < 64; i++) {
      const s0 = (rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)) >>> 0;
      const s1 = (rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10)) >>> 0;
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }

    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;

    for (let i = 0; i < 64; i++) {
      const S1 = (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) >>> 0;
      const ch = ((e & f) ^ (~e & g)) >>> 0;
      const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) >>> 0;
      const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
      const temp2 = (S0 + maj) >>> 0;

      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }

    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }

  return [h0, h1, h2, h3, h4, h5, h6, h7]
    .map(word => word.toString(16).padStart(8, "0"))
    .join("");
}

/**
 * Validates that a BigQuery label key conforms to ^[a-z][a-z0-9_-]{0,62}$.
 * @param {string} key Candidate label key string.
 * @returns {string} The validated key string.
 */
function validateLabelKey(key) {
  const strKey = String(key);
  if (!LABEL_KEY_RE.test(strKey)) {
    throw new Error(
      `Invalid BigQuery label key '${strKey}': must be 1 to 63 characters, start with a ` +
        "lowercase letter, and contain only lowercase letters, digits, underscores, or hyphens."
    );
  }
  return strKey;
}

/**
 * Sanitizes and clamps a raw value to a valid BigQuery label value (^[a-z0-9_-]{0,63}$).
 * Values exceeding 63 characters are clamped to a 54-char prefix + "_" + 8-char SHA-256 hex suffix.
 * @param {*} rawValue Raw label value.
 * @returns {string} Sanitized BigQuery label value of at most 63 characters.
 */
function sanitizeLabelValue(rawValue) {
  const strValue = typeof rawValue === "string" ? rawValue : String(rawValue);
  const sanitized = strValue.toLowerCase().replace(INVALID_LABEL_VALUE_CHARS_RE, "_");
  if (sanitized.length <= MAX_LABEL_VALUE_LENGTH) {
    return sanitized;
  }
  const digest = sha256Hex(sanitized).slice(0, LABEL_HASH_SUFFIX_LENGTH);
  const prefixLen = MAX_LABEL_VALUE_LENGTH - LABEL_HASH_SUFFIX_LENGTH - 1;
  return `${sanitized.slice(0, prefixLen)}_${digest}`;
}

/**
 * Validates label keys and count, and sanitizes/clamps all label values to <= 63 characters.
 * @param {?Object} labels Raw key-value label dictionary.
 * @returns {!Object} New dictionary with validated keys and sanitized, 63-char-clamped string values.
 */
function sanitizeLabels(labels) {
  const sanitized = {};
  if (!labels || typeof labels !== "object" || Array.isArray(labels)) {
    return sanitized;
  }
  const entries = Object.entries(labels).filter(
    ([, rawValue]) => rawValue !== null && rawValue !== undefined
  );
  if (entries.length > MAX_LABELS_PER_RESOURCE) {
    throw new Error(
      `Too many BigQuery labels (${entries.length}): a resource may have at most ` +
        `${MAX_LABELS_PER_RESOURCE} labels.`
    );
  }
  for (const [key, rawValue] of entries) {
    const validKey = validateLabelKey(key);
    sanitized[validKey] = sanitizeLabelValue(rawValue);
  }
  return sanitized;
}

module.exports = {
  MAX_LABEL_VALUE_LENGTH,
  MAX_LABELS_PER_RESOURCE,
  LABEL_HASH_SUFFIX_LENGTH,
  sha256Hex,
  validateLabelKey,
  sanitizeLabelValue,
  sanitizeLabels,
};
