import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
  type McpUiHostContext,
} from "@modelcontextprotocol/ext-apps/app-with-deps";
import {
  type DraftRetryState,
  applyDraftSubmitOutcome,
  armUnknownRetry,
  canConfirmUnknownRetry,
  classifyDraftSubmitResponse,
  createInitialRetryState,
  disarmUnknownRetry,
  extractAdvocuPortalUrl,
  isUncertainToolErrorText,
  parseDuplicateCheckResult,
  shouldAllowFormSubmit,
} from "./draft-editor-logic";
import { buildUnknownDraftContextMessage, buildWriteContextMessage } from "./model-context";

type JsonObject = Record<string, unknown>;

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

interface DuplicateMatch {
  id: string;
  type: string;
  title?: string;
  date?: string;
  url?: string;
  reasons?: string[];
  score?: number;
}

type EditorMode = "draft" | "update";

interface AppState {
  phase: "loading" | "editing" | "confirmed" | "error";
  mode: EditorMode;
  activityType: string;
  activityId: string | null;
  community: string;
  portalUrl: string;
  data: JsonObject;
  existing: JsonObject | null;
  richTextFields: string[];
  schema: ActivitySchemaPayload | null;
  validTags: string[];
  warnings: string[];
  errorMessage: string | null;
  duplicates: DuplicateMatch[];
  duplicatesChecked: boolean;
  duplicatesLoading: boolean;
  duplicatesError: string | null;
  duplicatesTruncated: boolean;
  strictTags: boolean;
  allowHtmlDowngrade: boolean;
  retry: DraftRetryState;
  confirmedId: string | null;
  confirmedNote: string | null;
  rawJsonMode: boolean;
  rawJsonText: string;
}

const RICH_TEXT_FIELD_NAMES = new Set([
  "description",
  "additionalInfo",
  "whyIsSignificant",
  "productDescription",
  "additionalLinks",
]);

const LOCATION_FIELDS = ["country", "city", "cityState", "cityPlaceId"];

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

const app = new App({ name: "Advocu Draft & Update Review", version: "0.1.0" }, {});

const DEFAULT_PORTAL_URL = "https://app.advocu.com/activities";

const state: AppState = {
  phase: "loading",
  mode: "draft",
  activityType: "",
  activityId: null,
  community: "gde",
  portalUrl: `${DEFAULT_PORTAL_URL}?communityslug=gde`,
  data: {},
  existing: null,
  richTextFields: [],
  schema: null,
  validTags: [],
  warnings: [],
  errorMessage: null,
  duplicates: [],
  duplicatesChecked: false,
  duplicatesLoading: false,
  duplicatesError: null,
  duplicatesTruncated: false,
  strictTags: false,
  allowHtmlDowngrade: false,
  retry: createInitialRetryState(),
  confirmedId: null,
  confirmedNote: null,
  rawJsonMode: false,
  rawJsonText: "{}",
};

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

function cloneData(obj: JsonObject): JsonObject {
  return JSON.parse(JSON.stringify(obj ?? {})) as JsonObject;
}

function cleanPayload(raw: JsonObject): JsonObject {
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
      const nested = cleanPayload(val as JsonObject);
      if (Object.keys(nested).length > 0) out[key] = nested;
      continue;
    }
    out[key] = val;
  }
  return out;
}

