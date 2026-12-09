#!/usr/bin/env python3
"""
Google Drive 최소 클라이언트 (표준 라이브러리만 사용)

GitHub Actions에서 사용자 계정의 OAuth refresh token 으로 Drive v3 REST API를 호출합니다.
(개인 Gmail 계정의 '내 드라이브'에는 서비스 계정이 파일을 만들 수 없어서 OAuth 방식을 씁니다.)

필요한 환경 변수 (GitHub → Settings → Secrets and variables → Actions):
  - GDRIVE_OAUTH_CLIENT_ID       (secret)
  - GDRIVE_OAUTH_CLIENT_SECRET   (secret)
  - GDRIVE_OAUTH_REFRESH_TOKEN   (secret, scope: https://www.googleapis.com/auth/drive)
  - DRIVE_CARD_FOLDER_ID         (variable, 선택) 02_Card_Brief 폴더 ID (트랙 하위 폴더의 부모)
  - DRIVE_ROOT_FOLDER_ID         (variable, 선택) Worldwide News 루트 폴더 ID
    → DRIVE_CARD_FOLDER_ID 가 없으면 루트 아래 '02_Card_Brief' 폴더를 찾고, 없으면 만듭니다.
    → 그 아래 트랙 폴더('world' / 'it')도 없으면 만듭니다. 최종 위치: 02_Card_Brief/<track>/YYYY-MM-DD.json

※ 이 파일은 worldwide-morning-briefing / ai-tech-weekly-briefing 두 저장소에 똑같이 들어 있습니다.

CLI:
  python3 scripts/drive_client.py --track world exists 2026-12-10.json             # stdout: true / false
  python3 scripts/drive_client.py --track world upload card_brief/world/2026-12-10.json   # 같은 이름이 있으면 덮어쓰기
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
DEFAULT_ROOT_FOLDER_ID = "1bnn8QqcDy-9U5un_ckk4T3X1QJF-rcGM"  # Worldwide News
CARD_FOLDER_NAME = "02_Card_Brief"


class DriveError(RuntimeError):
    pass


def _require_env(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise DriveError(f"환경 변수 {name} 이(가) 비어 있습니다. GitHub Actions secret 을 확인하세요.")
    return val


def get_access_token() -> str:
    body = urllib.parse.urlencode(
        {
            "client_id": _require_env("GDRIVE_OAUTH_CLIENT_ID"),
            "client_secret": _require_env("GDRIVE_OAUTH_CLIENT_SECRET"),
            "refresh_token": _require_env("GDRIVE_OAUTH_REFRESH_TOKEN"),
            "grant_type": "refresh_token",
        }
    ).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())["access_token"]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        hint = ""
        if "invalid_grant" in detail:
            hint = (
                " (refresh token 이 만료/폐기되었습니다. OAuth 동의 화면이 'Testing' 상태면 7일 후 만료되므로 "
                "'In production' 으로 게시한 뒤 토큰을 다시 발급하세요.)"
            )
        raise DriveError(f"OAuth 토큰 갱신 실패: HTTP {exc.code} {detail}{hint}") from None


class Drive:
    def __init__(self, access_token: str):
        self.token = access_token

    def _call(self, method: str, url: str, data: bytes = None, content_type: str = None):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise DriveError(f"Drive API {method} {url.split('?')[0]} 실패: HTTP {exc.code} {exc.read().decode('utf-8', 'replace')}") from None

    def find(self, parent_id: str, name: str, mime_type: str = None):
        safe_name = name.replace("\\", "\\\\").replace("'", "\\'")
        q = f"'{parent_id}' in parents and name = '{safe_name}' and trashed = false"
        if mime_type:
            q += f" and mimeType = '{mime_type}'"
        params = urllib.parse.urlencode(
            {
                "q": q,
                "fields": "files(id,name,webViewLink,modifiedTime)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "pageSize": "10",
            }
        )
        files = self._call("GET", f"{API}/files?{params}").get("files", [])
        return files[0] if files else None

    def create_folder(self, parent_id: str, name: str) -> dict:
        meta = json.dumps({"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}).encode()
        return self._call("POST", f"{API}/files?supportsAllDrives=true&fields=id,name,webViewLink", meta, "application/json")

    def upsert_file(self, parent_id: str, name: str, content: bytes, mime_type: str) -> dict:
        """같은 이름의 파일이 있으면 내용만 갱신(파일 ID 유지), 없으면 새로 만듭니다."""
        existing = self.find(parent_id, name)
        boundary = "card-brief-" + uuid.uuid4().hex
        meta = {"name": name, "mimeType": mime_type}
        if not existing:
            meta["parents"] = [parent_id]
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
            + json.dumps(meta).encode()
            + f"\r\n--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode()
            + content
            + f"\r\n--{boundary}--\r\n".encode()
        )
        ctype = f"multipart/related; boundary={boundary}"
        fields = "fields=id,name,webViewLink,modifiedTime"
        if existing:
            url = f"{UPLOAD_API}/files/{existing['id']}?uploadType=multipart&supportsAllDrives=true&{fields}"
            return self._call("PATCH", url, body, ctype)
        url = f"{UPLOAD_API}/files?uploadType=multipart&supportsAllDrives=true&{fields}"
        return self._call("POST", url, body, ctype)


def find_or_create_folder(drive: Drive, parent_id: str, name: str) -> str:
    folder = drive.find(parent_id, name, FOLDER_MIME)
    if folder:
        return folder["id"]
    created = drive.create_folder(parent_id, name)
    print(f"[drive] '{name}' 폴더를 새로 만들었습니다: {created.get('id')}", file=sys.stderr)
    return created["id"]


def resolve_card_folder(drive: Drive, track: str) -> str:
    """02_Card_Brief/<track> 폴더 ID를 돌려줍니다 (없으면 생성)."""
    base_id = os.environ.get("DRIVE_CARD_FOLDER_ID", "").strip()
    if not base_id:
        root_id = os.environ.get("DRIVE_ROOT_FOLDER_ID", "").strip() or DEFAULT_ROOT_FOLDER_ID
        base_id = find_or_create_folder(drive, root_id, CARD_FOLDER_NAME)
    return find_or_create_folder(drive, base_id, track)


def _set_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="02_Card_Brief/<track> 드라이브 도우미")
    ap.add_argument("--track", required=True, choices=("world", "it"))
    ap.add_argument("action", choices=("exists", "upload"))
    ap.add_argument("target", help="exists: 파일 이름 / upload: 로컬 파일 경로")
    args = ap.parse_args(argv[1:])

    drive = Drive(get_access_token())
    folder_id = resolve_card_folder(drive, args.track)

    if args.action == "exists":
        found = drive.find(folder_id, args.target) is not None
        print("true" if found else "false")
        _set_output("exists", "true" if found else "false")
        return 0

    path = args.target
    name = os.path.basename(path)
    with open(path, "rb") as f:
        content = f.read()
    json.loads(content)  # 업로드 전 JSON 유효성 확인
    result = drive.upsert_file(folder_id, name, content, "application/json")
    link = result.get("webViewLink", "")
    print(f"[drive] 업로드 완료: {CARD_FOLDER_NAME}/{args.track}/{name} (id={result.get('id')}) {link}")
    _set_output("file_id", result.get("id", ""))
    _set_output("file_url", link)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except DriveError as e:
        print(f"[drive][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
