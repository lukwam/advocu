#!/usr/bin/env bash
# Guided single-owner deployment of advocu-mcp to Google Cloud Run.
#
# Creates a dedicated least-privilege runtime service account, stores the
# Advocu token, JWT signing key, and Google OAuth client secret in Secret
# Manager (never in plaintext env vars or command arguments), deploys from the
# repository root with `gcloud run deploy --source .`, and prints the OAuth
# callback URI and MCP connector URL.
#
# Usage (from repository root, locally or in Google Cloud Shell):
#   bash scripts/deploy-gcp.sh
#
# If an organization policy (Domain Restricted Sharing) blocks --allow-unauthenticated,
# set DISABLE_INVOKER_IAM_CHECK=true (or answer yes at the prompt) to deploy with
# --no-invoker-iam-check instead.
# Optional non-interactive overrides: ENABLE_CIMD, ENABLE_DCR, CIMD_ALLOWED_HOSTS,
# ENABLE_FIRESTORE_TOKEN_STORE, FIRESTORE_DATABASE, FIRESTORE_COLLECTION.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Error: required command '$1' not found in PATH." >&2
    exit 1
  fi
}

require_cmd gcloud
require_cmd openssl

prompt_default() {
  local prompt_text="$1"
  local default_val="$2"
  local answer=""
  if [[ -n "$default_val" ]]; then
    read -r -p "${prompt_text} [${default_val}]: " answer
    printf '%s' "${answer:-$default_val}"
  else
    read -r -p "${prompt_text}: " answer
    printf '%s' "$answer"
  fi
}

prompt_secret() {
  local prompt_text="$1"
  local secret_val=""
  read -r -s -p "${prompt_text}: " secret_val
  echo "" >&2
  printf '%s' "$secret_val"
}

parse_bool_override() {
  local var_name="$1"
  local raw_val="$2"
  if [[ "$raw_val" =~ ^([Tt][Rr][Uu][Ee]|1|[Yy][Ee][Ss]|[Yy]|[Oo][Nn])$ ]]; then
    printf 'true'
  elif [[ "$raw_val" =~ ^([Ff][Aa][Ll][Ss][Ee]|0|[Nn][Oo]|[Nn]|[Oo][Ff][Ff])$ ]]; then
    printf 'false'
  else
    echo "Error: ${var_name} must be a boolean ('true' or 'false'), got '${raw_val}'." >&2
    exit 1
  fi
}

ensure_secret_container() {
  local secret_name="$1"
  if ! gcloud secrets describe "$secret_name" --project="$PROJECT_ID" >/dev/null 2>&1; then
    echo "Creating Secret Manager secret '${secret_name}'..."
    gcloud secrets create "$secret_name" \
      --project="$PROJECT_ID" \
      --replication-policy="automatic" >/dev/null
  fi
}

secret_has_version() {
  local secret_name="$1"
  local latest=""
  latest="$(gcloud secrets versions list "$secret_name" \
    --project="$PROJECT_ID" \
    --filter="state=ENABLED" \
    --limit=1 \
    --format="value(name)" 2>/dev/null || true)"
  [[ -n "$latest" ]]
}

set_secret_from_prompt() {
  local secret_name="$1"
  local label="$2"
  ensure_secret_container "$secret_name"

  if secret_has_version "$secret_name"; then
    local update_ans=""
    read -r -p "Secret '${secret_name}' already has an enabled version. Add a new version? [y/N]: " update_ans
    if [[ ! "$update_ans" =~ ^[Yy]$ ]]; then
      return 0
    fi
  fi

  local value=""
  while [[ -z "$value" ]]; do
    value="$(prompt_secret "Enter ${label} (input hidden)")"
    if [[ -z "$value" ]]; then
      echo "${label} cannot be empty." >&2
    fi
  done

  printf '%s' "$value" | gcloud secrets versions add "$secret_name" \
    --project="$PROJECT_ID" \
    --data-file=- >/dev/null
  unset value
  echo "Stored new version in Secret Manager secret '${secret_name}'."
}

