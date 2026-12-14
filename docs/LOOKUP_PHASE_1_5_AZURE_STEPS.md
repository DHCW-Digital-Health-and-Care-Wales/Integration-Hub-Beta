# Lookup Service Phase 1.5 — Manual Azure Cutover Runbook

> **Companion PRs:**
> - `Integration-Hub-Beta`: `shared_libs/lookup_client_lib` + `transformers/hl7_pims_transformer` migration
> - `Integration-Hub-Terraform`: declarative Container Apps Easy Auth (`azapi_resource`) + Key Vault secret reference + staged PIMS `LOOKUP_SERVICE_AUDIENCE` wiring
>
> **Applies to:** DEV, TST, and future environments (repeat once per environment — **never** share an Entra App Registration or client secret across environments).

---

## 1. Overview & Zero-Downtime Cutover Sequence

In Phase 1.25, `lookup_service` runs unauthenticated in DEV (`lookup_service_auth_disabled = true`) and `pims_hl7_transformer` calls `GET /api/v1/lookup/pims_to_mpi_codes` with no bearer token.

Enabling Phase 1.5 turns on **two** authentication layers via Terraform:
1. **Machine API (`/api/v1/lookup*`):** excluded from Easy Auth; `lookup_service` validates Entra ID RS256 JWT bearer tokens against JWKS and requires at least `Lookup.Reader`.
2. **Human GUI & Admin API (`/`, `/upload`, `/api/v1/tables*`):** protected by Container Apps Easy Auth (`Microsoft.App/containerApps/authConfigs@2024-03-01`), backed by an Entra client secret stored in Key Vault and read by `lookup_service_mi`.

Because Container App revisions roll out asynchronously, flipping `lookup_service` auth and `pims_hl7_transformer`'s audience in a single apply can produce a brief `401` window if `lookup_service` activates first. Instead, follow this **two-apply staged sequence** so PIMS never hits `401 Unauthorized`:

```mermaid
flowchart TD
    A["1. Merge & deploy Integration-Hub-Beta PR<br/>(hl7_pims_transformer now supports LOOKUP_SERVICE_AUDIENCE,<br/>stays unauthenticated while env var is empty)"] --> B["2. Merge Integration-Hub-Terraform PR<br/>(non-breaking while lookup_service_auth_disabled = true<br/>and lookup_service_auth_client_id is unset)"]
    B --> C["3. Create Entra App Registration & App Roles<br/>(App ID URI: api://&lt;CLIENT_ID&gt;,<br/>Lookup.Reader/Editor/Admin, Assignment required = Yes)"]
    C --> D["4. Create Easy Auth client secret & store in Key Vault<br/>(hidden prompt + --output none)"]
    D --> E["5. Assign Lookup.Reader to pims_hl7_transformer MI<br/>(POST .../appRoleAssignedTo) & assign operator groups"]
    E --> F["6. Add Web Redirect URI on App Registration<br/>(https://&lt;FQDN&gt;/.auth/login/aad/callback + ID tokens)"]
    F --> G["7. Terraform Apply 1 (Stage Caller):<br/>Set lookup_service_auth_client_id while keeping<br/>lookup_service_auth_disabled = true;<br/>verify PIMS sends MI bearer tokens cleanly"]
    G --> H["8. Terraform Apply 2 (Enforce Auth):<br/>Flip lookup_service_auth_disabled = false<br/>(Easy Auth + JWT verification enabled with zero 401 window)"]
    H --> I["9. Run Verification Matrix & PIMS -> MPI E2E test"]
```

---

## 2. Prerequisites & Environment Reference

### Required Permissions
- **Microsoft Entra ID:** `Application Administrator` or `Cloud Application Administrator` (to create the App Registration, App Roles, client secret, and Enterprise App role assignments; raise an IAM request if you do not hold this role).
- **Azure Key Vault:** `Key Vault Secrets Officer` (or `DHC-IntHub-<ENV>-Elevated`) on the environment's shared Key Vault.
- **Terraform / ADO:** Ability to open PRs updating `environments/app-platform-<env>.tfvars` and run the `app-platform` Terraform pipeline.
- **Network:** Access to the DHCW VNet (VPN or jump box) to test `https://<FQDN>` (the Container Apps Environment uses an internal load balancer).

