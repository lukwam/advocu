import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
  type McpUiHostContext,
} from "@modelcontextprotocol/ext-apps/app-with-deps";
import {
  applyRawJsonEdit,
  applySelectionPreset,
  applyValidationFailure,
  applyValidationSuccess,
  buildBatchContextMessage,
  canConfirmUnknownItemRetry,
  classifySubmitOutcome,
  cleanDraftPayload,
  computeBatchSummary,
  computePacingDelayMs,
  formatDuplicateReason,
  isItemSelectable,
  parseBatchItems,
  summarizeItemMetrics,
  syncPayloadFromRawJson,
  type BatchItemState,
  type JsonObject,
} from "./batch-triage-logic";

interface ToolResultLike {
  isError?: boolean;
  content?: Array<{ type: string; text?: string }>;
  structuredContent?: JsonObject;
}

interface SchemaProperty {
  type?: string;
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  enum?: string[];
  $ref?: string;
  anyOf?: SchemaProperty[];
  items?: SchemaProperty;
  title?: string;
}

interface ActivitySchemaPayload {
  type: string;
  notes?: string[];
  schema: {
    $defs?: Record<string, { enum?: string[]; properties?: Record<string, SchemaProperty> }>;
    properties?: Record<string, SchemaProperty>;
  };
}

interface BatchAppState {
  phase: "loading" | "ready" | "error";
  community: string;
  portalUrl: string;
  strictTags: boolean;
  duplicatesChecked: boolean;
  duplicatesScannedFrom: string | null;
  duplicatesTruncated: boolean;
  duplicateCheckError: string | null;
  note: string | null;
  errorMessage: string | null;
  items: BatchItemState[];
  expandedIndices: Set<number>;
  schemaCache: Map<string, ActivitySchemaPayload | null>;
  schemaLoading: Set<string>;
  validTags: string[];
  tagsLoaded: boolean;
  validatingIndices: Set<number>;
  dupCheckingIndices: Set<number>;
  confirmRetryUnknownArmedAt: Map<number, number>;
  running: boolean;
  cancelRequested: boolean;
  runTotal: number;
  runCompleted: number;
  runStatusText: string;
  runOutcome: "idle" | "running" | "done" | "cancelled" | "rate_limited";
  contextSyncedSignature: string;
}

const DEFAULT_PORTAL_URL = "https://app.advocu.com/activities";
const LOCATION_FIELDS = ["country", "city", "cityState", "cityPlaceId"];
const RICH_TEXT_FIELDS = new Set([
  "description",
  "additionalInfo",
  "whyIsSignificant",
  "productDescription",
  "additionalLinks",
]);

const FIELD_LABELS: Record<string, string> = {
  title: "Title",
  description: "Description",
  contentType: "Content Type",
  eventFormat: "Event Format",
  format: "Format",
  interactionType: "Interaction Type",
  significanceType: "Significance Type",
  whyIsSignificant: "Why Is Significant",
  productDescription: "Product Description",
  additionalInfo: "Additional Info",
  additionalLinks: "Additional Links",
  activityDate: "Activity Date",
  activityUrl: "Activity URL",
  country: "Country",
  city: "City",
  cityState: "State / Region",
  cityPlaceId: "City Place ID",
  inPersonAttendees: "In-Person Attendees",
  tags: "Tags",
  private: "Visibility",
  readers: "Readers",
  attendees: "Attendees",
  timeSpent: "Time Spent (minutes)",
  impact: "Impact",
};

const FIELD_ORDER = [
  "title",
  "contentType",
  "eventFormat",
  "format",
  "interactionType",
  "significanceType",
  "activityDate",
  "activityUrl",
  "metrics",
  "inPersonAttendees",
  "description",
  "whyIsSignificant",
  "productDescription",
  "additionalInfo",
  "additionalLinks",
  "tags",
  "country",
  "city",
  "cityState",
  "cityPlaceId",
  "private",
];

const rootEl = document.getElementById("app") as HTMLElement;
const announcerEl = document.getElementById("live-announcer") as HTMLElement;

const app = new App({ name: "Advocu Batch Draft Triage Queue", version: "0.1.0" }, {});

const state: BatchAppState = {
  phase: "loading",
  community: "gde",
  portalUrl: `${DEFAULT_PORTAL_URL}?communityslug=gde`,
  strictTags: false,
  duplicatesChecked: false,
  duplicatesScannedFrom: null,
  duplicatesTruncated: false,
  duplicateCheckError: null,
  note: null,
  errorMessage: null,
  items: [],
  expandedIndices: new Set<number>(),
  schemaCache: new Map<string, ActivitySchemaPayload | null>(),
  schemaLoading: new Set<string>(),
  validTags: [],
  tagsLoaded: false,
  validatingIndices: new Set<number>(),
  dupCheckingIndices: new Set<number>(),
  confirmRetryUnknownArmedAt: new Map<number, number>(),
  running: false,
  cancelRequested: false,
  runTotal: 0,
  runCompleted: 0,
  runStatusText: "",
  runOutcome: "idle",
  contextSyncedSignature: "",
};

let activeSleepCancel: (() => void) | null = null;
let runGeneration = 0;
let announceTimer: number | undefined;

function announce(message: string): void {
  window.clearTimeout(announceTimer);
  announcerEl.textContent = "";
  announceTimer = window.setTimeout(() => {
    announcerEl.textContent = message;
  }, 60);
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs?: Record<string, string | boolean | null | undefined>,
  ...children: Array<Node | string | null | undefined>
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, val] of Object.entries(attrs)) {
      if (val === undefined || val === null || val === false) continue;
      if (val === true) {
        node.setAttribute(key, "");
      } else {
        node.setAttribute(key, val);
      }
    }
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function safePortalUrl(community: string, provided?: unknown): string {
  if (typeof provided === "string" && /^https:\/\/[a-z0-9.-]+\/[^\s]*$/i.test(provided)) {
    return provided;
  }
  const slug = community.trim().toLowerCase();
  if (/^[a-z0-9-]+$/.test(slug)) {
    return `${DEFAULT_PORTAL_URL}?communityslug=${slug}`;
  }
  return DEFAULT_PORTAL_URL;
}

function isSafeExternalUrl(url: unknown): url is string {
  return typeof url === "string" && /^https?:\/\/[^\s]+$/i.test(url);
}

function extractResultPayload(result: ToolResultLike): { data: JsonObject | null; errorText: string | null } {
  const textParts = (result.content ?? [])
    .filter((item) => item.type === "text" && typeof item.text === "string")
    .map((item) => item.text as string);
  const combinedText = textParts.join("\n").trim();

  if (result.isError) {
    return { data: null, errorText: combinedText || "The Advocu server returned an error." };
  }

  const structured = result.structuredContent;
  if (structured && typeof structured === "object") {
    const keys = Object.keys(structured);
    if (keys.length === 1 && keys[0] === "result" && structured.result && typeof structured.result === "object") {
      return { data: structured.result as JsonObject, errorText: null };
    }
    return { data: structured, errorText: null };
  }

  if (combinedText) {
    try {
      const parsed = JSON.parse(combinedText);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return { data: parsed as JsonObject, errorText: null };
      }
    } catch {
      return { data: null, errorText: combinedText };
    }
  }
  return { data: null, errorText: null };
}