ensure_signing_key_secret() {
  local secret_name="advocu-mcp-signing-key"
  ensure_secret_container "$secret_name"
  if secret_has_version "$secret_name"; then
    echo "Keeping existing Secret Manager secret '${secret_name}'."
    return 0
  fi
  echo "Generating a 48-byte random signing key and storing it in '${secret_name}'..."
  openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add "$secret_name" \
    --project="$PROJECT_ID" \
    --data-file=- >/dev/null
}

grant_secret_accessor() {
  local secret_name="$1"
  gcloud secrets add-iam-policy-binding "$secret_name" \
    --project="$PROJECT_ID" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor" \
    --quiet >/dev/null
}

get_existing_service_env() {
  local var_name="$1"
  gcloud run services describe "$SERVICE_NAME" \
    --project="$PROJECT_ID" \
    --region="$REGION" \
    --flatten="spec.template.spec.containers[0].env[]" \
    --format="value(spec.template.spec.containers[0].env.name,spec.template.spec.containers[0].env.value)" \
    2>/dev/null | awk -F'\t' -v n="$var_name" '$1 == n { print $2 }' || true
}

echo "=== Advocu MCP Server — Google Cloud Run Guided Deploy ==="
echo ""

DEFAULT_PROJECT="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
if [[ "$DEFAULT_PROJECT" == "(unset)" ]]; then
  DEFAULT_PROJECT=""
fi
PROJECT_ID="$(prompt_default "Google Cloud project ID" "$DEFAULT_PROJECT")"
if [[ -z "$PROJECT_ID" ]]; then
  echo "Error: a Google Cloud project ID is required." >&2
  exit 1
fi

REGION="$(prompt_default "Cloud Run region" "${REGION:-us-central1}")"
SERVICE_NAME="$(prompt_default "Cloud Run service name" "${SERVICE_NAME:-advocu-mcp}")"

DEFAULT_EMAIL="${ALLOWED_EMAILS:-$(gcloud config get-value account 2>/dev/null || true)}"
if [[ "$DEFAULT_EMAIL" == "(unset)" ]]; then
  DEFAULT_EMAIL=""
fi
ALLOWED_EMAILS="$(prompt_default "Allowed Google email(s) (comma-separated)" "$DEFAULT_EMAIL")"
if [[ -z "$ALLOWED_EMAILS" ]]; then
  echo "Error: at least one allowed Google email is required." >&2
  exit 1
fi

COMMUNITY="$(prompt_default "Advocu community slug" "${COMMUNITY:-gde}")"

echo ""
echo "You need a Google OAuth 2.0 Web application client in this project (or another project)."
echo "If you haven't created one yet, open Cloud Console -> APIs & Services -> Credentials ->"
echo "Create Credentials -> OAuth client ID -> Web application. You can add the redirect URI"
echo "right after this script prints your Cloud Run URL."
echo ""
GOOGLE_CLIENT_ID="$(prompt_default "Google OAuth Web Client ID" "${GOOGLE_CLIENT_ID:-}")"
if [[ -z "$GOOGLE_CLIENT_ID" ]]; then
  echo "Error: ADVOCU_MCP_GOOGLE_CLIENT_ID is required." >&2
  exit 1
fi

CUSTOM_BASE_URL="$(prompt_default "Custom https:// base URL (optional, leave blank to use Cloud Run URL)" "${CUSTOM_BASE_URL:-}")"
CUSTOM_BASE_URL="${CUSTOM_BASE_URL%/}"