function formatValueForDisplay(val: unknown): string {
  if (val === undefined || val === null || val === "") return "—";
  if (Array.isArray(val)) return val.length ? val.join(", ") : "—";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

function looksLikeHtml(value: unknown): boolean {
  return typeof value === "string" && /<[a-z][^>]*>/i.test(value);
}

function hasHtmlDowngradeRisk(): boolean {
  if (state.mode !== "update" || state.richTextFields.length === 0) return false;
  return state.richTextFields.some((field) => {
    const proposed = state.data[field];
    return typeof proposed === "string" && proposed.trim().length > 0 && !looksLikeHtml(proposed);
  });
}

async function hydrateMetadata(): Promise<void> {
  const isGde = state.community.toLowerCase() === "gde";
  const promises: Promise<void>[] = [];

  if (isGde && state.activityType) {
    promises.push(
      app
        .callServerTool({
          name: "activity_schema",
          arguments: { activity_type: state.activityType },
        })
        .then((res) => {
          const { data } = extractResultPayload(res as ToolResultLike);
          if (data && data.schema && typeof data.schema === "object") {
            state.schema = data as unknown as ActivitySchemaPayload;
            state.rawJsonMode = false;
          } else {
            state.schema = null;
            state.rawJsonMode = true;
            state.rawJsonText = JSON.stringify(state.data, null, 2);
          }
        })
        .catch(() => {
          state.schema = null;
          state.rawJsonMode = true;
          state.rawJsonText = JSON.stringify(state.data, null, 2);
        }),
    );

    promises.push(
      app
        .callServerTool({
          name: "list_tags",
          arguments: { scope: state.mode === "draft" ? "draft" : "all" },
        })
        .then((res) => {
          state.validTags = extractListPayload(res as ToolResultLike);
        })
        .catch(() => {
          state.validTags = [];
        }),
    );
  } else {
    state.schema = null;
    state.validTags = [];
    state.rawJsonMode = true;
    state.rawJsonText = JSON.stringify(state.data, null, 2);
  }

  if (state.mode === "update" && state.activityId && !state.existing) {
    promises.push(
      app
        .callServerTool({
          name: "get_activity",
          arguments: { activity_id: state.activityId, include_raw_rich_text: true },
        })
        .then((res) => {
          const { data } = extractResultPayload(res as ToolResultLike);
          if (data) {
            state.existing = (data.data && typeof data.data === "object" ? data.data : data) as JsonObject;
            state.richTextFields = Array.isArray(data.rich_text_fields)
              ? data.rich_text_fields.filter((f): f is string => typeof f === "string")
              : [];
          }
        })
        .catch(() => {
          // Non-fatal: diff falls back to showing proposed fields only.
        }),
    );
  }

  await Promise.all(promises);
  render();

  if (state.mode === "draft" && state.phase === "editing" && !state.duplicatesChecked) {
    void runDuplicateCheck();
  }
}

async function runDuplicateCheck(): Promise<void> {
  const effective = getEffectiveData();
  if (effective.parseError || !effective.payload) {
    state.duplicatesChecked = false;
    state.duplicates = [];
    state.duplicatesError = effective.parseError ?? "Fix the JSON payload before checking duplicates.";
    state.duplicatesTruncated = false;
    render();
    return;
  }

  const title = typeof effective.payload.title === "string" ? effective.payload.title.trim() : "";
  const activityUrl = typeof effective.payload.activityUrl === "string" ? effective.payload.activityUrl.trim() : "";
  const activityDate = typeof effective.payload.activityDate === "string" ? effective.payload.activityDate.trim() : "";
  if (!title && !activityUrl && !activityDate) {
    state.duplicatesChecked = false;
    state.duplicates = [];
    state.duplicatesError = null;
    state.duplicatesTruncated = false;
    render();
    return;
  }

  state.duplicatesLoading = true;
  state.duplicatesError = null;
  render();
  try {
    const args: JsonObject = {};
    if (title) args.title = title;
    if (activityUrl) args.activity_url = activityUrl;
    if (activityDate) args.activity_date = activityDate;
    if (state.activityType) args.activity_type = state.activityType;
    const res = await app.callServerTool({ name: "find_duplicate_activities", arguments: args });
    const { data, errorText } = extractResultPayload(res as ToolResultLike);
    const parsed = parseDuplicateCheckResult(data, errorText);
    state.duplicatesChecked = parsed.checked;
    state.duplicates = parsed.matches;
    state.duplicatesError = parsed.error;
    state.duplicatesTruncated = parsed.truncated;
  } catch (err) {
    state.duplicatesChecked = false;
    state.duplicates = [];
    state.duplicatesError = err instanceof Error ? err.message : "Duplicate check failed.";
    state.duplicatesTruncated = false;
  } finally {
    state.duplicatesLoading = false;
    render();
  }
}

function getEffectiveData(): { payload: JsonObject | null; parseError: string | null } {
  if (state.rawJsonMode) {
    try {
      const parsed = JSON.parse(state.rawJsonText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return { payload: null, parseError: "Payload must be a JSON object." };
      }
      return { payload: cleanPayload(parsed as JsonObject), parseError: null };
    } catch (err) {
      return {
        payload: null,
        parseError: `Invalid JSON payload: ${err instanceof Error ? err.message : "parse error"}`,
      };
    }
  }
  return { payload: cleanPayload(state.data), parseError: null };
}

async function runServerValidation(): Promise<void> {
  state.retry = disarmUnknownRetry(state.retry);
  const { payload, parseError } = getEffectiveData();
  if (parseError || !payload) {
    state.errorMessage = parseError ?? "Payload is empty.";
    announce(state.errorMessage);
    render();
    return;
  }

  state.retry = { ...state.retry, validating: true };
  state.errorMessage = null;
  render();

  try {
    if (state.mode === "draft") {
      const res = await app.callServerTool({
        name: "create_activity_draft",
        arguments: {
          activity_type: state.activityType,
          data: payload,
          strict_tags: state.strictTags,
          dry_run: true,
        },
      });
      const { data, errorText } = extractResultPayload(res as ToolResultLike);
      if (errorText) {
        state.errorMessage = errorText;
        announce(`Validation failed: ${errorText}`);
      } else if (data) {
        if (data.payload && typeof data.payload === "object") {
          state.data = cloneData(data.payload as JsonObject);
          state.rawJsonText = JSON.stringify(state.data, null, 2);
        }
        state.warnings = Array.isArray(data.warnings)
          ? data.warnings.filter((w): w is string => typeof w === "string")
          : [];
        announce(
          state.warnings.length
            ? `Validation passed with ${state.warnings.length} warning(s).`
            : "Validation passed with no issues.",
        );
      }
    } else if (state.activityId) {
      const res = await app.callServerTool({
        name: "update_activity",
        arguments: {
          activity_id: state.activityId,
          activity_type: state.activityType || undefined,
          data: payload,
          strict_tags: state.strictTags,
          allow_html_downgrade: state.allowHtmlDowngrade,
          dry_run: true,
        },
      });
      const { data, errorText } = extractResultPayload(res as ToolResultLike);
      if (errorText) {
        state.errorMessage = errorText;
        announce(`Validation failed: ${errorText}`);
      } else if (data) {
        const body = data.body as JsonObject | undefined;
        if (body && body.data && typeof body.data === "object") {
          state.data = cloneData(body.data as JsonObject);
          state.rawJsonText = JSON.stringify(state.data, null, 2);
        }
        state.warnings = Array.isArray(data.warnings)
          ? data.warnings.filter((w): w is string => typeof w === "string")
          : [];
        announce("Update preview validated.");
      }
    }
  } catch (err) {
    state.errorMessage = err instanceof Error ? err.message : "Validation request failed.";
    announce(state.errorMessage);
  } finally {
    state.retry = { ...state.retry, validating: false };
    render();
  }
}

async function handleSubmit(form: HTMLFormElement, options?: { confirmedUnknownRetry?: boolean }): Promise<void> {
  const confirmedUnknownRetry = options?.confirmedUnknownRetry === true;
  if (confirmedUnknownRetry) {
    if (!canConfirmUnknownRetry(state.retry, Date.now())) {
      return;
    }
  } else if (!shouldAllowFormSubmit(state.mode, state.retry)) {
    return;
  }

  if (!state.rawJsonMode && !form.checkValidity()) {
    const firstInvalid = form.querySelector<HTMLElement>(":invalid");
    if (firstInvalid) {
      firstInvalid.setAttribute("aria-invalid", "true");
      firstInvalid.focus();
    }
    announce("Please fix the highlighted form errors before submitting.");
    return;
  }

  const { payload, parseError } = getEffectiveData();
  if (parseError || !payload) {
    state.errorMessage = parseError ?? "Payload cannot be empty.";
    announce(state.errorMessage);
    render();
    return;
  }
  if (state.mode === "update" && Object.keys(payload).length === 0) {
    state.errorMessage = "Enter at least one field to update.";
    announce(state.errorMessage);
    render();
    return;
  }

  state.retry = { ...disarmUnknownRetry(state.retry), submitting: true };
  state.errorMessage = null;
  render();

  try {
    if (state.mode === "draft") {
      const res = await app.callServerTool({
        name: "app_submit_draft",
        arguments: {
          activity_type: state.activityType,
          data: payload,
          strict_tags: state.strictTags,
        },
      });
      const { data, errorText } = extractResultPayload(res as ToolResultLike);
      if (data && typeof data.community === "string") state.community = data.community;
      if (data && data.portal_url) state.portalUrl = safePortalUrl(state.community, data.portal_url);

      const classified = classifyDraftSubmitResponse(data, errorText);
      state.retry = applyDraftSubmitOutcome(state.retry, classified);

      if (classified.status === "unknown") {
        const reason = state.retry.unknownReason ?? "This draft may have been created. Check Advocu before retrying.";
        notifyModelOfUnknownDraft(reason, payload);
        announce(reason);
      } else if (classified.status === "failed") {
        state.errorMessage = classified.message ?? "Failed to create draft.";
        announce(state.errorMessage);
      } else {
        state.phase = "confirmed";
        state.confirmedId = classified.id;
        state.confirmedNote =
          data && typeof data.note === "string"
            ? data.note
            : "Draft created; review and submit it in the Advocu web portal.";
        if (data && data.payload && typeof data.payload === "object") {
          state.data = cloneData(data.payload as JsonObject);
        }
        state.warnings =
          data && Array.isArray(data.warnings)
            ? data.warnings.filter((w): w is string => typeof w === "string")
            : [];
        notifyModelOfWrite();
        announce("Draft created in Advocu.");
      }
    } else if (state.activityId) {
      const res = await app.callServerTool({
        name: "app_apply_update",
        arguments: {
          activity_id: state.activityId,
          activity_type: state.activityType || undefined,
          data: payload,
          strict_tags: state.strictTags,
          allow_html_downgrade: state.allowHtmlDowngrade,
        },
      });
      const { data, errorText } = extractResultPayload(res as ToolResultLike);
      if (errorText || !data) {
        state.errorMessage = errorText ?? "Failed to apply update.";
        announce(state.errorMessage);
      } else {
        state.phase = "confirmed";
        state.confirmedId = typeof data.id === "string" ? data.id : state.activityId;
        state.confirmedNote = "Activity updated in Advocu.";
        if (data.data && typeof data.data === "object") {
          state.data = cloneData(data.data as JsonObject);
        }
        state.warnings = Array.isArray(data.warnings)
          ? data.warnings.filter((w): w is string => typeof w === "string")
          : [];
        if (typeof data.community === "string") state.community = data.community;
        state.portalUrl = safePortalUrl(state.community, data.portal_url);
        notifyModelOfWrite();
        announce("Activity updated in Advocu.");
      }
    }
  } catch (err) {
    const rawMsg = err instanceof Error ? err.message : "Request failed.";
    if (state.mode === "draft") {
      const reason = `${rawMsg} This draft may have been created. Check Advocu before retrying.`;
      state.retry = applyDraftSubmitOutcome(state.retry, { status: "unknown", id: null, message: reason });
      notifyModelOfUnknownDraft(reason, payload);
      announce(reason);
    } else {
      state.errorMessage = rawMsg;
      announce(state.errorMessage);
    }
  } finally {
    state.retry = { ...state.retry, submitting: false };
    render();
  }
}

function notifyModelOfUnknownDraft(reason: string, submittedPayload: JsonObject): void {
  if (!app.getHostCapabilities()?.updateModelContext) return;
  const title = typeof submittedPayload.title === "string" ? submittedPayload.title : undefined;
  const msg = buildUnknownDraftContextMessage({
    activityType: state.activityType,
    title,
    portalUrl: state.portalUrl,
    reason,
  });
  void app
    .updateModelContext({
      content: [
        {
          type: "text",
          text: msg.text,
          _meta: { "com.google.antigravity/ui": { label: msg.label } },
        },
      ],
    })
    .catch(() => {
      // Non-fatal: the warning banner is already visible to the user.
    });
}

function notifyModelOfWrite(): void {
  if (!app.getHostCapabilities()?.updateModelContext) return;
  const title = typeof state.data.title === "string" ? state.data.title : undefined;
  const msg = buildWriteContextMessage({
    mode: state.mode,
    id: state.confirmedId,
    activityType: state.activityType,
    title,
    portalUrl: state.portalUrl,
  });
  void app
    .updateModelContext({
      content: [
        {
          type: "text",
          text: msg.text,
          _meta: { "com.google.antigravity/ui": { label: msg.label } },
        },
      ],
    })
    .catch(() => {
      // Non-fatal: the write already succeeded in Advocu.
    });
}

function renderBanner(
  kind: "warn" | "err" | "ok" | "info",
  title: string,
  items: string[],
): HTMLElement {
  const list = el(
    "ul",
    { class: "banner-list" },
    ...items.map((text) => el("li", {}, text)),
  );
  return el(
    "div",
    {
      class: `banner banner-${kind}`,
      role: kind === "err" ? "alert" : "status",
    },
    el("p", { class: "banner-title" }, title),
    items.length > 0 ? list : null,
  );
}

function renderHeader(): HTMLElement {
  const titleText =
    state.phase === "confirmed"
      ? state.mode === "draft"
        ? "Advocu Draft Created"
        : "Advocu Activity Updated"
      : state.mode === "draft"
        ? "Review Activity Draft"
        : "Review Activity Update";

  const statusBadge =
    state.phase === "confirmed"
      ? el("span", { class: "badge badge-ok" }, state.mode === "draft" ? "Draft Saved" : "Updated")
      : el("span", { class: "badge badge-info" }, state.mode === "draft" ? "Dry-Run Preview" : "PATCH Preview");

  const typeBadge = state.activityType
    ? el("span", { class: "badge" }, state.activityType)
    : null;

  const idBadge =
    state.activityId && state.mode === "update"
      ? el("span", { class: "badge" }, `ID: ${state.activityId}`)
      : null;

  const commBadge =
    state.community && state.community.toLowerCase() !== "gde"
      ? el("span", { class: "badge badge-warn" }, state.community)
      : null;

  return el(
    "header",
    { class: "header" },
    el("div", { class: "header-title-group" }, el("h1", {}, titleText), typeBadge, idBadge, commBadge),
    statusBadge,
  );
}

function renderTagsField(): HTMLElement {
  const currentTags = Array.isArray(state.data.tags)
    ? state.data.tags.filter((t): t is string => typeof t === "string")
    : [];
  const validSet = new Set(state.validTags);
  const validLower = new Map(state.validTags.map((t) => [t.trim().toLowerCase(), t]));

  const chipsWrap = el("div", { class: "tags-chips", role: "list", "aria-label": "Selected tags" });
  if (currentTags.length === 0) {
    chipsWrap.append(el("span", { class: "hint" }, "No tags selected."));
  } else {
    currentTags.forEach((tag, idx) => {
      const known = state.validTags.length === 0 || validSet.has(tag);
      const removeBtn = el(
        "button",
        {
          type: "button",
          "aria-label": `Remove tag ${tag.trim()}`,
          title: `Remove ${tag.trim()}`,
        },
        "×",
      );
      removeBtn.addEventListener("click", () => {
        state.retry = disarmUnknownRetry(state.retry);
        const next = currentTags.filter((_, i) => i !== idx);
        if (next.length) state.data.tags = next;
        else delete state.data.tags;
        render();
      });
      chipsWrap.append(
        el(
          "span",
          {
            class: known ? "chip" : "chip chip-unknown",
            role: "listitem",
            title: known ? undefined : "Not in the known GDE tag list",
          },
          tag.trim(),
          !known ? el("span", { class: "hint" }, " (unknown)") : null,
          removeBtn,
        ),
      );
    });
  }

  const datalistId = "advocu-tags-datalist";
  const datalist = el(
    "datalist",
    { id: datalistId },
    ...state.validTags.map((tag) => el("option", { value: tag })),
  );

  const inputId = "field-tags-input";
  const input = el("input", {
    id: inputId,
    type: "text",
    list: datalistId,
    placeholder: state.validTags.length ? "Search or add a GDE tag…" : "Add a tag…",
    autocorrect: "off",
    autocapitalize: "none",
    spellcheck: "false",
    enterkeyhint: "done",
  });

  const addTag = () => {
    const raw = input.value;
    if (!raw.trim()) return;
    state.retry = disarmUnknownRetry(state.retry);
    const matched = validLower.get(raw.trim().toLowerCase()) ?? raw.trim();
    if (!currentTags.includes(matched)) {
      state.data.tags = [...currentTags, matched];
    }
    input.value = "";
    render();
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      addTag();
    }
  });

  const addBtn = el("button", { type: "button", class: "btn btn-sm" }, "Add tag");
  addBtn.addEventListener("click", addTag);

  const hintText =
    state.mode === "update"
      ? "PATCH replaces the full tag list. Include existing tags you want to keep."
      : `Choose from valid ${state.community.toUpperCase()} draft tags.`;

  return el(
    "div",
    { class: "field" },
    el("label", { for: inputId }, "Tags"),
    el("span", { class: "hint" }, hintText),
    chipsWrap,
    el("div", { class: "tag-input-row" }, input, addBtn),
    datalist,
  );
}

