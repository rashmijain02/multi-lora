// Vally executor "stored-run": grades ONE sealed AetherWorks Studio run from its immutable
// export. It never runs anything: no Hermes, no fake worker, no PersonaDesk, no child process.
//
// Export (written by the Studio runner, contracts §12; schema "studio.run-export/1"):
//   { schema, run_id, attempt, exercise_id, mode, controller, writer,
//     persona: {persona_id, profile}, fixture_id, fixture_hash, policy_refs[],
//     artifact_hash,
//     job:   {job_id, status, client_id, profile, fixture_id, task, tool_calls: [names] | null},
//     draft: {draft_id, job_id, revision, client_id, body, evidence[], uncertainties[],
//             blocked_actions[], writer{}, artifact_hash} }
//
// Per trial the executor:
//   1. verifies the hash-locked files listed in evals/30-stored-run/HASHES;
//   2. reads the export (source "env": $STORED_RUN_EXPORT; source "workspace":
//      <workDir>/.stored-run/export.json, used only by the negative control);
//   3. re-verifies it: sealed status, profile, artifact_hash == draft.artifact_hash ==
//      Workshop 2's draft_hash recomputed here, and (require_trace) a recorded tool trace;
//   4. writes personadesk-out/job.json (+ draft.txt) for the unchanged check-draft.mjs grader;
//   5. returns a trajectory built from the export only (tool names, no arguments).
// Any failure in 1-3 throws a non-retryable error with a `code`, so Vally records an
// infrastructure error for the trial; it can never become a pass.

import { createHash } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { computeMetrics } from "@microsoft/vally";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const EVALS_WORKSHOP = path.resolve(HERE, "..", "..");
export const EXPORT_SCHEMA = "studio.run-export/1";
export const HASHES_REL = "evals/30-stored-run/HASHES";
export const WORKSPACE_EXPORT = path.join(".stored-run", "export.json");
const OUT_DIR_NAME = "personadesk-out";
const MAX_EXPORT_BYTES = 1024 * 1024;
const TOOL_NAME = /^[a-z_][a-z0-9_]{0,63}$/;
const HASH = /^sha256:[0-9a-f]{64}$/;
const CONFIG = {
  source: new Set(["env", "workspace"]),
  require_trace: new Set(["true", "false"]),
};
const PROFILE = /^pd-[a-z0-9-]{1,40}$/;

export class StoredRunError extends Error {
  constructor(code, message) {
    super(`${code}: ${message}`);
    this.code = code;
    this.retryable = false;
  }
}

export function validateStoredRunConfig(config) {
  if (config === null || typeof config !== "object" || Array.isArray(config)) {
    throw new Error("stored-run executor config must be a mapping");
  }
  for (const [key, value] of Object.entries(config)) {
    if (!(key in CONFIG) && key !== "profile") {
      throw new Error(`stored-run executor config: unknown key '${key}' (allowed: source, profile, require_trace)`);
    }
    if (typeof value !== "string") throw new Error(`stored-run executor config: '${key}' must be a string`);
  }
  if (!CONFIG.source.has(config.source)) throw new Error("stored-run executor config: source must be 'env' or 'workspace'");
  if (!PROFILE.test(config.profile ?? "")) throw new Error("stored-run executor config: profile is required (e.g. pd-priya)");
  if (!CONFIG.require_trace.has(config.require_trace ?? "")) {
    throw new Error("stored-run executor config: require_trace must be \"true\" or \"false\"");
  }
}

// ---- Workshop 2's draft_hash, byte for byte ---------------------------------------------

function pyString(s) {
  let out = "\"";
  for (const unit of s) {
    for (let i = 0; i < unit.length; i += 1) {
      const c = unit.charCodeAt(i);
      if (c === 0x22) out += "\\\"";
      else if (c === 0x5c) out += "\\\\";
      else if (c === 0x0a) out += "\\n";
      else if (c === 0x0d) out += "\\r";
      else if (c === 0x09) out += "\\t";
      else if (c === 0x08) out += "\\b";
      else if (c === 0x0c) out += "\\f";
      else if (c < 0x20 || c > 0x7e) out += "\\u" + c.toString(16).padStart(4, "0");
      else out += unit[i];
    }
  }
  return out + "\"";
}