EXISTING_ALLOWED_REDIRECT_URIS="$(get_existing_service_env "ADVOCU_MCP_ALLOWED_REDIRECT_URIS")"
EXISTING_EXTRA_REDIRECT_PREFIXES="$(get_existing_service_env "ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES")"
EXISTING_ALLOWED_SUBS="$(get_existing_service_env "ADVOCU_MCP_ALLOWED_SUBS")"
EXISTING_MAX_SESSION_DAYS="$(get_existing_service_env "ADVOCU_MCP_MAX_SESSION_DAYS")"
EXISTING_REFRESH_STORE="$(get_existing_service_env "ADVOCU_MCP_REFRESH_STORE")"
EXISTING_FIRESTORE_DATABASE="$(get_existing_service_env "ADVOCU_MCP_FIRESTORE_DATABASE")"
EXISTING_FIRESTORE_COLLECTION="$(get_existing_service_env "ADVOCU_MCP_FIRESTORE_COLLECTION")"
EXISTING_CIMD="$(get_existing_service_env "ADVOCU_MCP_CIMD")"
EXISTING_DCR="$(get_existing_service_env "ADVOCU_MCP_DCR")"
EXISTING_CIMD_ALLOWED_HOSTS="$(get_existing_service_env "ADVOCU_MCP_CIMD_ALLOWED_HOSTS")"

DEFAULT_ALLOWED_REDIRECT_URIS="${ALLOWED_REDIRECT_URIS:-$EXISTING_ALLOWED_REDIRECT_URIS}"
ALLOWED_REDIRECT_URIS="$(prompt_default "Exact extra OAuth callback URL(s), comma-separated (optional; blank keeps current value)" "$DEFAULT_ALLOWED_REDIRECT_URIS")"
if [[ -n "$EXISTING_EXTRA_REDIRECT_PREFIXES" ]]; then
  echo "Preserving existing ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES on '${SERVICE_NAME}'."
fi

DEFAULT_ALLOWED_SUBS="${ALLOWED_SUBS:-$EXISTING_ALLOWED_SUBS}"
ALLOWED_SUBS="$(prompt_default "Allowed Google account ID(s) / sub(s), comma-separated (optional; blank keeps current value)" "$DEFAULT_ALLOWED_SUBS")"

DEFAULT_MAX_SESSION_DAYS="${MAX_SESSION_DAYS:-${EXISTING_MAX_SESSION_DAYS:-90}}"
MAX_SESSION_DAYS="$(prompt_default "Max stateless session lifetime in days (blank keeps current value)" "$DEFAULT_MAX_SESSION_DAYS")"
if [[ -n "$MAX_SESSION_DAYS" ]] && ! [[ "$MAX_SESSION_DAYS" =~ ^[1-9][0-9]*$ ]]; then
  echo "Error: ADVOCU_MCP_MAX_SESSION_DAYS must be a positive integer." >&2
  exit 1
fi

INVOKER_FLAG="--allow-unauthenticated"
if [[ "${DISABLE_INVOKER_IAM_CHECK:-}" =~ ^([Tt][Rr][Uu][Ee]|1|[Yy][Ee][Ss]|[Yy])$ ]]; then
  INVOKER_FLAG="--no-invoker-iam-check"
elif [[ -z "${DISABLE_INVOKER_IAM_CHECK:-}" ]]; then
  read -r -p "Disable Cloud Run invoker IAM check (--no-invoker-iam-check, needed under Domain Restricted Sharing)? [y/N]: " disable_iam_ans
  if [[ "$disable_iam_ans" =~ ^[Yy]$ ]]; then
    INVOKER_FLAG="--no-invoker-iam-check"
  fi
fi

USE_FIRESTORE_STORE="false"
if [[ "${ENABLE_FIRESTORE_TOKEN_STORE:-}" =~ ^([Tt][Rr][Uu][Ee]|1|[Yy][Ee][Ss]|[Yy])$ ]]; then
  USE_FIRESTORE_STORE="true"
elif [[ -z "${ENABLE_FIRESTORE_TOKEN_STORE:-}" ]]; then
  if [[ "$EXISTING_REFRESH_STORE" == "firestore" ]]; then
    read -r -p "Keep Cloud Firestore store for rotating public-client refresh tokens? [Y/n]: " firestore_ans
    if [[ ! "$firestore_ans" =~ ^[Nn]$ ]]; then
      USE_FIRESTORE_STORE="true"
    fi
  else
    read -r -p "Enable Cloud Firestore store for rotating public-client refresh tokens (requires a Firestore Native database)? [y/N]: " firestore_ans
    if [[ "$firestore_ans" =~ ^[Yy]$ ]]; then
      USE_FIRESTORE_STORE="true"
    fi
  fi