function renderSchemaField(key: string, rawProp: SchemaProperty): HTMLElement | null {
  const prop = unwrapSchemaProp(rawProp);
  const defs = state.schema?.schema.$defs ?? {};
  const refName = resolveRefName(prop.$ref);
  const refDef = refName ? defs[refName] : undefined;

  if (key === "tags") {
    return renderTagsField();
  }

  if (key === "private") {
    const id = "field-private";
    const checkbox = el("input", {
      id,
      name: "private",
      type: "checkbox",
      checked: state.data.private === true,
    });
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) {
        state.data.private = true;
      } else if ("private" in state.data) {
        delete state.data.private;
      }
      render();
    });
    return el(
      "div",
      { class: "checkbox-row" },
      checkbox,
      el("label", { for: id }, "Mark activity as private"),
    );
  }

  if (key === "metrics" && refDef?.properties) {
    const metricsObj =
      state.data.metrics && typeof state.data.metrics === "object"
        ? (state.data.metrics as JsonObject)
        : {};
    const fieldset = el(
      "fieldset",
      { class: "group" },
      el("legend", {}, "Metrics"),
    );
    if (state.mode === "update") {
      fieldset.append(
        el("span", { class: "hint" }, "PATCH replaces the metrics object when sent."),
      );
    }
    const grid = el("div", { class: "two-col" });
    for (const [mKey, mRaw] of Object.entries(refDef.properties)) {
      const mProp = unwrapSchemaProp(mRaw);
      const id = `field-metric-${mKey}`;
      const errId = `${id}-err`;
      const minVal = typeof mProp.minimum === "number" ? String(mProp.minimum) : "1";
      const val = metricsObj[mKey];
      const input = el("input", {
        id,
        name: `metrics.${mKey}`,
        type: "number",
        inputmode: "numeric",
        min: minVal,
        step: "1",
        value: val !== undefined && val !== null ? String(val) : "",
        "aria-invalid": "false",
        "data-error": errId,
      });
      input.addEventListener("input", () => {
        const nextMetrics: JsonObject = { ...metricsObj };
        if (input.value === "") {
          delete nextMetrics[mKey];
        } else {
          const parsed = Number.parseInt(input.value, 10);
          if (!Number.isNaN(parsed)) nextMetrics[mKey] = parsed;
        }
        if (Object.keys(nextMetrics).length > 0) state.data.metrics = nextMetrics;
        else delete state.data.metrics;
        input.setAttribute("aria-invalid", input.validity.valid ? "false" : "true");
        refreshDynamicSlots();
      });
      grid.append(
        el(
          "div",
          { class: "field" },
          el("label", { for: id }, fieldLabel(mKey)),
          input,
          el("div", { id: errId, class: "field-error" }, `Enter a whole number of at least ${minVal}.`),
        ),
      );
    }
    fieldset.append(grid);
    return fieldset;
  }

  const enumValues = refDef?.enum ?? prop.enum;
  if (enumValues && enumValues.length > 0) {
    const current = typeof state.data[key] === "string" ? (state.data[key] as string) : "";
    if (enumValues.length <= 5) {
      const fieldset = el("fieldset", { class: "group" }, el("legend", {}, fieldLabel(key)));
      const group = el("div", { class: "radio-group" });
      for (const option of enumValues) {
        const radioId = `field-${key}-${option.replace(/[^a-z0-9]+/gi, "-")}`;
        const radio = el("input", {
          id: radioId,
          type: "radio",
          name: key,
          value: option,
          checked: current === option,
        });
        radio.addEventListener("change", () => {
          state.retry = disarmUnknownRetry(state.retry);
          state.data[key] = option;
          render();
        });
        group.append(el("label", { class: "radio-option", for: radioId }, radio, option));
      }
      if (current) {
        const clearBtn = el("button", { type: "button", class: "btn btn-sm" }, "Clear");
        clearBtn.addEventListener("click", () => {
          state.retry = disarmUnknownRetry(state.retry);
          delete state.data[key];
          render();
        });
        group.append(clearBtn);
      }
      fieldset.append(group);
      return fieldset;
    }

    const id = `field-${key}`;
    const select = el(
      "select",
      { id, name: key },
      el("option", { value: "" }, "— Select —"),
      ...enumValues.map((option) => el("option", { value: option, selected: current === option }, option)),
    );
    select.addEventListener("change", () => {
      if (select.value) state.data[key] = select.value;
      else delete state.data[key];
      render();
    });
    return el("div", { class: "field" }, el("label", { for: id }, fieldLabel(key)), select);
  }

  if (key === "inPersonAttendees") {
    const eventFormat = state.data.eventFormat;
    if (eventFormat && eventFormat !== "Hybrid" && state.data[key] === undefined) {
      return null;
    }
    const id = "field-inPersonAttendees";
    const errId = `${id}-err`;
    const val = state.data[key];
    const input = el("input", {
      id,
      name: key,
      type: "number",
      inputmode: "numeric",
      min: "0",
      step: "1",
      value: val !== undefined && val !== null ? String(val) : "",
      "aria-invalid": "false",
      "data-error": errId,
    });
    input.addEventListener("input", () => {
      if (input.value === "") delete state.data[key];
      else {
        const parsed = Number.parseInt(input.value, 10);
        if (!Number.isNaN(parsed)) state.data[key] = parsed;
      }
      input.setAttribute("aria-invalid", input.validity.valid ? "false" : "true");
      refreshDynamicSlots();
    });
    return el(
      "div",
      { class: "field" },
      el("label", { for: id }, fieldLabel(key)),
      el("span", { class: "hint" }, "Accepted only when Event Format is Hybrid."),
      input,
      el("div", { id: errId, class: "field-error" }, "Enter 0 or a positive whole number."),
    );
  }

  const isRichText = RICH_TEXT_FIELD_NAMES.has(key);
  const id = `field-${key}`;
  const errId = `${id}-err`;
  const currentVal = typeof state.data[key] === "string" ? (state.data[key] as string) : "";

  if (isRichText) {
    const maxLen = typeof prop.maxLength === "number" ? prop.maxLength : 2000;
    const countEl = el("span", { class: "char-count" }, `${currentVal.length} / ${maxLen}`);
    const textarea = el("textarea", {
      id,
      name: key,
      maxlength: String(maxLen),
      "aria-invalid": "false",
      "data-error": errId,
    });
    textarea.value = currentVal;
    textarea.addEventListener("input", () => {
      if (textarea.value.trim()) state.data[key] = textarea.value;
      else delete state.data[key];
      countEl.textContent = `${textarea.value.length} / ${maxLen}`;
      textarea.setAttribute("aria-invalid", textarea.validity.valid ? "false" : "true");
      refreshDynamicSlots();
    });

    const isStoredHtml = state.mode === "update" && state.richTextFields.includes(key);
    return el(
      "div",
      { class: "field" },
      el(
        "div",
        { class: "field-label-row" },
        el("label", { for: id }, fieldLabel(key)),
        countEl,
      ),
      isStoredHtml
        ? el("span", { class: "hint" }, "Stored value contains HTML markup. Preserve HTML tags or allow plain-text downgrade below.")
        : null,
      textarea,
      el("div", { id: errId, class: "field-error" }, `Maximum length is ${maxLen} characters.`),
    );
  }

  const inputType = key === "activityDate" ? "date" : key === "activityUrl" ? "url" : "text";
  const attrs: Record<string, string | boolean | undefined> = {
    id,
    name: key,
    type: inputType,
    value: currentVal,
    "aria-invalid": "false",
    "data-error": errId,
  };
  if (typeof prop.minLength === "number") attrs.minlength = String(prop.minLength);
  if (typeof prop.maxLength === "number") attrs.maxlength = String(prop.maxLength);
  if (inputType === "url") {
    attrs.autocorrect = "off";
    attrs.autocapitalize = "none";
    attrs.spellcheck = "false";
    attrs.placeholder = "https://…";
  }

  const input = el("input", attrs);
  input.addEventListener("input", () => {
    if (input.value.trim()) state.data[key] = input.value;
    else delete state.data[key];
    input.setAttribute("aria-invalid", input.validity.valid ? "false" : "true");
    refreshDynamicSlots();
  });

  const constraintHint =
    typeof prop.minLength === "number" && typeof prop.maxLength === "number"
      ? `${prop.minLength}–${prop.maxLength} characters.`
      : inputType === "url"
        ? "Include https:// or http://."
        : null;

  const errorText =
    inputType === "url"
      ? "Enter a valid URL starting with https:// or http://."
      : typeof prop.minLength === "number"
        ? `Enter between ${prop.minLength} and ${prop.maxLength ?? 200} characters.`
        : "Enter a valid value.";

  return el(
    "div",
    { class: "field" },
    el("label", { for: id }, fieldLabel(key)),
    constraintHint ? el("span", { class: "hint" }, constraintHint) : null,
    input,
    el("div", { id: errId, class: "field-error" }, errorText),
  );
}

