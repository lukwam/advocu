export interface ActivitySummary {
  id: string;
  type: string;
  date: string;
  title: string;
  metric: string | null;
  tags: string[];
  url: string | null;
  private: boolean | null;
  archived: boolean;
  submitted: string;
  updated: string;
}

export interface ActivityDetail {
  id: string;
  type: string;
  writable: boolean;
  rich_text_fields: string[];
  submissionDate: string;
  updatedDate: string;
  archiveDate?: string;
  data: Record<string, unknown>;
}

export interface ActivityStatsPayload {
  total: number;
  active: number;
  archived: number;
  private: number;
  public: number;
  by_type: Record<string, number>;
  by_year: Record<string, number>;
  by_tag: Record<string, number>;
  metrics: Record<string, number>;
  earliest_activity_date: string | null;
  latest_activity_date: string | null;
}

export interface LocalFilterOptions {
  query: string;
  type: string;
  year: string;
  tag: string;
  includeArchived: boolean;
}

export interface ActivityContextMessage {
  label: string;
  text: string;
}

const METRIC_LABELS: Record<string, string> = {
  readers: "Readers",
  attendees: "Attendees",
  in_person_attendees: "In-person attendees",
  time_spent_minutes: "Time spent (min)",
  impact: "Impact",
  views: "Views",
  likes: "Likes",
  comments: "Comments",
  stars: "GitHub stars",
  forks: "GitHub forks",
  watching: "Watchers",
};

const METRIC_KEY_NORMALIZE: Record<string, string> = {
  timeSpent: "time_spent_minutes",
  inPersonAttendees: "in_person_attendees",
};

const ACTIVITY_TYPE_LABELS: Record<string, string> = {
  "content-creation": "Content Creation",
  "github-repository": "GitHub Repository",
  "interaction-with-googlers": "Interaction with Googlers",
  mentoring: "Mentoring",
  "product-feedback-given": "Product Feedback Given",
  "public-speaking": "Public Speaking",
  stories: "Stories",
  workshop: "Workshop",
  "youtube-video": "YouTube Video",
};

export function formatActivityTypeLabel(slug: string): string {
  const key = slug.trim().toLowerCase();
  if (ACTIVITY_TYPE_LABELS[key]) return ACTIVITY_TYPE_LABELS[key]!;
  return slug
    .trim()
    .split(/[-_]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function formatDurationSubtext(minutes: number): string | null {
  if (!Number.isFinite(minutes) || minutes < 60) return null;
  const total = Math.round(minutes);
  const hours = Math.floor(total / 60);
  const rem = total % 60;
  return rem > 0 ? `${formatNumber(hours)}h ${rem}m` : `${formatNumber(hours)}h`;
}

export function formatMetricLabel(key: string): string {
  return METRIC_LABELS[key] ?? key.replace(/_/g, " ");
}

export function formatNumber(value: number): string {
  return new Intl.NumberFormat(undefined).format(value);
}

export function parsePrimaryMetricValue(metric: string | null | undefined): number {
  if (!metric) return -1;
  const match = metric.match(/^\s*(\d+(?:[.,]\d+)?)/);
  if (!match) return -1;
  const num = Number(match[1]!.replace(/,/g, ""));
  return Number.isFinite(num) ? num : -1;
}

export function isSafeHttpUrl(raw: unknown): raw is string {
  if (typeof raw !== "string") return false;
  return /^https?:\/\/[^\s<>"]+$/i.test(raw.trim());
}

export function formatStatsScopeNotice(params: {
  source: "server" | "partial";
  loadedCount: number;
  truncated: boolean;
}): string | null {
  if (params.source === "server") return null;
  const suffix = params.truncated ? " (more available)" : "";
  return `Based on ${formatNumber(params.loadedCount)} loaded activities${suffix}.`;
}

export function computeClientStats(activities: ActivitySummary[]): ActivityStatsPayload {
  const byType = new Map<string, number>();
  const byYear = new Map<string, number>();
  const byTag = new Map<string, number>();
  const metrics = new Map<string, number>();

  let archived = 0;
  let priv = 0;
  let pub = 0;
  let earliest: string | null = null;
  let latest: string | null = null;

  for (const item of activities) {
    byType.set(item.type, (byType.get(item.type) ?? 0) + 1);
    if (item.archived) archived += 1;
    if (item.private === true) priv += 1;
    else if (item.private === false) pub += 1;

    if (item.date) {
      if (!earliest || item.date < earliest) earliest = item.date;
      if (!latest || item.date > latest) latest = item.date;
      if (item.date.length >= 4) {
        const year = item.date.slice(0, 4);
        byYear.set(year, (byYear.get(year) ?? 0) + 1);
      }
    }

    for (const tag of item.tags ?? []) {
      const trimmed = tag.trim();
      if (trimmed) byTag.set(trimmed, (byTag.get(trimmed) ?? 0) + 1);
    }

    if (item.metric) {
      const match = item.metric.match(/^\s*(\d+)\s+([a-zA-Z_]+)\s*$/);
      if (match) {
        const amount = Number.parseInt(match[1]!, 10);
        const rawKey = match[2]!;
        const key = METRIC_KEY_NORMALIZE[rawKey] ?? rawKey;
        if (!Number.isNaN(amount) && amount > 0) {
          metrics.set(key, (metrics.get(key) ?? 0) + amount);
        }
      }
    }
  }

  const sortDesc = (entries: Iterable<[string, number]>): Record<string, number> =>
    Object.fromEntries([...entries].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])));

  const sortAscKey = (entries: Iterable<[string, number]>): Record<string, number> =>
    Object.fromEntries([...entries].sort((a, b) => a[0].localeCompare(b[0])));

  return {
    total: activities.length,
    active: activities.length - archived,
    archived,
    private: priv,
    public: pub,
    by_type: sortDesc(byType.entries()),
    by_year: sortAscKey(byYear.entries()),
    by_tag: sortDesc(byTag.entries()),
    metrics: sortAscKey(metrics.entries()),
    earliest_activity_date: earliest,
    latest_activity_date: latest,
  };
}