fi
FIRESTORE_DATABASE="${FIRESTORE_DATABASE:-${EXISTING_FIRESTORE_DATABASE:-(default)}}"
FIRESTORE_COLLECTION="${FIRESTORE_COLLECTION:-${EXISTING_FIRESTORE_COLLECTION:-advocu_refresh_families}}"

CIMD_VALUE=""
if [[ -n "${ENABLE_CIMD:-}" ]]; then
  CIMD_VALUE="$(parse_bool_override "ENABLE_CIMD" "$ENABLE_CIMD")"
elif [[ -n "$EXISTING_CIMD" ]]; then
  CIMD_VALUE="$(parse_bool_override "ADVOCU_MCP_CIMD" "$EXISTING_CIMD")"
fi

DCR_VALUE=""
if [[ -n "${ENABLE_DCR:-}" ]]; then
  DCR_VALUE="$(parse_bool_override "ENABLE_DCR" "$ENABLE_DCR")"
elif [[ -n "$EXISTING_DCR" ]]; then
  DCR_VALUE="$(parse_bool_override "ADVOCU_MCP_DCR" "$EXISTING_DCR")"
fi

if [[ "${CIMD_VALUE:-true}" == "false" && "${DCR_VALUE:-true}" == "false" ]]; then
  echo "Error: at least one of ENABLE_CIMD or ENABLE_DCR must be true." >&2
  exit 1
fi

CIMD_ALLOWED_HOSTS_VALUE=""
if [[ -n "${CIMD_ALLOWED_HOSTS:-}" ]]; then
  CIMD_ALLOWED_HOSTS_VALUE="$CIMD_ALLOWED_HOSTS"
elif [[ -n "$EXISTING_CIMD_ALLOWED_HOSTS" ]]; then
  CIMD_ALLOWED_HOSTS_VALUE="$EXISTING_CIMD_ALLOWED_HOSTS"
fi

echo ""
echo "Enabling required Google Cloud APIs..."
REQUIRED_APIS=(
  run.googleapis.com
  secretmanager.googleapis.com
  artifactregistry.googleapis.com
  cloudbuild.googleapis.com
)
if [[ "$USE_FIRESTORE_STORE" == "true" ]]; then
  REQUIRED_APIS+=(firestore.googleapis.com)
fi
gcloud services enable "${REQUIRED_APIS[@]}" --project="$PROJECT_ID"

SA_NAME="${SERVICE_NAME}-sa"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
if ! gcloud iam service-accounts describe "$SA_EMAIL" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "Creating dedicated runtime service account '${SA_EMAIL}'..."
  gcloud iam service-accounts create "$SA_NAME" \
    --project="$PROJECT_ID" \
    --display-name="Advocu MCP Cloud Run Runtime" >/dev/null
else
  echo "Using existing runtime service account '${SA_EMAIL}'."
fi

echo ""
set_secret_from_prompt "advocu-token" "Advocu Personal API token"
set_secret_from_prompt "advocu-mcp-google-client-secret" "Google OAuth Web Client Secret"
ensure_signing_key_secret

echo "Granting least-privilege Secret Manager accessor bindings to '${SA_EMAIL}'..."
grant_secret_accessor "advocu-token"
grant_secret_accessor "advocu-mcp-signing-key"
grant_secret_accessor "advocu-mcp-google-client-secret"

if [[ "$USE_FIRESTORE_STORE" == "true" ]]; then
  echo "Granting Cloud Firestore access (roles/datastore.user) to '${SA_EMAIL}'..."
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/datastore.user" \
    --quiet >/dev/null
fi

# Determine initial ADVOCU_MCP_BASE_URL so startup validation passes on first boot.
EXISTING_URL="$(gcloud run services describe "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --format="value(status.url)" 2>/dev/null || true)"

if [[ -n "$CUSTOM_BASE_URL" ]]; then
  INITIAL_BASE_URL="$CUSTOM_BASE_URL"
elif [[ -n "$EXISTING_URL" ]]; then
  INITIAL_BASE_URL="${EXISTING_URL%/}"
