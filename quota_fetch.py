import base64
import json
import os
import re
from typing import Any, Dict, Optional

import requests

try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None

if load_dotenv is not None:
    load_dotenv()

# ====== Configuration ======
BASE = os.getenv("BASE")
MGMT_KEY = os.getenv("MGMT_KEY")

# ====== Constants (from frontend logic) ======
ANTIGRAVITY_QUOTA_URLS = [
    "https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels",
    "https://daily-cloudcode-pa.sandbox.googleapis.com/v1internal:fetchAvailableModels",
    "https://cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels",
]
ANTIGRAVITY_HEADERS = {
    "Authorization": "Bearer $TOKEN$",
    "Content-Type": "application/json",
    "User-Agent": "antigravity/1.11.5 windows/amd64",
}
DEFAULT_ANTIGRAVITY_PROJECT_ID = "bamboo-precept-lgxtn"

GEMINI_CLI_QUOTA_URL = "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota"
GEMINI_CLI_HEADERS = {
    "Authorization": "Bearer $TOKEN$",
    "Content-Type": "application/json",
}

CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CODEX_HEADERS = {
    "Authorization": "Bearer $TOKEN$",
    "Content-Type": "application/json",
    "User-Agent": "codex_cli_rs/0.76.0 (Debian 13.0.0; x86_64) WindowsTerminal",
}


def mgmt_get(path: str, **kwargs: Any) -> requests.Response:
    return requests.get(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {MGMT_KEY}"},
        **kwargs,
    )


def mgmt_post(path: str, json_data: Optional[Dict[str, Any]] = None, **kwargs: Any) -> requests.Response:
    return requests.post(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {MGMT_KEY}", "Content-Type": "application/json"},
        json=json_data,
        **kwargs,
    )


def decode_base64url_payload(seg: str) -> Optional[str]:
    try:
        normalized = seg.replace("-", "+").replace("_", "/")
        padded = normalized + "=" * ((4 - len(normalized) % 4) % 4)
        return base64.b64decode(padded).decode("utf-8")
    except Exception:
        return None


def parse_id_token_payload(value: Any) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    try:
        parsed = json.loads(trimmed)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    parts = trimmed.split(".")
    if len(parts) < 2:
        return None
    decoded = decode_base64url_payload(parts[1])
    if not decoded:
        return None
    try:
        parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def resolve_codex_account_id(file_item: Dict[str, Any]) -> Optional[str]:
    metadata = file_item.get("metadata") if isinstance(file_item.get("metadata"), dict) else {}
    attributes = file_item.get("attributes") if isinstance(file_item.get("attributes"), dict) else {}
    candidates = [file_item.get("id_token"), metadata.get("id_token"), attributes.get("id_token")]
    for candidate in candidates:
        payload = parse_id_token_payload(candidate)
        if not payload:
            continue
        value = payload.get("chatgpt_account_id") or payload.get("chatgptAccountId")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def resolve_gemini_cli_project_id(file_item: Dict[str, Any]) -> Optional[str]:
    candidates = [
        file_item.get("account"),
        file_item.get("metadata", {}).get("account") if isinstance(file_item.get("metadata"), dict) else None,
        file_item.get("attributes", {}).get("account") if isinstance(file_item.get("attributes"), dict) else None,
    ]
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        matches = re.findall(r"\(([^()]+)\)", candidate)
        if matches:
            return matches[-1].strip()
    return None


