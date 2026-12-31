import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
  type McpUiHostContext,
} from "@modelcontextprotocol/ext-apps/app-with-deps";
import {
  type ActivityDetail,
  type ActivityStatsPayload,
  type ActivitySummary,
  buildActivityContextMessage,
  computeClientStats,
  filterActivitiesLocal,
  formatActivityTypeLabel,
  formatDurationSubtext,
  formatMetricLabel,
  formatNumber,
  formatStatsScopeNotice,
  isSafeHttpUrl,
  parsePrimaryMetricValue,
} from "./dashboard-logic";

type JsonObject = Record<string, unknown>;

interface ToolResultLike {
  isError?: boolean;
  content?: Array<{ type: string; text?: string }>;
  structuredContent?: JsonObject;
}

type ActiveTab = "overview" | "activities";

interface DashboardState {
  phase: "loading" | "ready" | "error";
  activeTab: ActiveTab;
  community: string;
  portalUrl: string;
  fromDate: string;
  toDate: string;
  includeArchived: boolean;
  stats: ActivityStatsPayload | null;
  statsSource: "server" | "partial";
  activities: ActivitySummary[];
  activitiesLoaded: boolean;
  activitiesLoading: boolean;
  truncated: boolean;
  nextPage: number | null;
  partialError: string | null;
  localQuery: string;
  localType: string;
  localYear: string;
  localTag: string;
  showAllTags: boolean;
  selectedId: string | null;
  detailCache: Map<string, ActivityDetail>;
  detailLoadingId: string | null;
  detailError: string | null;
  attachedNotice: string | null;
  errorMessage: string | null;
  refreshing: boolean;
}

const DEFAULT_PORTAL_URL = "https://app.advocu.com/activities";
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

const rootEl = document.getElementById("app") as HTMLElement;
const announcerEl = document.getElementById("live-announcer") as HTMLElement;

const app = new App({ name: "Advocu Activity Explorer", version: "0.1.0" }, {});

const state: DashboardState = {
  phase: "loading",
  activeTab: "overview",
  community: "gde",
  portalUrl: `${DEFAULT_PORTAL_URL}?communityslug=gde`,
  fromDate: "",
  toDate: "",
  includeArchived: true,
  stats: null,
  statsSource: "server",
  activities: [],
  activitiesLoaded: false,
  activitiesLoading: false,
  truncated: false,
  nextPage: null,
  partialError: null,
  localQuery: "",
  localType: "",
  localYear: "",
  localTag: "",
  showAllTags: false,
  selectedId: null,
  detailCache: new Map(),
  detailLoadingId: null,
  detailError: null,
  attachedNotice: null,
  errorMessage: null,
  refreshing: false,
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
      if (val === true) node.setAttribute(key, "");
      else node.setAttribute(key, val);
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

function normalizeSummary(raw: unknown): ActivitySummary | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as JsonObject;
  if (typeof obj.id !== "string") return null;
  return {
    id: obj.id,
    type: typeof obj.type === "string" ? obj.type : "unknown",
    date: typeof obj.date === "string" ? obj.date : "",
    title: typeof obj.title === "string" ? obj.title : "",
    metric: typeof obj.metric === "string" ? obj.metric : null,
    tags: Array.isArray(obj.tags) ? obj.tags.filter((t): t is string => typeof t === "string") : [],
    url: typeof obj.url === "string" ? obj.url : null,
    private: typeof obj.private === "boolean" ? obj.private : null,
    archived: obj.archived === true,
    submitted: typeof obj.submitted === "string" ? obj.submitted : "",
    updated: typeof obj.updated === "string" ? obj.updated : "",
  };
}

function isoDateMinusOneDay(isoTimestamp: string): string | undefined {
  const datePart = isoTimestamp.slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(datePart)) return undefined;
  const dt = new Date(`${datePart}T00:00:00Z`);
  if (Number.isNaN(dt.getTime())) return undefined;
  dt.setUTCDate(dt.getUTCDate() - 1);
  return dt.toISOString().slice(0, 10);
}

