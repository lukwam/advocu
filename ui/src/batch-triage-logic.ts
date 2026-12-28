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

export type BatchItemStatus = "ready" | "invalid" | "submitting" | "created" | "failed";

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
  submitting: number;
}

export interface BatchContextMessage {
  label: string;
  text: string;
}

export const ADVOCU_RATE_LIMIT_PER_MINUTE = 30;
export const DEFAULT_PACING_DELAY_MS = 2100;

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
  return item.valid && item.status !== "created" && item.status !== "submitting";
}

export function computeBatchSummary(items: readonly BatchItemState[]): BatchSummary {
  let ready = 0;
  let invalid = 0;
  let withDuplicates = 0;
  let selected = 0;
  let created = 0;
  let failed = 0;
  let submitting = 0;

  for (const item of items) {
    if (item.duplicates.length > 0 && item.status !== "created") withDuplicates += 1;
    if (item.status === "created") {
      created += 1;
    } else if (item.status === "submitting") {
      submitting += 1;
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
  if (created.length === 0) return null;

  const failed = items.filter((item) => item.status === "failed");
  const remaining = items.filter((item) => item.status !== "created" && item.status !== "failed");

  const lines = created.map((item) => {
    const title = typeof item.payload.title === "string" && item.payload.title.trim()
      ? `"${item.payload.title.trim()}"`
      : "Untitled draft";
    const idPart = item.createdId ? `id: ${item.createdId}` : "created";
    return `- ${item.activityType || "activity"} ${title} (${idPart})`;
  });

  const tail: string[] = [];
  if (failed.length > 0) tail.push(`${failed.length} failed`);
  if (remaining.length > 0) tail.push(`${remaining.length} left unsubmitted`);
  const summaryNote = tail.length ? ` Remaining in queue: ${tail.join(", ")}.` : "";

  return {
    label: created.length === 1 ? "1 draft created" : `${created.length} drafts created`,
    text:
      `The user created ${created.length} Advocu draft${created.length === 1 ? "" : "s"} from the Batch Draft Triage Queue:\n` +
      `${lines.join("\n")}\n` +
      `All created entries are saved as unsubmitted drafts to review and submit at ${portalUrl}.${summaryNote} ` +
      "Do not call create_activity_draft again for the already-created drafts.",
  };
}
