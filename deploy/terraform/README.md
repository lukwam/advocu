# Terraform Example: Single-Owner `advocu-mcp` on Google Cloud Run

This example provisions a personal, single-owner `advocu-mcp` deployment in your
own Google Cloud project:

- Enables required APIs (`run`, `secretmanager`, `artifactregistry`, `cloudbuild`)
- Creates a dedicated least-privilege runtime service account
- Creates an Artifact Registry Docker repository
- Creates the three Secret Manager secret **containers** (`advocu-token`,
  `advocu-mcp-signing-key`, `advocu-mcp-google-client-secret`) and binds
  `roles/secretmanager.secretAccessor` only to the runtime service account
- Deploys `google_cloud_run_v2_service` (`min_instance_count = 0`,
  `max_instance_count = 1`, `/health` startup & liveness probes, public invoker;
  set `disable_invoker_iam_check = true` to use `invoker_iam_disabled = true`
  instead of an `allUsers` IAM binding when Domain Restricted Sharing applies;
  set `enable_firestore_token_store = true` to persist rotating public-client
  refresh token families in Cloud Firestore with `roles/datastore.user` and an
  automatic `expireAt` TTL policy, plus `create_firestore_database = true` if
  your project does not already have a Firestore Native database; CIMD and DCR
  are both enabled by default via `enable_cimd` and `enable_dcr`, with optional
  host pinning via `cimd_allowed_hosts`)

Secret **values** are intentionally never managed by Terraform so they never
enter Terraform state.

See [docs/how-to/deploy-gcp.md](../../docs/how-to/deploy-gcp.md) for the full deployment,
client-connection, operations, and troubleshooting guide.

## Usage

1. Copy the example variables file and fill in your values:

   ```bash
   cp terraform.tfvars.example terraform.tfvars
   ```

   (`*.tfvars` is ignored by `.gitignore` and `.dockerignore`.)

2. Initialize Terraform and create the APIs, Artifact Registry repository, and
   empty Secret Manager containers first:

   ```bash
   terraform init
   terraform apply \
     -target=google_project_service.apis \
     -target=google_artifact_registry_repository.advocu_mcp \
     -target=google_secret_manager_secret.secrets
   ```

3. Build and push the container image from the repository root:

   ```bash
   gcloud builds submit ../.. \
     --project="YOUR_PROJECT_ID" \
     --tag="us-central1-docker.pkg.dev/YOUR_PROJECT_ID/advocu-mcp/advocu-mcp:latest"
   ```

4. Create your Google OAuth 2.0 Web application client manually in Google Cloud
   Console (**APIs & Services → Credentials → Create Credentials → OAuth client
   ID → Web application**; standard Google OAuth clients cannot be created via
   Terraform or `gcloud`). Put the resulting **Client ID** in `terraform.tfvars`
   (`google_client_id`).

5. Add the three secret versions out of band (never via Terraform):

   ```bash
   # Advocu Personal API token
   read -r -s -p "Advocu token: " ADVOCU_TOKEN; echo
   printf '%s' "$ADVOCU_TOKEN" | gcloud secrets versions add advocu-token --data-file=-
   unset ADVOCU_TOKEN

   # 48-byte random JWT signing key
   openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add advocu-mcp-signing-key --data-file=-

   # Google OAuth Web Client Secret
   read -r -s -p "Google OAuth client secret: " GOOGLE_SECRET; echo
   printf '%s' "$GOOGLE_SECRET" | gcloud secrets versions add advocu-mcp-google-client-secret --data-file=-
   unset GOOGLE_SECRET
   ```

6. Apply the full configuration to deploy Cloud Run:

   ```bash
   terraform apply
   ```

7. Register the printed `google_oauth_redirect_uri` output
   (`https://<service-url>/oauth/google/callback`) as an **Authorized redirect
   URI** on your Google OAuth Web client in Cloud Console, then connect your MCP
   client to the printed `mcp_connector_url` (`https://<service-url>/mcp`).