async function fetchActivities(opts: { append?: boolean } = {}): Promise<void> {
  if (state.activitiesLoading) return;
  const append = opts.append === true;
  const startPage = append && state.nextPage !== null ? state.nextPage : 0;

  state.activitiesLoading = true;
  state.partialError = null;
  render();

  try {
    const args: JsonObject = {
      include_archived: state.includeArchived,
      fetch_all: true,
      page: startPage,
      size: 100,
      max_pages: 5,
    };
    if (state.fromDate) args.from_date = state.fromDate;
    if (state.toDate) args.to_date = state.toDate;

    const res = await app.callServerTool({ name: "list_activities", arguments: args });
    const { data, errorText } = extractResultPayload(res as ToolResultLike);
    if (errorText || !data) {
      state.partialError = errorText ?? "Failed to load activities.";
    } else {
      const incoming = Array.isArray(data.activities)
        ? data.activities.map(normalizeSummary).filter((a): a is ActivitySummary => a !== null)
        : [];
      if (append) {
        const seen = new Set(state.activities.map((a) => a.id));
        for (const item of incoming) {
          if (!seen.has(item.id)) state.activities.push(item);
        }
      } else {
        state.activities = incoming;
      }
      // Show newest activities first by default.
      state.activities.sort((a, b) => b.date.localeCompare(a.date) || b.submitted.localeCompare(a.submitted));
      state.activitiesLoaded = true;
      state.truncated = data.truncated === true;
      state.nextPage = typeof data.next_page === "number" ? data.next_page : null;
      state.partialError = typeof data.error === "string" ? data.error : null;
      if (typeof data.community === "string") state.community = data.community;
      state.portalUrl = safePortalUrl(state.community, data.portal_url);
      if (!state.stats) {
        state.stats = computeClientStats(state.activities);
        state.statsSource = "partial";
      }
    }
  } catch (err) {
    state.partialError = err instanceof Error ? err.message : "Failed to load activities.";
  } finally {
    state.activitiesLoading = false;
    render();
  }
}

async function refreshDashboard(): Promise<void> {
  if (state.refreshing) return;
  state.refreshing = true;
  state.errorMessage = null;
  state.selectedId = null;
  state.detailError = null;
  state.attachedNotice = null;
  render();

  try {
    const args: JsonObject = {
      include_archived: state.includeArchived,
    };
    if (state.fromDate) args.from_date = state.fromDate;
    if (state.toDate) args.to_date = state.toDate;

    const res = await app.callServerTool({ name: "activity_stats", arguments: args });
    const { data, errorText } = extractResultPayload(res as ToolResultLike);
    if (errorText || !data) {
      state.errorMessage = errorText ?? "Failed to refresh Advocu stats.";
    } else {
      if (typeof data.community === "string") state.community = data.community;
      state.portalUrl = safePortalUrl(state.community, data.portal_url);
      state.stats = data as unknown as ActivityStatsPayload;
      state.statsSource = "server";
      state.phase = "ready";
      state.activitiesLoaded = false;
      state.activities = [];
      state.truncated = false;
      state.nextPage = null;
      announce(`Loaded stats for ${state.stats.total} activities.`);
    }
  } catch (err) {
    state.errorMessage = err instanceof Error ? err.message : "Failed to refresh stats.";
  } finally {
    state.refreshing = false;
    render();
  }

  if (state.activeTab === "activities" && !state.errorMessage) {
    await fetchActivities();
  }
}

async function selectActivity(activity: ActivitySummary): Promise<void> {
  state.selectedId = activity.id;
  state.detailError = null;
  state.attachedNotice = null;
  if (state.detailCache.has(activity.id)) {
    render();
    return;
  }

  state.detailLoadingId = activity.id;
  render();
  try {
    const args: JsonObject = {
      activity_id: activity.id,
      include_raw_rich_text: true,
    };
    const narrowFrom = isoDateMinusOneDay(activity.submitted) ?? (state.fromDate || undefined);
    if (narrowFrom) args.from_date = narrowFrom;
    if (state.toDate) args.to_date = state.toDate;

    const res = await app.callServerTool({ name: "get_activity", arguments: args });
    const { data, errorText } = extractResultPayload(res as ToolResultLike);
    if (errorText || !data) {
      state.detailError = errorText ?? "Unable to load full activity details.";
    } else {
      state.detailCache.set(activity.id, data as unknown as ActivityDetail);
    }
  } catch (err) {
    state.detailError = err instanceof Error ? err.message : "Unable to load full activity details.";
  } finally {
    if (state.detailLoadingId === activity.id) state.detailLoadingId = null;
    render();
  }
}

async function attachActivityToChat(mode: "update" | "template", activity: ActivitySummary): Promise<void> {
  if (!app.getHostCapabilities()?.updateModelContext) return;
  const detail = state.detailCache.get(activity.id) ?? null;
  const msg = buildActivityContextMessage({ mode, activity, detail });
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
    state.attachedNotice =
      mode === "template"
        ? `Attached "${activity.title || activity.id}" as a draft template for your next message.`
        : `Attached "${activity.title || activity.id}" to your next message.`;
    announce(state.attachedNotice);
    render();
  } catch {
    state.detailError = "Could not attach context to the conversation on this host.";
    render();
  }
}

function drillIntoActivities(filter: { type?: string; year?: string; tag?: string }): void {
  state.localType = filter.type ?? "";
  state.localYear = filter.year ?? "";
  state.localTag = filter.tag ?? "";
  state.localQuery = "";
  state.activeTab = "activities";
  render();
  if (!state.activitiesLoaded && !state.activitiesLoading) {
    void fetchActivities();
  }
}

