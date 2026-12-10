#!/usr/bin/env python3
"""
X / SNS 게시용 4줄 캡션(caption.txt) 생성기 — 트랙 공용 (world / it)

형식 (정확히 4줄):
  1줄: 고정 첫 줄 "🐯 어흥! 오늘의 {세계 정세|IT·AI} 배달 왔어요"
  2줄: Gemini가 brief.json 으로 쓴 오늘 핵심 한 줄
  3줄: 가볍게 던지는 중립 질문 한 줄 (정치적 찬반을 묻는 질문 금지)
  4줄: 해시태그 "#어흥AI #<주제태그>" (총 2개)

검증 규칙:
  - 링크 절대 금지 (URL·도메인 패턴 차단: 링크 포함 시 X 글 단가 $0.015 -> $0.20 방지)
  - X 가중치 길이 280 이내 (한글/CJK/이모지 = 2, ASCII = 1)
  - 정치적 찬반/편향 유도 질문 금지
"""
import argparse
import json
import os
import re
import sys
import time
import unicodedata
from typing import List

TRACK_LABELS = {
    "world": "세계 정세",
    "it": "IT·AI",
}

X_WEIGHTED_MAX = 280
URL_RE = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|kr|co|io|ai|me|ly|gl|tv|gov|edu)\b)", re.IGNORECASE)
PARTISAN_Q_BANNED = [
    "찬성", "반대", "옳다고", "잘못", "누구 편", "어느 쪽", "탄핵", "심판", "정당", "좌파", "우파",
    "규탄", "비판해야", "응원", "지지하",
]

CAPTION_SCHEMA = {
    "type": "object",
    "properties": {
        "core_line": {"type": "string", "description": "오늘 핵심 한 줄 요약 (공백 포함 45자 이내, 링크·따옴표 금지)"},
        "question_line": {"type": "string", "description": "가볍게 던지는 중립 질문 한 줄 (공백 포함 32자 이내, 정치적 찬반 질문 금지)"},
        "topic_tag": {"type": "string", "description": "# 없이 주제 해시태그 1개 (한글 또는 영문, 공백 없이 2~10자, 예: 글로벌경제, AI뉴스)"},
    },
    "required": ["core_line", "question_line", "topic_tag"],
}

CAPTION_SYSTEM = """당신은 '어흥 AI' SNS 채널의 한국어 캡션 작성자입니다.
오늘의 브리프(brief.json)를 바탕으로 X(트위터) 게시용 4줄 캡션의 2~4줄 요소를 만듭니다.

규칙:
1. core_line: 오늘 가장 중요한 흐름을 담백하고 쉽게 1줄(45자 이내)로 정리합니다.
2. question_line: 독자에게 가볍게 말을 거는 중립적인 질문 1줄(32자 이내).
   - 정치적 찬반·편가르기·선악 판단을 묻는 질문은 절대 금지합니다.
   - 좋은 예: "여러분은 이 변화 어떻게 보세요?", "가장 눈에 띄는 소식은 무엇인가요?"
3. topic_tag: '#' 기호 없이 짧은 주제 태그 1개 (예: 글로벌경제, 국제뉴스, AI에이전트, 반도체).
4. 어떤 링크(URL, 도메인 주소)도 절대 넣지 마세요."""


def x_weighted_len(text: str) -> int:
    """X(Twitter) 가중치 글자 수 계산: ASCII(<=0x7F)는 1, 한글·CJK·이모지 등 비ASCII는 2."""
    total = 0
    for ch in unicodedata.normalize("NFC", text):
        total += 1 if ord(ch) <= 0x7F else 2
    return total


def first_line_for_track(track: str) -> str:
    label = TRACK_LABELS.get(track)
    if not label:
        raise ValueError(f"알 수 없는 track: {track}")
    return f"🐯 어흥! 오늘의 {label} 배달 왔어요"


def assemble_caption(track: str, core_line: str, question_line: str, topic_tag: str) -> str:
    tag = re.sub(r"[^0-9A-Za-z가-힣_]", "", (topic_tag or "").lstrip("#"))
    if not tag:
        tag = "세계정세" if track == "world" else "IT뉴스"
    lines = [
        first_line_for_track(track),
        unicodedata.normalize("NFC", core_line.strip().replace("\n", " ")),
        unicodedata.normalize("NFC", question_line.strip().replace("\n", " ")),
        f"#어흥AI #{tag}",
    ]
    return "\n".join(lines)


