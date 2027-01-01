import assert from "node:assert/strict";
import test from "node:test";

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
  parseRetryAfterSeconds,
  summarizeItemMetrics,
  syncPayloadFromRawJson,
  UNKNOWN_RETRY_CONFIRM_COOLDOWN_MS,
} from "./src/batch-triage-logic.ts";

test("parseBatchItems selects valid non-duplicate items and unchecks duplicates and invalid items", () => {
  const items = parseBatchItems([
    {
      index: 0,
      type: "public-speaking",
      valid: true,
      payload: { title: "Cloud Run Keynote", activityDate: "2026-04-01" },
      warnings: [],
      error: null,
      duplicates: [],
    },
    {
      index: 1,
      type: "content-creation",
      valid: true,
      payload: { title: "MCP Apps Deep Dive", activityDate: "2026-04-02" },
      warnings: ["Unknown tag"],
      error: null,
      duplicates: [{ id: "act-9", type: "content-creation", title: "MCP Apps Deep Dive", reasons: ["similar_title"] }],
    },
    {
      index: 2,
      type: "workshop",
      valid: false,
      payload: { title: "Hi" },
      warnings: [],
      error: "Invalid payload: title: String should have at least 3 characters",
      duplicates: [],
    },
  ]);

  assert.equal(items.length, 3);
  assert.equal(items[0].selected, true);
  assert.equal(items[0].status, "ready");
  assert.equal(items[1].selected, false);
  assert.equal(items[1].status, "ready");
  assert.equal(items[1].duplicates.length, 1);
  assert.equal(items[2].selected, false);
  assert.equal(items[2].status, "invalid");

  const summary = computeBatchSummary(items);
  assert.deepEqual(summary, {
    total: 3,
    ready: 2,
    invalid: 1,
    withDuplicates: 1,
    selected: 1,
    created: 0,
    failed: 0,
    unknown: 0,
    submitting: 0,
  });
});

test("classifySubmitOutcome distinguishes structured failures from ambiguous and unknown outcomes", () => {
  const created = classifySubmitOutcome({
    isError: false,
    data: { outcome: "created", id: "draft-42" },
    errorText: null,
  });
  assert.deepEqual(created, { status: "created", createdId: "draft-42", message: null, retryAfterSeconds: null });

  const definite4xx = classifySubmitOutcome({
    isError: false,
    data: { outcome: "failed", error: "Advocu rejected the request payload: title too short" },
    errorText: null,
  });
  assert.equal(definite4xx.status, "failed");
  assert.equal(definite4xx.retryAfterSeconds, null);

  const definite429 = classifySubmitOutcome({
    isError: false,
    data: { outcome: "failed", error: "Advocu is rate limiting requests.", retry_after: 12 },
    errorText: null,
  });
  assert.equal(definite429.status, "failed");
  assert.equal(definite429.retryAfterSeconds, 12);

  const server5xx = classifySubmitOutcome({
    isError: false,
    data: { outcome: "unknown", error: "Advocu returned HTTP 502; the draft may have been created." },
    errorText: null,
  });
  assert.equal(server5xx.status, "unknown");

  const bareMcpError = classifySubmitOutcome({
    isError: true,
    data: null,
    errorText: "Error executing tool app_submit_draft",
  });
  assert.equal(bareMcpError.status, "unknown");

  const thrown = classifySubmitOutcome({
    thrownError: new Error("Host connection closed"),
    data: null,
    errorText: null,
  });
  assert.equal(thrown.status, "unknown");
  assert.match(thrown.message ?? "", /Host connection closed/);

  const missingData = classifySubmitOutcome({ isError: false, data: null, errorText: null });
  assert.equal(missingData.status, "unknown");

  const missingId = classifySubmitOutcome({ isError: false, data: { outcome: "created" }, errorText: null });
  assert.equal(missingId.status, "unknown");
});

test("re-validation and bad JSON errors never clear unknown status or re-select unknown items", () => {
  const items = parseBatchItems([
    { index: 0, type: "public-speaking", valid: true, payload: { title: "Talk A" }, duplicates: [] },
  ]);
  const item = items[0];
  item.status = "unknown";
  item.selected = false;
  item.submitError = "Connection error while sending draft";

  applyValidationFailure(item, "Raw JSON is not valid JSON.");
  assert.equal(item.status, "unknown");
  assert.equal(item.valid, false);
  assert.equal(item.selected, false);

  applyValidationSuccess(item, { title: "Talk A (fixed)" }, []);
  assert.equal(item.status, "unknown");
  assert.equal(item.valid, true);
  assert.equal(item.selected, false);
  assert.equal(isItemSelectable(item), false);
});

test("non-GDE / fallback raw JSON edits mark rawJsonMode and parse into payload before validation", () => {
  const items = parseBatchItems([
    { index: 0, type: "resources", valid: true, payload: { title: "Original Title" }, duplicates: [] },
  ]);
  const item = items[0];
  assert.equal(item.rawJsonMode, false);

  applyRawJsonEdit(item, '{"title": "Edited Docker Captains Resource"}');
  assert.equal(item.rawJsonMode, true);
  assert.equal(item.dirty, true);

  const parsed = syncPayloadFromRawJson(item);
  assert.deepEqual(parsed, { ok: true });
  assert.deepEqual(item.payload, { title: "Edited Docker Captains Resource" });

  applyRawJsonEdit(item, "{bad json");
  const bad = syncPayloadFromRawJson(item);
  assert.equal(bad.ok, false);
});