function renderHeader(): HTMLElement {
  const caps = app.getHostCapabilities();
  const stats = state.stats;
  const dateRangeLabel =
    state.fromDate || state.toDate
      ? `${state.fromDate || "Start"} → ${state.toDate || "Now"}`
      : stats?.earliest_activity_date && stats?.latest_activity_date
        ? `${stats.earliest_activity_date} → ${stats.latest_activity_date}`
        : null;

  const refreshBtn = el(
    "button",
    { type: "button", class: "btn btn-sm", disabled: state.refreshing },
    state.refreshing ? "Refreshing…" : "Refresh",
  );
  refreshBtn.addEventListener("click", () => {
    void refreshDashboard();
  });

  const actions = el("div", { class: "header-actions" }, refreshBtn);
  if (caps?.openLinks) {
    const openBtn = el("button", { type: "button", class: "btn btn-sm btn-primary" }, "Open in Advocu");
    openBtn.addEventListener("click", () => {
      void app.openLink({ url: state.portalUrl });
    });
    actions.append(openBtn);
  }

  return el(
    "header",
    { class: "header" },
    el(
      "div",
      { class: "header-title-group" },
      el("h1", {}, "Advocu Activity Explorer"),
      dateRangeLabel ? el("span", { class: "badge badge-info" }, dateRangeLabel) : null,
      state.community.toLowerCase() !== "gde" ? el("span", { class: "badge badge-warn" }, state.community) : null,
    ),
    actions,
  );
}

function renderDateFilterForm(): HTMLElement {
  const fromInput = el("input", { id: "filter-from", type: "date", value: state.fromDate });
  const toInput = el("input", { id: "filter-to", type: "date", value: state.toDate });
  const archivedCb = el("input", { id: "filter-archived", type: "checkbox", checked: state.includeArchived });

  const form = el(
    "form",
    { class: "filter-bar", "aria-label": "Date range filters" },
    el("div", { class: "filter-field" }, el("label", { for: "filter-from" }, "From date"), fromInput),
    el("div", { class: "filter-field" }, el("label", { for: "filter-to" }, "To date"), toInput),
    el("label", { class: "checkbox-inline", for: "filter-archived" }, archivedCb, "Include archived"),
    el("button", { type: "submit", class: "btn btn-sm", disabled: state.refreshing }, "Apply"),
  );

  if (state.fromDate || state.toDate || !state.includeArchived) {
    const resetBtn = el("button", { type: "button", class: "btn btn-sm" }, "Reset");
    resetBtn.addEventListener("click", () => {
      state.fromDate = "";
      state.toDate = "";
      state.includeArchived = true;
      void refreshDashboard();
    });
    form.append(resetBtn);
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    state.fromDate = fromInput.value;
    state.toDate = toInput.value;
    state.includeArchived = archivedCb.checked;
    void refreshDashboard();
  });

  return el("search", {}, form);
}

function renderKpiStrip(): HTMLElement | null {
  const stats = state.stats;
  if (!stats) return null;

  const cards: HTMLElement[] = [
    el(
      "div",
      { class: "kpi-card" },
      el("span", { class: "kpi-label" }, "Total Activities"),
      el("span", { class: "kpi-value" }, formatNumber(stats.total)),
      el("span", { class: "kpi-sub" }, `${formatNumber(stats.active)} active · ${formatNumber(stats.archived)} archived`),
    ),
  ];

  const metricEntries = Object.entries(stats.metrics ?? {})
    .filter(([, val]) => typeof val === "number" && val > 0)
    .sort((a, b) => b[1] - a[1]);

  for (const [key, val] of metricEntries.slice(0, 5)) {
    const durationSub = key === "time_spent_minutes" ? formatDurationSubtext(val) : null;
    cards.push(
      el(
        "div",
        { class: "kpi-card" },
        el("span", { class: "kpi-label" }, formatMetricLabel(key)),
        el("span", { class: "kpi-value" }, formatNumber(val)),
        durationSub ? el("span", { class: "kpi-sub" }, durationSub) : null,
      ),
    );
  }

  return el(
    "section",
    { class: "kpi-grid", "data-kpi-count": String(cards.length), "aria-label": "Headline metrics" },
    ...cards,
  );
}