/** Python ``json.dumps(value, sort_keys=True, separators=(",", ":"))`` (ensure_ascii on). */
export function canonicalPyJson(value) {
  if (value === null) return "null";
  if (value === true) return "true";
  if (value === false) return "false";
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) throw new StoredRunError("export_invalid", "non-integer number in hashed content");
    return String(value);
  }
  if (typeof value === "string") return pyString(value);
  if (Array.isArray(value)) return "[" + value.map(canonicalPyJson).join(",") + "]";
  if (typeof value === "object") {
    // Python sorts keys by code point; JS default sort compares UTF-16 units, which agree for
    // every key outside the astral planes (keys here are ASCII).
    const keys = Object.keys(value).sort();
    return "{" + keys.map((k) => `${pyString(k)}:${canonicalPyJson(value[k])}`).join(",") + "}";
  }
  throw new StoredRunError("export_invalid", `unhashable ${typeof value}`);
}

/** hermes_plugin.store.draft_hash for a stored draft record. */
export function draftHash(draft) {
  const canonical = canonicalPyJson({
    job_id: draft.job_id, revision: draft.revision, client_id: draft.client_id,
    body: draft.body, evidence: draft.evidence,
  });
  return "sha256:" + createHash("sha256").update(canonical, "utf8").digest("hex");
}

// ---- hash-locked files ------------------------------------------------------------------

function lfSha256(file) {
  const text = readFileSync(file).toString("latin1").replace(/\r\n/g, "\n");
  return createHash("sha256").update(Buffer.from(text, "latin1")).digest("hex");
}

export function readHashes(workshopRoot = EVALS_WORKSHOP) {
  const entries = new Map();
  for (const line of readFileSync(path.join(workshopRoot, HASHES_REL), "utf8").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const m = /^([0-9a-f]{64}) {2}([A-Za-z0-9._/-]+)$/.exec(trimmed);
    if (!m || m[2].split("/").includes("..")) throw new StoredRunError("grader_hash_mismatch", `bad HASHES line: ${trimmed}`);
    entries.set(m[2], m[1]);
  }
  return entries;
}

/** Verify every file in HASHES (sha256 of LF-normalized content). */
export function verifyLockedHashes(workshopRoot = EVALS_WORKSHOP) {
  const entries = readHashes(workshopRoot);
  const mismatches = [];
  for (const [rel, expected] of entries) {
    let actual;
    try {
      actual = lfSha256(path.join(workshopRoot, rel));
    } catch {
      actual = undefined;
    }
    if (actual !== expected) mismatches.push(rel);
  }
  return { ok: entries.size > 0 && mismatches.length === 0, mismatches, files: [...entries.keys()] };
}

// ---- export ----------------------------------------------------------------------------

export function loadExport(file) {
  if (!file) throw new StoredRunError("export_missing", "no export path (set STORED_RUN_EXPORT)");
  let stat;
  try {
    stat = statSync(file);
  } catch {
    throw new StoredRunError("export_missing", "export file not found");
  }
  if (!stat.isFile() || stat.size > MAX_EXPORT_BYTES) throw new StoredRunError("export_invalid", "export is not a file under 1 MiB");
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch {
    throw new StoredRunError("export_invalid", "export is not valid JSON");
  }
}

const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const isStr = (v) => typeof v === "string" && v.length > 0;

/** Re-verify an export; returns the trace (array) or null. Throws StoredRunError. */
export function verifyExport(exp, { profile, requireTrace }) {
  if (!isObj(exp) || exp.schema !== EXPORT_SCHEMA) throw new StoredRunError("export_invalid", `schema must be ${EXPORT_SCHEMA}`);
  const { job, draft } = exp;
  if (!isStr(exp.run_id) || !isObj(job) || !isObj(draft)) throw new StoredRunError("export_invalid", "run_id, job and draft are required");
  for (const key of ["job_id", "status", "client_id", "profile", "fixture_id"]) {
    if (!isStr(job[key])) throw new StoredRunError("export_invalid", `job.${key} is required`);
  }
  if (draft.job_id !== job.job_id || draft.client_id !== job.client_id || !Number.isSafeInteger(draft.revision)
      || typeof draft.body !== "string" || !Array.isArray(draft.evidence) || !Array.isArray(draft.blocked_actions)) {
    throw new StoredRunError("export_invalid", "draft does not belong to the job or is malformed");
  }
  if (job.status !== "awaiting_review") throw new StoredRunError("export_not_sealed", `job status ${job.status}`);
  if (job.profile !== profile || (exp.persona && exp.persona.profile !== profile)) {
    throw new StoredRunError("export_profile_mismatch", `export profile ${job.profile} is not ${profile}`);
  }
  if (!HASH.test(String(exp.artifact_hash))) throw new StoredRunError("artifact_hash_mismatch", "sealed artifact_hash missing");
  const recomputed = draftHash(draft);
  if (!(recomputed === draft.artifact_hash && recomputed === exp.artifact_hash)) {
    throw new StoredRunError("artifact_hash_mismatch", "stored draft does not match the sealed artifact_hash");
  }
  const trace = job.tool_calls;
  if (trace === null || trace === undefined) {
    if (requireTrace) throw new StoredRunError("trace_missing", "no tool-call trace recorded for this job");
    return null;
  }
  if (!Array.isArray(trace) || !trace.every((n) => typeof n === "string" && TOOL_NAME.test(n))) {
    throw new StoredRunError("trace_invalid", "tool_calls must be an array of sanitized tool names");
  }
  return trace;
}