### Environment Naming Reference

| Placeholder | DEV Example | TST Example |
|---|---|---|
| `<ENV>` / `<env>` | `DEV` / `dev` | `TST` / `tst` |
| `<APP_RG>` | `UK-South-DHCW-IntHub-DEV-RG` | `UK-South-DHCW-IntHub-TST-App-RG` |
| `<KV_NAME>` | `UKS-DHCW-IH-DEV-KV` | `UKS-DHCW-IH-TST-KV` |
| `<LOOKUP_APP>` | `uks-dev-lookup-service-ca` | `uks-tst-lookup-service-ca` |
| `<PIMS_APP>` | `uks-dev-pims-hl7transformer-ca` | `uks-tst-pims-hl7transformer-ca` |
| `<APP_ID_URI>` | `api://<DEV_CLIENT_ID>` *(or verified-domain URI)* | `api://<TST_CLIENT_ID>` *(or verified-domain URI)* |
| `<KV_SECRET_NAME>` | `lookup-service-easy-auth-client-secret` | `lookup-service-easy-auth-client-secret` |

---

## 3. Step 1 — Deploy Updated `hl7_pims_transformer` First

Before touching Entra or Terraform `tfvars`, deploy the migrated `hl7_pims_transformer` image (which bundles `lookup_client_lib`) to `<ENV>`:

1. Merge the `Integration-Hub-Beta` PR to `main`.
2. Confirm **`HL7 Pims Transformer - Build`** succeeds and pushes `pims-hl7transformer:<env>`.
3. Release **`HL7 Pims Transformer`** to `<ENV>` via `pipeline-ado/release-apps.yml`.
4. Verify in Container Apps logs / App Insights that `uks-<env>-pims-hl7transformer-ca` starts cleanly and continues resolving codes from `lookup_service` (still unauthenticated because `LOOKUP_SERVICE_AUDIENCE` is not set yet).

*(You may also merge the `Integration-Hub-Terraform` PR at this point; while `lookup_service_auth_disabled = true` and `lookup_service_auth_client_id` is unset in `tfvars`, Terraform plans zero breaking changes.)*

---

## 4. Step 2 — Create the Microsoft Entra ID App Registration

Create **one** App Registration per environment (`DEV`, `TST`, `PRD`).

### 4.1 Register the Application

**Azure Portal:**
1. Open **Microsoft Entra ID → App registrations → New registration**.
2. **Name:** `Integration Hub Lookup Service (<ENV>)` (e.g. `Integration Hub Lookup Service (DEV)`).
3. **Supported account types:** `Accounts in this organizational directory only (Single tenant)`.
4. **Redirect URI:** leave blank for now (configured in Step 5 once the FQDN is confirmed).
5. Click **Register**.
6. On the **Overview** page, record:
   - **Application (client) ID** → `<CLIENT_ID>`
   - **Directory (tenant) ID** → `<TENANT_ID>`

### 4.2 Set the Application ID URI (Audience)