function renderBarSection(
  title: string,
  entries: Array<[string, number]>,
  onPick: (key: string) => void,
  formatLabel: (key: string) => string = (k) => k,
): HTMLElement {
  const maxVal = entries.reduce((acc, [, v]) => Math.max(acc, v), 0) || 1;
  const list = el("div", { class: "bar-list" });
  if (entries.length === 0) {
    list.append(el("span", { class: "hint" }, "No data for this range."));
  } else {
    for (const [key, count] of entries) {
      const displayLabel = formatLabel(key);
      const pct = Math.max(4, Math.round((count / maxVal) * 100));
      const fill = el("div", { class: "bar-fill" });
      fill.style.width = `${pct}%`;
      const row = el(
        "button",
        { type: "button", class: "bar-row", title: `Filter activities by ${displayLabel}` },
        el(
          "span",
          { class: "bar-row-head" },
          el("span", {}, displayLabel),
          el("span", { class: "bar-row-count" }, formatNumber(count)),
        ),
        el("span", { class: "bar-track", "aria-hidden": "true" }, fill),
      );
      row.addEventListener("click", () => onPick(key));
      list.append(row);
    }
  }
  return el(
    "section",
    { class: "section-card" },
    el("div", { class: "section-header" }, el("h2", {}, title)),
    list,
  );
}