function renderUpdateDiffSection(): HTMLElement | null {
  if (state.mode !== "update") return null;
  const proposed = cleanPayload(state.data);
  const changedKeys = Object.keys(proposed);
  if (changedKeys.length === 0) return null;

  const rows = changedKeys.map((key) => {
    const curRaw = state.existing ? state.existing[key] : undefined;
    const nextRaw = proposed[key];
    return el(
      "tr",
      {},
      el("th", { scope: "row" }, fieldLabel(key)),
      el("td", { class: "diff-old", "data-label": "Current" }, formatValueForDisplay(curRaw)),
      el("td", { class: "diff-new", "data-label": "Proposed" }, formatValueForDisplay(nextRaw)),
    );
  });

  const captionId = "diff-table-caption";
  const table = el(
    "table",
    { class: "diff-table" },
    el("caption", { id: captionId, class: "visually-hidden" }, "Current versus proposed field values"),
    el(
      "thead",
      {},
      el("tr", {}, el("th", { scope: "col" }, "Field"), el("th", { scope: "col" }, "Current"), el("th", { scope: "col" }, "Proposed")),
    ),
    el("tbody", {}, ...rows),
  );

  return el(
    "section",
    { class: "section-card" },
    el("div", { class: "section-header" }, el("h2", {}, "Proposed PATCH Diff")),
    el("div", { class: "table-wrapper", tabindex: "0", role: "region", "aria-labelledby": captionId }, table),
  );
}

