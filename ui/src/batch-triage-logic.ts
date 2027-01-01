export type JsonObject = Record<string, unknown>;

export interface DuplicateMatch {
  id: string;
  type: string;
  title?: string;
  date?: string;
  url?: string | null;
  reasons?: string[];
  similarity?: number;
}

export type BatchItemStatus = "ready" | "invalid" | "submitting" | "created" | "failed" | "unknown";

export interface BatchItemState {
  index: number;
  activityType: string;
  valid: boolean;
  status: BatchItemStatus;
  selected: boolean;
  dirty: boolean;
  payload: JsonObject;
  warnings: string[];
  error: string | null;
  duplicates: DuplicateMatch[];
  createdId: string | null;
  submitError: string | null;
  rawJsonMode: boolean;
  rawJsonText: string;
}

export interface BatchSummary {
  total: number;
  ready: number;
  invalid: number;
  withDuplicates: number;
  selected: number;
  created: number;
  failed: number;
  unknown: number;
  submitting: number;
}

export interface SubmitOutcomeClassification {
  status: "created" | "failed" | "unknown";
  createdId: string | null;
  message: string | null;
  retryAfterSeconds: number | null;
}

export interface BatchContextMessage {
  label: string;
  text: string;
}

export const ADVOCU_RATE_LIMIT_PER_MINUTE = 30;
export const DEFAULT_PACING_DELAY_MS = 2100;
export const UNKNOWN_RETRY_CONFIRM_COOLDOWN_MS = 500;

export function canConfirmUnknownItemRetry(
  armedAtMs: number | undefined,
  nowMs: number,
  busy: boolean,
): boolean {
  if (busy || armedAtMs === undefined) return false;
  return nowMs - armedAtMs >= UNKNOWN_RETRY_CONFIRM_COOLDOWN_MS;
}

export function cloneJson(obj: JsonObject): JsonObject {
  return JSON.parse(JSON.stringify(obj ?? {})) as JsonObject;
}

export function cleanDraftPayload(raw: JsonObject): JsonObject {
  const out: JsonObject = {};
  for (const [key, val] of Object.entries(raw)) {
    if (val === undefined || val === null) continue;
    if (typeof val === "string") {
      if (!val.trim()) continue;
      out[key] = val;
      continue;
    }
    if (Array.isArray(val)) {
      if (val.length > 0) out[key] = val;
      continue;
    }
    if (typeof val === "object") {
      const nested = cleanDraftPayload(val as JsonObject);
      if (Object.keys(nested).length > 0) out[key] = nested;
      continue;
    }
    out[key] = val;
  }
  return out;
}

export function parseBatchItems(rawItems: unknown): BatchItemState[] {
  if (!Array.isArray(rawItems)) return [];
  return rawItems.map((entry, fallbackIdx) => {
    const rec = entry && typeof entry === "object" ? (entry as JsonObject) : {};
    const index = typeof rec.index === "number" ? rec.index : fallbackIdx;
    const activityType = typeof rec.type === "string" ? rec.type : "";
    const valid = Boolean(rec.valid);
    const payload =
      rec.payload && typeof rec.payload === "object" && !Array.isArray(rec.payload)
        ? cloneJson(rec.payload as JsonObject)
        : {};
    const warnings = Array.isArray(rec.warnings)
      ? rec.warnings.filter((w): w is string => typeof w === "string")
      : [];
    const error = typeof rec.error === "string" && rec.error.trim() ? rec.error.trim() : null;
    const duplicates: DuplicateMatch[] = Array.isArray(rec.duplicates)
      ? rec.duplicates
          .filter((d): d is JsonObject => Boolean(d) && typeof d === "object")
          .map((d) => ({
            id: typeof d.id === "string" ? d.id : "",
            type: typeof d.type === "string" ? d.type : "",
            title: typeof d.title === "string" ? d.title : undefined,
            date: typeof d.date === "string" ? d.date : undefined,
            url: typeof d.url === "string" ? d.url : null,
            reasons: Array.isArray(d.reasons)
              ? d.reasons.filter((r): r is string => typeof r === "string")
              : [],
            similarity: typeof d.similarity === "number" ? d.similarity : undefined,
          }))
      : [];

    return {
      index,
      activityType,
      valid,
      status: valid ? "ready" : "invalid",
      selected: valid && duplicates.length === 0,
      dirty: false,
      payload,
      warnings,
      error,
      duplicates,
      createdId: null,
      submitError: null,
      rawJsonMode: false,
      rawJsonText: JSON.stringify(payload, null, 2),
    };
  });
}

export function isItemSelectable(item: BatchItemState): boolean {
  return item.valid && item.status !== "created" && item.status !== "submitting" && item.status !== "unknown";
}