def validate_caption(caption: str, track: str) -> List[str]:
    errs = []
    lines = [ln for ln in caption.splitlines()]
    if len(lines) != 4:
        errs.append(f"캡션은 정확히 4줄이어야 합니다 (현재 {len(lines)}줄).")
    elif lines[0] != first_line_for_track(track):
        errs.append(f"1줄 고정 문구가 다릅니다: {lines[0]}")
    if URL_RE.search(caption):
        errs.append("캡션에 링크/도메인이 포함되어 있습니다 (링크 절대 금지).")
    wlen = x_weighted_len(caption)
    if wlen > X_WEIGHTED_MAX:
        errs.append(f"X 가중치 길이가 {wlen}입니다 ({X_WEIGHTED_MAX} 이내여야 합니다).")
    if len(lines) >= 3:
        q = lines[2]
        hits = [w for w in PARTISAN_Q_BANNED if w in q]
        if hits:
            errs.append(f"3줄 질문에 정치적 찬반/편향 표현 {hits} 이 포함되었습니다.")
    if len(lines) >= 4:
        tags = re.findall(r"#[^\s#]+", lines[3])
        if "#어흥AI" not in tags or len(tags) != 2:
            errs.append(f"4줄 해시태그는 '#어흥AI' 포함 정확히 2개여야 합니다 (현재: {lines[3]}).")
    return errs


class _GeminiCaptionLLM:
    def __init__(self, model: str):
        from google import genai
        if not os.environ.get("GEMINI_API_KEY"):
            raise RuntimeError("GEMINI_API_KEY 가 비어 있습니다.")
        self.client = genai.Client()
        self.model = model

    def generate_json(self, system: str, prompt: str, schema: dict) -> dict:
        last_exc = None
        for attempt in range(1, 4):
            try:
                res = self.client.interactions.create(
                    model=self.model,
                    system_instruction=system,
                    input=prompt,
                    response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                    store=False,
                )
                return json.loads(res.output_text or "{}")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                time.sleep((20 if "429" in str(exc) else 5) * attempt)
        raise RuntimeError(f"캡션 생성 Gemini 호출 실패: {last_exc}")


def generate_caption(card_data: dict, llm, max_attempts: int = 3) -> str:
    track = card_data["track"]
    feedback: List[str] = []
    for _ in range(1, max_attempts + 1):
        prompt_lines = [
            f"트랙: {TRACK_LABELS.get(track, track)} / 날짜: {card_data.get('date', '')}",
            "아래 브리프를 바탕으로 X 게시용 4줄 캡션 요소를 작성하세요.",
            "",
            json.dumps({"cover_line": card_data.get("cover_line", ""), "items": card_data.get("items", [])}, ensure_ascii=False, indent=2),
        ]
        if feedback:
            prompt_lines += ["", "직전 결과가 아래 규칙을 어겼습니다. 고쳐서 다시 작성하세요:"]
            prompt_lines += [f"- {e}" for e in feedback]
        res = llm.generate_json(CAPTION_SYSTEM, "\n".join(prompt_lines), CAPTION_SCHEMA)
        cap = assemble_caption(track, res.get("core_line", ""), res.get("question_line", ""), res.get("topic_tag", ""))
        errs = validate_caption(cap, track)
        if not errs:
            return cap
        feedback = errs
    raise RuntimeError(f"캡션 검증 실패: {feedback}")


def main() -> int:
    ap = argparse.ArgumentParser(description="X 게시용 4줄 caption.txt 생성")
    ap.add_argument("--card-json", required=True, help="brief.json 경로")
    ap.add_argument("--out", required=True, help="저장할 caption.txt 경로")
    ap.add_argument("--model", default="", help="Gemini 모델 (기본 env GEMINI_MODEL 또는 gemini-4-hydrogen)")
    args = ap.parse_args()

    with open(args.card_json, encoding="utf-8") as f:
        card_data = json.load(f)

    model = args.model.strip() or os.environ.get("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen"
    llm = _GeminiCaptionLLM(model)
    caption = generate_caption(card_data, llm)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(caption + "\n")
    print(f"[caption] 저장 완료: {args.out} (X 가중치 길이 {x_weighted_len(caption)}/{X_WEIGHTED_MAX})")
    print(caption)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"[caption][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
