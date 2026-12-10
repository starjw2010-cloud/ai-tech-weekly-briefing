#!/usr/bin/env python3
"""
Google Drive 최소 클라이언트 (표준 라이브러리만 사용)

GitHub Actions에서 사용자 계정의 OAuth refresh token 으로 Drive v3 REST API를 호출합니다.

폴더 경로 규칙은 아래 DRIVE_LAYOUT 한 곳에서 관리합니다:
  Worldwide News/
    어흥 AI 카드뉴스/
      세계 정세/          (track = world)
        YYYY-MM/
          YYYY-MM-DD/
            brief.json
            factcheck.json
            01.jpg, 02.jpg, ...
      IT·AI/             (track = it)
        YYYY-MM/
          YYYY-MM-DD/
            (같은 구성)

※ 이 파일은 worldwide-morning-briefing / ai-tech-weekly-briefing 두 저장소에 똑같이 들어 있습니다.

CLI:
  python3 scripts/drive_client.py --track world --date 2026-12-10 exists
  python3 scripts/drive_client.py --track world --date 2026-12-10 upload-file --remote-name brief.json card_brief/world/2026-12-10.json
  python3 scripts/drive_client.py --track world --date 2026-12-10 upload-file --remote-name factcheck.json card_brief/world/2026-12-10.factcheck.json
  python3 scripts/drive_client.py --track world --date 2026-12-10 upload-cards --result-json /tmp/cards_upload.json cards/world/2026-12-10
"""
import argparse
import glob
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import List, Optional

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"

