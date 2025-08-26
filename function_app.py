import azure.functions as func
import logging, os, json, requests, datetime, tempfile
from azure.storage.blob import BlobServiceClient, generate_blob_sas, BlobSasPermissions, ContentSettings

app = func.FunctionApp()

# --- Env config ---
DATABRICKS_HOST = os.environ.get("DATABRICKS_HOST", "").rstrip("/")
TOKEN = os.environ.get("DATABRICKS_TOKEN", "")
STORAGE_CONNECT_STR = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
STORAGE_CONTAINER = os.environ.get("AZURE_STORAGE_CONTAINER", "databricks-results")

def _auth_headers():
    return {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

def _download_file(url: str) -> str:
    """Download a Databricks presigned file to a temp path and return the path."""
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    tmp = tempfile.NamedTemporaryFile(delete=False)
    tmp.write(r.content)
    tmp.close()
    return tmp.name

def _upload_to_blob(local_path: str, blob_name: str, content_type="text/csv") -> str:
    """Upload local file to Blob Storage and return a presigned SAS URL."""
    blob_service_client = BlobServiceClient.from_connection_string(STORAGE_CONNECT_STR)
    blob_client = blob_service_client.get_blob_client(container=STORAGE_CONTAINER, blob=blob_name)

    # Upload file
    with open(local_path, "rb") as data:
        blob_client.upload_blob(
            data,
            overwrite=True,
            content_settings=ContentSettings(
                content_type=content_type,
                content_disposition=f'attachment; filename="{blob_name}"'
            )
        )

    # SAS token
    sas_token = generate_blob_sas(
        account_name=blob_service_client.account_name,
        container_name=STORAGE_CONTAINER,
        blob_name=blob_name,
        account_key=blob_service_client.credential.account_key,
        permission=BlobSasPermissions(read=True),
        expiry=datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    )

    url = f"https://{blob_service_client.account_name}.blob.core.windows.net/{STORAGE_CONTAINER}/{blob_name}?{sas_token}"
    return url

def _add_openai_file_response(payload: dict) -> dict:
    """If EXTERNAL_LINKS, download files and re-upload to Azure; return SAS URLs."""
    links = payload.get("result", {}).get("external_links", []) or []
    urls = [l.get("external_link") for l in links if l.get("external_link")]

    payload["openaiFileResponse"] = []

    for idx, u in enumerate(urls):
        try:
            local_path = _download_file(u)
            # Give human-readable name
            stmt_id = payload.get("statement_id", "unknown")
            blob_name = f"query_{stmt_id}_chunk{idx}.csv"
            sas_url = _upload_to_blob(local_path, blob_name, content_type="text/csv")
            payload["openaiFileResponse"].append(sas_url)
        except Exception as e:
            logging.error(f"Failed to process link {u}: {e}")

    return payload

# ---------- POST /sql/statements ----------
@app.route(route="sql/statements", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def sql_statements_post(req: func.HttpRequest) -> func.HttpResponse:
    logging.info("POST /sql/statements invoked")

    try:
        body = req.get_json()
    except ValueError:
        return func.HttpResponse("Invalid JSON body", status_code=400)

    body.setdefault("disposition", "EXTERNAL_LINKS")
    body.setdefault("format", "JSON_ARRAY")
    body.setdefault("wait_timeout", "40s")
    body.setdefault("on_wait_timeout", "CONTINUE")

    try:
        r = requests.post(
            f"{DATABRICKS_HOST}/api/2.0/sql/statements/",
            headers=_auth_headers(),
            json=body,
            timeout=60
        )
    except requests.RequestException as e:
        logging.exception("Databricks POST failed")
        return func.HttpResponse(str(e), status_code=502)

    try:
        data = r.json()
    except ValueError:
        return func.HttpResponse(r.text, status_code=r.status_code)

    data = _add_openai_file_response(data)
    return func.HttpResponse(json.dumps(data), status_code=r.status_code, mimetype="application/json")

# ---------- GET /sql/statements/{statement_id} ----------
@app.route(route="sql/statements/{statement_id}", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def sql_statements_status(req: func.HttpRequest) -> func.HttpResponse:
    statement_id = req.route_params.get("statement_id")
    logging.info(f"GET /sql/statements/{statement_id} invoked")

    try:
        r = requests.get(
            f"{DATABRICKS_HOST}/api/2.0/sql/statements/{statement_id}",
            headers=_auth_headers(),
            timeout=60
        )
    except requests.RequestException as e:
        logging.exception("Databricks GET failed")
        return func.HttpResponse(str(e), status_code=502)

    try:
        data = r.json()
    except ValueError:
        return func.HttpResponse(r.text, status_code=r.status_code)

    data = _add_openai_file_response(data)
    return func.HttpResponse(json.dumps(data), status_code=r.status_code, mimetype="application/json")
