# Google Gemini (Desktop Web & macOS App)

> **Desktop-only for now (Gemini limitation):** Custom MCP connectors in Gemini
> currently work at `gemini.google.com` in a **desktop browser** and in the
> **Gemini macOS desktop app**, but do not appear in the Gemini iOS app or in
> mobile Safari (even on the same account). As a workaround on a phone or
> tablet, open `gemini.google.com` in a mobile browser and enable **Request
> desktop site**. Gemini also requires a **personal Google account** (not
> Google Workspace), **History / Gemini Apps Activity turned on**, and
> **English**.

## Exact Per-User Callback Setup

Gemini connects through Google's shared OAuth relay
(`oauth-redirect.googleusercontent.com`), giving each user connector a unique
callback URL. **Never allow `oauth-redirect.googleusercontent.com` whole**—that
host forwards to whichever connector the path names, so allowing the whole host
would let another user's connector receive authorization codes if you approved
it. Allow **only your exact per-user URL** via
`ADVOCU_MCP_ALLOWED_REDIRECT_URIS`:

1. Deploy your single-owner server following
   [Deploying to Google Cloud Run](../deploy-gcp.md).
2. At `gemini.google.com` in a desktop browser, start adding a custom MCP
   connector with URL `https://<your-service-url>/mcp` and open **Additional
   settings** to copy your exact per-user callback URL:

   ```text
   https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>
   ```

3. Add that exact URL to `ADVOCU_MCP_ALLOWED_REDIRECT_URIS` on your Cloud Run
   service (using `^|^` so multiple comma-separated URLs stay intact):

   ```bash
   gcloud run services update "$SERVICE_NAME" \
     --project="$PROJECT_ID" \
     --region="$REGION" \
     --update-env-vars="^|^ADVOCU_MCP_ALLOWED_REDIRECT_URIS=https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>"
   ```

   If you use Terraform, set
   `allowed_redirect_uris = ["https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>"]`
   in `terraform.tfvars`.
4. Save and connect in Gemini. Gemini's automatic registration (`OpenAuth`) may
   send multiple candidate callback URLs; `advocu-mcp` keeps your allowed `/r/`
   URL, drops the rest, and logs any dropped URLs without secrets.
5. Approve the consent screen (verifying you started the connection) and sign
   in with Google. Once connected on desktop web, the connector is also
   available in the Gemini macOS desktop app.
6. **Fallback if a Gemini client asks for manual OAuth credentials:** register
   a client by hand using
   [Manual OAuth client fallback](../streamable-http.md#manual-oauth-client-fallback)
   and paste the returned `client_id` and `client_secret` into Gemini's OAuth
   fields.

> **Gemini Enterprise (out of scope):** Gemini Enterprise uses its own fixed
> redirect (`https://vertexaisearch.cloud.google.com/oauth-redirect`) and
> admin-configured client credentials rather than per-user dynamic registration.
