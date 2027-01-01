import assert from "node:assert/strict";
import test from "node:test";
import {
  RETRY_CONFIRM_COOLDOWN_MS,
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
} from "./src/draft-editor-logic.ts";

test("double-click cooldown blocks immediate confirmation after arming", () => {
  let state = createInitialRetryState();
  state = applyDraftSubmitOutcome(state, {
    status: "unknown",
    id: null,
    message: "Advocu returned HTTP 502; the draft may have been created. Check Advocu before retrying.",
  });

  assert.equal(state.unknownOutcome, true);
  assert.equal(state.unknownConfirmArmed, false);
  assert.equal(canConfirmUnknownRetry(state, 1000), false);

  state = armUnknownRetry(state, 1000);
  assert.equal(state.unknownConfirmArmed, true);
  assert.equal(canConfirmUnknownRetry(state, 1000), false);
  assert.equal(canConfirmUnknownRetry(state, 1000 + RETRY_CONFIRM_COOLDOWN_MS - 1), false);
  assert.equal(canConfirmUnknownRetry(state, 1000 + RETRY_CONFIRM_COOLDOWN_MS), true);
});

test("form submit (Enter key) is blocked whenever unknownOutcome is set, even while armed", () => {
  let state = createInitialRetryState();
  assert.equal(shouldAllowFormSubmit("draft", state), true);

  state = applyDraftSubmitOutcome(state, {
    status: "unknown",
    id: null,
    message: "Timed out. Check Advocu before retrying.",
  });
  assert.equal(shouldAllowFormSubmit("draft", state), false);

  state = armUnknownRetry(state, 2000);
  assert.equal(shouldAllowFormSubmit("draft", state), false);

  // Update mode is unaffected by draft unknown state when not busy
  assert.equal(shouldAllowFormSubmit("update", state), true);
});

test("disarming on edits or validation preserves unknownOutcome and unknownReason", () => {
  let state = createInitialRetryState();
  state = applyDraftSubmitOutcome(state, {
    status: "unknown",
    id: null,
    message: "HTTP 502; check Advocu before retrying.",
  });
  state = armUnknownRetry(state, 5000);
  assert.equal(state.unknownConfirmArmed, true);

  state = disarmUnknownRetry(state);
  assert.equal(state.unknownConfirmArmed, false);
  assert.equal(state.unknownArmedAt, null);
  assert.equal(state.unknownOutcome, true);
  assert.equal(state.unknownReason, "HTTP 502; check Advocu before retrying.");
  assert.equal(canConfirmUnknownRetry(state, 9999), false);

  // Validating blocks arming and confirming
  const validatingState = { ...state, validating: true };
  assert.equal(armUnknownRetry(validatingState, 6000).unknownConfirmArmed, false);
  assert.equal(shouldAllowFormSubmit("draft", validatingState), false);
});

test("retry outcome transitions cleanly to failed, unknown, or created", () => {
  const unknownResp = classifyDraftSubmitResponse(
    { outcome: "unknown", error: "Advocu returned HTTP 502; check Advocu before retrying." },
    null,
  );
  assert.equal(unknownResp.status, "unknown");

  let state = applyDraftSubmitOutcome(createInitialRetryState(), unknownResp);
  assert.equal(state.unknownOutcome, true);

  // Retry returns definite failure -> clears unknown state
  const failedResp = classifyDraftSubmitResponse(
    { outcome: "failed", error: "Advocu rejected the request payload: title required" },
    null,
  );
  assert.equal(failedResp.status, "failed");
  const afterFail = applyDraftSubmitOutcome(state, failedResp);
  assert.equal(afterFail.unknownOutcome, false);
  assert.equal(afterFail.unknownReason, null);

  // Retry returns unknown again -> stays unknown and disarmed
  const armed = armUnknownRetry(state, 1000);
  const missingIdResp = classifyDraftSubmitResponse({ outcome: "created" }, null);
  assert.equal(missingIdResp.status, "unknown");
  const afterUnknown = applyDraftSubmitOutcome(armed, missingIdResp);
  assert.equal(afterUnknown.unknownOutcome, true);
  assert.equal(afterUnknown.unknownConfirmArmed, false);

  // Retry succeeds -> clears unknown state
  const createdResp = classifyDraftSubmitResponse({ outcome: "created", id: "draft-123" }, null);
  assert.equal(createdResp.status, "created");
  assert.equal(createdResp.id, "draft-123");
  const afterCreated = applyDraftSubmitOutcome(armed, createdResp);
  assert.equal(afterCreated.unknownOutcome, false);
  assert.equal(afterCreated.unknownReason, null);
  assert.equal(afterCreated.unknownConfirmArmed, false);
});

test("isUncertainToolErrorText distinguishes uncertain draft errors from preview errors", () => {
  assert.equal(
    isUncertainToolErrorText("Advocu returned HTTP 502; the draft may have been created. Check Advocu first."),
    true,
  );
  assert.equal(isUncertainToolErrorText("Invalid payload: title: String should have at least 1 character"), false);
  assert.equal(isUncertainToolErrorText(null), false);
});

test("extractAdvocuPortalUrl extracts community-specific Advocu URLs only", () => {
  assert.equal(
    extractAdvocuPortalUrl(
      "Advocu returned HTTP 502; check Advocu (https://app.advocu.com/activities?communityslug=docker) before retrying.",
    ),
    "https://app.advocu.com/activities?communityslug=docker",
  );
  assert.equal(extractAdvocuPortalUrl("See https://evil.example.com/phish"), null);
  assert.equal(extractAdvocuPortalUrl(null), null);
});

test("parseDuplicateCheckResult surfaces errors and truncation instead of reporting no matches", () => {
  const errRes = parseDuplicateCheckResult(null, "Advocu is rate limiting requests (30 requests/minute per IP).");
  assert.equal(errRes.checked, false);
  assert.deepEqual(errRes.matches, []);
  assert.match(errRes.error ?? "", /rate limiting/);

  const badRes = parseDuplicateCheckResult({ count: 0 }, null);
  assert.equal(badRes.checked, false);
  assert.match(badRes.error ?? "", /unexpected response/);

  const truncRes = parseDuplicateCheckResult({ matches: [], truncated: true }, null);
  assert.equal(truncRes.checked, true);
  assert.equal(truncRes.error, null);
  assert.equal(truncRes.truncated, true);

  const okRes = parseDuplicateCheckResult(
    { matches: [{ id: "a1", type: "content-creation", title: "Existing Post" }] },
    null,
  );
  assert.equal(okRes.checked, true);
  assert.equal(okRes.error, null);
  assert.equal(okRes.truncated, false);
  assert.equal(okRes.matches.length, 1);
});