1. Open **Expose an API → Add** next to *Application ID URI*.
2. Accept Entra's default URI:
   ```text
   api://<CLIENT_ID>
   ```
   *(Entra's default identifier-URI policy requires either `api://<CLIENT_ID>` or a verified tenant domain such as `api://<verified-domain>/uks-<env>-lookup-service-ca`. Terraform defaults `lookup_service_auth_audience` to `api://<CLIENT_ID>` so caller and verifier match automatically; if you prefer a verified-domain URI, set `lookup_service_auth_audience` explicitly in `tfvars`.)*
3. Click **Save**.

### 4.3 Create the Three App Roles

Open **App roles → Create app role** and add all three roles (case-sensitive values must match `lookup_service/security.py`):

| Display name | Allowed member types | Value | Description |
|---|---|---|---|
| `Lookup Reader` | **Both (Users/Groups + Applications)** | `Lookup.Reader` | Read lookup rows via API and view tables in the GUI. Assigned to transformer Managed Identities and read-only operators. |
| `Lookup Editor` | **Both (Users/Groups + Applications)** | `Lookup.Editor` | Upload CSV/Excel tables and view tables. Includes `Lookup.Reader` permissions. |
| `Lookup Admin` | **Both (Users/Groups + Applications)** | `Lookup.Admin` | Full access: create/edit/delete table definitions, TTL/preload settings, and uploads. Includes `Lookup.Editor` and `Lookup.Reader`. |

> **Note:** Including `Applications` on `Lookup.Editor` / `Lookup.Admin` enables scripted/automated admin uploads later if needed. `Lookup.Reader` **must** allow `Applications` so Managed Identities (`pims_hl7_transformer`, etc.) can be assigned to it.

### 4.4 Enforce "Assignment Required"

1. Open **Microsoft Entra ID → Enterprise applications** and search for `Integration Hub Lookup Service (<ENV>)`.
2. Open **Properties**.
3. Set **Assignment required?** to **Yes** and click **Save**.

This ensures unassigned tenant users are blocked at Entra sign-in (`AADSTS50105`) before ever reaching the Container App.

---

## 5. Step 3 — Create the Easy Auth Client Secret & Store It in Key Vault

Easy Auth needs a client secret from the App Registration to complete the browser OAuth2 login flow. **Do not** run `az containerapp secret set` by hand — Terraform manages the Container App secret via a Key Vault secret reference using `lookup_service_mi`, preventing drift on future `terraform apply` runs.

1. In **App registrations → `Integration Hub Lookup Service (<ENV>)` → Certificates & secrets → Client secrets → New client secret**:
   - **Description:** `container-app-easy-auth-<env>`
   - **Expires:** per DHCW policy (e.g. 12 months). **Add a calendar reminder 30 days before expiry** for rotation (Section 10).
   - Copy the generated **Value** immediately (it is shown only once).
2. Store the secret in the environment's shared Key Vault using a hidden prompt and `--output none` (so the secret value is never printed to terminal logs or saved in shell history):
   ```bash
   read -r -s -p "Easy Auth client secret: " EASY_AUTH_SECRET && echo
   az keyvault secret set \
     --vault-name "<KV_NAME>" \
     --name "lookup-service-easy-auth-client-secret" \
     --value "$EASY_AUTH_SECRET" \
     --output none
   unset EASY_AUTH_SECRET
   ```
   *(If you use a different secret name, set `lookup_service_easy_auth_kv_secret_name` in `tfvars` to match.)*
3. Confirm the secret exists (metadata only — never prints the value):
   ```bash
   az keyvault secret show \
     --vault-name "<KV_NAME>" \
     --name "lookup-service-easy-auth-client-secret" \
     --query "{id:id, enabled:attributes.enabled, updated:attributes.updated}" \
     -o table
   ```

> **Ordering requirement:** This Key Vault secret **must exist before** Apply 2 (`lookup_service_auth_disabled = false`), otherwise Azure Container Apps cannot resolve the `key_vault_secret_id` when updating the `lookup_service` revision.

---

## 6. Step 4 — Assign Entra App Roles

### 6.1 Machine Caller: `pims_hl7_transformer` Managed Identity (`Lookup.Reader`)

`pims_hl7_transformer` does not set `AZURE_CLIENT_ID`, so `DefaultAzureCredential()` acquires tokens using its **System-Assigned Managed Identity**. Assign `Lookup.Reader` to that identity via Microsoft Graph's resource-side `appRoleAssignedTo` endpoint:

```bash
APP_RG="<APP_RG>"
PIMS_APP="uks-<env>-pims-hl7transformer-ca"
LOOKUP_CLIENT_ID="<CLIENT_ID>"

# 1. System-assigned Managed Identity object ID of pims_hl7_transformer
PIMS_MI_PRINCIPAL_ID=$(az containerapp show \
  -g "$APP_RG" -n "$PIMS_APP" \
  --query "identity.principalId" -o tsv)

# 2. Enterprise Application (Service Principal) object ID of lookup_service
LOOKUP_SP_OBJECT_ID=$(az ad sp show \
  --id "$LOOKUP_CLIENT_ID" \
  --query "id" -o tsv)

# 3. App Role ID for Lookup.Reader
READER_ROLE_ID=$(az ad app show \
  --id "$LOOKUP_CLIENT_ID" \
  --query "appRoles[?value=='Lookup.Reader'].id | [0]" -o tsv)

echo "PIMS MI:    $PIMS_MI_PRINCIPAL_ID"
echo "Lookup SP:  $LOOKUP_SP_OBJECT_ID"
echo "Role ID:    $READER_ROLE_ID"

# 4. Create the appRoleAssignment on the resource service principal (appRoleAssignedTo)
az rest --method POST \
  --uri "https://graph.microsoft.com/v1.0/servicePrincipals/${LOOKUP_SP_OBJECT_ID}/appRoleAssignedTo" \
  --headers "Content-Type=application/json" \
  --body "{
    \"principalId\": \"${PIMS_MI_PRINCIPAL_ID}\",
    \"resourceId\": \"${LOOKUP_SP_OBJECT_ID}\",
    \"appRoleId\": \"${READER_ROLE_ID}\"
  }"
```

Verify the assignment:

```bash
az rest --method GET \
  --uri "https://graph.microsoft.com/v1.0/servicePrincipals/${LOOKUP_SP_OBJECT_ID}/appRoleAssignedTo" \
  --query "value[].{principal:principalDisplayName, principalId:principalId, roleId:appRoleId}" \
  -o table
```

### 6.2 Human Operators (GUI & Admin API)

Assign Entra security groups (preferred over individual users for auditability):

1. Open **Microsoft Entra ID → Enterprise applications → `Integration Hub Lookup Service (<ENV>)` → Users and groups → Add user/group**.
2. Assign:
   - Read-only operators (e.g. `IH-Lookup-Readers-<ENV>`) → **`Lookup.Reader`**
   - Data stewards / developers who upload CSVs (e.g. `IH-Lookup-Editors-<ENV>`) → **`Lookup.Editor`**
   - Hub leads / platform admins (e.g. `IH-Lookup-Admins-<ENV>`) → **`Lookup.Admin`**

---

## 7. Step 5 — Add the Easy Auth Redirect URI

1. Retrieve the current `lookup_service` Container App FQDN (or check the Terraform output `lookup_service_fqdn`):
   ```bash
   LOOKUP_FQDN=$(az containerapp show \
     -g "<APP_RG>" -n "uks-<env>-lookup-service-ca" \
     --query "properties.configuration.ingress.fqdn" -o tsv)
   echo "https://${LOOKUP_FQDN}/.auth/login/aad/callback"
   ```
   *(If deploying `lookup_service` for the very first time in a new environment like TST where the Container App does not yet exist, run Step 6 first to create the Container App, read `lookup_service_fqdn`, then immediately complete this step.)*
2. Open **App registrations → `Integration Hub Lookup Service (<ENV>)` → Authentication**.
3. Click **Add a platform → Web**:
   - **Redirect URI:** `https://<FQDN>/.auth/login/aad/callback`
   - Under **Implicit grant and hybrid flows**, tick **ID tokens (used for implicit and hybrid flows)**.
4. Click **Configure** / **Save**.

---

## 8. Step 6 — Two-Step Zero-Downtime Terraform Cutover

### 8.1 Apply 1 — Stage `pims_hl7_transformer` onto Entra Bearer Tokens (Zero `401` Risk)

While `lookup_service` still accepts unauthenticated requests (`lookup_service_auth_disabled = true`), configure `lookup_service_auth_client_id` so Terraform injects `LOOKUP_SERVICE_AUDIENCE = "api://<CLIENT_ID>"` into `pims_hl7_transformer`:

1. In `Integration-Hub-Terraform`, edit `environments/app-platform-<env>.tfvars`:
   ```hcl
   deploy_lookup_service         = true
   lookup_service_auth_disabled  = true
   lookup_service_auth_client_id = "<CLIENT_ID>"

   # Optional overrides (defaults already match api://<CLIENT_ID> & current deployment tenant):
   # lookup_service_auth_tenant_id            = "<TENANT_ID>"
   # lookup_service_auth_audience             = "api://<verified-domain>/uks-<env>-lookup-service-ca"
   # lookup_service_easy_auth_kv_secret_name  = "lookup-service-easy-auth-client-secret"
   ```
2. Run `terraform plan` and confirm:
   - **Only** `pims_hl7_transformer` updates in place (receiving `LOOKUP_SERVICE_AUDIENCE = "api://<CLIENT_ID>"`).
   - `lookup_service` stays unchanged in Phase 1.25 unauthenticated mode.
3. Run `terraform apply`.
4. **Verify before proceeding to Apply 2:**
   - Wait for the new `pims_hl7_transformer` revision to reach `Running` / `100%` traffic and confirm older unauthenticated revisions are deactivated:
     ```bash
     az containerapp revision list \
       -g "<APP_RG>" -n "uks-<env>-pims-hl7transformer-ca" \
       --query "[].{name:name, active:properties.active, traffic:properties.trafficWeight, status:properties.runningState}" \
       -o table
     ```
   - Send a PIMS test message (or confirm live traffic) and verify `pims_hl7_transformer` logs show **no** `Failed to acquire Entra bearer token` or `LookupBackendError` messages. This proves Managed Identity token acquisition for `api://<CLIENT_ID>/.default` works end-to-end before enforcing auth on `lookup_service`.

### 8.2 Apply 2 — Enforce Entra Auth & Easy Auth on `lookup_service`

Now that every active `pims_hl7_transformer` revision is already sending valid bearer tokens with `Lookup.Reader`:

1. In `environments/app-platform-<env>.tfvars`, flip `lookup_service_auth_disabled` to `false`:
   ```hcl
   deploy_lookup_service         = true
   lookup_service_auth_disabled  = false
   lookup_service_auth_client_id = "<CLIENT_ID>"

   # Optional hardening for scripted admin bearer calls (App Registration + Azure CLI client ID):
   # lookup_service_auth_allowed_applications = ["<CLIENT_ID>", "04b07795-8ddb-461a-bbee-02f9e1bf7b46"]
   ```
2. Run `terraform plan` and verify the plan shows **only** the expected changes:
   - **Create:** `azurerm_role_assignment.lookup_service_easy_auth_kv_secret_user[0]` (`Key Vault Secrets User` scoped only to `.../secrets/lookup-service-easy-auth-client-secret` for `lookup_service_mi`).
   - **Create:** `module.container_app_lookup_service.azapi_resource.auth_config[0]` (`Microsoft.App/containerApps/authConfigs@2024-03-01`, `name = "current"`, `excludedPaths = ["/api/v1/lookup*", "/health/*"]`).
   - **Update in place:** `module.container_app_lookup_service.azurerm_container_app.main[0]` — removes `LOOKUP_AUTH_DISABLED` / `LOOKUP_AUTH_DISABLED_ACK`, adds `LOOKUP_AUTH_TENANT_ID` & `LOOKUP_AUTH_AUDIENCE`, and attaches the Key Vault secret `microsoft-provider-authentication-secret`.
   - **Unchanged:** `pims_hl7_transformer` (already sending bearer tokens from Apply 1).
   - **Confirm:** **0 destroys** on Container Apps or Cosmos DB.
3. Run `terraform apply`.

> **First-apply RBAC propagation note:** On the very first apply in an environment, Azure Key Vault RBAC (`Key Vault Secrets User`) can take 1–5 minutes to propagate on the data plane. If the first `lookup_service` revision fails to resolve `microsoft-provider-authentication-secret`, wait 2 minutes and re-run the apply or restart the revision.

---

## 9. Step 7 — Verification Matrix

Run these checks from inside the DHCW VNet (VPN / jump box). Use a private/incognito browser window so stale sessions do not hide issues.

| # | Check | Command / Action | Expected Result |
|---|---|---|---|
| 1 | Easy Auth config present | `az containerapp auth show -g <APP_RG> -n uks-<env>-lookup-service-ca --query "{enabled:platform.enabled, action:globalValidation.unauthenticatedClientAction, excluded:globalValidation.excludedPaths}"` | `enabled: true`, `RedirectToLoginPage`, `["/api/v1/lookup*", "/health/*"]` |
| 2 | Health probe bypassed | `curl -i https://<FQDN>/health/ready` | `200 OK` JSON (not `302`) |
| 3 | Unauth GUI redirected | `curl -i https://<FQDN>/` | `302 Found` with `Location: https://login.microsoftonline.com/<TENANT_ID>/oauth2/...` |
| 4 | Unauth Lookup API rejected as JSON | `curl -i "https://<FQDN>/api/v1/lookup/pims_to_mpi_codes?key.code_type=gender&key.pims_code=F"` | **`401 Unauthorized`** JSON (`"error":"unauthorized"`), **never** `302` |
| 5 | Browser sign-in (assigned user) | Open `https://<FQDN>/` and sign in as a user in a `Lookup.*` group | Redirects to Entra, signs in, shows Tables overview |
| 6 | Browser sign-in (unassigned user) | Sign in as a user with **no** role assignment | Blocked by Entra (`AADSTS50105`) |
| 7 | RBAC enforcement (Reader) | As `Lookup.Reader`, attempt `POST /upload` in GUI | `403 Forbidden` |
| 8 | RBAC enforcement (Editor) | As `Lookup.Editor`, upload a test CSV | Upload succeeds; **Last upload** records your username (not `unauthenticated`) |
| 9 | Sign-out | Open `https://<FQDN>/.auth/logout`, then revisit `/` | Session cleared; redirects back to Entra sign-in |
| 10 | Machine bearer token (PIMS MI) | Send a PIMS ADT test message through `pims-to-mpi` in `<ENV>` | PID.8 / 16 / 22 / 32 enriched end-to-end; `pims_hl7_transformer` logs show **no** `401` / `403` / `LookupBackendError` |
| 11 | Token & key hygiene in logs | Search Log Analytics / App Insights for `Bearer ` or lookup key query strings in `pims_hl7_transformer` and `lookup_service` | **0 matches** (tokens and keys are never logged, including on `urllib3` retries) |
| 12 | No Terraform drift | Re-run `terraform plan` after apply | `No changes. Your infrastructure matches the configuration.` |

> **Important check on #4 (`excludedPaths` wildcard):** If `curl` to `/api/v1/lookup/...` returns `302` instead of `401` JSON, Azure's `authConfigs@2024-03-01` API version did not honour the trailing `*` wildcard on `/api/v1/lookup*`. Update `excluded_paths` in `components/app-platform/lookup_service.tf` (e.g. `["/api/v1/lookup/*", "/health/*"]`) and re-apply.

---

## 10. Ongoing Operations

### 10.1 Rotating the Easy Auth Client Secret (Zero Downtime, No Terraform Apply)

Because Terraform binds an **unversioned** Key Vault secret URI (`https://<KV_NAME>.vault.azure.net/secrets/lookup-service-easy-auth-client-secret`):

1. Create a **new** client secret on `Integration Hub Lookup Service (<ENV>)` in Entra ID (keep the old secret active until verified).
2. Write the new secret value as a new version in Key Vault without printing it or storing it in shell history:
   ```bash
   read -r -s -p "New Easy Auth client secret: " EASY_AUTH_SECRET && echo
   az keyvault secret set \
     --vault-name "<KV_NAME>" \
     --name "lookup-service-easy-auth-client-secret" \
     --value "$EASY_AUTH_SECRET" \
     --output none
   unset EASY_AUTH_SECRET
   ```
3. Azure Container Apps automatically refreshes unversioned Key Vault secret references within ~30 minutes — or restart the active revision immediately to pick it up at once:
   ```bash
   REV=$(az containerapp revision list -g "<APP_RG>" -n "uks-<env>-lookup-service-ca" --query "[?properties.active].name | [0]" -o tsv)
   az containerapp revision restart -g "<APP_RG>" -n "uks-<env>-lookup-service-ca" --revision "$REV"
   ```
4. Verify GUI sign-in in an incognito window (Check #5).
5. Delete the old client secret in Entra ID and update the team calendar reminder.

### 10.2 Onboarding Additional Transformer Callers (Phase 2+)

For every future transformer (`hl7_chemo_transformer`, `hl7_phw_transformer`, etc.):
1. Repeat **Section 6.1** with the new transformer's Container App name to assign `Lookup.Reader` to its Managed Identity via `POST .../appRoleAssignedTo`.
2. Add `LOOKUP_SERVICE_URL` and `LOOKUP_SERVICE_AUDIENCE` (bound to `local.lookup_service_caller_audience`) to its Container App definition in `Integration-Hub-Terraform`.

---

## 11. Troubleshooting & Rollback

### Common Failure Modes

| Symptom | Likely Cause | Fix |
|---|---|---|
| `AADSTS50011` reply URL mismatch | Redirect URI does not exactly match `https://<FQDN>/.auth/login/aad/callback` | Fix scheme/host/path/case in App Registration → Authentication (Step 5) |
| `AADSTS7000215` invalid client secret | Wrong or expired secret in Key Vault, or `lookup_service_mi` lacks `Key Vault Secrets User` | Verify Key Vault secret value (Step 3), verify RBAC assignment on that secret, and restart revision |
| `AADSTS50105` user not assigned | Expected when "Assignment required = Yes" and user has no role | Add user's Entra group to a `Lookup.*` role (Step 4.2) |
| Infinite redirect loop on GUI login | `requireHttps` / `forwardProxy.convention` missing | Verify `auth_config` applied cleanly via Check #1 |
| `/api/v1/lookup/...` returns `302` instead of `401` JSON | `excludedPaths` wildcard not matched | Check `az containerapp auth show` (Check #1) and see note under Check #4 |
| `pims_hl7_transformer` gets `401` from `lookup_service` | Wrong `LOOKUP_SERVICE_AUDIENCE` or `LOOKUP_AUTH_TENANT_ID` mismatch | Confirm `LOOKUP_SERVICE_AUDIENCE` matches App ID URI (`api://<CLIENT_ID>`) on both apps |
| `pims_hl7_transformer` gets `403` from `lookup_service` | `pims_hl7_transformer` MI missing `Lookup.Reader` role assignment | Re-run Step 4.1 (`POST .../appRoleAssignedTo`); allow up to 5 minutes for Entra token refresh (or restart `pims_hl7_transformer` revision to clear cached token) |

### Fast Rollback (DEV / TST Only)

If Apply 2 fails in DEV or TST and you need to restore Phase 1.25 unauthenticated mode immediately:

1. In `Integration-Hub-Terraform/environments/app-platform-<env>.tfvars`, set:
   ```hcl
   lookup_service_auth_disabled = true
   ```
   *(Optionally remove `lookup_service_auth_client_id` as well if you also want `pims_hl7_transformer` to stop requesting bearer tokens; leaving it set is also safe because unauthenticated `lookup_service` ignores incoming `Authorization` headers.)*
2. Run `terraform apply`.
   - Terraform automatically removes `azapi_resource.auth_config`, removes the Key Vault secret reference, and restores `LOOKUP_AUTH_DISABLED=true` + `LOOKUP_AUTH_DISABLED_ACK` on `lookup_service`.
3. No Entra or Key Vault cleanup is required — leave the App Registration and Key Vault secret ready for the next cutover attempt.