function extractListPayload(result: ToolResultLike): string[] {
  if (result.isError) return [];
  const structured = result.structuredContent;
  if (structured && Array.isArray(structured.result)) {
    return structured.result.filter((v): v is string => typeof v === "string");
  }
  const text = (result.content ?? []).find((c) => c.type === "text")?.text;
  if (text) {
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) return parsed.filter((v: unknown): v is string => typeof v === "string");
      if (parsed && Array.isArray(parsed.result)) {
        return parsed.result.filter((v: unknown): v is string => typeof v === "string");
      }
    } catch {
      return [];
    }
  }
  return [];
}

function unwrapSchemaProp(prop: SchemaProperty): SchemaProperty {
  if (prop.anyOf) {
    const nonNull = prop.anyOf.find((branch) => branch.type !== "null");
    if (nonNull) {
      return { ...prop, ...nonNull };
    }
  }
  return prop;
}

function resolveRefName(ref?: string): string | null {
  if (!ref) return null;
  const prefix = "#/$defs/";
  return ref.startsWith(prefix) ? ref.slice(prefix.length) : null;
}

function fieldLabel(key: string): string {
  return FIELD_LABELS[key] ?? key;
}

function sleepInterruptible(ms: number): Promise<void> {
  if (ms <= 0) return Promise.resolve();
  return new Promise((resolve) => {
    const finish = () => {
      activeSleepCancel = null;
      resolve();
    };
    const timer = window.setTimeout(finish, ms);
    activeSleepCancel = () => {
      window.clearTimeout(timer);
      finish();
    };
  });
}

async function ensureTagsLoaded(): Promise<void> {
  if (state.tagsLoaded || state.community.toLowerCase() !== "gde") return;
  state.tagsLoaded = true;
  try {
    const res = await app.callServerTool({ name: "list_tags", arguments: { scope: "draft" } });
    state.validTags = extractListPayload(res as ToolResultLike);
    render();
  } catch {
    state.tagsLoaded = false;
  }
}

async function ensureSchemaForType(activityType: string): Promise<void> {
  if (!activityType || state.community.toLowerCase() !== "gde") return;
  if (state.schemaCache.has(activityType) || state.schemaLoading.has(activityType)) return;
  state.schemaLoading.add(activityType);
  try {
    const res = await app.callServerTool({
      name: "activity_schema",
      arguments: { activity_type: activityType },
    });
    const { data } = extractResultPayload(res as ToolResultLike);
    if (data && data.schema && typeof data.schema === "object") {
      state.schemaCache.set(activityType, data as unknown as ActivitySchemaPayload);
    } else {
      state.schemaCache.set(activityType, null);
    }
  } catch {
    state.schemaCache.set(activityType, null);
  } finally {
    state.schemaLoading.delete(activityType);
    render();
  }
}

async function validateItem(item: BatchItemState, opts?: { duringQueueRun?: boolean }): Promise<void> {
  if (state.validatingIndices.has(item.index) || (state.running && !opts?.duringQueueRun)) return;
  state.confirmRetryUnknownArmedAt.delete(item.index);
  const parsedRaw = syncPayloadFromRawJson(item);
  if (!parsedRaw.ok) {
    applyValidationFailure(item, parsedRaw.error);
    render();
    return;
  }

  const myGeneration = runGeneration;
  state.validatingIndices.add(item.index);
  render();
  try {
    const cleaned = cleanDraftPayload(item.payload);
    const res = await app.callServerTool({
      name: "create_activity_draft",
      arguments: {
        activity_type: item.activityType,
        data: cleaned,
        strict_tags: state.strictTags,
        dry_run: true,
      },
    });
    if (myGeneration !== runGeneration) return;
    const { data, errorText } = extractResultPayload(res as ToolResultLike);
    if (errorText || !data) {
      applyValidationFailure(item, errorText || "Validation failed.");
      announce(`Draft ${item.index + 1} failed validation.`);
    } else {
      const normalizedPayload =
        data.payload && typeof data.payload === "object" && !Array.isArray(data.payload)
          ? (data.payload as JsonObject)
          : null;
      const warnings = Array.isArray(data.warnings)
        ? data.warnings.filter((w): w is string => typeof w === "string")
        : [];
      applyValidationSuccess(item, normalizedPayload, warnings);
      announce(`Draft ${item.index + 1} is valid and ready.`);
    }
  } catch (err) {
    if (myGeneration !== runGeneration) return;
    applyValidationFailure(item, err instanceof Error ? err.message : "Validation request failed.");
  } finally {
    if (myGeneration === runGeneration) {
      state.validatingIndices.delete(item.index);
      render();
    }
  }
}

async function recheckItemDuplicates(item: BatchItemState): Promise<void> {
  if (state.dupCheckingIndices.has(item.index) || state.running) return;
  const title = typeof item.payload.title === "string" ? item.payload.title.trim() : "";
  const url = typeof item.payload.activityUrl === "string" ? item.payload.activityUrl.trim() : "";
  const actDate = typeof item.payload.activityDate === "string" ? item.payload.activityDate.trim() : "";
  if (!title && !url && !actDate) {
    announce("Add a title, URL, or date before checking for duplicates.");
    return;
  }

  const myGeneration = runGeneration;
  state.dupCheckingIndices.add(item.index);
  render();
  try {
    const args: JsonObject = {};
    if (title) args.title = title;
    if (url) args.activity_url = url;
    if (actDate) args.activity_date = actDate;
    if (item.activityType) args.activity_type = item.activityType;
    const res = await app.callServerTool({
      name: "find_duplicate_activities",
      arguments: args,
    });
    if (myGeneration !== runGeneration) return;
    const { data, errorText } = extractResultPayload(res as ToolResultLike);
    if (!errorText && data && Array.isArray(data.matches)) {
      item.duplicates = data.matches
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
        }));
      if (item.duplicates.length === 0) {
        announce(`No submitted duplicates found for draft ${item.index + 1}.`);
      } else {
        announce(`Found ${item.duplicates.length} possible duplicate(s) for draft ${item.index + 1}.`);
      }
      state.duplicateCheckError = null;
    } else {
      state.duplicateCheckError =
        errorText || `Duplicate check for draft ${item.index + 1} returned an unexpected response.`;
      announce(state.duplicateCheckError);
    }
  } catch (err) {
    if (myGeneration !== runGeneration) return;
    state.duplicateCheckError =
      err instanceof Error ? err.message : `Duplicate check failed for draft ${item.index + 1}.`;
    announce(state.duplicateCheckError);
  } finally {
    if (myGeneration === runGeneration) {
      state.dupCheckingIndices.delete(item.index);
      render();
    }
  }
}