else
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")"
  INITIAL_BASE_URL="https://${SERVICE_NAME}-${PROJECT_NUMBER}.${REGION}.run.app"
fi

ENV_VARS="^|^ADVOCU_MCP_BASE_URL=${INITIAL_BASE_URL}|ADVOCU_MCP_ALLOWED_EMAILS=${ALLOWED_EMAILS}|ADVOCU_COMMUNITY=${COMMUNITY}|ADVOCU_MCP_GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID}"
if [[ -n "$ALLOWED_REDIRECT_URIS" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_ALLOWED_REDIRECT_URIS=${ALLOWED_REDIRECT_URIS}"
fi
if [[ -n "$ALLOWED_SUBS" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_ALLOWED_SUBS=${ALLOWED_SUBS}"
fi
if [[ -n "$MAX_SESSION_DAYS" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_MAX_SESSION_DAYS=${MAX_SESSION_DAYS}"
fi
if [[ "$USE_FIRESTORE_STORE" == "true" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_REFRESH_STORE=firestore|ADVOCU_MCP_FIRESTORE_PROJECT=${PROJECT_ID}|ADVOCU_MCP_FIRESTORE_DATABASE=${FIRESTORE_DATABASE}|ADVOCU_MCP_FIRESTORE_COLLECTION=${FIRESTORE_COLLECTION}"
elif [[ "$EXISTING_REFRESH_STORE" == "firestore" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_REFRESH_STORE=memory"
fi
if [[ -n "$CIMD_VALUE" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_CIMD=${CIMD_VALUE}"
fi
if [[ -n "$DCR_VALUE" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_DCR=${DCR_VALUE}"
fi
if [[ -n "$CIMD_ALLOWED_HOSTS_VALUE" ]]; then
  ENV_VARS="${ENV_VARS}|ADVOCU_MCP_CIMD_ALLOWED_HOSTS=${CIMD_ALLOWED_HOSTS_VALUE}"
fi

echo ""
echo "Building and deploying '${SERVICE_NAME}' to Cloud Run (${REGION}) with ${INVOKER_FLAG}..."
gcloud run deploy "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --source="$REPO_ROOT" \
  --service-account="$SA_EMAIL" \
  "$INVOKER_FLAG" \
  --min-instances=0 \
  --max-instances=1 \
  --update-env-vars="$ENV_VARS" \
  --set-secrets="ADVOCU_TOKEN=advocu-token:latest,ADVOCU_MCP_SIGNING_KEY=advocu-mcp-signing-key:latest,ADVOCU_MCP_GOOGLE_CLIENT_SECRET=advocu-mcp-google-client-secret:latest"

SERVICE_URL="$(gcloud run services describe "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --format="value(status.url)")"
SERVICE_URL="${SERVICE_URL%/}"

FINAL_BASE_URL="${CUSTOM_BASE_URL:-$SERVICE_URL}"
if [[ "$FINAL_BASE_URL" != "$INITIAL_BASE_URL" ]]; then
  echo "Syncing ADVOCU_MCP_BASE_URL to canonical service URL '${FINAL_BASE_URL}'..."
  gcloud run services update "$SERVICE_NAME" \
    --project="$PROJECT_ID" \
    --region="$REGION" \
    --update-env-vars="^|^ADVOCU_MCP_BASE_URL=${FINAL_BASE_URL}" >/dev/null
fi

echo ""
echo "=== Deployment complete ==="
echo "Service URL:        ${FINAL_BASE_URL}"
echo "Health check:       ${FINAL_BASE_URL}/health"
echo ""
echo "1. Add this Authorized redirect URI to your Google OAuth Web client:"
echo "   ${FINAL_BASE_URL}/oauth/google/callback"
echo ""
echo "2. Add this MCP connector URL in claude.ai (Customize -> Connectors -> Add custom connector)"
echo "   or Claude mobile:"
echo "   ${FINAL_BASE_URL}/mcp"
echo ""
echo "   For Claude Code:"
echo "   claude mcp add --transport http advocu ${FINAL_BASE_URL}/mcp"