export function filterActivitiesLocal(
  activities: ActivitySummary[],
  opts: LocalFilterOptions,
): ActivitySummary[] {
  const q = opts.query.trim().toLowerCase();
  const wantedType = opts.type.trim().toLowerCase();
  const wantedYear = opts.year.trim();
  const wantedTag = opts.tag.trim().toLowerCase();

  return activities.filter((item) => {
    if (!opts.includeArchived && item.archived) return false;
    if (wantedType && item.type.toLowerCase() !== wantedType) return false;
    if (wantedYear && !item.date.startsWith(wantedYear)) return false;
    if (wantedTag && !item.tags.some((t) => t.trim().toLowerCase() === wantedTag)) return false;
    if (q) {
      const haystack = [
        item.title,
        item.type,
        formatActivityTypeLabel(item.type),
        item.date,
        item.url ?? "",
        item.metric ?? "",
        ...item.tags,
      ]
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(q)) return false;
    }
    return true;
  });
}

export function buildActivityContextMessage(params: {
  mode: "update" | "template";
  activity: ActivitySummary;
  detail?: ActivityDetail | null;
}): ActivityContextMessage {
  const { mode, activity, detail } = params;
  const title = activity.title.trim() || activity.id;
  const writable = detail ? detail.writable : activity.type !== "github-repository" && activity.type !== "youtube-video";
  const tags = detail && Array.isArray(detail.data.tags)
    ? detail.data.tags.filter((t): t is string => typeof t === "string")
    : activity.tags;
  const richFields = detail?.rich_text_fields ?? [];
  const lines: string[] = [
    `Activity ID: ${activity.id}`,
    `Type: ${activity.type}${writable ? " (writable)" : " (read-only)"}`,
    `Title: ${title}`,
  ];
  if (activity.date) lines.push(`Date: ${activity.date}`);
  if (tags.length) lines.push(`Tags: ${tags.join(", ")}`);
  if (detail?.data.metrics && typeof detail.data.metrics === "object") {
    lines.push(`Metrics: ${JSON.stringify(detail.data.metrics)}`);
  } else if (activity.metric) {
    lines.push(`Metric: ${activity.metric}`);
  }
  if (activity.url) lines.push(`URL: ${activity.url}`);

  if (mode === "template") {
    const templateFields: string[] = [];
    if (detail?.data) {
      for (const field of ["eventFormat", "contentType", "format", "interactionType", "significanceType", "country", "city"]) {
        const val = detail.data[field];
        if (typeof val === "string" && val.trim()) {
          templateFields.push(`${field}: ${val.trim()}`);
        }
      }
      const descPlain = detail.data.description_plain_text ?? detail.data.description;
      if (typeof descPlain === "string" && descPlain.trim()) {
        templateFields.push(`Description style sample: ${descPlain.trim().slice(0, 240)}`);
      }
    }
    if (templateFields.length) lines.push(...templateFields);
    lines.push(
      "",
      `Use this submitted Advocu activity (${activity.id}) as a template for a new draft: match its type, tags, and writing style, but do not copy its date, URL, or metrics unless the user provides them. Call create_activity_draft with dry_run=true first.`,
    );
    return {
      label: `Template: ${title.slice(0, 40)}`,
      text: lines.join("\n"),
    };
  }

  if (richFields.length) {
    lines.push(`Rich-text HTML fields: ${richFields.join(", ")} (preserve HTML markup unless user approves plain-text downgrade)`);
  }
  if (writable) {
    lines.push(
      "",
      `The user selected submitted Advocu activity ${activity.id} from the Explorer to inspect or update. Call update_activity with dry_run=true before applying any changes.`,
    );
  } else {
    lines.push(
      "",
      `The user attached read-only Advocu activity ${activity.id} (${activity.type}) for reference. Do not attempt to patch it.`,
    );
  }
  return {
    label: `Activity: ${title.slice(0, 40)}`,
    text: lines.join("\n"),
  };
}
