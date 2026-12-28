export interface WriteContextInput {
  mode: "draft" | "update";
  id: string | null;
  activityType: string;
  title?: string;
  portalUrl: string;
}

export interface WriteContextMessage {
  label: string;
  text: string;
}

export function buildWriteContextMessage(input: WriteContextInput): WriteContextMessage {
  const details: string[] = [];
  if (input.activityType) details.push(`type: ${input.activityType}`);
  if (input.title && input.title.trim()) details.push(`title: "${input.title.trim()}"`);
  const detailSuffix = details.length ? ` (${details.join(", ")})` : "";

  if (input.mode === "draft") {
    const idPart = input.id ? `draft ${input.id}` : "a draft";
    return {
      label: input.id ? `Draft ${input.id} created` : "Advocu draft created",
      text:
        `The user created Advocu ${idPart}${detailSuffix} from the review card. ` +
        `It is saved as an unsubmitted draft to review at ${input.portalUrl}. ` +
        "Do not call create_activity_draft again for this activity.",
    };
  }

  const idPart = input.id ? `activity ${input.id}` : "the activity";
  return {
    label: input.id ? `Activity ${input.id} updated` : "Advocu activity updated",
    text:
      `The user applied the PATCH update to Advocu ${idPart}${detailSuffix} from the review card. ` +
      "Do not call update_activity again for these changes.",
  };
}