function renderOverviewPanel(): HTMLElement {
  const stats = state.stats;
  if (!stats) {
    return el("div", { class: "panel-inner" }, el("p", { class: "empty-state" }, "No activity statistics available."));
  }

  const typeEntries = Object.entries(stats.by_type ?? {}).sort((a, b) => b[1] - a[1]);
  const yearEntries = Object.entries(stats.by_year ?? {}).sort((a, b) => b[0].localeCompare(a[0]));
  const tagEntries = Object.entries(stats.by_tag ?? {}).sort((a, b) => b[1] - a[1]);
  const visibleTags = state.showAllTags ? tagEntries : tagEntries.slice(0, 20);

  const tagCloud = el("div", { class: "tag-cloud" });
  if (visibleTags.length === 0) {
    tagCloud.append(el("span", { class: "hint" }, "No tags recorded in this range."));
  } else {
    for (const [tag, count] of visibleTags) {
      const pill = el(
        "button",
        { type: "button", class: "tag-pill" },
        tag,
        el("span", { class: "tag-pill-count" }, String(count)),
      );
      pill.addEventListener("click", () => drillIntoActivities({ tag }));
      tagCloud.append(pill);
    }
  }

  const tagHeader = el("div", { class: "section-header" }, el("h2", {}, `Tags (${tagEntries.length})`));
  if (tagEntries.length > 20) {
    const toggleBtn = el(
      "button",
      { type: "button", class: "btn btn-sm" },
      state.showAllTags ? "Show top 20" : `Show all ${tagEntries.length}`,
    );
    toggleBtn.addEventListener("click", () => {
      state.showAllTags = !state.showAllTags;
      render();
    });
    tagHeader.append(toggleBtn);
  }

  const tagsCard = el("section", { class: "section-card" }, tagHeader, tagCloud);

  const metricEntries = Object.entries(stats.metrics ?? {})
    .filter(([, v]) => typeof v === "number" && v > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const metricsCard =
    metricEntries.length > 0
      ? el(
          "section",
          { class: "section-card" },
          el("div", { class: "section-header" }, el("h2", {}, "All Summed Metrics")),
          el(
            "div",
            { class: "metrics-grid" },
            ...metricEntries.map(([k, v]) => {
              const durationSub = k === "time_spent_minutes" ? formatDurationSubtext(v) : null;
              const formatted = durationSub ? `${formatNumber(v)} (${durationSub})` : formatNumber(v);
              return el(
                "div",
                { class: "metric-tile" },
                el("span", { class: "metric-tile-label" }, formatMetricLabel(k)),
                el("span", { class: "metric-tile-value" }, formatted),
              );
            }),
          ),
        )
      : null;

  const scopeNotice = formatStatsScopeNotice({
    source: state.statsSource,
    loadedCount: state.activities.length,
    truncated: state.truncated,
  });
  let scopeBanner: HTMLElement | null = null;
  if (scopeNotice) {
    const loadFullBtn = el(
      "button",
      { type: "button", class: "btn btn-sm", disabled: state.refreshing },
      state.refreshing ? "Loading…" : "Load full stats",
    );
    loadFullBtn.addEventListener("click", () => {
      void refreshDashboard();
    });
    scopeBanner = el(
      "div",
      { class: "banner banner-warn table-toolbar", role: "status" },
      el("span", {}, scopeNotice),
      loadFullBtn,
    );
  }

  return el(
    "div",
    { class: "panel-inner" },
    scopeBanner,
    el(
      "div",
      { class: "overview-grid" },
      renderBarSection("By Activity Type", typeEntries, (type) => drillIntoActivities({ type }), formatActivityTypeLabel),
      renderBarSection("By Year", yearEntries, (year) => drillIntoActivities({ year })),
    ),
    tagsCard,
    metricsCard,
  );
}

function wireSortableTable(table: HTMLTableElement, tbody: HTMLTableSectionElement): void {
  const sortBy = (button: HTMLButtonElement) => {
    const th = button.closest("th");
    if (!th || !table.tHead) return;
    const direction = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
    for (const header of table.tHead.rows[0]!.cells) {
      header.removeAttribute("aria-sort");
    }
    th.setAttribute("aria-sort", direction);

    const colIndex = th.cellIndex;
    const colType = th.dataset.type ?? "string";
    const factor = direction === "ascending" ? 1 : -1;

    const rows = [...tbody.rows];
    const keyed = rows.map((row) => {
      const cell = row.cells[colIndex];
      const raw = cell?.dataset.value ?? cell?.textContent?.trim() ?? "";
      return { row, raw, num: colType === "number" ? Number(raw) : 0 };
    });

    keyed.sort((a, b) =>
      factor * (colType === "number" ? a.num - b.num : collator.compare(a.raw, b.raw)),
    );

    const hasMoveBefore = typeof (tbody as unknown as { moveBefore?: unknown }).moveBefore === "function";
    for (const { row } of keyed) {
      if (hasMoveBefore) {
        (tbody as unknown as { moveBefore: (n: Node, ref: Node | null) => void }).moveBefore(row, null);
      } else {
        tbody.append(row);
      }
    }

    announce(`Sorted by ${button.textContent?.trim() ?? "column"}, ${direction}, ${rows.length} rows.`);
  };

  table.addEventListener("command", (event) => {
    const cmdEvent = event as Event & { command?: string; source?: HTMLElement };
    if (cmdEvent.command === "--sort" && cmdEvent.source instanceof HTMLButtonElement) {
      sortBy(cmdEvent.source);
    }
  });

  if (!("commandForElement" in HTMLButtonElement.prototype)) {
    for (const button of table.tHead?.querySelectorAll<HTMLButtonElement>('button[command="--sort"]') ?? []) {
      button.addEventListener("click", () => sortBy(button));
    }
  }
}

function renderDetailCard(activity: ActivitySummary): HTMLElement {
  const detail = state.detailCache.get(activity.id) ?? null;
  const loading = state.detailLoadingId === activity.id;
  const caps = app.getHostCapabilities();
  const writable = detail
    ? detail.writable
    : activity.type !== "github-repository" && activity.type !== "youtube-video";

  const closeBtn = el("button", { type: "button", class: "btn btn-sm" }, "Close");
  closeBtn.addEventListener("click", () => {
    state.selectedId = null;
    state.detailError = null;
    state.attachedNotice = null;
    render();
  });

  const header = el(
    "div",
    { class: "detail-header" },
    el(
      "div",
      {},
      el("h3", {}, activity.title || activity.id),
      el(
        "div",
        { class: "detail-meta" },
        el("span", { class: "badge" }, formatActivityTypeLabel(activity.type)),
        el("span", { class: writable ? "badge badge-ok" : "badge badge-warn" }, writable ? "Writable" : "Read-only"),
        activity.archived ? el("span", { class: "badge badge-warn" }, "Archived") : null,
        detail && detail.rich_text_fields.length > 0
          ? el("span", { class: "badge badge-info" }, `HTML fields: ${detail.rich_text_fields.join(", ")}`)
          : null,
      ),
    ),
    closeBtn,
  );

  const card = el("section", { class: "detail-card", "aria-label": "Selected activity details" }, header);

  if (state.attachedNotice) {
    card.append(el("div", { class: "banner banner-ok", role: "status" }, state.attachedNotice));
  }
  if (state.detailError) {
    card.append(el("div", { class: "banner banner-err", role: "alert" }, state.detailError));
  }

  if (loading) {
    card.append(
      el(
        "div",
        { class: "loading-state" },
        el("div", { class: "spinner", "aria-hidden": "true" }),
        el("span", {}, "Loading full activity details…"),
      ),
    );
  } else {
    const dl = el("dl", { class: "detail-kv" });
    dl.append(el("dt", {}, "Activity ID"), el("dd", {}, activity.id));
    if (activity.date) dl.append(el("dt", {}, "Date"), el("dd", {}, activity.date));
    if (activity.tags.length) dl.append(el("dt", {}, "Tags"), el("dd", {}, activity.tags.join(", ")));

    if (detail?.data) {
      if (detail.data.metrics && typeof detail.data.metrics === "object") {
        const mText = Object.entries(detail.data.metrics as JsonObject)
          .map(([k, v]) => `${formatMetricLabel(k)}: ${typeof v === "number" ? formatNumber(v) : String(v)}`)
          .join(" · ");
        if (mText) dl.append(el("dt", {}, "Metrics"), el("dd", {}, mText));
      }
      for (const [field, label] of [
        ["eventFormat", "Event Format"],
        ["contentType", "Content Type"],
        ["format", "Format"],
        ["interactionType", "Interaction Type"],
        ["significanceType", "Significance Type"],
        ["country", "Country"],
        ["city", "City"],
      ] as const) {
        const val = detail.data[field];
        if (typeof val === "string" && val.trim()) {
          dl.append(el("dt", {}, label), el("dd", {}, val.trim()));
        }
      }
      const desc = detail.data.description_plain_text ?? detail.data.description;
      if (typeof desc === "string" && desc.trim()) {
        dl.append(el("dt", {}, "Description"), el("dd", {}, desc.trim()));
      }
      const addInfo = detail.data.additionalInfo_plain_text ?? detail.data.additionalInfo;
      if (typeof addInfo === "string" && addInfo.trim()) {
        dl.append(el("dt", {}, "Additional Info"), el("dd", {}, addInfo.trim()));
      }
    } else if (activity.metric) {
      dl.append(el("dt", {}, "Metric"), el("dd", {}, activity.metric));
    }

    card.append(dl);
  }

  const actions = el("div", { class: "detail-actions" });
  if (caps?.updateModelContext) {
    const updateBtn = el(
      "button",
      { type: "button", class: "btn btn-sm btn-primary" },
      writable ? "Attach for Update" : "Attach to Chat",
    );
    updateBtn.addEventListener("click", () => {
      void attachActivityToChat("update", activity);
    });
    actions.append(updateBtn);

    if (writable) {
      const tplBtn = el("button", { type: "button", class: "btn btn-sm" }, "Use as Draft Template");
      tplBtn.addEventListener("click", () => {
        void attachActivityToChat("template", activity);
      });
      actions.append(tplBtn);
    }
  }

  if (caps?.openLinks && isSafeHttpUrl(activity.url)) {
    const linkBtn = el("button", { type: "button", class: "btn btn-sm" }, "Open Activity Link");
    linkBtn.addEventListener("click", () => {
      if (activity.url) void app.openLink({ url: activity.url });
    });
    actions.append(linkBtn);
  }

  if (actions.childNodes.length > 0) {
    card.append(actions);
  }
  return card;
}

function renderActivitiesPanel(): HTMLElement {
  const wrap = el("div", { class: "panel-inner" });

  if (state.activitiesLoading && !state.activitiesLoaded) {
    wrap.append(
      el(
        "div",
        { class: "loading-state" },
        el("div", { class: "spinner", "aria-hidden": "true" }),
        el("p", {}, "Loading submitted Advocu activities…"),
      ),
    );
    return wrap;
  }

  if (state.partialError) {
    wrap.append(el("div", { class: "banner banner-warn", role: "status" }, state.partialError));
  }

  const uniqueTypes = [...new Set(state.activities.map((a) => a.type))].sort();
  const uniqueYears = [...new Set(state.activities.map((a) => a.date.slice(0, 4)).filter((y) => y.length === 4))].sort(
    (a, b) => b.localeCompare(a),
  );
  const uniqueTags = [
    ...new Set(state.activities.flatMap((a) => a.tags.map((t) => t.trim())).filter(Boolean)),
  ].sort();

  const searchInput = el("input", {
    id: "local-search",
    type: "search",
    placeholder: "Search title, tag, URL…",
    value: state.localQuery,
    autocorrect: "off",
    autocapitalize: "none",
    spellcheck: "false",
  });
  const typeSelect = el(
    "select",
    { id: "local-type" },
    el("option", { value: "" }, "All types"),
    ...uniqueTypes.map((t) => el("option", { value: t, selected: state.localType === t }, formatActivityTypeLabel(t))),
  );
  const yearSelect = el(
    "select",
    { id: "local-year" },
    el("option", { value: "" }, "All years"),
    ...uniqueYears.map((y) => el("option", { value: y, selected: state.localYear === y }, y)),
  );
  const tagSelect = el(
    "select",
    { id: "local-tag" },
    el("option", { value: "" }, "All tags"),
    ...uniqueTags.map((t) => el("option", { value: t, selected: state.localTag.toLowerCase() === t.toLowerCase() }, t)),
  );

  const tableSlot = el("div", {});
  const detailSlot = el("div", {});

  const renderTableAndDetail = () => {
    const filtered = filterActivitiesLocal(state.activities, {
      query: state.localQuery,
      type: state.localType,
      year: state.localYear,
      tag: state.localTag,
      includeArchived: state.includeArchived,
    });

    const toolbar = el(
      "div",
      { class: "table-toolbar" },
      el(
        "span",
        {},
        `Showing ${formatNumber(filtered.length)} of ${formatNumber(state.activities.length)} loaded activities`,
        state.truncated ? " (more pages available)" : "",
      ),
    );

    if (state.truncated && state.nextPage !== null) {
      const moreBtn = el(
        "button",
        { type: "button", class: "btn btn-sm", disabled: state.activitiesLoading },
        state.activitiesLoading ? "Loading…" : "Load more",
      );
      moreBtn.addEventListener("click", () => {
        void fetchActivities({ append: true });
      });
      toolbar.append(moreBtn);
    }

    if (filtered.length === 0) {
      tableSlot.replaceChildren(
        toolbar,
        el("p", { class: "empty-state" }, "No activities match the current filters."),
      );
    } else {
      const makeSortTh = (label: string, dataType: string, initialSort?: "ascending" | "descending") => {
        const btn = el(
          "button",
          {
            type: "button",
            commandfor: "activities-table",
            command: "--sort",
            "aria-description": "Sortable",
          },
          label,
          el("span", { class: "sort-indicator", "aria-hidden": "true" }),
        );
        return el(
          "th",
          { scope: "col", "data-type": dataType, "aria-sort": initialSort },
          btn,
        );
      };

      const tbody = el("tbody", {});
      for (const item of filtered) {
        const titleBtn = el("button", { type: "button", class: "row-title-btn" }, item.title || item.id);
        titleBtn.addEventListener("click", () => {
          void selectActivity(item);
        });
        const inspectBtn = el(
          "button",
          { type: "button", class: "btn btn-sm" },
          state.selectedId === item.id ? "Selected" : "Inspect",
        );
        inspectBtn.addEventListener("click", () => {
          void selectActivity(item);
        });
        const tagsPreview = item.tags.slice(0, 3).map((t) => t.trim()).join(", ");
        const extraTags = item.tags.length > 3 ? ` +${item.tags.length - 3}` : "";

        tbody.append(
          el(
            "tr",
            { class: state.selectedId === item.id ? "row-selected" : undefined },
            el("td", { class: "cell-nowrap", "data-value": item.date }, item.date || "—"),
            el("td", { class: "cell-nowrap", "data-value": item.type }, formatActivityTypeLabel(item.type)),
            el("td", { "data-value": item.title || item.id }, titleBtn),
            el(
              "td",
              { class: "cell-nowrap", "data-value": String(parsePrimaryMetricValue(item.metric)) },
              item.metric || "—",
            ),
            el("td", {}, tagsPreview ? `${tagsPreview}${extraTags}` : "—"),
            el("td", { class: "cell-nowrap" }, inspectBtn),
          ),
        );
      }

      const table = el(
        "table",
        { id: "activities-table", class: "activities-table" },
        el("caption", { id: "activities-caption", class: "visually-hidden" }, "Submitted Advocu activities"),
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            makeSortTh("Date", "string", "descending"),
            makeSortTh("Type", "string"),
            makeSortTh("Title", "string"),
            makeSortTh("Metric", "number"),
            el("th", { scope: "col" }, "Tags"),
            el("th", { scope: "col" }, "Action"),
          ),
        ),
        tbody,
      );
      wireSortableTable(table, tbody);

      tableSlot.replaceChildren(
        toolbar,
        el("div", { class: "table-wrapper", tabindex: "0", role: "region", "aria-labelledby": "activities-caption" }, table),
      );
    }

    const selected = state.activities.find((a) => a.id === state.selectedId) ?? null;
    detailSlot.replaceChildren(...(selected ? [renderDetailCard(selected)] : []));
  };

  searchInput.addEventListener("input", () => {
    state.localQuery = searchInput.value;
    renderTableAndDetail();
  });
  typeSelect.addEventListener("change", () => {
    state.localType = typeSelect.value;
    renderTableAndDetail();
  });
  yearSelect.addEventListener("change", () => {
    state.localYear = yearSelect.value;
    renderTableAndDetail();
  });
  tagSelect.addEventListener("change", () => {
    state.localTag = tagSelect.value;
    renderTableAndDetail();
  });

  const filterForm = el(
    "div",
    { class: "filter-bar" },
    el("div", { class: "filter-field" }, el("label", { for: "local-search" }, "Search"), searchInput),
    el("div", { class: "filter-field" }, el("label", { for: "local-type" }, "Type"), typeSelect),
    el("div", { class: "filter-field" }, el("label", { for: "local-year" }, "Year"), yearSelect),
    el("div", { class: "filter-field" }, el("label", { for: "local-tag" }, "Tag"), tagSelect),
  );

  if (state.localQuery || state.localType || state.localYear || state.localTag) {
    const clearBtn = el("button", { type: "button", class: "btn btn-sm" }, "Clear filters");
    clearBtn.addEventListener("click", () => {
      state.localQuery = "";
      state.localType = "";
      state.localYear = "";
      state.localTag = "";
      render();
    });
    filterForm.append(clearBtn);
  }

  renderTableAndDetail();
  wrap.append(el("search", { "aria-label": "Filter loaded activities" }, filterForm), detailSlot, tableSlot);
  return wrap;
}