test("unknown items are excluded from selection presets and included in updateModelContext", () => {
  const items = parseBatchItems([
    { index: 0, type: "public-speaking", valid: true, payload: { title: "Talk A" }, duplicates: [] },
    { index: 1, type: "content-creation", valid: true, payload: { title: "Post B" }, duplicates: [] },
  ]);
  items[0].status = "unknown";
  items[0].selected = false;
  items[1].status = "failed";

  assert.equal(isItemSelectable(items[0]), false);
  assert.equal(isItemSelectable(items[1]), true);

  const allReady = applySelectionPreset(items, "all_ready");
  assert.deepEqual(
    allReady.map((i) => i.selected),
    [false, true],
  );
  const failedOnly = applySelectionPreset(items, "failed_only");
  assert.deepEqual(
    failedOnly.map((i) => i.selected),
    [false, true],
  );

  const summary = computeBatchSummary(items);
  assert.equal(summary.unknown, 1);
  assert.equal(summary.failed, 1);

  const msg = buildBatchContextMessage(items, "https://app.advocu.com/activities?communityslug=gde");
  assert.ok(msg);
  assert.equal(msg.label, "1 draft outcome unknown");
  assert.match(msg.text, /Talk A/);
  assert.match(msg.text, /uncertain outcome/);
  assert.match(msg.text, /checking Advocu first/);
});

test("applySelectionPreset respects validity and created status", () => {
  const items = parseBatchItems([
    { index: 0, type: "public-speaking", valid: true, payload: { title: "Talk A" }, duplicates: [] },
    {
      index: 1,
      type: "public-speaking",
      valid: true,
      payload: { title: "Talk B" },
      duplicates: [{ id: "dup-1", type: "public-speaking" }],
    },
    { index: 2, type: "workshop", valid: false, payload: { title: "x" }, error: "bad" },
  ]);
  items[0].status = "created";

  const allReady = applySelectionPreset(items, "all_ready");
  assert.deepEqual(
    allReady.map((i) => i.selected),
    [false, true, false],
  );

  const skipDups = applySelectionPreset(allReady, "skip_duplicates");
  assert.deepEqual(
    skipDups.map((i) => i.selected),
    [false, false, false],
  );

  allReady[1].status = "failed";
  const failedOnly = applySelectionPreset(allReady, "failed_only");
  assert.deepEqual(
    failedOnly.map((i) => i.selected),
    [false, true, false],
  );

  const none = applySelectionPreset(failedOnly, "none");
  assert.deepEqual(
    none.map((i) => i.selected),
    [false, false, false],
  );
});

test("computePacingDelayMs returns 0 for last item and respects 30 req/min otherwise", () => {
  assert.equal(computePacingDelayMs(0), 0);
  assert.ok(computePacingDelayMs(1) >= 2100);
  assert.ok(computePacingDelayMs(5, 30) >= 2100);
});

test("parseRetryAfterSeconds extracts seconds from rate-limit errors", () => {
  assert.equal(parseRetryAfterSeconds("Advocu is rate limiting requests. Try again in 14.2 seconds."), 15);
  assert.equal(parseRetryAfterSeconds("HTTP 429 Too Many Requests"), 10);
  assert.equal(parseRetryAfterSeconds("Invalid payload: title too short"), null);
});

test("buildBatchContextMessage summarizes created drafts and remaining queue items", () => {
  const items = parseBatchItems([
    { index: 0, type: "public-speaking", valid: true, payload: { title: "Keynote" }, duplicates: [] },
    { index: 1, type: "content-creation", valid: true, payload: { title: "Blog Post" }, duplicates: [] },
    { index: 2, type: "workshop", valid: false, payload: { title: "Bad" }, error: "err", duplicates: [] },
  ]);

  assert.equal(buildBatchContextMessage(items, "https://app.advocu.com/activities?communityslug=gde"), null);

  items[0].status = "created";
  items[0].createdId = "draft-101";
  items[1].status = "failed";

  const msg = buildBatchContextMessage(items, "https://app.advocu.com/activities?communityslug=gde");
  assert.ok(msg);
  assert.equal(msg.label, "1 draft created");
  assert.match(msg.text, /draft-101/);
  assert.match(msg.text, /Keynote/);
  assert.match(msg.text, /1 failed, 1 left unsubmitted/);
  assert.match(msg.text, /https:\/\/app\.advocu\.com\/activities\?communityslug=gde/);
});

test("cleanDraftPayload, summarizeItemMetrics, and formatDuplicateReason handle edge cases", () => {
  assert.deepEqual(cleanDraftPayload({ title: "Hi", blank: "   ", empty: {}, metrics: { attendees: 50 } }), {
    title: "Hi",
    metrics: { attendees: 50 },
  });
  assert.equal(summarizeItemMetrics({ metrics: { timeSpent: 45 } }), "45 min");
  assert.equal(summarizeItemMetrics({}), "");
  assert.equal(formatDuplicateReason("matching_url"), "Matching URL");
  assert.equal(formatDuplicateReason("similar_title"), "Similar title");
  assert.equal(formatDuplicateReason("same_date_and_type"), "Same date & type");
});

test("canConfirmUnknownItemRetry enforces arming, busy guard, and double-click cooldown", () => {
  assert.equal(canConfirmUnknownItemRetry(undefined, 2000, false), false);
  assert.equal(canConfirmUnknownItemRetry(1000, 1000, false), false);
  assert.equal(canConfirmUnknownItemRetry(1000, 1000 + UNKNOWN_RETRY_CONFIRM_COOLDOWN_MS - 1, false), false);
  assert.equal(canConfirmUnknownItemRetry(1000, 1000 + UNKNOWN_RETRY_CONFIRM_COOLDOWN_MS, true), false);
  assert.equal(canConfirmUnknownItemRetry(1000, 1000 + UNKNOWN_RETRY_CONFIRM_COOLDOWN_MS, false), true);
});