function renderDuplicatesSection(): HTMLElement | null {
  if (state.mode !== "draft") return null;

  const refreshBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: state.duplicatesLoading },
    state.duplicatesLoading ? "Checking…" : "Check Duplicates",
  );
  refreshBtn.addEventListener("click", () => {
    void runDuplicateCheck();
  });

  const header = el(
    "div",
    { class: "section-header" },
    el(
      "h2",
      {},
      state.duplicates.length > 0
        ? `Possible Duplicates (${state.duplicates.length})`
        : "Duplicate Check",
    ),
    refreshBtn,
  );

  let body: HTMLElement;
  if (state.duplicatesLoading) {
    body = el("span", { class: "hint" }, "Scanning submitted Advocu activities…");
  } else if (state.duplicatesError) {
    body = renderBanner("warn", "Duplicate check did not complete", [
      state.duplicatesError,
      "Click Check Duplicates to try again, or check Advocu before creating this draft.",
    ]);
  } else if (state.duplicates.length > 0) {
    body = el(
      "div",
      { class: "form-grid" },
      ...(state.duplicatesTruncated
        ? [
            el(
              "span",
              { class: "hint" },
              "Scan was truncated; the most recent submitted activities may not have been checked.",
            ),
          ]
        : []),
      ...state.duplicates.map((match) =>
        el(
          "div",
          { class: "dup-item" },
          el("div", { class: "dup-title" }, match.title || match.id),
          el(
            "div",
            { class: "dup-meta" },
            [match.type, match.date, match.reasons?.join(", ")].filter(Boolean).join(" · "),
          ),
        ),
      ),
    );
  } else if (state.duplicatesChecked) {
    body = el(
      "span",
      { class: "hint" },
      state.duplicatesTruncated
        ? "No matching activities found in the scanned window (scan was truncated; the most recent activities and unsubmitted drafts were not checked)."
        : "No matching submitted activities found. (Unsubmitted drafts cannot be checked via API.)",
    );
  } else {
    body = el(
      "span",
      { class: "hint" },
      "Enter a title, URL, or activity date and click Check Duplicates to scan submitted activities.",
    );
  }

  return el("section", { class: "section-card" }, header, body);
}

