# Deploying `advocu-mcp` to Google Cloud Run

Deploy your own single-owner copy of `advocu-mcp` to your own Google Cloud
project so you can connect from **claude.ai** (web), the **Claude mobile apps**,
**Claude Code**, **ChatGPT**, **Google Gemini**, **Antigravity**, and other
remote MCP clients without running a local server.

> **One deployment per person:** Your Advocu Personal API token stays in your
> own Google Cloud Secret Manager, and only Google accounts listed in
> `ADVOCU_MCP_ALLOWED_EMAILS` can sign in. Do not operate this as a shared
> multi-user service.

## Quickest Path: Deploy from Your Browser (Cloud Shell)

Google's Cloud Run Button (`app.json`) only injects plaintext environment
variables and cannot bind Secret Manager secrets, so `advocu` uses an interactive
Cloud Shell script instead.

[![Open in Cloud Shell](https://gstatic.com/cloudssh/images/open-btn.svg)](https://shell.cloud.google.com/cloudshell/editor?cloudshell_git_repo=https://github.com/lukwam/advocu.git&cloudshell_tutorial=docs/deploy-gcp.md)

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
  within the Cloud Run free tier; see [Cost notes](#cost-notes)).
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
   - Choose **External** (leaving the app in **Testing** mode is fine — add your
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

- **`--allow-unauthenticated`:** `claude.ai` and Claude mobile cannot send
  Google Cloud IAM ID tokens, so Cloud Run IAM would block them before OAuth
  discovery. `advocu-mcp` enforces its own OAuth 2.1 Google sign-in, per-client
  consent screen, and `ADVOCU_MCP_ALLOWED_EMAILS` allowlist on `/mcp`.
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
[deploy/terraform/](../deploy/terraform/README.md). It provisions the required
APIs, runtime service account, Artifact Registry repository, Secret Manager
secret containers (with accessor bindings only — secret values stay out of
Terraform state), and the `google_cloud_run_v2_service` with `/health` startup
and liveness probes.

## Connecting Clients

`advocu-mcp` implements MCP Streamable HTTP (`POST /mcp`) with OAuth 2.1
(RFC 9728 Protected Resource Metadata, RFC 8414 Authorization Server Metadata,
RFC 7591 dynamic client registration, and PKCE `S256`).

- **Built-in callback URLs:** `https://claude.ai/api/mcp/auth_callback`,
  `https://claude.com/api/mcp/auth_callback`,
  `https://chatgpt.com/connector_platform_oauth_redirect`,
  `https://chatgpt.com/connector/oauth/*`,
  `https://antigravity.google/oauth-callback`,
  `https://antigravity.google.com/oauth/callback`, and loopback
  (`http://localhost:*` / `http://127.0.0.1:*`) are allowed out of the box.
- **Exact per-user callbacks (`ADVOCU_MCP_ALLOWED_REDIRECT_URIS`):** use this
  comma-separated variable for shared relay hosts like Google's Gemini app
  (`oauth-redirect.googleusercontent.com`) so only your exact per-user URL is
  accepted. Never allow `oauth-redirect.googleusercontent.com` as a host prefix.
- **Prefix callbacks (`ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES`):** matches only at
  path boundaries (`/`, `?`, or end of path) for connectors that own a dedicated
  path prefix.
- **Mixed callback lists & client auth methods:** during `POST /register`,
  `advocu-mcp` drops any disallowed callbacks, registers the allowed ones, and
  returns the reduced `redirect_uris` list (RFC 7591). At `POST /token`,
  secret-bearing clients can send `client_secret` in either the
  `Authorization: Basic` header or the form body regardless of whether they
  registered as `client_secret_basic` or `client_secret_post`.

### Claude (`claude.ai` Web, Claude iOS / Mobile, Claude Desktop, Claude Code)

- **claude.ai (web), Claude mobile (iOS / Android), & Claude desktop app:**
  1. Open **Customize → Connectors → Add custom connector** in claude.ai.
  2. Enter `https://<your-service-url>/mcp` and click **Connect**.
  3. On the `advocu-mcp` **per-client consent screen** (`Claude` / `claude.ai`),
     **only approve a connection you started yourself** — the consent screen
     looks identical if someone else added your server URL in their own
     `claude.ai` account and sent you the authorization link. Click **Approve &
     Continue to Google**, then sign in with your allowlisted Google account.
  4. Once connected in claude.ai, the account connector automatically works in
     the Claude iOS app, Claude desktop app, and Claude Code.
- **Claude Code (direct registration):**

  ```bash
  claude mcp add --transport http advocu https://<your-service-url>/mcp
  ```

  Run `/mcp` inside Claude Code to authenticate through your browser (loopback
  callback is built in).

### Google Gemini (Desktop Web & macOS App) — Worked Example

> **Desktop-only for now (Gemini limitation):** Custom MCP connectors in Gemini
> currently work at `gemini.google.com` in a **desktop browser** and in the
> **Gemini macOS desktop app**, but do not appear in the Gemini iOS app or in
> mobile Safari (even on the same account). As a workaround on a phone or
> tablet, open `gemini.google.com` in a mobile browser and enable **Request
> desktop site**. Gemini also requires a **personal Google account** (not
> Google Workspace), **History / Gemini Apps Activity turned on**, and
> **English**.

Gemini connects through Google's shared OAuth relay
(`oauth-redirect.googleusercontent.com`), giving each user connector a unique
callback URL. **Never allow `oauth-redirect.googleusercontent.com` whole** —
that host forwards to whichever connector the path names, so allowing the whole
host would let another user's connector receive authorization codes if you
approved it. Allow **only your exact per-user URL** via
`ADVOCU_MCP_ALLOWED_REDIRECT_URIS`:

1. At `gemini.google.com` in a desktop browser, start adding a custom MCP
   connector with URL `https://<your-service-url>/mcp` and open **Additional
   settings** to copy your exact per-user callback URL, which looks like:

   ```text
   https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>
   ```

2. Add that exact URL to `ADVOCU_MCP_ALLOWED_REDIRECT_URIS` on your Cloud Run
   service (using `^|^` so multiple comma-separated URLs stay intact):

   ```bash
   gcloud run services update "$SERVICE_NAME" \
     --project="$PROJECT_ID" \
     --region="$REGION" \
     --update-env-vars="^|^ADVOCU_MCP_ALLOWED_REDIRECT_URIS=https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>"
   ```

   (If you use Terraform, set `allowed_redirect_uris = ["https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>"]` in `terraform.tfvars`.)
3. Save and connect in Gemini. Gemini's automatic registration (`OpenAuth`) may
   send multiple candidate callback URLs; `advocu-mcp` keeps your allowed `/r/`
   URL, drops the rest, and logs any dropped URLs without secrets.
4. Approve the consent screen (verifying you started the connection) and sign
   in with Google. Once connected on desktop web, the connector is also
   available in the Gemini macOS desktop app.
5. **Fallback if a Gemini client asks for manual OAuth credentials:** register
   a client by hand using the [Manual OAuth client fallback](#manual-oauth-client-fallback)
   below and paste the returned `client_id` and `client_secret` into Gemini's
   OAuth fields.

> **Gemini Enterprise (out of scope):** Gemini Enterprise uses its own fixed
> redirect (`https://vertexaisearch.cloud.google.com/oauth-redirect`) and
> admin-configured client credentials rather than per-user dynamic registration.

### OpenAI ChatGPT (Web, iOS, macOS App) & Codex CLI

- **ChatGPT (web, iOS, & macOS app):** ChatGPT's connector callbacks
  (`https://chatgpt.com/connector_platform_oauth_redirect` and
  `https://chatgpt.com/connector/oauth/*`) are built in and automatic
  registration works out of the box. Add a custom MCP connector in ChatGPT on
  the web pointing at `https://<your-service-url>/mcp`, approve the consent
  screen, and sign in with Google. The connector automatically syncs to the
  ChatGPT iOS and macOS apps.
- **OpenAI Codex CLI:** uses a loopback callback (built in). Point your remote
  MCP entry in `~/.codex/config.toml` at `https://<your-service-url>/mcp` and
  complete the browser sign-in flow when prompted.

### Antigravity App & `agy` CLI

Antigravity does **not** use a loopback callback: it registers with
`https://antigravity.google/oauth-callback` (built in, along with
`https://antigravity.google.com/oauth/callback` for Remote Agents), which opens
a Google page displaying the authorization code for you to paste back into
Antigravity.

1. Add the server to `~/.gemini/config/mcp_config.json` using `serverUrl`
   (Antigravity's documented field; `url` also works):

   ```json
   {
     "mcpServers": {
       "advocu": {
         "serverUrl": "https://<your-service-url>/mcp"
       }
     }
   }
   ```

2. Trigger OAuth sign-in and paste the code back:
   - **Antigravity app:** open **Plugins → Installed → MCP Servers →
     Authenticate** for `advocu`.
   - **`agy` CLI:** run `/mcp` → **Authenticate**.
   - Approve the consent screen and sign in with your allowlisted Google
     account. Copy the authorization code shown on
     `https://antigravity.google/oauth-callback` and paste it into the
     Antigravity prompt.
3. The Antigravity app and `agy` CLI share both
   `~/.gemini/config/mcp_config.json` and the OAuth token store
   (`~/.gemini/antigravity/mcp_oauth_tokens.json`), so authenticating once
   covers both.

### Manual OAuth Client Fallback

If an MCP client cannot complete automatic dynamic client registration and asks
you to paste a **Client ID** and **Client Secret**, register one against your
hosted server with the CLI helper:

```bash
advocu mcp register-client \
  --url https://<your-service-url>/mcp \
  --redirect-uri "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>" \
  --client-name "Gemini" \
  --auth-method client_secret_post
```

Or with `curl` directly:

```bash
curl -fsS -X POST "https://<your-service-url>/register" \
  -H "Content-Type: application/json" \
  -d '{
    "client_name": "Gemini",
    "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>"],
    "token_endpoint_auth_method": "client_secret_post",
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"]
  }'
```

The callback URL must still be allowed by `ADVOCU_MCP_ALLOWED_REDIRECT_URIS`
(or built in). Treat the returned `client_secret` like a password.

## Running Locally (Testing)

### Local Python Process (`--auth none`, Loopback Only)

For quick local smoke testing without setting up Google OAuth, `--auth none` is
allowed strictly on loopback (`127.0.0.1`, `localhost`, `::1`):

```bash
ADVOCU_TOKEN="your-advocu-token" \
  advocu-mcp --transport streamable-http --host 127.0.0.1 --port 8080 --auth none
```

Verify the health endpoint:

```bash
curl http://127.0.0.1:8080/health
```

You can also inspect tools, resources, and prompts interactively with the MCP
Inspector pointing at `http://127.0.0.1:8080/mcp`:

```bash
npx @modelcontextprotocol/inspector
```

### Local Docker Build & Run

Build the multi-stage container image from the repository root:

```bash
docker build -t advocu-mcp .
```

Run it locally bound to loopback with Google sign-in enabled (placeholder Google
credentials are enough to verify `/health`, `401` discovery on `/mcp`, `/register`,
and `/oauth/consent`):

```bash
docker run --rm -p 127.0.0.1:8080:8080 \
  -e ADVOCU_TOKEN="test-token" \
  -e ADVOCU_MCP_BASE_URL="http://localhost:8080" \
  -e ADVOCU_MCP_GOOGLE_CLIENT_ID="test-client.apps.googleusercontent.com" \
  -e ADVOCU_MCP_GOOGLE_CLIENT_SECRET="test-secret" \
  -e ADVOCU_MCP_SIGNING_KEY="$(openssl rand -hex 32)" \
  -e ADVOCU_MCP_ALLOWED_EMAILS="you@example.com" \
  advocu-mcp
```

Then check `curl http://127.0.0.1:8080/health`.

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
tokens) are stateless JWTs signed with `ADVOCU_MCP_SIGNING_KEY`, rotating that
secret and updating the Cloud Run revision immediately signs out every client:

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
as the new revision is serving: new sign-ins, token refreshes, and existing access
tokens are all rejected. To sign out every client at once, rotate
`advocu-mcp-signing-key` as shown above.

### Pinning Your Google Account ID and Tuning Session Lifetime (Optional)

- **`ADVOCU_MCP_ALLOWED_SUBS`:** optionally pin one or more immutable Google
  account IDs (ID token `sub` claims) in addition to `ADVOCU_MCP_ALLOWED_EMAILS`
  so losing control of a custom domain cannot grant access. Before this variable
  is set, approved sign-ins log `google_sub=<id>` once; copy that ID into
  `ADVOCU_MCP_ALLOWED_SUBS` (via `scripts/deploy-gcp.sh`, `allowed_subs` in
  `terraform.tfvars`, or `gcloud run services update --update-env-vars`).
- **`ADVOCU_MCP_MAX_SESSION_DAYS`:** positive integer capping total stateless
  session lifetime across refreshes (default `90` days; configurable via
  `scripts/deploy-gcp.sh`, `max_session_days` in `terraform.tfvars`, or
  `--update-env-vars`). Once the original sign-in is older than this limit,
  clients must sign in with Google again.

```bash
gcloud run services update "$SERVICE_NAME" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --update-env-vars="^|^ADVOCU_MCP_ALLOWED_SUBS=100000000000000000001|ADVOCU_MCP_MAX_SESSION_DAYS=90"
```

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

## Troubleshooting

- **Sign-in fails or loops back after the Google step (`access_denied`):** Check
  which Google account your browser picked—browsers signed into multiple
  personal and Google Workspace accounts often default to a different account
  than the one listed in `ADVOCU_MCP_ALLOWED_EMAILS`. Check Cloud Run logs for
  `Sign-in denied for email_hash=...` (you can compare against your own email
  with `ADVOCU_MCP_SIGNING_KEY=... advocu mcp email-id you@example.com`), then
  either pick your allowlisted account at the Google chooser or add that email
  to `ADVOCU_MCP_ALLOWED_EMAILS`.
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
  automatic `roles/editor` permissions. Grant it the Cloud Run Builder role
  (`roles/run.builder`) and retry:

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
