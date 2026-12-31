import assert from "node:assert/strict";
import test from "node:test";
import {
  buildActivityContextMessage,
  computeClientStats,
  filterActivitiesLocal,
  formatActivityTypeLabel,
  formatDurationSubtext,
  formatStatsScopeNotice,
  isSafeHttpUrl,
  parsePrimaryMetricValue,
} from "./src/dashboard-logic.ts";

const SAMPLE = [
  {
    id: "act-1",
    type: "content-creation",
    date: "2026-06-15",
    title: "Typed Firestore Models",
    metric: "1200 readers",
    tags: ["Python", "Cloud - Firestore"],
    url: "https://example.com/post-1",
    private: false,
    archived: false,
    submitted: "2026-06-16T10:00:00Z",
    updated: "2026-06-16T10:00:00Z",
  },
  {
    id: "act-2",
    type: "public-speaking",
    date: "2025-11-02",
    title: "Cloud Run Workshop",
    metric: "85 attendees",
    tags: ["Cloud - Cloud Run", "Python"],
    url: "https://example.com/talk-2",
    private: true,
    archived: true,
    submitted: "2025-11-03T10:00:00Z",
    updated: "2025-11-03T10:00:00Z",
  },
];

test("computeClientStats aggregates counts, years, tags, and metrics", () => {
  const stats = computeClientStats(SAMPLE);
  assert.equal(stats.total, 2);
  assert.equal(stats.active, 1);
  assert.equal(stats.archived, 1);
  assert.equal(stats.public, 1);
  assert.equal(stats.private, 1);
  assert.deepEqual(stats.by_year, { "2025": 1, "2026": 1 });
  assert.equal(stats.by_tag.Python, 2);
  assert.equal(stats.metrics.readers, 1200);
  assert.equal(stats.metrics.attendees, 85);
  assert.equal(stats.earliest_activity_date, "2025-11-02");
  assert.equal(stats.latest_activity_date, "2026-06-15");
});

test("filterActivitiesLocal filters by query, type, year, tag, and archive state", () => {
  assert.equal(
    filterActivitiesLocal(SAMPLE, { query: "firestore", type: "", year: "", tag: "", includeArchived: true }).length,
    1,
  );
  assert.equal(
    filterActivitiesLocal(SAMPLE, { query: "", type: "", year: "2025", tag: "", includeArchived: true }).length,
    1,
  );
  assert.equal(
    filterActivitiesLocal(SAMPLE, { query: "", type: "", year: "", tag: "python", includeArchived: false }).length,
    1,
  );
  assert.equal(
    filterActivitiesLocal(SAMPLE, { query: "", type: "public-speaking", year: "", tag: "", includeArchived: true })[0]
      ?.id,
    "act-2",
  );
  assert.equal(
    filterActivitiesLocal(SAMPLE, { query: "Public Speaking", type: "", year: "", tag: "", includeArchived: true })[0]
      ?.id,
    "act-2",
  );
});

test("parsePrimaryMetricValue and isSafeHttpUrl validate numbers and schemes", () => {
  assert.equal(parsePrimaryMetricValue("1200 readers"), 1200);
  assert.equal(parsePrimaryMetricValue(null), -1);
  assert.equal(isSafeHttpUrl("https://app.advocu.com/activities"), true);
  assert.equal(isSafeHttpUrl("javascript:alert(1)"), false);
  assert.equal(isSafeHttpUrl("data:text/html,hi"), false);
});

test("buildActivityContextMessage builds update and template instructions", () => {
  const upd = buildActivityContextMessage({
    mode: "update",
    activity: SAMPLE[0],
    detail: {
      id: "act-1",
      type: "content-creation",
      writable: true,
      rich_text_fields: ["description"],
      submissionDate: "2026-06-16T10:00:00Z",
      updatedDate: "2026-06-16T10:00:00Z",
      data: { tags: ["Python"], metrics: { readers: 1200 } },
    },
  });
  assert.match(upd.label, /^Activity: Typed Firestore Models/);
  assert.match(upd.text, /update_activity with dry_run=true/);
  assert.match(upd.text, /Rich-text HTML fields: description/);

  const tpl = buildActivityContextMessage({
    mode: "template",
    activity: SAMPLE[0],
    detail: {
      id: "act-1",
      type: "content-creation",
      writable: true,
      rich_text_fields: [],
      submissionDate: "2026-06-16T10:00:00Z",
      updatedDate: "2026-06-16T10:00:00Z",
      data: { contentType: "Articles", tags: ["Python"], description_plain_text: "Short overview." },
    },
  });
  assert.match(tpl.label, /^Template: Typed Firestore Models/);
  assert.match(tpl.text, /contentType: Articles/);
  assert.match(tpl.text, /do not copy its date, URL, or metrics/);
  assert.match(tpl.text, /create_activity_draft with dry_run=true/);
});

test("formatStatsScopeNotice labels partial client-side stats and truncation", () => {
  assert.equal(formatStatsScopeNotice({ source: "server", loadedCount: 20, truncated: true }), null);
  assert.equal(
    formatStatsScopeNotice({ source: "partial", loadedCount: 20, truncated: false }),
    "Based on 20 loaded activities.",
  );
  assert.equal(
    formatStatsScopeNotice({ source: "partial", loadedCount: 20, truncated: true }),
    "Based on 20 loaded activities (more available).",
  );
});

test("formatActivityTypeLabel and formatDurationSubtext format human-readable labels", () => {
  assert.equal(formatActivityTypeLabel("interaction-with-googlers"), "Interaction with Googlers");
  assert.equal(formatActivityTypeLabel("github-repository"), "GitHub Repository");
  assert.equal(formatActivityTypeLabel("youtube-video"), "YouTube Video");
  assert.equal(formatActivityTypeLabel("community-amplification"), "Community Amplification");

  assert.equal(formatDurationSubtext(45), null);
  assert.equal(formatDurationSubtext(120), "2h");
  assert.equal(formatDurationSubtext(693), "11h 33m");
});