let diffSlotEl: HTMLElement | null = null;
let downgradeSlotEl: HTMLElement | null = null;
let actionsSlotEl: HTMLElement | null = null;
let activeFormEl: HTMLFormElement | null = null;

function renderDowngradeWarning(): HTMLElement | null {
  if (!hasHtmlDowngradeRisk()) return null;
  const cbId = "field-allow-html-downgrade";
  const cb = el("input", {
    id: cbId,
    type: "checkbox",
    checked: state.allowHtmlDowngrade,
  });
  cb.addEventListener("change", () => {
    state.allowHtmlDowngrade = cb.checked;
  });
  return el(
    "div",
    { class: "banner banner-warn" },
    el("p", { class: "banner-title" }, "Rich-text HTML downgrade protection"),
    el(
      "div",
      { class: "checkbox-row" },
      cb,
      el("label", { for: cbId }, "Allow replacing stored HTML formatting with plain text"),
    ),
  );
}

function refreshDynamicSlots(): void {
  if (diffSlotEl) {
    const diffNode = renderUpdateDiffSection();
    diffSlotEl.replaceChildren(...(diffNode ? [diffNode] : []));
  }
  if (downgradeSlotEl) {
    const warnNode = renderDowngradeWarning();
    downgradeSlotEl.replaceChildren(...(warnNode ? [warnNode] : []));
  }
}

function renderActionsBar(form: HTMLFormElement): HTMLElement {
  const busy = state.retry.submitting || state.retry.validating;
  const validateBtn = el(
    "button",
    { type: "button", class: "btn", disabled: busy },
    state.retry.validating ? "Validating…" : "Validate",
  );
  validateBtn.addEventListener("click", () => {
    void runServerValidation();
  });

  const actions = el("div", { class: "actions" }, validateBtn);
  if (state.retry.submitting) {
    actions.append(
      el(
        "button",
        { type: "button", class: "btn btn-primary", disabled: true },
        state.mode === "draft" ? "Creating Draft…" : "Applying Update…",
      ),
    );
    return actions;
  }

  if (state.mode === "draft" && state.retry.unknownOutcome) {
    if (state.retry.unknownConfirmArmed) {
      // Place Confirm before Cancel (right-aligned) so a double-click on Retry lands on Cancel, not Confirm.
      const confirmBtn = el(
        "button",
        { type: "button", class: "btn btn-danger", disabled: busy },
        "Confirm: Create Draft Again",
      );
      confirmBtn.addEventListener("click", () => {
        void handleSubmit(form, { confirmedUnknownRetry: true });
      });
      const cancelConfirmBtn = el(
        "button",
        { type: "button", class: "btn", disabled: state.retry.submitting },
        "Cancel",
      );
      cancelConfirmBtn.addEventListener("click", () => {
        state.retry = disarmUnknownRetry(state.retry);
        refreshActionsSlot();
      });
      actions.append(confirmBtn, cancelConfirmBtn);
    } else {
      const retryUnknownBtn = el(
        "button",
        { type: "button", class: "btn", disabled: busy },
        "I checked Advocu — Retry",
      );
      retryUnknownBtn.addEventListener("click", () => {
        state.retry = armUnknownRetry(state.retry, Date.now());
        refreshActionsSlot();
      });
      actions.append(retryUnknownBtn);
    }
  } else {
    const submitBtn = el(
      "button",
      { type: "submit", class: "btn btn-primary", disabled: busy },
      state.mode === "draft" ? "Create Draft" : "Apply Update",
    );
    actions.append(submitBtn);
  }

  return actions;
}