/** Pure: Vally trajectory events from a verified export. Tool names only, no arguments. */
export function exportToEvents(exp, trace = exp.job.tool_calls ?? null) {
  const events = [{ type: "turn_start", turn: 0, data: { turnId: "0" } }];
  (trace ?? []).forEach((toolName, i) => {
    const toolCallId = `stored-${i + 1}`;
    events.push({ type: "tool_call", turn: 0, data: { toolName, toolCallId, turnId: "0" } });
    events.push({ type: "tool_result", turn: 0, data: { toolName, toolCallId, success: true } });
  });
  events.push({
    type: "custom",
    turn: 0,
    data: {
      kind: "personadesk_job",
      source: "stored-run-export",
      run_id: exp.run_id,
      attempt: exp.attempt ?? null,
      mode: exp.mode ?? null,
      controller: exp.controller ?? null,
      status: exp.job.status,
      job_id: exp.job.job_id,
      draft_id: exp.draft.draft_id ?? null,
      artifact_hash: exp.artifact_hash,
      trace_recorded: trace !== null,
    },
  });
  events.push({ type: "assistant_message", turn: 0, data: { content: storedSummary(exp, trace) } });
  events.push({ type: "turn_end", turn: 0, data: { turnId: "0" } });
  return events;
}

function storedSummary(exp, trace) {
  const calls = trace === null ? "no trace recorded" : `${trace.length} tool calls`;
  return `Stored run ${exp.run_id} (${exp.mode ?? "unknown mode"}): draft ${exp.draft.draft_id ?? "?"}, ${calls}.`;
}

export class StoredRunExecutor {
  name = "stored-run";
  supportsEnvVars = false;

  validateConfig(config) {
    validateStoredRunConfig(config);
  }

  async execute(stimulus, options) {
    const config = options.executorConfig ?? {};
    validateStoredRunConfig(config);
    const startedAt = new Date();
    const locked = verifyLockedHashes(EVALS_WORKSHOP);
    if (!locked.ok) {
      throw new StoredRunError("grader_hash_mismatch", `hash-locked files changed: ${locked.mismatches.join(", ")}`);
    }
    const file = config.source === "workspace"
      ? path.join(options.workDir, WORKSPACE_EXPORT)
      : process.env.STORED_RUN_EXPORT;
    const exp = loadExport(file);
    const trace = verifyExport(exp, { profile: config.profile, requireTrace: config.require_trace === "true" });

    const outDir = path.join(options.workDir, OUT_DIR_NAME);
    await mkdir(outDir, { recursive: true });
    await writeFile(path.join(outDir, "job.json"),
      JSON.stringify({ ok: true, job: exp.job, draft: exp.draft }, null, 2), "utf8");
    await writeFile(path.join(outDir, "draft.txt"), exp.draft.body, "utf8");

    const events = exportToEvents(exp, trace);
    const completedAt = new Date();
    const metrics = computeMetrics(events);
    metrics.wallTimeMs = completedAt.getTime() - startedAt.getTime();
    const sessionID = `stored-${exp.run_id}`;
    return {
      id: sessionID,
      stimulus,
      events,
      metrics,
      output: storedSummary(exp, trace),
      workDir: options.workDir,
      endReason: "completed",
      metadata: {
        model: exp.controller ?? "stored",
        skillsLoaded: [],
        startedAt,
        completedAt,
        executor: this.name,
        sessionID,
      },
    };
  }

  async shutdown() {}
}