export function classifySubmitOutcome(input: {
  thrownError?: unknown;
  isError?: boolean;
  data: JsonObject | null;
  errorText: string | null;
}): SubmitOutcomeClassification {
  if (input.thrownError !== undefined) {
    const message =
      input.thrownError instanceof Error && input.thrownError.message.trim()
        ? input.thrownError.message.trim()
        : "Request was interrupted or timed out before a confirmation was received.";
    return {
      status: "unknown",
      createdId: null,
      message,
      retryAfterSeconds: parseRetryAfterSeconds(message),
    };
  }

  // Only a structured outcome="failed" from app_submit_draft attests that Advocu rejected the POST;
  // bare MCP isError results can come from unhandled transport/host failures after persistence.
  if (input.isError || !input.data) {
    const message =
      input.errorText?.trim() || "Server returned an unexpected error; the draft may have been created.";
    return {
      status: "unknown",
      createdId: null,
      message,
      retryAfterSeconds: parseRetryAfterSeconds(message),
    };
  }

  const outcome = typeof input.data.outcome === "string" ? input.data.outcome : null;
  const serverError = typeof input.data.error === "string" && input.data.error.trim() ? input.data.error.trim() : null;
  const serverRetryAfter =
    typeof input.data.retry_after === "number" && Number.isFinite(input.data.retry_after) && input.data.retry_after > 0
      ? Math.ceil(input.data.retry_after)
      : null;

  if (outcome === "failed") {
    const message = serverError || "Advocu rejected this draft.";
    return {
      status: "failed",
      createdId: null,
      message,
      retryAfterSeconds: serverRetryAfter ?? parseRetryAfterSeconds(message),
    };
  }

  if (outcome === "unknown") {
    const message = serverError || "This draft may have been created. Check Advocu before retrying.";
    return {
      status: "unknown",
      createdId: null,
      message,
      retryAfterSeconds: serverRetryAfter ?? parseRetryAfterSeconds(message),
    };
  }

  if (outcome !== null && outcome !== "created") {
    return {
      status: "unknown",
      createdId: null,
      message: serverError || "Unrecognized server response; check Advocu before retrying.",
      retryAfterSeconds: null,
    };
  }

  const createdId = typeof input.data.id === "string" && input.data.id.trim() ? input.data.id.trim() : null;
  if (!createdId) {
    return {
      status: "unknown",
      createdId: null,
      message: "Server response did not include a created draft ID.",
      retryAfterSeconds: null,
    };
  }

  return {
    status: "created",
    createdId,
    message: null,
    retryAfterSeconds: null,
  };
}

export function applyRawJsonEdit(item: BatchItemState, rawText: string): void {
  item.rawJsonMode = true;
  item.rawJsonText = rawText;
  item.dirty = true;
}

export function syncPayloadFromRawJson(item: BatchItemState): { ok: true } | { ok: false; error: string } {
  if (!item.rawJsonMode) return { ok: true };
  try {
    const parsed = JSON.parse(item.rawJsonText);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, error: "Raw JSON must be a JSON object." };
    }
    item.payload = parsed as JsonObject;
    return { ok: true };
  } catch {
    return { ok: false, error: "Raw JSON is not valid JSON." };
  }
}

export function applyValidationFailure(item: BatchItemState, message: string): void {
  item.valid = false;
  if (item.status !== "unknown" && item.status !== "created") {
    item.status = "invalid";
  }
  item.selected = false;
  item.error = message;
  item.dirty = false;
}

export function applyValidationSuccess(
  item: BatchItemState,
  payload: JsonObject | null,
  warnings: string[],
): void {
  item.valid = true;
  if (item.status !== "created" && item.status !== "unknown") {
    item.status = "ready";
    item.submitError = null;
  }
  item.error = null;
  if (payload) {
    item.payload = cloneJson(payload);
    item.rawJsonText = JSON.stringify(item.payload, null, 2);
  }
  item.warnings = warnings;
  item.dirty = false;
  if (item.status === "ready" && item.duplicates.length === 0) {
    item.selected = true;
  }
}

export function computeBatchSummary(items: readonly BatchItemState[]): BatchSummary {
  let ready = 0;
  let invalid = 0;
  let withDuplicates = 0;
  let selected = 0;
  let created = 0;
  let failed = 0;
  let unknown = 0;
  let submitting = 0;

  for (const item of items) {
    if (item.duplicates.length > 0 && item.status !== "created") withDuplicates += 1;
    if (item.status === "created") {
      created += 1;
    } else if (item.status === "submitting") {
      submitting += 1;
    } else if (item.status === "unknown") {
      unknown += 1;
    } else if (item.status === "failed") {
      failed += 1;
      if (item.selected && item.valid) selected += 1;
    } else if (!item.valid) {
      invalid += 1;
    } else {
      ready += 1;
      if (item.selected) selected += 1;
    }
  }

  return {
    total: items.length,
    ready,
    invalid,
    withDuplicates,
    selected,
    created,
    failed,
    unknown,
    submitting,
  };
}