function refreshActionsSlot(): void {
  if (actionsSlotEl && activeFormEl) {
    actionsSlotEl.replaceChildren(renderActionsBar(activeFormEl));
  }
}

function disarmOnFormEdit(): void {
  if (state.retry.unknownConfirmArmed) {
    state.retry = disarmUnknownRetry(state.retry);
    refreshActionsSlot();
  }
}

function renderEditorForm(): HTMLElement {
  const form = el("form", { class: "form-grid", novalidate: true });
  activeFormEl = form;
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void handleSubmit(form, { confirmedUnknownRetry: false });
  });
  form.addEventListener("input", disarmOnFormEdit);
  form.addEventListener("change", disarmOnFormEdit);

  const patchWarnings: string[] = [];
  if (state.mode === "update") {
    if ("tags" in state.data) {
      patchWarnings.push("Sending tags replaces the activity's existing tag list rather than merging.");
    }
    if ("metrics" in state.data) {
      patchWarnings.push("Sending metrics replaces the existing metrics object.");
    }
  }
  const allWarnings = [...state.warnings, ...patchWarnings];
  if (allWarnings.length > 0) {
    form.append(renderBanner("warn", "Warnings", allWarnings));
  }

  if (state.mode === "draft" && state.retry.unknownOutcome) {
    const caps = app.getHostCapabilities();
    const banner = renderBanner("warn", "Draft status uncertain — check Advocu before retrying", [
      state.retry.unknownReason || "This draft may have been created. Check Advocu before retrying.",
    ]);
    const bannerActions = el("div", { class: "banner-actions" });
    if (caps?.openLinks) {
      const openBtn = el("button", { type: "button", class: "btn btn-sm" }, "Open in Advocu");
      openBtn.addEventListener("click", () => {
        void app.openLink({ url: state.portalUrl });
      });
      bannerActions.append(openBtn);
    } else {
      bannerActions.append(el("span", { class: "hint" }, `Check Advocu: ${state.portalUrl}`));
    }
    banner.append(bannerActions);
    form.append(banner);
  }

  if (state.errorMessage) {
    form.append(renderBanner("err", "Validation or Request Error", [state.errorMessage]));
  }

  diffSlotEl = el("div", {});
  const diffSection = renderUpdateDiffSection();
  if (diffSection) diffSlotEl.append(diffSection);
  form.append(diffSlotEl);

  const dupSection = renderDuplicatesSection();
  if (dupSection) form.append(dupSection);

  if (state.rawJsonMode || !state.schema?.schema.properties) {
    const id = "field-raw-json";
    const textarea = el("textarea", { id, name: "raw_json", rows: "10" });
    textarea.value = state.rawJsonText;
    textarea.addEventListener("input", () => {
      state.rawJsonText = textarea.value;
    });
    form.append(
      el(
        "div",
        { class: "field" },
        el("label", { for: id }, "Activity Payload (JSON)"),
        el(
          "span",
          { class: "hint" },
          `Non-GDE or custom activity type (${state.activityType || "custom"}): edit raw JSON fields directly.`,
        ),
        textarea,
      ),
    );
  } else {
    const props = state.schema.schema.properties;
    const orderedKeys = [
      ...FIELD_ORDER.filter((k) => k in props),
      ...Object.keys(props).filter((k) => !FIELD_ORDER.includes(k)),
    ];

    const locationKeys = orderedKeys.filter((k) => LOCATION_FIELDS.includes(k));
    const regularKeys = orderedKeys.filter((k) => !LOCATION_FIELDS.includes(k));

    for (const key of regularKeys) {
      const node = renderSchemaField(key, props[key]!);
      if (node) form.append(node);
    }

    if (locationKeys.length > 0) {
      const eventFormat = state.data.eventFormat;
      const hasLocationValue = locationKeys.some((k) => Boolean(state.data[k]));
      if (!eventFormat || eventFormat !== "Virtual" || hasLocationValue) {
        const locFieldset = el("fieldset", { class: "group" }, el("legend", {}, "Location"));
        locFieldset.append(
          el("span", { class: "hint" }, "Accepted for In-Person and Hybrid events."),
        );
        const grid = el("div", { class: "two-col" });
        for (const lKey of locationKeys) {
          const node = renderSchemaField(lKey, props[lKey]!);
          if (node) grid.append(node);
        }
        locFieldset.append(grid);
        form.append(locFieldset);
      }
    }
  }

  downgradeSlotEl = el("div", {});
  const downgradeNode = renderDowngradeWarning();
  if (downgradeNode) downgradeSlotEl.append(downgradeNode);
  form.append(downgradeSlotEl);

  actionsSlotEl = el("div", {}, renderActionsBar(form));
  form.append(actionsSlotEl);
  return form;
}

function renderConfirmedView(): HTMLElement {
  const wrap = el("div", { class: "form-grid" });

  wrap.append(
    renderBanner(
      "ok",
      state.mode === "draft" ? "Draft saved in Advocu" : "Activity updated in Advocu",
      [
        state.confirmedNote ||
          (state.mode === "draft"
            ? "This entry is a DRAFT. Review and submit it in the Advocu web portal."
            : "Your changes have been applied to the submitted activity."),
      ],
    ),
  );

  if (state.warnings.length > 0) {
    wrap.append(renderBanner("warn", "Warnings", state.warnings));
  }

  const dl = el("dl", { class: "summary-kv" });
  if (state.confirmedId) {
    dl.append(
      el("dt", {}, state.mode === "draft" ? "Draft ID" : "Activity ID"),
      el("dd", {}, el("span", { class: "code-inline" }, state.confirmedId)),
    );
  }
  if (state.activityType) {
    dl.append(el("dt", {}, "Type"), el("dd", {}, state.activityType));
  }
  for (const [k, v] of Object.entries(cleanPayload(state.data))) {
    if (k.endsWith("_plain_text")) continue;
    dl.append(el("dt", {}, fieldLabel(k)), el("dd", {}, formatValueForDisplay(v)));
  }
  wrap.append(el("section", { class: "section-card" }, dl));

  const caps = app.getHostCapabilities();
  const actions = el("div", { class: "actions" });
  if (caps?.openLinks) {
    const openBtn = el(
      "button",
      { type: "button", class: "btn btn-primary" },
      "Open in Advocu",
    );
    openBtn.addEventListener("click", () => {
      void app.openLink({ url: state.portalUrl });
    });
    actions.append(openBtn);
  } else {
    actions.append(el("span", { class: "hint" }, `Review in Advocu: ${state.portalUrl}`));
  }
  wrap.append(actions);
  return wrap;
}

