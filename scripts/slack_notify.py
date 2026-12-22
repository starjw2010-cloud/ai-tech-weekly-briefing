#!/usr/bin/env python3
"""
슬랙 #어흥-카드알림 웹훅 전송 도우미 (표준 라이브러리만 사용)

※ 두 저장소(worldwide-morning-briefing, ai-tech-weekly-briefing)에 동일하게 들어 있습니다.
※ 보안: SLACK_WEBHOOK_URL 값은 절대 로그/표준출력/오류 메시지에 출력하지 않습니다.

CLI 예시:
  python3 scripts/slack_notify.py ready --track it --date 2026-12-10 --count 2 --eval-summary "2/2 통과 (재생성 0회)" --folder-url "https://..."
  python3 scripts/slack_notify.py fail --track it --date 2026-12-10 --stage "이미지 생성" --error "Timeout"
  python3 scripts/slack_notify.py raw --text "[세계 정세] 올렸어요 https://x.com/..."
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Optional

APPROVAL_URL = "https://claude.ai/artifact/JNsXkpv8aXUUEkFdwuwYe2"
TRACK_LABELS = {
    "world": "세계 정세",
    "it": "IT·AI",
}


def format_ready_message(
    track: str,
    date_str: str,
    count: int,
    eval_summary: str,
    folder_url: str,
    usage_summary: str = "",
) -> str:
    label = TRACK_LABELS.get(track, track)
    lines = [
        f"[{label}] {date_str} 카드 {count}장 준비됐어요",
        f"• 글자 검사: {eval_summary or '확인 완료'}",
    ]
    if usage_summary:
        lines.append(f"• API 사용량: {usage_summary}")
    if folder_url:
        lines.append(f"• 드라이브: {folder_url}")
    lines.append(f"• 승인하러 가기 {APPROVAL_URL}")
    return "\n".join(lines)


def format_fail_message(track: str, date_str: str, stage: str, error_line: str) -> str:
    label = TRACK_LABELS.get(track, track)
    clean_err = " ".join((error_line or "알 수 없는 오류").splitlines()).strip()[:200]
    return f"[{label}] {date_str} 실패: {stage}, {clean_err}"


def format_needs_review_message(track: str, date_str: str, files: list, folder_url: str = "") -> str:
    label = TRACK_LABELS.get(track, track)
    file_list = ", ".join(str(f) for f in files)
    lines = [
        f"[{label}] {date_str} 사람 확인 필요: {file_list} (1회 다시 그리기 후에도 글자 확인 필요)",
    ]
    if folder_url:
        lines.append(f"• 드라이브: {folder_url}")
    lines.append(f"• 확인하러 가기 {APPROVAL_URL}")
    return "\n".join(lines)


def send_slack(text: str, webhook_url: Optional[str] = None) -> bool:
    """슬랙 웹훅으로 메시지를 보냅니다. 웹훅 URL은 절대 출력하지 않습니다."""
    url = (webhook_url if webhook_url is not None else os.environ.get("SLACK_WEBHOOK_URL", "")).strip()
    if not url:
        print("[slack][WARN] SLACK_WEBHOOK_URL 이 설정되지 않아 알림을 건너뜁니다.", file=sys.stderr)
        return False
    body = json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = getattr(resp, "status", 200)
            print(f"[slack] 알림 전송 완료 (HTTP {status})")
            return 200 <= status < 300
    except urllib.error.HTTPError as e:
        print(f"[slack][ERROR] 알림 전송 실패: HTTP {e.code}", file=sys.stderr)
        return False
    except Exception as e:  # noqa: BLE001
        print(f"[slack][ERROR] 알림 전송 실패: {type(e).__name__}", file=sys.stderr)
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="슬랙 #어흥-카드알림 전송")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ready = sub.add_parser("ready")
    p_ready.add_argument("--track", required=True, choices=("world", "it"))
    p_ready.add_argument("--date", required=True)
    p_ready.add_argument("--count", type=int, required=True)
    p_ready.add_argument("--eval-summary", default="")
    p_ready.add_argument("--folder-url", default="")
    p_ready.add_argument("--usage-summary", default="")
    p_ready.add_argument("--usage-json", default="")

    p_fail = sub.add_parser("fail")
    p_fail.add_argument("--track", required=True, choices=("world", "it"))
    p_fail.add_argument("--date", required=True)
    p_fail.add_argument("--stage", required=True)
    p_fail.add_argument("--error", required=True)

    p_raw = sub.add_parser("raw")
    p_raw.add_argument("--text", required=True)

    args = ap.parse_args(argv)
    if args.cmd == "ready":
        usage_summary = args.usage_summary.strip()
        if not usage_summary and args.usage_json.strip() and os.path.exists(args.usage_json.strip()):
            try:
                import gemini_usage as gu
                with open(args.usage_json.strip(), encoding="utf-8") as f:
                    usage_summary = gu.format_slack_usage_line(json.load(f))
            except Exception:  # noqa: BLE001
                usage_summary = ""
        msg = format_ready_message(
            args.track, args.date, args.count, args.eval_summary, args.folder_url, usage_summary=usage_summary
        )
    elif args.cmd == "fail":
        msg = format_fail_message(args.track, args.date, args.stage, args.error)
    else:
        msg = args.text

    send_slack(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