async function syncBatchContext(): Promise<void> {
  const caps = app.getHostCapabilities();
  if (!caps?.updateModelContext) return;
  const msg = buildBatchContextMessage(state.items, state.portalUrl);
  if (!msg) {
    if (state.contextSyncedSignature !== "") {
      try {
        await app.updateModelContext({ content: [] });
        state.contextSyncedSignature = "";
      } catch {
        // Non-fatal: host may decline context updates.
      }
    }
    return;
  }
  const sig = state.items
    .filter((i) => i.status === "created" || i.status === "unknown")
    .map((i) => `${i.index}:${i.status}:${i.createdId ?? ""}`)
    .join("|");
  if (sig === state.contextSyncedSignature) return;
  try {
    await app.updateModelContext({
      content: [
        {
          type: "text",
          text: msg.text,
          _meta: { "com.google.antigravity/ui": { label: msg.label } },
        },
      ],
    });
    state.contextSyncedSignature = sig;
  } catch {
    // Non-fatal: host may decline context updates.
  }
}

async function submitQueue(targetIndices?: number[], allowUnknownSingle = false): Promise<void> {
  if (state.running || state.validatingIndices.size > 0) return;
  const initialIndices = state.items
    .filter((item) => {
      if (allowUnknownSingle && targetIndices && targetIndices.length === 1 && targetIndices[0] === item.index) {
        return item.valid && item.status === "unknown";
      }
      if (!isItemSelectable(item)) return false;
      if (targetIndices) return targetIndices.includes(item.index);
      return item.selected;
    })
    .map((item) => item.index);
  if (initialIndices.length === 0) return;

  // Lock the queue before the first await so double-clicks or preset changes cannot race.
  const myGeneration = runGeneration;
  state.running = true;
  state.cancelRequested = false;
  state.runTotal = initialIndices.length;
  state.runCompleted = 0;
  state.runOutcome = "running";
  state.runStatusText = `Preparing ${initialIndices.length} draft${initialIndices.length === 1 ? "" : "s"}…`;
  render();

  let createdInRun = 0;
  let failedInRun = 0;
  let unknownInRun = 0;
  let hitRateLimit = false;
  let pausedOnUnknown = false;
  let rateLimitWaitSec: number | null = null;
  let stoppedOnValidation = false;

  try {
    // Validate any edited-but-unvalidated items first so payloads stay clean.
    for (const idx of initialIndices) {
      if (state.cancelRequested || myGeneration !== runGeneration) break;
      const item = state.items.find((candidate) => candidate.index === idx);
      if (!item || !item.dirty) continue;
      state.runStatusText = `Validating edited draft ${item.index + 1}…`;
      render();
      await validateItem(item, { duringQueueRun: true });
      if (myGeneration !== runGeneration) return;
      const refreshed = state.items.find((candidate) => candidate.index === idx);
      if (!refreshed || !refreshed.valid) {
        state.expandedIndices.add(idx);
        state.runStatusText = `Stopped: draft ${idx + 1} failed validation after editing.`;
        state.runOutcome = "done";
        stoppedOnValidation = true;
        return;
      }
    }

    if (myGeneration !== runGeneration) return;
    if (state.cancelRequested) {
      state.runOutcome = "cancelled";
      state.runStatusText = "Cancelled before submitting any drafts.";
      return;
    }

    const readyIndices = initialIndices.filter((idx) => {
      const item = state.items.find((candidate) => candidate.index === idx);
      if (!item) return false;
      return allowUnknownSingle ? item.valid && item.status === "unknown" : isItemSelectable(item);
    });
    if (readyIndices.length === 0) {
      state.runOutcome = "done";
      state.runStatusText = "No eligible drafts to submit.";
      return;
    }

    state.runTotal = readyIndices.length;
    state.runCompleted = 0;
    state.runStatusText = `Submitting ${readyIndices.length} draft${readyIndices.length === 1 ? "" : "s"}…`;
    render();

    for (let pos = 0; pos < readyIndices.length; pos += 1) {
      if (state.cancelRequested || myGeneration !== runGeneration) break;
      const idx = readyIndices[pos];
      if (idx === undefined) continue;
      const item = state.items.find((candidate) => candidate.index === idx);
      if (!item) continue;
      const titleLabel =
        typeof item.payload.title === "string" && item.payload.title.trim()
          ? item.payload.title.trim()
          : `Draft ${item.index + 1}`;

      state.confirmRetryUnknownArmedAt.delete(item.index);
      item.status = "submitting";
      item.submitError = null;
      state.runStatusText = `Creating draft ${pos + 1} of ${readyIndices.length}: ${titleLabel}…`;
      render();

      try {
        const res = (await app.callServerTool({
          name: "app_submit_draft",
          arguments: {
            activity_type: item.activityType,
            data: cleanDraftPayload(item.payload),
            strict_tags: state.strictTags,
          },
        })) as ToolResultLike;
        if (myGeneration !== runGeneration) return;
        const { data, errorText } = extractResultPayload(res);
        const outcome = classifySubmitOutcome({
          isError: Boolean(res.isError),
          data,
          errorText,
        });

        if (outcome.status === "created") {
          item.status = "created";
          item.createdId = outcome.createdId;
          item.submitError = null;
          item.selected = false;
          item.dirty = false;
          if (data?.portal_url) {
            state.portalUrl = safePortalUrl(state.community, data.portal_url);
          }
          createdInRun += 1;
          state.runCompleted += 1;
        } else if (outcome.status === "failed") {
          item.status = "failed";
          item.submitError = outcome.message;
          item.selected = true;
          state.expandedIndices.add(item.index);
          failedInRun += 1;
          state.runCompleted += 1;
          if (outcome.retryAfterSeconds !== null) {
            hitRateLimit = true;
            rateLimitWaitSec = outcome.retryAfterSeconds;
            break;
          }
        } else {
          item.status = "unknown";
          item.submitError = outcome.message;
          item.selected = false;
          state.expandedIndices.add(item.index);
          unknownInRun += 1;
          state.runCompleted += 1;
          pausedOnUnknown = readyIndices.length - (pos + 1) > 0;
          break;
        }
      } catch (err) {
        if (myGeneration !== runGeneration) return;
        const outcome = classifySubmitOutcome({ thrownError: err, data: null, errorText: null });
        item.status = "unknown";
        item.submitError = outcome.message;
        item.selected = false;
        state.expandedIndices.add(item.index);
        unknownInRun += 1;
        state.runCompleted += 1;
        if (outcome.retryAfterSeconds !== null) {
          hitRateLimit = true;
          rateLimitWaitSec = outcome.retryAfterSeconds;
        } else {
          pausedOnUnknown = readyIndices.length - (pos + 1) > 0;
        }
        break;
      }

      const remainingAfter = readyIndices.length - (pos + 1);
      if (remainingAfter > 0 && !state.cancelRequested && !hitRateLimit && myGeneration === runGeneration) {
        const delayMs = computePacingDelayMs(remainingAfter);
        const waitSec = Math.max(1, Math.round(delayMs / 1000));
        state.runStatusText =
          `Created ${createdInRun}/${readyIndices.length}. Waiting ~${waitSec}s before next draft ` +
          "(respecting Advocu 30 req/min rate limit)…";
        render();
        await sleepInterruptible(delayMs);
      }
    }

    if (myGeneration !== runGeneration) return;
    const parts: string[] = [];
    if (createdInRun > 0) parts.push(`${createdInRun} created`);
    if (unknownInRun > 0) parts.push(`${unknownInRun} outcome unknown (check Advocu)`);
    if (failedInRun > 0) parts.push(`${failedInRun} failed`);
    const countsText = parts.join(", ") || "0 created";

    if (hitRateLimit) {
      state.runOutcome = "rate_limited";
      const waitNote = rateLimitWaitSec ? ` Wait ~${rateLimitWaitSec}s before retrying.` : "";
      state.runStatusText = `Paused on Advocu rate limit (${countsText}).${waitNote}`;
    } else if (pausedOnUnknown) {
      state.runOutcome = "done";
      state.runStatusText = `Paused remaining drafts after an uncertain outcome (${countsText}). Check Advocu before continuing.`;
    } else if (state.cancelRequested) {
      state.runOutcome = "cancelled";
      state.runStatusText = `Cancelled remaining drafts (${countsText}).`;
    } else {
      state.runOutcome = "done";
      state.runStatusText =
        failedInRun > 0 || unknownInRun > 0
          ? `Finished: ${countsText}.`
          : `Created ${createdInRun} draft${createdInRun === 1 ? "" : "s"} — review and submit in Advocu.`;
    }
  } finally {
    if (myGeneration === runGeneration) {
      state.running = false;
      render();
    }
  }

  if (!stoppedOnValidation && myGeneration === runGeneration) {
    announce(state.runStatusText);
    await syncBatchContext();
  }
}