function renderTabs(): HTMLElement {
  const overviewSelected = state.activeTab === "overview";
  const activitiesLabel = state.activitiesLoaded
    ? `Activities (${formatNumber(state.activities.length)}${state.truncated ? "+" : ""})`
    : state.stats
      ? `Activities (${formatNumber(state.stats.total)})`
      : "Activities";

  const overviewTab = el(
    "button",
    {
      type: "button",
      id: "tab-overview",
      role: "tab",
      "aria-selected": overviewSelected ? "true" : "false",
      tabindex: overviewSelected ? "0" : "-1",
    },
    "Overview",
  );
  const activitiesTab = el(
    "button",
    {
      type: "button",
      id: "tab-activities",
      role: "tab",
      "aria-selected": !overviewSelected ? "true" : "false",
      tabindex: !overviewSelected ? "0" : "-1",
    },
    activitiesLabel,
  );

  const selectTab = (next: ActiveTab, focusTab = false) => {
    state.activeTab = next;
    render();
    if (next === "activities" && !state.activitiesLoaded && !state.activitiesLoading) {
      void fetchActivities();
    }
    if (focusTab) {
      const target = document.getElementById(next === "overview" ? "tab-overview" : "tab-activities");
      target?.focus();
    }
  };

  overviewTab.addEventListener("click", () => selectTab("overview"));
  activitiesTab.addEventListener("click", () => selectTab("activities"));

  const tablist = el(
    "div",
    { class: "tablist", role: "tablist", "aria-label": "Explorer views" },
    overviewTab,
    activitiesTab,
  );
  tablist.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      selectTab(state.activeTab === "overview" ? "activities" : "overview", true);
    } else if (e.key === "Home") {
      e.preventDefault();
      selectTab("overview", true);
    } else if (e.key === "End") {
      e.preventDefault();
      selectTab("activities", true);
    }
  });

  const overviewPanel = el(
    "div",
    { role: "tabpanel", "aria-labelledby": "tab-overview", hidden: !overviewSelected },
    overviewSelected ? renderOverviewPanel() : null,
  );
  const activitiesPanel = el(
    "div",
    { role: "tabpanel", "aria-labelledby": "tab-activities", hidden: overviewSelected },
    !overviewSelected ? renderActivitiesPanel() : null,
  );

  return el("div", {}, tablist, overviewPanel, activitiesPanel);
}

