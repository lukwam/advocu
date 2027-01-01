import assert from "node:assert/strict";
import test from "node:test";
import { buildUnknownDraftContextMessage, buildWriteContextMessage } from "./src/model-context.ts";

test("buildWriteContextMessage for draft creation warns model not to duplicate", () => {
  const msg = buildWriteContextMessage({
    mode: "draft",
    id: "draft-42",
    activityType: "public-speaking",
    title: "Cloud Run Deep Dive",
    portalUrl: "https://app.advocu.com/activities?communityslug=gde",
  });
  assert.equal(msg.label, "Draft draft-42 created");
  assert.match(msg.text, /draft draft-42/);
  assert.match(msg.text, /public-speaking/);
  assert.match(msg.text, /Cloud Run Deep Dive/);
  assert.match(msg.text, /Do not call create_activity_draft again/);
});

test("buildWriteContextMessage for activity update identifies activity ID", () => {
  const msg = buildWriteContextMessage({
    mode: "update",
    id: "act-99",
    activityType: "content-creation",
    portalUrl: "https://app.advocu.com/activities?communityslug=gde",
  });
  assert.equal(msg.label, "Activity act-99 updated");
  assert.match(msg.text, /activity act-99/);
  assert.match(msg.text, /content-creation/);
  assert.match(msg.text, /Do not call update_activity again/);
});

test("buildUnknownDraftContextMessage warns model not to retry blindly", () => {
  const msg = buildUnknownDraftContextMessage({
    activityType: "content-creation",
    title: "Introducing advocu",
    portalUrl: "https://app.advocu.com/activities?communityslug=gde",
    reason: "Advocu returned HTTP 502.",
  });
  assert.equal(msg.label, "Advocu draft status uncertain");
  assert.match(msg.text, /content-creation/);
  assert.match(msg.text, /Introducing advocu/);
  assert.match(msg.text, /uncertain outcome/);
  assert.match(msg.text, /https:\/\/app\.advocu\.com\/activities\?communityslug=gde/);
  assert.match(msg.text, /Do not call create_activity_draft again/);
});