function requestCancelRun(): void {
  if (!state.running) return;
  state.cancelRequested = true;
  state.runStatusText = "Cancelling remaining drafts…";
  if (activeSleepCancel) activeSleepCancel();
  render();
}

function openExternal(url: string): void {
  if (!isSafeExternalUrl(url)) return;
  if (!app.getHostCapabilities()?.openLinks) return;
  void app.openLink({ url });
}

function renderStatusBadges(item: BatchItemState): HTMLElement {
  const wrap = el("div", { class: "summary-badges" });
  if (item.status === "created") {
    wrap.append(
      el("span", { class: "badge badge-success" }, item.createdId ? `Created #${item.createdId}` : "Created"),
    );
    return wrap;
  }
  if (item.status === "submitting") {
    wrap.append(el("span", { class: "badge badge-info" }, "Submitting…"));
    return wrap;
  }
  if (item.status === "unknown") {
    wrap.append(el("span", { class: "badge badge-warning" }, "Outcome unknown"));
  } else if (item.status === "failed") {
    wrap.append(el("span", { class: "badge badge-danger" }, "Failed"));
  } else if (!item.valid) {
    wrap.append(el("span", { class: "badge badge-danger" }, "Needs fix"));
  } else if (item.dirty) {
    wrap.append(el("span", { class: "badge badge-info" }, "Edited"));
  } else {
    wrap.append(el("span", { class: "badge badge-success" }, "Ready"));
  }

  if (item.duplicates.length > 0) {
    wrap.append(
      el(
        "span",
        { class: "badge badge-warning" },
        item.duplicates.length === 1 ? "Possible duplicate" : `${item.duplicates.length} possible duplicates`,
      ),
    );
  }
  if (item.warnings.length > 0) {
    wrap.append(
      el(
        "span",
        { class: "badge badge-warning" },
        item.warnings.length === 1 ? "1 warning" : `${item.warnings.length} warnings`,
      ),
    );
  }
  return wrap;
}

function renderDuplicateBox(item: BatchItemState): HTMLElement | null {
  if (item.duplicates.length === 0) return null;
  const list = el("ul", { class: "dup-list" });
  const canOpen = Boolean(app.getHostCapabilities()?.openLinks);

  for (const dup of item.duplicates) {
    const reasonsText = (dup.reasons ?? []).map(formatDuplicateReason).join(", ");
    const simText = typeof dup.similarity === "number" && dup.similarity > 0
      ? ` (${Math.round(dup.similarity * 100)}% title match)`
      : "";
    const li = el("li");
    li.append(
      el("strong", undefined, dup.title || dup.id || "Submitted activity"),
      " ",
      el("span", { class: "dup-meta" }, [dup.type, dup.date, reasonsText + simText].filter(Boolean).join(" · ")),
    );
    if (canOpen && isSafeExternalUrl(dup.url)) {
      const btn = el("button", { type: "button", class: "btn btn-sm" }, "Open link");
      btn.style.marginLeft = "6px";
      btn.addEventListener("click", () => openExternal(dup.url as string));
      li.append(btn);
    }
    list.append(li);
  }

  return el(
    "div",
    { class: "banner banner-warning" },
    el(
      "div",
      { class: "banner-title" },
      "Possible submitted duplicate detected (unchecked by default — check the box to create anyway)",
    ),
    list,
  );
}

