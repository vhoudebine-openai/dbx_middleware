## Azure Functions Middleware for ChatGPT ↔ Databricks (Large Result File Links)

This Azure Function App acts as a lightweight middleware between ChatGPT and Databricks SQL. It proxies the Databricks SQL Statements API and, when results are returned via external links, it downloads those files, re-uploads them to your Azure Blob Storage, and adds a field `openaiFileResponse` containing temporary SAS URLs. ChatGPT can then work with large query result files without hitting token or response-size limits.

### What this does
- Proxies Databricks SQL Statements API:
  - `POST /api/sql/statements` → forwards to Databricks `POST /api/2.0/sql/statements/`
  - `GET  /api/sql/statements/{statement_id}` → forwards to Databricks `GET /api/2.0/sql/statements/{statement_id}`
- Sets sensible defaults for large results: `disposition=EXTERNAL_LINKS`, `format=CSV`, and adds `openaiFileResponse: ["https://...sas"]` in the response by uploading files into your blob container.

### Architecture (high-level)
- ChatGPT (via OpenAPI Action) → Azure Function (this project) → Databricks SQL Statements API → returns external file links → Function downloads and uploads to Azure Blob → returns SAS links in `openaiFileResponse`.

---

## Prerequisites
- Python 3.10+ and pip
- Azure Functions Core Tools v4
- An Azure Storage account and a blob container (default: `databricks-results`)
- Databricks workspace URL and a Personal Access Token
- Optional for local dev: Azurite (or use a real storage account)

Environment configuration used by the function (set as App Settings in Azure or in `local.settings.json` for local):
- `DATABRICKS_HOST` (e.g., `https://<your-workspace>.cloud.databricks.com`)
- `DATABRICKS_TOKEN` (Databricks PAT)
- `AZURE_STORAGE_CONNECTION_STRING` (for the storage account used to store results)
- `AZURE_STORAGE_CONTAINER` (default: `databricks-results`)

Security note: Do not commit secrets. Use environment/App Settings. If you need to restrict public access, you can switch the function `auth_level` to `FUNCTION` and require an `x-functions-key` (see “Hardening” below).

---

## Local Setup
1) Create and activate a virtual environment, then install dependencies.

```bash
cd azure/dbx_middleware
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2) Configure local settings.

Copy `local.settings.sample.json` to `local.settings.json`, then set values for:
- `DATABRICKS_HOST`
- `DATABRICKS_TOKEN`
- `AZURE_STORAGE_CONNECTION_STRING`
- `AZURE_STORAGE_CONTAINER` (ensure the container exists)

Do not commit `local.settings.json` to source control.

3) Start the Azure Function locally.

```bash
func start
```

The local base URL will be `http://localhost:7071/api`.

---

## Test Locally

Submit a SQL statement (adjust `warehouse_id`, `catalog`, `schema`, and `statement`):

```bash
curl -sS -X POST \
  http://localhost:7071/api/sql/statements \
  -H 'Content-Type: application/json' \
  -d '{
    "statement": "SELECT 1 as c UNION ALL SELECT 2 as c",
    "warehouse_id": "<YOUR_WAREHOUSE_ID>",
    "catalog": "hive_metastore",
    "schema": "default",
    "disposition": "EXTERNAL_LINKS",
    "format": "CSV",
    "wait_timeout": "40s",
    "on_wait_timeout": "CONTINUE"
  }' | jq .
```

You will receive an object that includes `statement_id`. Poll for status (and to collect `openaiFileResponse` when links are present):

```bash
STATEMENT_ID=<ID_FROM_PREVIOUS_RESPONSE>
curl -sS http://localhost:7071/api/sql/statements/$STATEMENT_ID | jq .
```

When Databricks returns large results via external links, this function will:
1) Download the presigned file chunks from Databricks
2) Upload them to your blob container
3) Add `openaiFileResponse: [ "https://<account>.blob.core.windows.net/<container>/<blob>?<sas>" ]`

Each SAS URL is time-limited and can be provided to ChatGPT as a file reference.

---

## Deploy to Azure

You can deploy with Azure Functions Core Tools or VS Code. Below is a CLI-based flow (Consumption plan example):

```bash
# Login and set subscription
az login
az account set --subscription <SUBSCRIPTION_ID>

# Resource group, storage, and function app names
RG=<resource-group>
LOC=<azure-region>
STO=<uniqueStorageName>
APP=<uniqueFunctionAppName>

az group create -n $RG -l $LOC
az storage account create -n $STO -g $RG -l $LOC --sku Standard_LRS

# Create a Python v4 Linux Consumption Function App
az functionapp create \
  -g $RG -n $APP \
  --storage-account $STO \
  --consumption-plan-location $LOC \
  --functions-version 4 \
  --os-type Linux \
  --runtime python

# Configure required settings
az functionapp config appsettings set -g $RG -n $APP \
  --settings \
  DATABRICKS_HOST="https://<your-workspace>.cloud.databricks.com" \
  DATABRICKS_TOKEN="<your-databricks-pat>" \
  AZURE_STORAGE_CONNECTION_STRING="<your-storage-connection-string>" \
  AZURE_STORAGE_CONTAINER="databricks-results"

# Ensure the blob container exists
az storage container create --account-name $STO --name databricks-results

# Publish from this folder
func azure functionapp publish $APP --python
```

Once deployed, your base URL is:
`https://<FUNCTION_APP_NAME>.azurewebsites.net/api`

Endpoints:
- `POST https://<APP>.azurewebsites.net/api/sql/statements`
- `GET  https://<APP>.azurewebsites.net/api/sql/statements/{statement_id}`

---

## OpenAPI schema (for ChatGPT Actions)