function render(): void {
  if (state.phase === "loading") {
    rootEl.replaceChildren(
      el(
        "div",
        { class: "loading-state" },
        el("div", { class: "spinner", "aria-hidden": "true" }),
        el("p", {}, "Loading Advocu activity summary…"),
      ),
    );
    return;
  }

  if (state.phase === "error") {
    rootEl.replaceChildren(
      renderHeader(),
      el("div", { class: "banner banner-err", role: "alert" }, state.errorMessage || "Unable to load Advocu data."),
    );
    return;
  }

  const nodes: Array<HTMLElement | null> = [
    renderHeader(),
    state.errorMessage ? el("div", { class: "banner banner-err", role: "alert" }, state.errorMessage) : null,
    renderDateFilterForm(),
    renderKpiStrip(),
    renderTabs(),
  ];
  rootEl.replaceChildren(...nodes.filter((n): n is HTMLElement => n !== null));
}

function applyToolInput(args: JsonObject | undefined): void {
  if (!args) return;
  if (typeof args.from_date === "string") state.fromDate = args.from_date.slice(0, 10);
  if (typeof args.to_date === "string") state.toDate = args.to_date.slice(0, 10);
  if (typeof args.include_archived === "boolean") state.includeArchived = args.include_archived;
  if (typeof args.activity_type === "string") state.localType = args.activity_type;
  if (typeof args.tag === "string") state.localTag = args.tag;
  if (typeof args.query === "string") state.localQuery = args.query;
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
  state.errorMessage = null;

  if (Array.isArray(data.activities)) {
    const items = data.activities.map(normalizeSummary).filter((a): a is ActivitySummary => a !== null);
    items.sort((a, b) => b.date.localeCompare(a.date) || b.submitted.localeCompare(a.submitted));
    state.activities = items;
    state.activitiesLoaded = true;
    state.truncated = data.truncated === true;
    state.nextPage = typeof data.next_page === "number" ? data.next_page : null;
    state.partialError = typeof data.error === "string" ? data.error : null;
    state.stats = computeClientStats(items);
    state.statsSource = "partial";
    state.activeTab = "activities";
    state.phase = "ready";
    render();
    return;
  }

  // activity_stats payload
  state.stats = data as unknown as ActivityStatsPayload;
  state.statsSource = "server";
  state.activitiesLoaded = false;
  state.activities = [];
  state.truncated = false;
  state.nextPage = null;
  state.activeTab = "overview";
  state.phase = "ready";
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
  state.errorMessage = "Request was cancelled.";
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
