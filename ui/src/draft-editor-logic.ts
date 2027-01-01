export type JsonObject = Record<string, unknown>;

export const RETRY_CONFIRM_COOLDOWN_MS = 500;

export interface DraftRetryState {
  unknownOutcome: boolean;
  unknownReason: string | null;
  unknownConfirmArmed: boolean;
  unknownArmedAt: number | null;
  submitting: boolean;
  validating: boolean;
}

export interface DraftSubmitClassification {
  status: "created" | "failed" | "unknown";
  id: string | null;
  message: string | null;
}

export function createInitialRetryState(): DraftRetryState {
  return {
    unknownOutcome: false,
    unknownReason: null,
    unknownConfirmArmed: false,
    unknownArmedAt: null,
    submitting: false,
    validating: false,
  };
}

export function armUnknownRetry(state: DraftRetryState, nowMs: number): DraftRetryState {
  if (!state.unknownOutcome || state.submitting || state.validating) {
    return state;
  }
  return {
    ...state,
    unknownConfirmArmed: true,
    unknownArmedAt: nowMs,
  };
}

export function disarmUnknownRetry(state: DraftRetryState): DraftRetryState {
  if (!state.unknownConfirmArmed && state.unknownArmedAt === null) {
    return state;
  }
  return {
    ...state,
    unknownConfirmArmed: false,
    unknownArmedAt: null,
  };
}

export function canConfirmUnknownRetry(state: DraftRetryState, nowMs: number): boolean {
  if (!state.unknownOutcome || !state.unknownConfirmArmed || state.submitting || state.validating) {
    return false;
  }
  if (state.unknownArmedAt === null) return false;
  return nowMs - state.unknownArmedAt >= RETRY_CONFIRM_COOLDOWN_MS;
}

export function shouldAllowFormSubmit(mode: "draft" | "update", state: DraftRetryState): boolean {
  if (state.submitting || state.validating) return false;
  // Once a draft attempt has an uncertain outcome, Enter/form submit never bypasses the explicit button flow.
  if (mode === "draft" && state.unknownOutcome) return false;
  return true;
}

export function classifyDraftSubmitResponse(
  data: JsonObject | null,
  errorText: string | null,
): DraftSubmitClassification {
  const outcome = data && typeof data.outcome === "string" ? data.outcome : null;
  const serverError = data && typeof data.error === "string" && data.error.trim() ? data.error.trim() : null;

  if (!errorText && data && outcome !== "failed" && outcome !== "unknown" && typeof data.id === "string") {
    return { status: "created", id: data.id, message: null };
  }

  if (outcome === "failed") {
    return {
      status: "failed",
      id: null,
      message: serverError ?? errorText ?? "Failed to create draft.",
    };
  }

  const detail = serverError ?? errorText;
  let message: string;
  if (!detail) {
    message = "This draft may have been created. Check Advocu before retrying.";
  } else if (/check advocu/i.test(detail)) {
    message = detail;
  } else {
    message = `${detail} This draft may have been created. Check Advocu before retrying.`;
  }
  return { status: "unknown", id: null, message };
}

export function applyDraftSubmitOutcome(
  state: DraftRetryState,
  classification: DraftSubmitClassification,
): DraftRetryState {
  if (classification.status === "unknown") {
    return {
      ...state,
      unknownOutcome: true,
      unknownReason: classification.message ?? "This draft may have been created. Check Advocu before retrying.",
      unknownConfirmArmed: false,
      unknownArmedAt: null,
    };
  }
  return {
    ...state,
    unknownOutcome: false,
    unknownReason: null,
    unknownConfirmArmed: false,
    unknownArmedAt: null,
  };
}

export function isUncertainToolErrorText(errorText: string | null | undefined): boolean {
  if (!errorText) return false;
  return /may have been created|check advocu/i.test(errorText);
}

export function extractAdvocuPortalUrl(errorText: string | null | undefined): string | null {
  if (!errorText) return null;
  const match = errorText.match(/https:\/\/app\.advocu\.com\/activities(?:\?communityslug=[a-z0-9-]+)?/i);
  return match ? match[0] : null;
}

export interface DuplicateMatchLike {
  id: string;
  type: string;
  title?: string;
  date?: string;
  url?: string;
  reasons?: string[];
  score?: number;
}

export interface DuplicateCheckResult {
  checked: boolean;
  matches: DuplicateMatchLike[];
  error: string | null;
  truncated: boolean;
}

export function parseDuplicateCheckResult(
  data: JsonObject | null,
  errorText: string | null,
): DuplicateCheckResult {
  if (errorText) {
    return { checked: false, matches: [], error: errorText, truncated: false };
  }
  if (!data || !Array.isArray(data.matches)) {
    return {
      checked: false,
      matches: [],
      error: "Duplicate check returned an unexpected response.",
      truncated: false,
    };
  }
  return {
    checked: true,
    matches: data.matches as DuplicateMatchLike[],
    error: null,
    truncated: data.truncated === true,
  };
}