Use the schema below to connect this API to ChatGPT Actions or a Custom GPT. Replace the server URL with your deployed Function App URL.

```yaml
openapi: 3.1.0
info:
  title: Databricks SQL Proxy API
  version: 1.0.0
  description: >
    A proxy Function App for Databricks SQL API.
    - Submits SQL statements to Databricks (`POST /sql/statements`)
    - Polls statement status and results (`GET /sql/statements/{statement_id}`)
    - Adds `openaiFileResponse` field for simplified access to presigned result URLs.

servers:
  - url: https://vince-dbx-gpt-middleware.azurewebsites.net/api
    description: Azure Function App proxy

paths:
  /sql/statements:
    post:
      operationId: submitSqlStatement
      summary: Submit a SQL statement
      description: >
        Submits a SQL statement to Databricks through the proxy. Defaults to `INLINE` disposition and `JSON_ARRAY` format.
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [warehouse_id, statement]
              properties:
                warehouse_id:
                  type: string
                  description: Target Databricks SQL warehouse ID.
                statement:
                  type: string
                  description: SQL statement to execute.
                disposition:
                  type: string
                  enum: [INLINE, EXTERNAL_LINKS]
                  default: INLINE
                  description: Mode for fetching results.
                format:
                  type: string
                  enum: [JSON_ARRAY, ARROW_STREAM, CSV]
                  default: JSON_ARRAY
                  description: Result format.
                wait_timeout:
                  type: string
                  default: "40s"
                  description: >
                    Time to wait synchronously for statement execution (Ns format).
                    If exceeded, execution continues asynchronously.
                on_wait_timeout:
                  type: string
                  enum: [CONTINUE, CANCEL]
                  default: CONTINUE
                  description: Action when wait_timeout is exceeded.
      responses:
        '200':
          description: SQL statement accepted. May include manifest and results if completed quickly.
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/StatementResponse'
        '400':
          description: Bad request.
        '401':
          description: Unauthorized.
        '500':
          description: Internal server error.

  /sql/statements/{statement_id}:
    get:
      operationId: getStatementStatus
      summary: Get statement status and results
      description: >
        Polls the status of a SQL statement by ID.  
        If `SUCCEEDED`, response includes manifest, first result chunk, and `openaiFileResponse`.  
        Terminal states (`FAILED`, `CANCELED`, `CLOSED`) return 200 with state.  
        After 12h in a terminal state, returns 404.
      parameters:
        - name: statement_id
          in: path
          required: true
          schema:
            type: string
          description: Statement ID returned by `POST /sql/statements`.
      responses:
        '200':
          description: Current statement status and results (if available).
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/StatementResponse'
        '404':
          description: Statement not found or expired.
        '500':
          description: Internal server error.

components:
  schemas:
    StatementResponse:
      type: object
      properties:
        statement_id:
          type: string
        status:
          type: object
          properties:
            state:
              type: string
              enum: [PENDING, RUNNING, SUCCEEDED, FAILED, CANCELED, CLOSED]
            error:
              type: object
              nullable: true
              properties:
                error_code:
                  type: string
                message:
                  type: string
        manifest:
          type: object
          additionalProperties: true
        result:
          type: object
          properties:
            data:
              type: array
              description: Inline result rows if disposition=INLINE.
              items:
                type: array
                items: {}
            external_links:
              type: array
              description: Raw Databricks presigned URLs (EXTERNAL_LINKS mode).
              items:
                type: object
                properties:
                  external_link:
                    type: string
                    format: uri
                  expiration:
                    type: string
                    format: date-time
                  byte_count:
                    type: integer
                  chunk_index:
                    type: integer
                  row_count:
                    type: integer
                  row_offset:
                    type: integer
                  next_chunk_index:
                    type: integer
                  next_chunk_internal_link:
                    type: string
        openaiFileResponse:
          type: array
          items:
            type: string
            format: uri
          description: Flattened array of presigned result URLs derived from result.external_links.

```

---

## Connect to ChatGPT using the OpenAPI spec

Option A: Custom GPT (chat.openai.com → Create → Configure → Actions)
- Click “Add action” → “Import from URL or file”, paste the OpenAPI YAML above (or host it and provide the URL)
- Set authentication to “None” (the middleware is configured as anonymous). If you add a key later, update the schema and settings accordingly.
- Save the GPT. In the GPT’s instructions, include guidance like: “Use the middleware to run SQL, poll until status is SUCCEEDED, and retrieve any SAS file links from `openaiFileResponse` for large results.”

Option B: Actions (if using the standalone Actions UI)
- Create a new Action → Import the OpenAPI YAML → Set base URL → Save.

Usage pattern from ChatGPT:
1) Call `POST /sql/statements` with `statement` and `warehouse_id`
2) If response shows a running state, call `GET /sql/statements/{statement_id}` until `SUCCEEDED`
3) If `openaiFileResponse` exists, download the SAS URLs to access the large results

---

## Hardening (optional)
- Require a function key: change `auth_level` from `ANONYMOUS` to `FUNCTION` in the Python routes, then add an API key security scheme in the OpenAPI spec and configure ChatGPT’s Action to send `x-functions-key`.
- Private networking: place Function and Storage behind VNets/private endpoints.
- Secrets: store all secrets in Azure App Settings/Key Vault; do not commit to source control.

---

## Troubleshooting
- Empty `openaiFileResponse`: ensure your query uses `EXTERNAL_LINKS` and the result set is large enough to be provided as external links by Databricks.
- Blob upload errors: verify `AZURE_STORAGE_CONNECTION_STRING` and that the container exists.
- Databricks request failures: verify `DATABRICKS_HOST`, `DATABRICKS_TOKEN`, and `warehouse_id`.