def resolve_antigravity_project_id_from_download(name: str) -> str:
    resp = mgmt_get(f"/v0/management/auth-files/download?name={requests.utils.quote(name)}")
    resp.raise_for_status()
    text = resp.text.strip()
    if not text:
        return DEFAULT_ANTIGRAVITY_PROJECT_ID
    try:
        parsed = json.loads(text)
    except Exception:
        return DEFAULT_ANTIGRAVITY_PROJECT_ID

    for key in ("project_id", "projectId"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    for section in ("installed", "web"):
        obj = parsed.get(section)
        if isinstance(obj, dict):
            for key in ("project_id", "projectId"):
                value = obj.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()

    return DEFAULT_ANTIGRAVITY_PROJECT_ID


def api_call(auth_index: str, method: str, url: str, header: Dict[str, str], data: Optional[str]) -> requests.Response:
    payload = {
        "authIndex": auth_index,
        "method": method,
        "url": url,
        "header": header,
        "data": data or "",
    }
    return mgmt_post("/v0/management/api-call", json_data=payload, verify=False, timeout=60)


def is_disabled(file_item: Dict[str, Any]) -> bool:
    raw = file_item.get("disabled")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    if isinstance(raw, str):
        return raw.strip().lower() == "true"
    return False


def is_runtime_only(file_item: Dict[str, Any]) -> bool:
    raw = file_item.get("runtime_only") or file_item.get("runtimeOnly")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() == "true"
    return False


def require_env() -> None:
    if not BASE or not MGMT_KEY:
        raise RuntimeError("Missing required env vars: BASE and MGMT_KEY")


def fetch_quota_results() -> list[Dict[str, Any]]:
    require_env()
    resp = mgmt_get("/v0/management/auth-files")
    resp.raise_for_status()
    files = resp.json().get("files", [])
    results = []

    for file_item in files:
        provider = str(file_item.get("provider", "")).lower()
        auth_index = file_item.get("auth_index") or file_item.get("authIndex")
        name = file_item.get("name")

        if not auth_index or not name:
            continue

        # Skip disabled accounts
        if is_disabled(file_item):
            print(f"[SKIP DISABLED] {name}")
            continue

        # Skip runtime_only for gemini-cli
        if provider == "gemini-cli" and is_runtime_only(file_item):
            print(f"[SKIP RUNTIME_ONLY] {name}")
            continue

        if provider == "antigravity":
            project_id = resolve_antigravity_project_id_from_download(name)
            body = json.dumps({"project": project_id})
            last_error = None
            for url in ANTIGRAVITY_QUOTA_URLS:
                r = api_call(auth_index, "POST", url, ANTIGRAVITY_HEADERS, body)
                if 200 <= r.status_code < 300:
                    print(f"[ANTIGRAVITY OK] {name} auth={auth_index} project={project_id}")
                    print(r.text)
                    results.append({
                        "provider": "antigravity",
                        "name": name,
                        "auth_index": auth_index,
                        "url": url,
                        "status": r.status_code,
                        "body": r.text,
                    })
                    break
                last_error = (r.status_code, r.text)
            else:
                print(f"[ANTIGRAVITY FAIL] {name} auth={auth_index} project={project_id} err={last_error}")
                if last_error:
                    results.append({
                        "provider": "antigravity",
                        "name": name,
                        "auth_index": auth_index,
                        "url": url,
                        "status": last_error[0],
                        "body": last_error[1],
                    })

        if provider == "codex":
            account_id = resolve_codex_account_id(file_item)
            if not account_id:
                print(f"[CODEX SKIP] {name} auth={auth_index} missing chatgpt_account_id")
            else:
                headers = dict(CODEX_HEADERS)
                headers["Chatgpt-Account-Id"] = account_id
                r = api_call(auth_index, "GET", CODEX_USAGE_URL, headers, None)
                if 200 <= r.status_code < 300:
                    print(f"[CODEX OK] {name} auth={auth_index} account={account_id}")
                    print(r.text)
                    results.append({
                        "provider": "codex",
                        "name": name,
                        "auth_index": auth_index,
                        "url": CODEX_USAGE_URL,
                        "status": r.status_code,
                        "body": r.text,
                    })
                else:
                    print(f"[CODEX FAIL] {name} auth={auth_index} status={r.status_code} body={r.text}")
                    results.append({
                        "provider": "codex",
                        "name": name,
                        "auth_index": auth_index,
                        "url": CODEX_USAGE_URL,
                        "status": r.status_code,
                        "body": r.text,
                    })

        if provider == "gemini-cli":
            project_id = resolve_gemini_cli_project_id(file_item)
            if not project_id:
                print(f"[GEMINI-CLI SKIP] {name} auth={auth_index} missing project_id")
            else:
                body = json.dumps({"project": project_id})
                r = api_call(auth_index, "POST", GEMINI_CLI_QUOTA_URL, GEMINI_CLI_HEADERS, body)
                if 200 <= r.status_code < 300:
                    print(f"[GEMINI-CLI OK] {name} auth={auth_index} project={project_id}")
                    print(r.text)
                    results.append({
                        "provider": "gemini-cli",
                        "name": name,
                        "auth_index": auth_index,
                        "url": GEMINI_CLI_QUOTA_URL,
                        "status": r.status_code,
                        "body": r.text,
                    })
                else:
                    print(f"[GEMINI-CLI FAIL] {name} auth={auth_index} status={r.status_code} body={r.text}")
                    results.append({
                        "provider": "gemini-cli",
                        "name": name,
                        "auth_index": auth_index,
                        "url": GEMINI_CLI_QUOTA_URL,
                        "status": r.status_code,
                        "body": r.text,
                    })

    return results


def main() -> None:
    results = fetch_quota_results()
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