function renderFieldEditor(item: BatchItemState): HTMLElement {
  const locked =
    state.running ||
    state.validatingIndices.has(item.index) ||
    item.status === "created" ||
    item.status === "submitting";
  const schema = state.schemaCache.get(item.activityType) ?? null;
  const useRaw = item.rawJsonMode || state.community.toLowerCase() !== "gde" || schema === null;

  if (useRaw) {
    const loadingSchema = state.schemaLoading.has(item.activityType);
    const ta = el("textarea", {
      class: "json-editor",
      id: `item-raw-${item.index}`,
      "aria-label": `Raw JSON payload for draft ${item.index + 1}`,
      disabled: locked,
    });
    ta.value = item.rawJsonText;
    ta.addEventListener("input", () => {
      applyRawJsonEdit(item, ta.value);
    });
    return el(
      "div",
      { class: "field field-full" },
      el(
        "label",
        { for: `item-raw-${item.index}` },
        loadingSchema ? "Loading schema… (JSON payload)" : "Draft JSON Payload",
      ),
      ta,
    );
  }

  const props = schema.schema.properties ?? {};
  const defs = schema.schema.$defs ?? {};
  const eventFormat = typeof item.payload.eventFormat === "string" ? item.payload.eventFormat : "";

  const keys = Object.keys(props).sort((a, b) => {
    const ia = FIELD_ORDER.indexOf(a);
    const ib = FIELD_ORDER.indexOf(b);
    if (ia === -1 && ib === -1) return a.localeCompare(b);
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });

  const grid = el("div", { class: "form-grid" });

  for (const key of keys) {
    if (LOCATION_FIELDS.includes(key) && eventFormat === "Virtual") continue;
    if (key === "inPersonAttendees" && eventFormat !== "Hybrid") continue;

    const rawProp = props[key];
    if (!rawProp) continue;
    const prop = unwrapSchemaProp(rawProp);
    const inputId = `item-${item.index}-${key}`;

    if (key === "metrics") {
      const refName = resolveRefName(prop.$ref);
      const metricProps = (refName && defs[refName]?.properties) || {};
      const currentMetrics =
        item.payload.metrics && typeof item.payload.metrics === "object" && !Array.isArray(item.payload.metrics)
          ? (item.payload.metrics as JsonObject)
          : {};
      for (const [metricKey, mPropRaw] of Object.entries(metricProps)) {
        const mProp = unwrapSchemaProp(mPropRaw);
        const mId = `${inputId}-${metricKey}`;
        const input = el("input", {
          id: mId,
          type: "number",
          min: String(mProp.minimum ?? 1),
          step: "1",
          placeholder: "Optional",
          disabled: locked,
        });
        const existingVal = currentMetrics[metricKey];
        if (typeof existingVal === "number") input.value = String(existingVal);
        input.addEventListener("input", () => {
          const metricsObj =
            item.payload.metrics && typeof item.payload.metrics === "object" && !Array.isArray(item.payload.metrics)
              ? { ...(item.payload.metrics as JsonObject) }
              : {};
          if (!input.value.trim()) {
            delete metricsObj[metricKey];
          } else {
            const num = Number(input.value);
            if (Number.isFinite(num)) metricsObj[metricKey] = Math.trunc(num);
          }
          if (Object.keys(metricsObj).length === 0) {
            delete item.payload.metrics;
          } else {
            item.payload.metrics = metricsObj;
          }
          item.rawJsonText = JSON.stringify(item.payload, null, 2);
          item.dirty = true;
        });
        grid.append(el("div", { class: "field" }, el("label", { for: mId }, fieldLabel(metricKey)), input));
      }
      continue;
    }

    if (key === "tags") {
      const currentTags = Array.isArray(item.payload.tags)
        ? item.payload.tags.filter((t): t is string => typeof t === "string")
        : [];
      const chips = el("div", { class: "tag-row" });
      for (const tag of currentTags) {
        const chip = el("span", { class: "tag-chip" }, tag);
        if (!locked) {
          const rm = el(
            "button",
            {
              type: "button",
              class: "tag-chip-remove",
              "aria-label": `Remove tag ${tag}`,
            },
            "×",
          );
          rm.addEventListener("click", () => {
            state.confirmRetryUnknownArmedAt.delete(item.index);
            const next = currentTags.filter((t) => t !== tag);
            if (next.length > 0) {
              item.payload.tags = next;
            } else {
              delete item.payload.tags;
            }
            item.rawJsonText = JSON.stringify(item.payload, null, 2);
            item.dirty = true;
            render();
          });
          chip.append(rm);
        }
        chips.append(chip);
      }

      const listId = `tags-list-${item.index}`;
      const datalist = el("datalist", { id: listId });
      for (const candidateTag of state.validTags) {
        if (!currentTags.includes(candidateTag)) {
          datalist.append(el("option", { value: candidateTag }));
        }
      }

      const tagInput = el("input", {
        id: inputId,
        type: "text",
        list: listId,
        placeholder: "Add GDE tag…",
        disabled: locked,
      });
      const addBtn = el("button", { type: "button", class: "btn btn-sm", disabled: locked }, "Add");
      const commitTag = () => {
        const val = tagInput.value.trim();
        if (!val) return;
        if (!currentTags.includes(val)) {
          state.confirmRetryUnknownArmedAt.delete(item.index);
          item.payload.tags = [...currentTags, val];
          item.rawJsonText = JSON.stringify(item.payload, null, 2);
          item.dirty = true;
        }
        tagInput.value = "";
        render();
      };
      addBtn.addEventListener("click", commitTag);
      tagInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          commitTag();
        }
      });

      grid.append(
        el(
          "div",
          { class: "field field-full" },
          el("label", { for: inputId }, fieldLabel(key)),
          chips,
          el("div", { class: "tag-input-row" }, tagInput, addBtn, datalist),
        ),
      );
      continue;
    }

    if (key === "private") {
      const sel = el("select", { id: inputId, disabled: locked });
      sel.append(
        el("option", { value: "" }, "Unset (Advocu default)"),
        el("option", { value: "false" }, "Public"),
        el("option", { value: "true" }, "Private"),
      );
      if (item.payload.private === true) sel.value = "true";
      else if (item.payload.private === false) sel.value = "false";
      else sel.value = "";

      sel.addEventListener("change", () => {
        if (sel.value === "") delete item.payload.private;
        else item.payload.private = sel.value === "true";
        item.rawJsonText = JSON.stringify(item.payload, null, 2);
        item.dirty = true;
      });
      grid.append(el("div", { class: "field" }, el("label", { for: inputId }, fieldLabel(key)), sel));
      continue;
    }

    const refName = resolveRefName(prop.$ref);
    const enumValues = prop.enum ?? (refName ? defs[refName]?.enum : undefined);
    if (enumValues && enumValues.length > 0) {
      const sel = el("select", { id: inputId, disabled: locked });
      sel.append(el("option", { value: "" }, "— Select —"));
      for (const opt of enumValues) {
        sel.append(el("option", { value: opt }, opt));
      }
      const cur = typeof item.payload[key] === "string" ? (item.payload[key] as string) : "";
      sel.value = cur;
      sel.addEventListener("change", () => {
        if (!sel.value) delete item.payload[key];
        else item.payload[key] = sel.value;
        item.rawJsonText = JSON.stringify(item.payload, null, 2);
        item.dirty = true;
        if (key === "eventFormat") render();
      });
      grid.append(el("div", { class: "field" }, el("label", { for: inputId }, fieldLabel(key)), sel));
      continue;
    }

    if (RICH_TEXT_FIELDS.has(key)) {
      const ta = el("textarea", {
        id: inputId,
        maxlength: prop.maxLength ? String(prop.maxLength) : undefined,
        disabled: locked,
      });
      ta.value = typeof item.payload[key] === "string" ? (item.payload[key] as string) : "";
      ta.addEventListener("input", () => {
        if (!ta.value.trim()) delete item.payload[key];
        else item.payload[key] = ta.value;
        item.rawJsonText = JSON.stringify(item.payload, null, 2);
        item.dirty = true;
      });
      grid.append(el("div", { class: "field field-full" }, el("label", { for: inputId }, fieldLabel(key)), ta));
      continue;
    }

    const isDate = key === "activityDate";
    const isUrl = key === "activityUrl";
    const isInt = prop.type === "integer";
    const input = el("input", {
      id: inputId,
      type: isDate ? "date" : isUrl ? "url" : isInt ? "number" : "text",
      min: isInt && prop.minimum !== undefined ? String(prop.minimum) : undefined,
      maxlength: !isInt && prop.maxLength ? String(prop.maxLength) : undefined,
      placeholder: isUrl ? "https://…" : undefined,
      disabled: locked,
    });
    const curVal = item.payload[key];
    if (curVal !== undefined && curVal !== null) input.value = String(curVal);

    input.addEventListener("input", () => {
      if (!input.value.trim()) {
        delete item.payload[key];
      } else if (isInt) {
        const num = Number(input.value);
        if (Number.isFinite(num)) item.payload[key] = Math.trunc(num);
      } else {
        item.payload[key] = input.value;
      }
      item.rawJsonText = JSON.stringify(item.payload, null, 2);
      item.dirty = true;
    });

    const fieldClass = key === "title" || isUrl ? "field field-full" : "field";
    grid.append(el("div", { class: fieldClass }, el("label", { for: inputId }, fieldLabel(key)), input));
  }

  return grid;
}