function render(): void {
  if (state.phase === "loading") {
    rootEl.replaceChildren(
      el(
        "div",
        { class: "loading-state" },
        el("div", { class: "spinner", "aria-hidden": "true" }),
        el("p", {}, "Loading Advocu activity preview…"),
      ),
    );
    return;
  }

  if (state.phase === "error") {
    const uncertain = isUncertainToolErrorText(state.errorMessage);
    const banner = renderBanner(
      uncertain ? "warn" : "err",
      uncertain ? "Draft status uncertain — check Advocu" : "Unable to preview activity",
      [state.errorMessage || "An unexpected error occurred."],
    );
    if (uncertain) {
      const targetPortalUrl = extractAdvocuPortalUrl(state.errorMessage) ?? state.portalUrl;
      const caps = app.getHostCapabilities();
      const bannerActions = el("div", { class: "banner-actions" });
      if (caps?.openLinks) {
        const openBtn = el("button", { type: "button", class: "btn btn-sm" }, "Open in Advocu");
        openBtn.addEventListener("click", () => {
          void app.openLink({ url: targetPortalUrl });
        });
        bannerActions.append(openBtn);
      } else {
        bannerActions.append(el("span", { class: "hint" }, `Check Advocu: ${targetPortalUrl}`));
      }
      banner.append(bannerActions);
    }
    rootEl.replaceChildren(renderHeader(), banner);
    return;
  }

  rootEl.replaceChildren(
    renderHeader(),
    state.phase === "confirmed" ? renderConfirmedView() : renderEditorForm(),
  );
}

function applyToolInput(args: JsonObject | undefined): void {
  if (!args) return;
  if (typeof args.activity_id === "string" && args.activity_id.trim()) {
    state.mode = "update";
    state.activityId = args.activity_id.trim();
  } else {
    state.mode = "draft";
    state.activityId = null;
  }
  if (typeof args.activity_type === "string" && args.activity_type.trim()) {
    state.activityType = args.activity_type.trim();
  }
  if (args.data && typeof args.data === "object" && !Array.isArray(args.data)) {
    state.data = cloneData(args.data as JsonObject);
    state.rawJsonText = JSON.stringify(state.data, null, 2);
  }
  if (typeof args.strict_tags === "boolean") state.strictTags = args.strict_tags;
  if (typeof args.allow_html_downgrade === "boolean") {
    state.allowHtmlDowngrade = args.allow_html_downgrade;
  }
  state.duplicates = [];
  state.duplicatesChecked = false;
  state.duplicatesError = null;
  state.duplicatesTruncated = false;
  state.retry = createInitialRetryState();
  state.phase = "loading";
  render();
}

function applyToolResult(result: ToolResultLike): void {
  const { data, errorText } = extractResultPayload(result);
  if (errorText || !data) {
    state.phase = "error";
    state.errorMessage = errorText || "Tool returned no structured data.";
    render();
    return;
  }

  if (typeof data.community === "string" && data.community.trim()) {
    state.community = data.community.trim();
  }
  state.portalUrl = safePortalUrl(state.community, data.portal_url);

  if (typeof data.type === "string" && data.type.trim()) {
    state.activityType = data.type.trim();
  }
  state.warnings = Array.isArray(data.warnings)
    ? data.warnings.filter((w): w is string => typeof w === "string")
    : [];
  state.errorMessage = null;
  state.duplicates = [];
  state.duplicatesChecked = false;
  state.duplicatesError = null;
  state.duplicatesTruncated = false;
  state.retry = createInitialRetryState();

  const isDryRun = data.dry_run === true;
  const isUpdateBody = data.body && typeof data.body === "object";
  const isUpdateResult = !isDryRun && typeof data.id === "string" && data.data && typeof data.data === "object";

  if (isDryRun && isUpdateBody) {
    state.mode = "update";
    state.activityId = typeof data.id === "string" ? data.id : state.activityId;
    const bodyObj = data.body as JsonObject;
    state.data = cloneData((bodyObj.data as JsonObject) ?? {});
    state.rawJsonText = JSON.stringify(state.data, null, 2);
    state.phase = "editing";
    render();
    void hydrateMetadata();
    return;
  }

  if (isDryRun) {
    state.mode = "draft";
    state.activityId = null;
    state.data = cloneData((data.payload as JsonObject) ?? state.data);
    state.rawJsonText = JSON.stringify(state.data, null, 2);
    state.phase = "editing";
    render();
    void hydrateMetadata();
    return;
  }

  if (isUpdateResult) {
    state.mode = "update";
    state.confirmedId = data.id as string;
    state.confirmedNote = "Activity updated in Advocu.";
    state.data = cloneData(data.data as JsonObject);
    state.phase = "confirmed";
    render();
    return;
  }

  // Non-dry-run draft creation result
  state.mode = "draft";
  state.confirmedId = typeof data.id === "string" ? data.id : null;
  state.confirmedNote =
    typeof data.note === "string"
      ? data.note
      : "Draft created; review and submit it in the Advocu web portal.";
  if (data.payload && typeof data.payload === "object") {
    state.data = cloneData(data.payload as JsonObject);
  }
  state.phase = "confirmed";
  render();
}

function applyThemeContext(ctx: McpUiHostContext | undefined): void {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

app.ontoolinput = ({ arguments: args }) => {
  applyToolInput(args as JsonObject | undefined);
};

app.ontoolresult = (result) => {
  applyToolResult(result as unknown as ToolResultLike);
};

app.ontoolcancelled = () => {
  state.phase = "error";
  state.errorMessage = "Tool execution was cancelled.";
  render();
};

app.onhostcontextchanged = (ctx) => {
  applyThemeContext(ctx);
};

async function init(): Promise<void> {
  await app.connect();
  applyThemeContext(app.getHostContext());
}

void init();