# 경로 규칙 단일 설정 지점
DRIVE_LAYOUT = {
    "root_folder_id": "1bnn8QqcDy-9U5un_ckk4T3X1QJF-rcGM",  # Worldwide News
    "base_folder_name": "어흥 AI 카드뉴스",
    "track_folders": {
        "world": "세계 정세",
        "it": "IT·AI",
    },
    "brief_filename": "brief.json",
    "factcheck_filename": "factcheck.json",
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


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
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        hint = ""
        if "invalid_grant" in detail:
            hint = " (refresh token 이 만료/폐기되었습니다. OAuth 클라이언트와 일치하는 토큰을 다시 발급하세요.)"
        raise DriveError(f"OAuth 토큰 갱신 실패: HTTP {e.code} {detail}{hint}") from e
    token = data.get("access_token")
    if not token:
        raise DriveError(f"OAuth 응답에 access_token 이 없습니다: {data}")
    return token


class Drive:
    def __init__(self, token: str):
        self.token = token

    def _call(self, method: str, url: str, data: Optional[bytes] = None, content_type: Optional[str] = None) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw = resp.read().decode()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            raise DriveError(f"Drive API {method} 실패: HTTP {e.code} {detail}") from e

    def find(self, parent_id: str, name: str, mime_type: Optional[str] = None) -> Optional[dict]:
        safe_name = name.replace("\\", "\\\\").replace("'", "\\'")
        q = [f"'{parent_id}' in parents", f"name = '{safe_name}'", "trashed = false"]
        if mime_type:
            q.append(f"mimeType = '{mime_type}'")
        params = urllib.parse.urlencode(
            {
                "q": " and ".join(q),
                "fields": "files(id,name,webViewLink,modifiedTime)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "pageSize": "10",
            }
        )
        files = self._call("GET", f"{API}/files?{params}").get("files", [])
        return files[0] if files else None

    def list_files(self, parent_id: str) -> List[dict]:
        params = urllib.parse.urlencode(
            {
                "q": f"'{parent_id}' in parents and trashed = false",
                "fields": "files(id,name,mimeType,webViewLink,modifiedTime)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "pageSize": "100",
            }
        )
        return self._call("GET", f"{API}/files?{params}").get("files", [])

    def download_file(self, file_id: str) -> bytes:
        req = urllib.request.Request(
            f"{API}/files/{file_id}?alt=media&supportsAllDrives=true",
            headers={"Authorization": f"Bearer {self.token}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            raise DriveError(f"Drive 파일 다운로드 실패: HTTP {e.code} {detail}") from e

    def create_folder(self, parent_id: str, name: str) -> dict:
        meta = json.dumps({"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}).encode()
        return self._call("POST", f"{API}/files?supportsAllDrives=true&fields=id,name,webViewLink", meta, "application/json")

    def grant_anyone_read(self, file_id: str) -> str:
        """파일을 '링크가 있는 모든 사용자 보기'로 임시 공개하고 permission ID를 반환합니다."""
        meta = json.dumps({"role": "reader", "type": "anyone"}).encode()
        res = self._call("POST", f"{API}/files/{file_id}/permissions?supportsAllDrives=true&fields=id", meta, "application/json")
        return str(res.get("id") or "anyoneWithLink")

    def revoke_permission(self, file_id: str, permission_id: str) -> None:
        """임시 공개 권한을 즉시 회수합니다."""
        self._call("DELETE", f"{API}/files/{file_id}/permissions/{permission_id}?supportsAllDrives=true")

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


def build_day_folder_path(track: str, date_str: str) -> List[str]:
    """DRIVE_LAYOUT 기준으로 [베이스폴더, 분류, YYYY-MM, YYYY-MM-DD] 경로 목록을 반환합니다."""
    if track not in DRIVE_LAYOUT["track_folders"]:
        raise DriveError(f"알 수 없는 track 입니다: {track}")
    if not DATE_RE.match(date_str or ""):
        raise DriveError(f"date 는 YYYY-MM-DD 형식이어야 합니다: {date_str}")
    month_str = date_str[:7]
    return [
        DRIVE_LAYOUT["base_folder_name"],
        DRIVE_LAYOUT["track_folders"][track],
        month_str,
        date_str,
    ]


def find_or_create_folder(drive: Drive, parent_id: str, name: str) -> str:
    folder = drive.find(parent_id, name, FOLDER_MIME)
    if folder:
        return folder["id"]
    created = drive.create_folder(parent_id, name)
    print(f"[drive] '{name}' 폴더를 새로 만들었습니다: {created.get('id')}", file=sys.stderr)
    return created["id"]


def resolve_day_folder(drive: Drive, track: str, date_str: str) -> str:
    """어흥 AI 카드뉴스/<분류>/<YYYY-MM>/<YYYY-MM-DD> 폴더 ID를 돌려줍니다 (없으면 자동 생성)."""
    segments = build_day_folder_path(track, date_str)
    base_id = os.environ.get("DRIVE_CARD_ROOT_ID", "").strip()
    if base_id:
        cur_id = base_id
        walk = segments[1:]
    else:
        cur_id = os.environ.get("DRIVE_ROOT_FOLDER_ID", "").strip() or DRIVE_LAYOUT["root_folder_id"]
        walk = segments
    for seg in walk:
        cur_id = find_or_create_folder(drive, cur_id, seg)
    return cur_id


def find_day_folder(drive: Drive, track: str, date_str: str) -> Optional[str]:
    """어흥 AI 카드뉴스/<분류>/<YYYY-MM>/<YYYY-MM-DD> 폴더 ID를 읽기 전용으로 조회합니다 (없으면 None 반환, 생성 안 함)."""
    segments = build_day_folder_path(track, date_str)
    base_id = os.environ.get("DRIVE_CARD_ROOT_ID", "").strip()
    if base_id:
        cur_id = base_id
        walk = segments[1:]
    else:
        cur_id = os.environ.get("DRIVE_ROOT_FOLDER_ID", "").strip() or DRIVE_LAYOUT["root_folder_id"]
        walk = segments
    for seg in walk:
        folder = drive.find(cur_id, seg, FOLDER_MIME)
        if not folder:
            return None
        cur_id = folder["id"]
    return cur_id


def has_day_cards(drive: Drive, track: str, date_str: str, remote_name: str = "") -> tuple:
    """읽기 전용으로 오늘 날짜 폴더와 카드 이미지(JPG 1장 이상) 존재 여부를 확인합니다 (빈 폴더 생성 금지)."""
    folder_id = find_day_folder(drive, track, date_str)
    if not folder_id:
        return False, None
    if remote_name:
        return drive.find(folder_id, remote_name) is not None, folder_id
    files = drive.list_files(folder_id)
    has_jpg = any(str(f.get("name") or "").lower().endswith(".jpg") for f in files)
    return has_jpg, folder_id


def _set_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def _guess_mime(path: str, remote_name: str) -> str:
    if remote_name.endswith(".json"):
        return "application/json"
    if remote_name.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if remote_name.endswith(".png"):
        return "image/png"
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="어흥 AI 카드뉴스 드라이브 도우미")
    ap.add_argument("--track", required=True, choices=tuple(DRIVE_LAYOUT["track_folders"]))
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--remote-name", default="", help="upload-file 시 드라이브에 저장할 파일명 (예: brief.json)")
    ap.add_argument("--result-json", default="", help="upload-cards 결과 메타데이터 JSON 저장 경로")
    ap.add_argument("action", choices=("exists", "upload-file", "upload-cards"))
    ap.add_argument("target", nargs="?", default="", help="upload-file: 로컬 파일 / upload-cards: JPG 디렉토리")
    args = ap.parse_args(argv[1:])

    drive = Drive(get_access_token())

    if args.action == "exists":
        found, folder_id = has_day_cards(drive, args.track, args.date, remote_name=args.remote_name.strip())
        print("true" if found else "false")
        _set_output("exists", "true" if found else "false")
        if folder_id:
            _set_output("folder_id", folder_id)
            _set_output("folder_url", f"https://drive.google.com/drive/folders/{folder_id}")
        return 0

    folder_id = resolve_day_folder(drive, args.track, args.date)
    folder_url = f"https://drive.google.com/drive/folders/{folder_id}"
    rel_path = "/".join(build_day_folder_path(args.track, args.date))

    if args.action == "upload-file":
        if not args.target:
            raise DriveError("upload-file 에는 로컬 파일 경로가 필요합니다.")
        remote_name = args.remote_name.strip() or os.path.basename(args.target)
        with open(args.target, "rb") as f:
            content = f.read()
        mime = _guess_mime(args.target, remote_name)
        if mime == "application/json":
            json.loads(content)
        result = drive.upsert_file(folder_id, remote_name, content, mime)
        link = result.get("webViewLink", "")
        print(f"[drive] 업로드 완료: {rel_path}/{remote_name} (id={result.get('id')}) {link}")
        _set_output("file_id", result.get("id", ""))
        _set_output("file_url", link)
        _set_output("folder_id", folder_id)
        _set_output("folder_url", folder_url)
        return 0

    # upload-cards
    if not args.target:
        raise DriveError("upload-cards 에는 JPG 디렉토리 경로가 필요합니다.")
    jpgs = sorted(glob.glob(os.path.join(args.target, "*.jpg")))
    if not jpgs:
        raise DriveError(f"업로드할 JPG 파일이 없습니다: {args.target}")
    uploaded = []
    for path in jpgs:
        name = os.path.basename(path)
        with open(path, "rb") as f:
            content = f.read()
        res = drive.upsert_file(folder_id, name, content, "image/jpeg")
        link = res.get("webViewLink", "")
        print(f"[drive] 카드 업로드 완료: {rel_path}/{name} (id={res.get('id')}) {link}")
        uploaded.append({"name": name, "id": res.get("id", ""), "url": link})
    payload = {"folder_id": folder_id, "folder_url": folder_url, "path": rel_path, "files": uploaded}
    if args.result_json:
        with open(args.result_json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    _set_output("folder_id", folder_id)
    _set_output("folder_url", folder_url)
    _set_output("count", str(len(uploaded)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except DriveError as e:
        print(f"[drive][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