function renderItemRow(item: BatchItemState): HTMLElement {
  const rowClasses = ["queue-row"];
  if (item.status === "created") rowClasses.push("row-created");
  else if (item.status === "submitting") rowClasses.push("row-submitting");
  else if (!item.valid || item.status === "failed") rowClasses.push("row-invalid");
  else if (item.status === "unknown" || item.duplicates.length > 0) rowClasses.push("row-duplicate");

  const selectable = isItemSelectable(item) && !state.running;
  const checkbox = el("input", {
    type: "checkbox",
    class: "row-checkbox",
    "aria-label": `Select draft ${item.index + 1}: ${typeof item.payload.title === "string" ? item.payload.title : item.activityType || "Untitled"}`,
    disabled: !selectable,
  });
  checkbox.checked = item.selected && isItemSelectable(item);
  checkbox.addEventListener("change", () => {
    item.selected = checkbox.checked;
    render();
  });

  const titleText =
    typeof item.payload.title === "string" && item.payload.title.trim()
      ? item.payload.title.trim()
      : "Untitled draft";
  const dateText = typeof item.payload.activityDate === "string" ? item.payload.activityDate : "";
  const metricsText = summarizeItemMetrics(item.payload);
  const tags = Array.isArray(item.payload.tags)
    ? item.payload.tags.filter((t): t is string => typeof t === "string")
    : [];

  const metaParts = [dateText, metricsText, tags.length > 0 ? tags.slice(0, 4).join(", ") : ""].filter(Boolean);

  const summary = el(
    "summary",
    { class: "item-summary" },
    el(
      "div",
      { class: "summary-content" },
      el(
        "div",
        { class: "summary-top" },
        el(
          "div",
          { class: "summary-title-group" },
          el("span", { class: "badge badge-info" }, item.activityType || "unknown"),
          el("span", { class: "item-title" }, titleText),
        ),
        renderStatusBadges(item),
      ),
      metaParts.length > 0 ? el("div", { class: "summary-meta" }, metaParts.join(" · ")) : null,
    ),
  );

  const details = el("details", { class: "item-details" }, summary);
  details.open = state.expandedIndices.has(item.index);

  details.addEventListener("toggle", () => {
    if (details.open) {
      state.expandedIndices.add(item.index);
      void ensureTagsLoaded();
      void ensureSchemaForType(item.activityType);
    } else {
      state.expandedIndices.delete(item.index);
    }
    syncToggleAllButton();
  });

  const body = el("div", { class: "item-body" });

  if (item.status === "unknown") {
    const canOpenLinks = Boolean(app.getHostCapabilities()?.openLinks);
    const cleanedDetail = item.submitError
      ? item.submitError.replace(/[;\s]*Check Advocu(?: \([^)]*\))? before retrying\.?$/i, "").trim()
      : "";
    const unknownBanner = el(
      "div",
      { class: "banner banner-warning" },
      el("div", { class: "banner-title" }, "This draft may have been created. Check Advocu before retrying."),
      cleanedDetail ? el("div", undefined, cleanedDetail) : null,
    );
    if (canOpenLinks) {
      const openBtn = el("button", { type: "button", class: "btn btn-sm" }, "Open in Advocu");
      openBtn.style.alignSelf = "flex-start";
      openBtn.addEventListener("click", () => openExternal(state.portalUrl));
      unknownBanner.append(openBtn);
    }
    body.append(unknownBanner);
  } else if (item.submitError) {
    body.append(
      el(
        "div",
        { class: "banner banner-danger" },
        el("div", { class: "banner-title" }, "Submission failed"),
        el("div", undefined, item.submitError),
      ),
    );
  }

  if (item.error) {
    body.append(
      el(
        "div",
        { class: "banner banner-danger" },
        el("div", { class: "banner-title" }, "Validation error — fix fields and click Validate"),
        el("div", undefined, item.error),
      ),
    );
  }

  if (item.warnings.length > 0) {
    const warnList = el("ul", { class: "warning-list" });
    for (const warning of item.warnings) {
      warnList.append(el("li", undefined, warning));
    }
    body.append(
      el("div", { class: "banner banner-warning" }, el("div", { class: "banner-title" }, "Warnings"), warnList),
    );
  }

  const dupBox = renderDuplicateBox(item);
  if (dupBox) body.append(dupBox);

  if (item.status === "created") {
    body.append(
      el(
        "div",
        { class: "banner banner-success" },
        el(
          "div",
          { class: "banner-title" },
          item.createdId
            ? `Draft created (${item.createdId}) — review and submit in Advocu.`
            : "Draft created — review and submit in Advocu.",
        ),
      ),
    );
  }

  body.append(renderFieldEditor(item));

  const locked = state.running || item.status === "created" || item.status === "submitting";
  const validating = state.validatingIndices.has(item.index);
  const dupChecking = state.dupCheckingIndices.has(item.index);

  const validateBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: locked || validating },
    validating ? "Validating…" : "Validate draft",
  );
  validateBtn.addEventListener("click", () => void validateItem(item));

  const dupBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: locked || dupChecking },
    dupChecking ? "Checking…" : "Re-check duplicates",
  );
  dupBtn.addEventListener("click", () => void recheckItemDuplicates(item));

  const leftActions = el("div", { class: "item-actions-left" }, validateBtn, dupBtn);

  if (state.community.toLowerCase() === "gde" && state.schemaCache.get(item.activityType)) {
    const toggleJsonBtn = el(
      "button",
      { type: "button", class: "btn btn-sm", disabled: locked },
      item.rawJsonMode ? "Form fields" : "Raw JSON",
    );
    toggleJsonBtn.addEventListener("click", () => {
      if (item.rawJsonMode) {
        try {
          const parsed = JSON.parse(item.rawJsonText);
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            item.payload = parsed as JsonObject;
            item.rawJsonMode = false;
            item.error = null;
          } else {
            item.error = "Raw JSON must be an object before switching to form fields.";
          }
        } catch {
          item.error = "Fix invalid JSON syntax before switching to form fields.";
        }
      } else {
        item.rawJsonText = JSON.stringify(item.payload, null, 2);
        item.rawJsonMode = true;
      }
      render();
    });
    leftActions.append(toggleJsonBtn);
  }

  const rightActions = el("div", { class: "item-actions-right" });
  const busyValidatingAny = state.validatingIndices.size > 0;
  const renderRightActions = (): void => {
    rightActions.replaceChildren();
    if (item.status === "failed" && item.valid && !state.running) {
      const retryBtn = el(
        "button",
        { type: "button", class: "btn btn-sm btn-primary", disabled: busyValidatingAny },
        "Retry draft",
      );
      retryBtn.addEventListener("click", () => void submitQueue([item.index]));
      rightActions.append(retryBtn);
    } else if (item.status === "unknown" && item.valid && !state.running) {
      if (state.confirmRetryUnknownArmedAt.has(item.index)) {
        // Place Confirm before Cancel (right-aligned) so a double-click on Retry lands on Cancel, not Confirm.
        const confirmBtn = el(
          "button",
          { type: "button", class: "btn btn-sm btn-danger", disabled: busyValidatingAny },
          "Confirm: retry anyway",
        );
        confirmBtn.addEventListener("click", () => {
          const armedAt = state.confirmRetryUnknownArmedAt.get(item.index);
          if (!canConfirmUnknownItemRetry(armedAt, Date.now(), busyValidatingAny || state.running)) {
            return;
          }
          state.confirmRetryUnknownArmedAt.delete(item.index);
          void submitQueue([item.index], true);
        });
        const cancelConfirmBtn = el("button", { type: "button", class: "btn btn-sm" }, "Cancel");
        cancelConfirmBtn.addEventListener("click", () => {
          state.confirmRetryUnknownArmedAt.delete(item.index);
          renderRightActions();
        });
        rightActions.append(confirmBtn, cancelConfirmBtn);
      } else {
        const retryUnknownBtn = el(
          "button",
          { type: "button", class: "btn btn-sm" },
          "I checked Advocu — Retry",
        );
        retryUnknownBtn.addEventListener("click", () => {
          state.confirmRetryUnknownArmedAt.set(item.index, Date.now());
          renderRightActions();
        });
        rightActions.append(retryUnknownBtn);
      }
    }
  };
  renderRightActions();

  const disarmRowRetryOnEdit = (): void => {
    if (state.confirmRetryUnknownArmedAt.delete(item.index)) {
      renderRightActions();
    }
  };
  body.addEventListener("input", disarmRowRetryOnEdit);
  body.addEventListener("change", disarmRowRetryOnEdit);

  body.append(el("div", { class: "item-actions" }, leftActions, rightActions));
  details.append(body);

  return el("div", { class: rowClasses.join(" ") }, el("div", { class: "row-check-wrap" }, checkbox), details);
}