export function applySelectionPreset(
  items: readonly BatchItemState[],
  preset: "all_ready" | "skip_duplicates" | "none" | "failed_only",
): BatchItemState[] {
  return items.map((item) => {
    if (!isItemSelectable(item)) {
      return { ...item, selected: false };
    }
    if (preset === "none") return { ...item, selected: false };
    if (preset === "all_ready") return { ...item, selected: true };
    if (preset === "skip_duplicates") return { ...item, selected: item.duplicates.length === 0 };
    return { ...item, selected: item.status === "failed" };
  });
}

export function computePacingDelayMs(
  remainingAfterCurrent: number,
  rateLimitPerMinute: number = ADVOCU_RATE_LIMIT_PER_MINUTE,
): number {
  if (remainingAfterCurrent <= 0) return 0;
  if (rateLimitPerMinute <= 0) return DEFAULT_PACING_DELAY_MS;
  return Math.max(DEFAULT_PACING_DELAY_MS, Math.ceil((60_000 / rateLimitPerMinute) * 1.05));
}

export function parseRetryAfterSeconds(errorText: string): number | null {
  if (!errorText) return null;
  const match = errorText.match(/try again in\s+(\d+(?:\.\d+)?)\s*s(?:ec(?:ond)?s?)?/i);
  if (match) {
    const secs = Number(match[1]);
    if (Number.isFinite(secs) && secs > 0) return Math.ceil(secs);
  }
  if (/rate\s*limit|http\s*429|\b429\b/i.test(errorText)) {
    return 10;
  }
  return null;
}

export function formatDuplicateReason(reason: string): string {
  switch (reason) {
    case "matching_url":
      return "Matching URL";
    case "similar_title":
      return "Similar title";
    case "same_date_and_type":
      return "Same date & type";
    default:
      return reason;
  }
}

export function summarizeItemMetrics(payload: JsonObject): string {
  const metrics = payload.metrics;
  if (!metrics || typeof metrics !== "object" || Array.isArray(metrics)) return "";
  const parts: string[] = [];
  for (const [key, val] of Object.entries(metrics as JsonObject)) {
    if (typeof val !== "number" || !Number.isFinite(val)) continue;
    const label =
      key === "timeSpent" ? `${val} min` : `${val.toLocaleString()} ${key}`;
    parts.push(label);
  }
  return parts.join(" · ");
}

export function buildBatchContextMessage(
  items: readonly BatchItemState[],
  portalUrl: string,
): BatchContextMessage | null {
  const created = items.filter((item) => item.status === "created");
  const unknown = items.filter((item) => item.status === "unknown");
  if (created.length === 0 && unknown.length === 0) return null;

  const failed = items.filter((item) => item.status === "failed");
  const remaining = items.filter(
    (item) => item.status !== "created" && item.status !== "failed" && item.status !== "unknown",
  );

  const formatLine = (item: BatchItemState, suffix: string): string => {
    const title =
      typeof item.payload.title === "string" && item.payload.title.trim()
        ? `"${item.payload.title.trim()}"`
        : "Untitled draft";
    return `- ${item.activityType || "activity"} ${title} (${suffix})`;
  };

  const sections: string[] = [];
  if (created.length > 0) {
    const lines = created.map((item) => formatLine(item, item.createdId ? `id: ${item.createdId}` : "created"));
    sections.push(
      `The user created ${created.length} Advocu draft${created.length === 1 ? "" : "s"} from the Batch Draft Triage Queue:\n` +
        lines.join("\n"),
    );
  }
  if (unknown.length > 0) {
    const lines = unknown.map((item) => formatLine(item, "outcome unknown — may already exist in Advocu"));
    sections.push(
      `The following ${unknown.length} draft submission${unknown.length === 1 ? "" : "s"} had an uncertain outcome and may already have been created in Advocu:\n` +
        lines.join("\n"),
    );
  }

  const tail: string[] = [];
  if (failed.length > 0) tail.push(`${failed.length} failed`);
  if (remaining.length > 0) tail.push(`${remaining.length} left unsubmitted`);
  const summaryNote = tail.length ? ` Remaining in queue: ${tail.join(", ")}.` : "";

  let label: string;
  if (created.length > 0 && unknown.length > 0) {
    label = `${created.length} created, ${unknown.length} uncertain`;
  } else if (created.length > 0) {
    label = created.length === 1 ? "1 draft created" : `${created.length} drafts created`;
  } else {
    label = unknown.length === 1 ? "1 draft outcome unknown" : `${unknown.length} draft outcomes unknown`;
  }

  return {
    label,
    text:
      `${sections.join("\n\n")}\n` +
      `Review drafts in Advocu at ${portalUrl}.${summaryNote} ` +
      "Do not call create_activity_draft again for any created or uncertain-outcome drafts without checking Advocu first.",
  };
}
