# Deploying `advocu-mcp` to Google Cloud Run

Deploy your own single-owner copy of `advocu-mcp` to your own Google Cloud
project so you can connect from **claude.ai** (web), the **Claude mobile apps**,
**Claude Code**, **ChatGPT**, **Google Gemini**, **Antigravity**, and other
remote MCP clients without running a local server.

> **One deployment per person:** Your Advocu Personal API token stays in your
> own Google Cloud Secret Manager, and only Google accounts listed in
> `ADVOCU_MCP_ALLOWED_EMAILS` can sign in. Do not operate this as a shared
> multi-user service.
>
> **Recommended for daily Cloud Run use — enable Firestore refresh storage:**
> `advocu-mcp` defaults to an in-memory refresh token store for quick single-owner
> setup (logging a startup warning on Cloud Run). Because Cloud Run scales to
> zero (`--min-instances=0`), enabling Firestore (requires a Firestore Native
> database; set `ENABLE_FIRESTORE_TOKEN_STORE=true` in `scripts/deploy-gcp.sh`
> or `enable_firestore_token_store = true` / `create_firestore_database = true`
> in Terraform) keeps clients signed in across cold starts and redeploys. See
> [Persisting Refresh Token Rotation in Firestore](#persisting-refresh-token-rotation-in-firestore-recommended).

## Quickest Path: Deploy from Your Browser (Cloud Shell)

Google's Cloud Run Button (`app.json`) only injects plaintext environment
variables and cannot bind Secret Manager secrets, so `advocu` uses an interactive
Cloud Shell script instead.

[![Open in Cloud Shell](https://www.gstatic.com/cloudssh/images/open-btn.svg)](https://shell.cloud.google.com/cloudshell/editor?cloudshell_git_repo=https://github.com/lukwam/advocu.git&cloudshell_tutorial=docs/how-to/deploy-gcp.md)

In Cloud Shell (or in a local checkout with `gcloud` and `openssl` installed),
run:

```bash
bash scripts/deploy-gcp.sh
```

The guided script:

1. Enables the required Google Cloud APIs.
2. Creates a dedicated least-privilege runtime service account (`advocu-mcp-sa`).
3. Prompts for your Advocu Personal API token and Google OAuth client secret
   without echoing them, generates a 48-byte random JWT signing key, and stores
   all three in **Secret Manager** (never in plaintext env vars or shell args).
4. Grants `roles/secretmanager.secretAccessor` only on those three secrets.
5. Builds and deploys the container from the repository root with
   `gcloud run deploy --source .` (`--min-instances=0`, `--max-instances=1`,
   `--allow-unauthenticated`).
6. Prints the exact Google OAuth **Authorized redirect URI** and the **MCP
   connector URL**.

## Prerequisites

- A Google Cloud project with billing enabled (personal usage typically stays
  within the Cloud Run free tier; see [Cost Notes](#cost-notes)).
- Required Google Cloud APIs enabled:
  - Cloud Run (`run.googleapis.com`)
  - Secret Manager (`secretmanager.googleapis.com`)
  - Artifact Registry (`artifactregistry.googleapis.com`)
  - Cloud Build (`cloudbuild.googleapis.com`)
- An Advocu Personal API token (**Advocu → Settings → Integrations → Personal
  API**).

## Step-by-Step Deployment (`gcloud`)

### 1. Set shell variables and enable APIs

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="us-central1"
export SERVICE_NAME="advocu-mcp"
export ALLOWED_EMAILS="you@example.com"
export COMMUNITY="gde"

gcloud services enable \
  run.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  --project="$PROJECT_ID"
```

### 2. Create the Google OAuth 2.0 Web Client (Cloud Console)

Standard Google OAuth 2.0 clients cannot be created via Terraform or `gcloud`,
so create this once in the Google Cloud Console:

1. Open **APIs & Services → OAuth consent screen** (or **Google Auth Platform →
   Branding & Audience**):
   - Choose **External** (leaving the app in **Testing** mode is fine—add your
     own Google account under **Test users**; you do not need Google app
     verification for personal Testing mode), or **Internal** if you are using a
     Google Workspace organization account.
   - Only the basic `openid` and `email` scopes are requested.
2. Open **APIs & Services → Credentials → Create Credentials → OAuth client ID**
   and choose **Web application**.
3. Save the **Client ID** (`ADVOCU_MCP_GOOGLE_CLIENT_ID`) and **Client Secret**.
   - **Chicken-and-egg note on the redirect URI:** you can leave **Authorized
     redirect URIs** empty for now, deploy the Cloud Run service to get its URL
     (or choose a custom domain upfront), and then add
     `https://<service-url>/oauth/google/callback` to this OAuth client in
     step 5.

### 3. Create the Runtime Service Account and Secrets

Never pass your Advocu token, JWT signing key, or Google client secret as plain
environment variables or commit them to Terraform state. Store all three in
Secret Manager and grant access only to a dedicated service account:

```bash
export SA_EMAIL="${SERVICE_NAME}-sa@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud iam service-accounts create "${SERVICE_NAME}-sa" \
  --project="$PROJECT_ID" \
  --display-name="Advocu MCP Cloud Run Runtime"

for SECRET in advocu-token advocu-mcp-signing-key advocu-mcp-google-client-secret; do
  gcloud secrets create "$SECRET" \
    --project="$PROJECT_ID" \
    --replication-policy="automatic"
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --project="$PROJECT_ID" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor"
done

# 1) Advocu Personal API token (prompted silently)
read -r -s -p "Advocu Personal API token: " ADVOCU_TOKEN; echo
printf '%s' "$ADVOCU_TOKEN" | gcloud secrets versions add advocu-token \
  --project="$PROJECT_ID" --data-file=-
unset ADVOCU_TOKEN

# 2) Generated 48-byte HS256 JWT signing key
openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add advocu-mcp-signing-key \
  --project="$PROJECT_ID" --data-file=-

# 3) Google OAuth Web Client Secret (prompted silently)
read -r -s -p "Google OAuth Client Secret: " GOOGLE_CLIENT_SECRET; echo
printf '%s' "$GOOGLE_CLIENT_SECRET" | gcloud secrets versions add advocu-mcp-google-client-secret \
  --project="$PROJECT_ID" --data-file=-
unset GOOGLE_CLIENT_SECRET
```

### 4. Deploy to Cloud Run

Compute Cloud Run's deterministic service URL (or use your own `https://` custom
domain) so `ADVOCU_MCP_BASE_URL` is valid on first boot, then deploy from the
repository root:

```bash
export GOOGLE_CLIENT_ID="1234567890-abcdefg.apps.googleusercontent.com"
export PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
export BASE_URL="https://${SERVICE_NAME}-${PROJECT_NUMBER}.${REGION}.run.app"

gcloud run deploy "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --source="." \
  --service-account="$SA_EMAIL" \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=1 \
  --set-env-vars="^|^ADVOCU_MCP_BASE_URL=${BASE_URL}|ADVOCU_MCP_ALLOWED_EMAILS=${ALLOWED_EMAILS}|ADVOCU_COMMUNITY=${COMMUNITY}|ADVOCU_MCP_GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID}" \
  --set-secrets="ADVOCU_TOKEN=advocu-token:latest,ADVOCU_MCP_SIGNING_KEY=advocu-mcp-signing-key:latest,ADVOCU_MCP_GOOGLE_CLIENT_SECRET=advocu-mcp-google-client-secret:latest"
```

Why these flags matter:

- **`--allow-unauthenticated`:** remote MCP clients cannot send Google Cloud IAM
  ID tokens, so Cloud Run IAM would block them before OAuth discovery.
  `advocu-mcp` enforces its own OAuth 2.1 Google sign-in, per-client consent
  screen, and `ADVOCU_MCP_ALLOWED_EMAILS` allowlist before issuing tokens.
- **`--min-instances=0`:** scales to zero when idle.
- **`--max-instances=1`:** keeps the in-process 30 requests/minute Advocu rate
  limiter accurate.
- **`^|^` delimiter in `--set-env-vars`:** prevents commas in a multi-email
  `ADVOCU_MCP_ALLOWED_EMAILS` value from splitting the flag.

Verify the canonical service URL and health endpoint:

```bash
SERVICE_URL="$(gcloud run services describe "$SERVICE_NAME" \
  --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)')"
echo "$SERVICE_URL"
curl -fsS "${SERVICE_URL}/health"
```

If `SERVICE_URL` differs from `BASE_URL` (and you are not using a custom
domain), sync `ADVOCU_MCP_BASE_URL` without rebuilding:

```bash
gcloud run services update "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --update-env-vars="^|^ADVOCU_MCP_BASE_URL=${SERVICE_URL}"
```

### 5. Register the OAuth Redirect URI

In Google Cloud Console → **APIs & Services → Credentials**, open your Web
application OAuth client and add this exact **Authorized redirect URI** (no
trailing slash):

```text
https://<your-service-url>/oauth/google/callback
```

## Terraform Example

If you manage your project with Terraform, see
[deploy/terraform/README.md](https://github.com/lukwam/advocu/blob/main/deploy/terraform/README.md).
It provisions the required APIs, runtime service account, Artifact Registry
repository, Secret Manager secret containers (with accessor bindings only—secret
values stay out of Terraform state), and the `google_cloud_run_v2_service` with
`/health` startup and liveness probes.

## Connecting Clients

See the per-client guides for exact remote setup steps:

- [Claude Desktop & `claude.ai`](mcp/claude-desktop.md) (`claude.ai` web, iOS/Android, desktop)
- [Claude Code](mcp/claude-code.md)
- [Google Gemini (Web, macOS & iOS)](mcp/gemini.md) (exact per-user callback via `ADVOCU_MCP_ALLOWED_REDIRECT_URIS`)
- [OpenAI Codex CLI & ChatGPT](mcp/codex.md)
- [Antigravity (App & `agy` CLI)](mcp/antigravity.md)
- [Manual OAuth Client Fallback](streamable-http.md#manual-oauth-client-fallback)

## Operations

### Rotating Your Advocu Token

Cloud Run resolves `:latest` secrets when a revision starts, so add a new secret
version and roll out a new revision:

```bash
read -r -s -p "New Advocu token: " ADVOCU_TOKEN; echo
printf '%s' "$ADVOCU_TOKEN" | gcloud secrets versions add advocu-token \
  --project="$PROJECT_ID" --data-file=-
unset ADVOCU_TOKEN

gcloud run services update "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --update-secrets="ADVOCU_TOKEN=advocu-token:latest"
```

### Signing Every Client Out Immediately

Because all OAuth artifacts (DCR client IDs, access tokens, and 30-day refresh
tokens) are signed with `ADVOCU_MCP_SIGNING_KEY`, rotating that secret and
updating the Cloud Run revision immediately signs out every client:

```bash
openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add advocu-mcp-signing-key \
  --project="$PROJECT_ID" --data-file=-

gcloud run services update "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --update-secrets="ADVOCU_MCP_SIGNING_KEY=advocu-mcp-signing-key:latest"
```

### Adding a Second Allowed Email

Use the `^|^` delimiter so the comma inside `ADVOCU_MCP_ALLOWED_EMAILS` is
preserved:

```bash
gcloud run services update "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --update-env-vars="^|^ADVOCU_MCP_ALLOWED_EMAILS=you@example.com,alias@example.com"
```

Removing an email from `ADVOCU_MCP_ALLOWED_EMAILS` blocks that account as soon
as the new revision is serving: new sign-ins, token refreshes, and existing
access tokens are all rejected. To sign out every client at once, rotate
`advocu-mcp-signing-key` as shown above.

### Pinning Your Google Account ID and Tuning Session Lifetime (Optional)

- **`ADVOCU_MCP_ALLOWED_SUBS`:** optionally pin one or more immutable Google
  account IDs (ID token `sub` claims) in addition to `ADVOCU_MCP_ALLOWED_EMAILS`
  so losing control of a custom domain cannot grant access. Before this variable
  is set, approved sign-ins log `subject=<id>` once; copy that ID into
  `ADVOCU_MCP_ALLOWED_SUBS`.
- **`ADVOCU_MCP_MAX_SESSION_DAYS`:** positive integer capping total session
  lifetime across refreshes (default `90` days).

```bash
gcloud run services update "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --update-env-vars="^|^ADVOCU_MCP_ALLOWED_SUBS=100000000000000000001|ADVOCU_MCP_MAX_SESSION_DAYS=90"
```

### Persisting Refresh Token Rotation in Firestore (Recommended)

All OAuth clients (both public CIMD/DCR clients and confidential DCR clients)
rotate refresh tokens on every refresh with reuse detection and RFC 7009
`POST /revoke` support. By default, `advocu-mcp` tracks token families in memory
(`ADVOCU_MCP_REFRESH_STORE=memory`). Because Cloud Run scales to zero
(`--min-instances=0`), an in-memory store resets across cold starts and asks
clients to sign in again when their 1-hour access token expires.

To persist rotating refresh token families across cold starts using Cloud
Firestore (`advocu-mcp` calls the Firestore REST API with the runtime service
account's ADC token):

1. Ensure a Firestore Native database exists in your project (once per project):

   ```bash
   gcloud services enable firestore.googleapis.com --project="$PROJECT_ID"
   gcloud firestore databases create --project="$PROJECT_ID" --location="$REGION" --type=firestore-native
   ```

2. Grant `roles/datastore.user` to the runtime service account and enable the
   Firestore store on Cloud Run (or set `enable_firestore_token_store = true`
   in `deploy/terraform/terraform.tfvars`, or run
   `ENABLE_FIRESTORE_TOKEN_STORE=true bash scripts/deploy-gcp.sh`):

   ```bash
   gcloud projects add-iam-policy-binding "$PROJECT_ID" \
     --member="serviceAccount:${SA_EMAIL}" \
     --role="roles/datastore.user"

   gcloud run services update "$SERVICE_NAME" \
     --project="$PROJECT_ID" \
     --region="$REGION" \
     --update-env-vars="^|^ADVOCU_MCP_REFRESH_STORE=firestore|ADVOCU_MCP_FIRESTORE_PROJECT=${PROJECT_ID}"
   ```

3. *(Optional, managed automatically by Terraform when
   `enable_firestore_token_store = true`)* Enable a Firestore TTL policy on the
   `expireAt` field of the `advocu_refresh_families` collection so expired
   family documents are cleaned up automatically:

   ```bash
   gcloud firestore fields ttls update expireAt \
     --project="$PROJECT_ID" \
     --collection-group=advocu_refresh_families \
     --enable-ttl
   ```

### Configuring CIMD and DCR (Optional)

Both Client ID Metadata Documents (`ADVOCU_MCP_CIMD=true`) and Dynamic Client
Registration (`ADVOCU_MCP_DCR=true`) are enabled by default, so CIMD-capable
clients (such as `claude.ai` and Claude Code) use URL client IDs while other
clients continue registering via `/register`. Only turn DCR off once every MCP
client you use supports CIMD (disabling both is rejected at startup).

- **Guided script (`scripts/deploy-gcp.sh`):** uses the server defaults on a
  fresh deploy and preserves existing values on redeploy. Override with
  environment variables when needed:

  ```bash
  ENABLE_CIMD=true ENABLE_DCR=false CIMD_ALLOWED_HOSTS="claude.ai" bash scripts/deploy-gcp.sh
  ```

- **Terraform (`deploy/terraform`):** configure `enable_cimd` (default `true`),
  `enable_dcr` (default `true`), and `cimd_allowed_hosts` (default `[]`) in
  `terraform.tfvars`.

### Using a Custom Domain (Optional)

1. Map your custom domain to the Cloud Run service (Cloud Run Domain Mapping or
   an HTTPS Load Balancer).
2. Update `ADVOCU_MCP_BASE_URL` to `https://<your-custom-domain>` (no trailing
   slash).
3. Add `https://<your-custom-domain>/oauth/google/callback` as an Authorized
   redirect URI on your Google OAuth Web client.
4. Reconnect your MCP clients to `https://<your-custom-domain>/mcp`.

### Cost Notes

- **Cloud Run:** With `--min-instances=0`, `--max-instances=1`, and single-owner
  usage, requests and CPU/memory normally fall well inside the Google Cloud Run
  free tier. Expect a brief cold start (a couple of seconds) on the first call
  after the container has scaled to zero.
- **Secret Manager & Artifact Registry:** Three small secrets and one container
  image typically cost pennies per month (or $0 within free-tier quotas).
- **Cloud Firestore (when enabled):** Single-owner refresh-token rotation reads
  and writes a handful of tiny documents per day (cleaned up automatically via
  TTL on `expireAt`), staying well within Firestore's free tier.

## Troubleshooting

- **Sign-in fails or loops back after the Google step (`access_denied`):** Check
  which Google account your browser picked—browsers signed into multiple
  personal and Google Workspace accounts often default to a different account
  than the one listed in `ADVOCU_MCP_ALLOWED_EMAILS`. Check Cloud Run logs for
  `Sign-in denied for email_hash=...` (compare against your email with
  `ADVOCU_MCP_SIGNING_KEY=... advocu mcp email-id you@example.com`), then either
  pick your allowlisted account at the Google chooser or add that email to
  `ADVOCU_MCP_ALLOWED_EMAILS`.
- **`redirect_uri_mismatch` from Google:** Verify that the **Authorized
  redirect URI** on your Google OAuth Web client matches
  `<ADVOCU_MCP_BASE_URL>/oauth/google/callback` character for character (exact
  scheme, hostname, path, and no trailing slash).
- **Org policy blocks `--allow-unauthenticated` (Domain Restricted Sharing):**
  Google Workspace-managed GCP organizations commonly enforce
  `constraints/iam.allowedPolicyMemberDomains`, which rejects binding `allUsers`
  to `roles/run.invoker`. You can bypass that binding cleanly by disabling Cloud
  Run's invoker IAM check at the service level instead (`advocu-mcp`'s own
  Google sign-in and allowlist still protect `/mcp`):
  - **Manual `gcloud`:** replace `--allow-unauthenticated` with
    `--no-invoker-iam-check` on `gcloud run deploy` (or run
    `gcloud run services update "$SERVICE_NAME" --region="$REGION" --no-invoker-iam-check`).
  - **Guided script:** run `DISABLE_INVOKER_IAM_CHECK=true bash scripts/deploy-gcp.sh`
    (or answer `y` at the prompt).
  - **Terraform:** set `disable_invoker_iam_check = true` in `terraform.tfvars`
    (sets `invoker_iam_disabled = true` on `google_cloud_run_v2_service` and
    skips the `allUsers` IAM binding).
  - If your organization also restricts disabling invoker IAM checks, deploy in
    a personal GCP project outside the organization or request a scoped policy
    exception.
- **`--source` build fails with a permission error:** Organizations created
  after May 3, 2024 enforce
  `constraints/iam.automaticIamGrantsForDefaultServiceAccounts` by default, so
  the Compute Engine default service account used by Cloud Build
  (`<PROJECT_NUMBER>-compute@developer.gserviceaccount.com`) no longer receives
  automatic `roles/editor` permissions. Grant it `roles/run.builder` and retry:

  ```bash
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
    --role="roles/run.builder"
  ```

- **`421 Misdirected Request` / invalid `Host` header (especially after adding a
  custom domain):** `advocu-mcp` derives its DNS-rebinding `allowed_hosts` list
  from `ADVOCU_MCP_BASE_URL`. Update `ADVOCU_MCP_BASE_URL` on the Cloud Run
  service to match the exact hostname clients use to reach it.
- **HTTP `429` rate limit from Advocu:** Advocu limits Personal API traffic to
  30 requests/minute per IP. Keep `--max-instances=1` so the in-process limiter
  throttles requests accurately, and wait a minute before retrying if exhausted.