function syncToggleAllButton(): void {
  const btn = rootEl.querySelector('[command="--toggle-all"]');
  if (!btn) return;
  const allOpen = state.items.length > 0 && state.items.every((item) => state.expandedIndices.has(item.index));
  btn.setAttribute("aria-expanded", String(allOpen));
}

function toggleAllItems(): void {
  const allOpen = state.items.length > 0 && state.items.every((item) => state.expandedIndices.has(item.index));
  if (allOpen) {
    state.expandedIndices.clear();
  } else {
    for (const item of state.items) {
      state.expandedIndices.add(item.index);
      void ensureSchemaForType(item.activityType);
    }
    void ensureTagsLoaded();
  }
  render();
}

function render(): void {
  if (state.phase === "loading") {
    rootEl.replaceChildren(
      el("section", { class: "card loading-card" }, el("p", { class: "muted" }, "Preparing batch draft triage queue…")),
    );
    return;
  }

  if (state.phase === "error") {
    rootEl.replaceChildren(
      el(
        "section",
        { class: "card loading-card" },
        el(
          "div",
          { class: "banner banner-danger" },
          el("div", { class: "banner-title" }, "Could not load batch draft candidates"),
          el("div", undefined, state.errorMessage || "An unexpected error occurred."),
        ),
      ),
    );
    return;
  }

  const summary = computeBatchSummary(state.items);
  const canOpenLinks = Boolean(app.getHostCapabilities()?.openLinks);

  const pills = el(
    "div",
    { class: "pill-strip" },
    el("span", { class: "badge badge-info" }, state.community),
    el("span", { class: "badge" }, `${summary.total} candidate${summary.total === 1 ? "" : "s"}`),
    summary.ready > 0 ? el("span", { class: "badge badge-success" }, `${summary.ready} ready`) : null,
    summary.invalid > 0 ? el("span", { class: "badge badge-danger" }, `${summary.invalid} need fix`) : null,
    summary.withDuplicates > 0
      ? el("span", { class: "badge badge-warning" }, `${summary.withDuplicates} possible dup`)
      : null,
    summary.created > 0 ? el("span", { class: "badge badge-success" }, `${summary.created} created`) : null,
    summary.unknown > 0 ? el("span", { class: "badge badge-warning" }, `${summary.unknown} unknown`) : null,
    summary.failed > 0 ? el("span", { class: "badge badge-danger" }, `${summary.failed} failed`) : null,
  );

  const header = el(
    "header",
    { class: "header" },
    el(
      "div",
      { class: "header-main" },
      el("div", { class: "title-row" }, el("h1", undefined, "Batch Draft Triage Queue")),
      el(
        "p",
        { class: "subtitle" },
        "Review, edit, and select candidate drafts to create. Created entries remain unsubmitted drafts in Advocu.",
      ),
    ),
    pills,
  );

  const allOpen = state.items.length > 0 && state.items.every((item) => state.expandedIndices.has(item.index));
  const toggleAllBtn = el(
    "button",
    {
      type: "button",
      class: "btn btn-sm",
      commandfor: "triage-queue",
      command: "--toggle-all",
      "aria-expanded": String(allOpen),
    },
    el("span", { class: "label-expand" }, "Expand all"),
    el("span", { class: "label-collapse" }, "Collapse all"),
  );
  if (!Object.hasOwn(HTMLButtonElement.prototype, "commandForElement")) {
    toggleAllBtn.addEventListener("click", () => toggleAllItems());
  }

  const selectReadyBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: state.running },
    "Select all ready",
  );
  selectReadyBtn.addEventListener("click", () => {
    if (state.running) return;
    state.items = applySelectionPreset(state.items, "all_ready");
    render();
  });

  const skipDupsBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: state.running || summary.withDuplicates === 0 },
    "Skip duplicates",
  );
  skipDupsBtn.addEventListener("click", () => {
    if (state.running) return;
    state.items = applySelectionPreset(state.items, "skip_duplicates");
    render();
  });

  const clearSelBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: state.running || summary.selected === 0 },
    "Clear selection",
  );
  clearSelBtn.addEventListener("click", () => {
    if (state.running) return;
    state.items = applySelectionPreset(state.items, "none");
    render();
  });

  const leftTools = el("div", { class: "toolbar-group" }, selectReadyBtn, skipDupsBtn, clearSelBtn, toggleAllBtn);
  const rightTools = el("div", { class: "toolbar-group" });

  if (state.running) {
    const cancelBtn = el(
      "button",
      { type: "button", class: "btn btn-danger", disabled: state.cancelRequested },
      state.cancelRequested ? "Cancelling…" : "Cancel remaining",
    );
    cancelBtn.addEventListener("click", () => requestCancelRun());
    rightTools.append(cancelBtn);
  } else {
    const busyValidating = state.validatingIndices.size > 0;
    if (summary.failed > 0) {
      const retryFailedBtn = el(
        "button",
        { type: "button", class: "btn", disabled: busyValidating },
        `Retry ${summary.failed} failed`,
      );
      retryFailedBtn.addEventListener("click", () => {
        const failedIds = state.items.filter((i) => i.status === "failed" && i.valid).map((i) => i.index);
        void submitQueue(failedIds);
      });
      rightTools.append(retryFailedBtn);
    }

    const submitLabel =
      summary.selected === 0
        ? "Create Selected Drafts"
        : `Create ${summary.selected} Selected Draft${summary.selected === 1 ? "" : "s"}`;
    const submitBtn = el(
      "button",
      { type: "button", class: "btn btn-primary", disabled: summary.selected === 0 || busyValidating },
      submitLabel,
    );
    submitBtn.addEventListener("click", () => void submitQueue());
    rightTools.append(submitBtn);
  }

  const toolbar = el("div", { class: "toolbar" }, leftTools, rightTools);

  let progressPanel: HTMLElement | null = null;
  if (state.runOutcome !== "idle") {
    const progLabel = el(
      "span",
      { class: "progress-label", id: "batch-progress-label" },
      `Submission progress (${state.runCompleted}/${state.runTotal})`,
    );
    const progBar = el("progress", {
      class: "batch-progress",
      max: String(Math.max(1, state.runTotal)),
      value: String(state.runCompleted),
      "aria-labelledby": "batch-progress-label",
    });
    const statusLine = el("p", { class: "progress-status", role: "status", "aria-live": "polite" }, state.runStatusText);

    const headerRight = el("div", { class: "toolbar-group" });
    if (canOpenLinks && (summary.created > 0 || summary.unknown > 0)) {
      const openBtn = el("button", { type: "button", class: "btn btn-sm" }, "Open in Advocu");
      openBtn.addEventListener("click", () => openExternal(state.portalUrl));
      headerRight.append(openBtn);
    }

    progressPanel = el(
      "section",
      { class: "progress-panel" },
      el("div", { class: "progress-header" }, progLabel, headerRight),
      progBar,
      statusLine,
    );
  }

  const queueSection = el("section", {
    class: "queue-list",
    id: "triage-queue",
    "aria-label": "Candidate activity drafts",
  });

  if (state.duplicateCheckError) {
    queueSection.append(
      el(
        "div",
        { class: "banner banner-warning" },
        el("div", { class: "banner-title" }, "Duplicate check unavailable"),
        el("div", undefined, state.duplicateCheckError),
      ),
    );
  } else if (state.duplicatesChecked) {
    const scanWindow = state.duplicatesScannedFrom
      ? `Scanned submitted activities from ${state.duplicatesScannedFrom} onward.`
      : "Scanned submitted activities.";
    const truncNote = state.duplicatesTruncated
      ? " Page cap reached; the most recent submissions after the last fetched page were not checked."
      : "";
    queueSection.append(
      el(
        "div",
        { class: "banner banner-info" },
        `${scanWindow}${truncNote} Unsubmitted drafts cannot be checked via the Advocu Personal API.`,
      ),
    );
  }

  for (const item of state.items) {
    queueSection.append(renderItemRow(item));
  }

  const footer = el(
    "footer",
    { class: "footer-bar" },
    el(
      "span",
      { class: "muted" },
      "Sequential submission paces requests to respect Advocu's 30 req/min limit. Created drafts stay unsubmitted until reviewed in Advocu.",
    ),
    canOpenLinks
      ? (() => {
          const btn = el("button", { type: "button", class: "btn btn-sm" }, "Open Advocu Portal");
          btn.addEventListener("click", () => openExternal(state.portalUrl));
          return btn;
        })()
      : null,
  );

  const card = el("section", { class: "card" }, header, toolbar, progressPanel, queueSection, footer);
  rootEl.replaceChildren(card);
}

document.addEventListener(
  "command",
  (event) => {
    const cmdEvent = event as Event & { command?: string };
    if (cmdEvent.command !== "--toggle-all") return;
    toggleAllItems();
  },
  { capture: true },
);

function applyHostContext(ctx: McpUiHostContext | undefined): void {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

function hydrateFromResult(result: ToolResultLike): void {
  runGeneration += 1;
  state.cancelRequested = true;
  state.running = false;
  if (activeSleepCancel) activeSleepCancel();

  const { data, errorText } = extractResultPayload(result);
  if (errorText || !data) {
    state.phase = "error";
    state.errorMessage = errorText || "No batch draft data was returned.";
    render();
    return;
  }

  state.community = typeof data.community === "string" && data.community.trim() ? data.community.trim() : "gde";
  state.portalUrl = safePortalUrl(state.community, data.portal_url);
  state.strictTags = Boolean(data.strict_tags);
  state.duplicatesChecked = Boolean(data.duplicates_checked);
  state.duplicatesScannedFrom = typeof data.duplicates_scanned_from === "string" ? data.duplicates_scanned_from : null;
  state.duplicatesTruncated = Boolean(data.duplicates_truncated);
  state.duplicateCheckError = typeof data.duplicate_check_error === "string" ? data.duplicate_check_error : null;
  state.note = typeof data.note === "string" ? data.note : null;
  state.items = parseBatchItems(data.items);
  state.expandedIndices.clear();
  state.validatingIndices.clear();
  state.dupCheckingIndices.clear();
  state.confirmRetryUnknownArmedAt.clear();
  state.runOutcome = "idle";
  state.runTotal = 0;
  state.runCompleted = 0;
  state.runStatusText = "";
  state.contextSyncedSignature = "";
  state.phase = "ready";

  // Expand invalid items immediately so validation errors are visible without extra clicks.
  for (const item of state.items) {
    if (!item.valid) {
      state.expandedIndices.add(item.index);
      void ensureSchemaForType(item.activityType);
    }
  }
  if (state.expandedIndices.size > 0) {
    void ensureTagsLoaded();
  }

  render();
  const summary = computeBatchSummary(state.items);
  announce(`Loaded ${summary.total} candidate drafts (${summary.ready} ready, ${summary.invalid} need fixes).`);
}

app.ontoolinput = () => {
  state.phase = "loading";
  render();
};

app.ontoolresult = (result) => {
  hydrateFromResult(result as ToolResultLike);
};

app.ontoolcancelled = () => {
  if (state.phase === "loading") {
    state.phase = "error";
    state.errorMessage = "Batch draft preparation was cancelled.";
    render();
  }
};

app.onhostcontextchanged = (ctx) => {
  applyHostContext(ctx);
};

await app.connect();
applyHostContext(app.getHostContext());
