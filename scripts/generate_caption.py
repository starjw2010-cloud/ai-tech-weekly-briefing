#!/usr/bin/env python3
"""
X / SNS 게시용 캡션(caption.txt) 생성기 — 트랙 공용 (world / it)

형식 (4~6줄, 기본 4줄):
  1줄: 고정 첫 줄 "🐯 어흥! 오늘의 {세계 정세|IT·AI} 배달 왔어요"
  본문 줄(1~3줄): Gemini가 brief.json 으로 쓴 오늘 핵심 요약 + 가볍게 던지는 중립 질문
  마지막 줄: 해시태그 "#어흥AI #<주제태그>" (총 2개)

검증 규칙 (지시서 v0.1 2절):
  - 쉼표(,) 0개 (문장을 짧게 끊거나 줄바꿈)
  - 어미 ~요·~습니다·~다·~죠 중 최소 2종류 이상 혼합
  - AI·보도자료 말투·'배출' 금지
  - 'ㅎㅎ' 최대 1회, 첫 줄 또는 마지막 본문 줄에만 허용
  - factcheck.json / brief.json 사실(숫자·연도) 일치
  - 링크 절대 금지 (URL·도메인 패턴 차단: 링크 포함 시 X 글 단가 $0.015 -> $0.20 방지)
  - X 가중치 길이 280 이내 (한글/CJK/이모지 = 2, ASCII = 1)
  - 검증 실패 시 캡션만 최대 1회 재작성 (max_attempts=2)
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
    "hist": "역사",
}

X_WEIGHTED_MAX = 280
URL_RE = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|kr|co|io|ai|me|ly|gl|tv|gov|edu)\b)", re.IGNORECASE)
PARTISAN_Q_BANNED = [
    "찬성", "반대", "옳다고", "잘못", "누구 편", "어느 쪽", "탄핵", "심판", "정당", "좌파", "우파",
    "규탄", "비판해야", "응원", "지지하",
]
AI_SPEAK_BANNED = [
    "하는 것이 중요합니다",
    "하는 것이 중요",
    "주목할 만한",
    "주목할만",
    "배출",
    "기대됩니다",
    "귀추가 주목",
    "시사하는 바가 크",
]
CAPTION_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?(?:\s*(?:%p|%|년|월|일|조|억|만|배|명|건|달러|원))?")

CAPTION_SCHEMA = {
    "type": "object",
    "properties": {
        "core_line": {
            "type": "string",
            "description": "오늘 핵심 요약 (브리프 뉴스 2건 이상 필수 포함, 1번 뉴스만 금지. 1~2줄로 줄바꿈 가능, 쉼표·링크·따옴표 금지, ~습니다 또는 ~다 어미 권장)",
        },
        "question_line": {"type": "string", "description": "가볍게 던지는 중립 질문 한 줄 (공백 포함 32자 이내, 쉼표·정치적 찬반 질문 금지)"},
        "topic_tag": {"type": "string", "description": "# 없이 주제 해시태그 1개 (한글 또는 영문, 공백 없이 2~10자, 예: 글로벌경제, AI뉴스)"},
    },
    "required": ["core_line", "question_line", "topic_tag"],
}

CAPTION_SYSTEM = """당신은 '어흥 AI' SNS 채널의 한국어 캡션 작성자입니다.
오늘의 브리프(brief.json)를 바탕으로 사람이 폰으로 쓴 것 같은 자연스러운 캡션을 만듭니다.

규칙 (세 트랙 공통):
1. 쉼표(,)는 하나도 쓰지 마세요. 문장을 짧게 끊거나 줄을 바꾸세요.
2. 어미는 ~요 하나로 통일하지 말고 ~요·~습니다·~다·~죠 중 최소 두 종류를 섞어 쓰세요.
   (1줄이 '~왔어요'이므로 core_line 은 '~습니다' 또는 '~다'로 끝내고 question_line 은 '~요' 또는 '~죠'로 쓰면 자연스럽습니다.)
3. 사람이 폰으로 쓴 말투여야 합니다. "~하는 것이 중요합니다", "주목할 만한", "배출" 같은 AI·보도자료 말투는 절대 금지합니다.
4. 'ㅎㅎ'는 쓰더라도 첫 줄이나 마지막 본문 줄에 한 번까지만 쓰세요.
5. 연도·숫자·인물은 브리프와 팩트체크 결과에 있는 사실과 정확히 일치해야 합니다.
6. 브리프에 뉴스가 2건 이상이면 core_line 에 반드시 서로 다른 뉴스 2건 이상을 함께 담으세요. 1번 뉴스 하나만 쓰지 마세요 (필요하면 줄바꿈으로 2줄로 나눠도 됩니다).
7. question_line 은 정치적 찬반·편가르기·선악 판단을 묻지 않는 중립 질문이어야 합니다.
8. 어떤 링크(URL, 도메인 주소)도 절대 넣지 마세요.

기준 말투 예시:
구텐베르크 얘기 읽다가 요즘 AI랑 너무 닮아서 놀랐어요 ㅎㅎ
손으로 몇 달씩 베끼던 책을 찍어 내자 루터의 글이 몇 주 만에 유럽을 가로질렀습니다
근데 정작 구텐베르크는 빚 소송에 져서 인쇄소를 뺏겼대요
돈 번 건 남이고 바뀐 건 세상이었다
AI도 그렇게 흘러가려나요
#어흥AI #어흥역사교실"""


def x_weighted_len(text: str) -> int:
    """X(Twitter) 가중치 글자 수 계산: ASCII(<=0x7F)는 1, 한글·CJK·이모지 등 비ASCII는 2."""
    total = 0
    for ch in unicodedata.normalize("NFC", text):
        total += 1 if ord(ch) <= 0x7F else 2
    return total


def classify_sentence_endings(body_lines: List[str]) -> set:
    """본문 줄들의 종결 어미 종류(~요, ~습니다, ~다, ~죠) 집합을 반환합니다."""
    types = set()
    for line in body_lines:
        segs = re.split(r"[.?!]+", line)
        for seg in segs:
            s = unicodedata.normalize("NFC", seg).strip()
            s = re.sub(r"(?:ㅎㅎ|ㅋㅋ|\s|['\"”’)\]])+$", "", s).strip()
            if not s:
                continue
            if s.endswith(("습니다", "입니다", "합니다", "됩니다", "랍니다", "갑니다", "옵니다", "봅니다", "냅니다")):
                types.add("sumnida")
            elif s.endswith(("죠", "지요")):
                types.add("jyo")
            elif s.endswith("요"):
                types.add("yo")
            elif s.endswith("다"):
                types.add("da")
    return types


def first_line_for_track(track: str) -> str:
    label = TRACK_LABELS.get(track)
    if not label:
        raise ValueError(f"알 수 없는 track: {track}")
    return f"🐯 어흥! 오늘의 {label} 배달 왔어요"


def assemble_caption(track: str, core_line: str, question_line: str, topic_tag: str) -> str:
    tag = re.sub(r"[^0-9A-Za-z가-힣_]", "", (topic_tag or "").lstrip("#"))
    if not tag:
        tag = "세계정세" if track == "world" else "IT뉴스"
    raw_core = [unicodedata.normalize("NFC", ln.strip()) for ln in (core_line or "").splitlines() if ln.strip()]
    if not raw_core:
        core_lines = [""]
    elif len(raw_core) <= 2:
        core_lines = raw_core
    else:
        core_lines = [raw_core[0], " ".join(raw_core[1:])]
    lines = [
        first_line_for_track(track),
        *core_lines,
        unicodedata.normalize("NFC", (question_line or "").strip().replace("\n", " ")),
        f"#어흥AI #{tag}",
    ]
    return "\n".join(lines)


def _build_factcheck_ref_compact(brief_data: dict = None, factcheck_data: dict = None) -> str:
    parts: List[str] = []
    if isinstance(brief_data, dict):
        parts.append(str(brief_data.get("title") or ""))
        parts.append(str(brief_data.get("hook") or ""))
        parts.append(str(brief_data.get("cover_line") or ""))
        for it in brief_data.get("items") or []:
            if isinstance(it, dict):
                parts.append(str(it.get("title") or ""))
                parts.append(str(it.get("summary") or ""))
                for f in it.get("facts") or []:
                    parts.append(str(f))
    if isinstance(factcheck_data, dict):
        for r in factcheck_data.get("results") or []:
            if not isinstance(r, dict):
                continue
            v = str(r.get("verdict") or "").strip().lower()
            if v and v not in ("verified", "corrected"):
                continue
            parts.append(str(r.get("headline") or ""))
            for c in r.get("checks") or []:
                parts.append(str(c))
    return re.sub(r"[\s,]+", "", " ".join(parts))


def validate_caption(
    caption: str,
    track: str,
    factcheck_data: dict = None,
    brief_data: dict = None,
) -> List[str]:
    errs = []
    lines = [ln.strip() for ln in caption.splitlines() if ln.strip()]

    # 공통 말투 규칙 (세 트랙 모두 적용)
    if "," in caption:
        errs.append("캡션에 쉼표(,)를 쓰지 마세요. 문장을 짧게 끊거나 줄을 바꾸세요.")

    hh_count = caption.count("ㅎㅎ")
    if hh_count > 1:
        errs.append(f"'ㅎㅎ'는 최대 한 번만 쓸 수 있습니다 (현재 {hh_count}회).")

    ai_hits = [w for w in AI_SPEAK_BANNED if w in caption]
    if ai_hits:
        errs.append(f"AI·보도자료 말투 금지 표현 {ai_hits} 이 포함되어 있습니다.")

    if URL_RE.search(caption):
        errs.append("캡션에 링크/도메인이 포함되어 있습니다 (링크 절대 금지).")

    wlen = x_weighted_len(caption)
    if wlen > X_WEIGHTED_MAX:
        errs.append(f"X 가중치 길이가 {wlen}입니다 ({X_WEIGHTED_MAX} 이내여야 합니다).")

    if track == "hist":
        if not (3 <= len(lines) <= 7):
            errs.append(f"역사 캡션은 3~7줄이어야 합니다 (현재 {len(lines)}줄).")
        body_lines = lines[:-1] if len(lines) >= 2 else lines
        if lines:
            tags = re.findall(r"#[^\s#]+", lines[-1])
            if "#어흥AI" not in tags or "#어흥역사교실" not in tags:
                errs.append(f"역사 캡션 마지막 줄에는 '#어흥AI #어흥역사교실'이 모두 포함되어야 합니다 (현재: {lines[-1]}).")
    else:
        raw_lines = [ln for ln in caption.splitlines() if ln.strip()]
        if not (4 <= len(raw_lines) <= 6):
            errs.append(f"캡션은 4~6줄이어야 합니다 (현재 {len(raw_lines)}줄).")
        elif raw_lines[0] != first_line_for_track(track):
            errs.append(f"1줄 고정 문구가 다릅니다: {raw_lines[0]}")
        body_lines = raw_lines[:-1] if len(raw_lines) >= 2 else raw_lines
        if len(raw_lines) >= 3:
            q = raw_lines[-2]
            hits = [w for w in PARTISAN_Q_BANNED if w in q]
            if hits:
                errs.append(f"질문 줄에 정치적 찬반/편향 표현 {hits} 이 포함되었습니다.")
        if len(raw_lines) >= 4:
            tags = re.findall(r"#[^\s#]+", raw_lines[-1])
            if "#어흥AI" not in tags or len(tags) != 2:
                errs.append(f"마지막 줄 해시태그는 '#어흥AI' 포함 정확히 2개여야 합니다 (현재: {raw_lines[-1]}).")

    # ㅎㅎ 위치 검사: 첫 본문 줄 또는 마지막 본문 줄에만 허용
    if hh_count == 1 and len(body_lines) >= 3:
        in_first = "ㅎㅎ" in body_lines[0]
        in_last = "ㅎㅎ" in body_lines[-1]
        if not (in_first or in_last):
            errs.append("'ㅎㅎ'는 첫 줄이나 마지막 본문 줄에만 쓸 수 있습니다.")

    # 어미 2종류 이상 섞기 검사 (~요·~습니다·~다·~죠)
    endings = classify_sentence_endings(body_lines)
    if len(endings) < 2:
        errs.append(f"어미를 ~요·~습니다·~다·~죠 중 최소 2종류 이상 섞어 쓰세요 (현재: {sorted(endings) or '없음'}).")

    # factcheck.json / brief.json 사실(숫자·연도) 일치 검사 (제공된 경우)
    if factcheck_data is not None or brief_data is not None:
        ref_compact = _build_factcheck_ref_compact(brief_data=brief_data, factcheck_data=factcheck_data)
        if ref_compact:
            for ln in body_lines:
                for m in CAPTION_NUM_RE.finditer(ln):
                    tok = m.group(0).strip()
                    bare = re.sub(r"[^0-9.]", "", tok)
                    if not bare or (tok == bare and len(bare) == 1):
                        continue
                    if bare not in ref_compact:
                        errs.append(f"캡션 수치 '{tok}' 가 brief/factcheck 근거에 없습니다.")
                        break

    return errs


class _GeminiCaptionLLM:
    def __init__(self, model: str = "gemini-4-hydrogen", usage_recorder=None, profile: str = None):
        from google import genai
        if not os.environ.get("GEMINI_API_KEY"):
            raise RuntimeError("GEMINI_API_KEY 가 비어 있습니다.")
        self.client = genai.Client()
        self.model = model
        self.usage_recorder = usage_recorder
        self.profile = profile

    def generate_json(self, system: str, prompt: str, schema: dict, stage: str = "caption") -> dict:
        import gemini_usage as gu

        stage_cfg = gu.get_stage_config(stage, default_model=self.model, profile=self.profile)
        model_name = stage_cfg.get("model") or self.model
        gen_cfg = gu.build_generation_config(stage_cfg)

        kwargs = dict(
            model=model_name,
            system_instruction=system,
            input=prompt,
            response_format={"type": "text", "mime_type": "application/json", "schema": schema},
            store=False,
        )
        if gen_cfg:
            kwargs["generation_config"] = gen_cfg

        last_exc = None
        for attempt in range(1, 4):
            try:
                res = self.client.interactions.create(**kwargs)
                if self.usage_recorder is not None:
                    self.usage_recorder.record(
                        stage,
                        model_name,
                        res,
                        thinking_level=stage_cfg.get("thinking_level"),
                        max_output_tokens=stage_cfg.get("max_output_tokens"),
                    )
                return json.loads(res.output_text or "{}")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                time.sleep((20 if "429" in str(exc) else 5) * attempt)
        raise RuntimeError(f"캡션 생성 Gemini 호출 실패: {last_exc}")


def generate_caption(
    card_data: dict,
    llm,
    max_attempts: int = 2,
    factcheck_data: dict = None,
) -> str:
    """캡션을 생성하고 말투·사실 규칙을 검증합니다. 실패하면 캡션만 최대 1회 다시 씁니다 (총 max_attempts=2)."""
    track = card_data["track"]
    items = card_data.get("items") or []
    multi_news_rule = (
        f"브리프에 뉴스가 {len(items)}건 있습니다. core_line 에는 반드시 서로 다른 뉴스 2건 이상을 담으세요 (1번 뉴스 하나만 쓰기 금지)."
        if len(items) >= 2
        else "브리프 핵심 내용을 자연스럽게 요약하세요."
    )
    feedback: List[str] = []
    last_cap = ""
    for _ in range(1, max_attempts + 1):
        prompt_lines = [
            f"트랙: {TRACK_LABELS.get(track, track)} / 날짜: {card_data.get('date', '')}",
            "아래 브리프를 바탕으로 X·스레드 게시용 캡션 요소를 작성하세요 (총 4~5줄).",
            "쉼표(,)는 하나도 쓰지 말고, 어미는 ~요·~습니다·~다·~죠 중 최소 2종류를 섞어 쓰세요.",
            multi_news_rule,
            "",
            json.dumps({"cover_line": card_data.get("cover_line", ""), "items": items}, ensure_ascii=False, indent=2),
        ]
        if feedback:
            prompt_lines += ["", "직전 결과가 아래 규칙을 어겼습니다. 고쳐서 1회 다시 작성하세요:"]
            prompt_lines += [f"- {e}" for e in feedback]
        res = llm.generate_json(CAPTION_SYSTEM, "\n".join(prompt_lines), CAPTION_SCHEMA)
        cap = assemble_caption(track, res.get("core_line", ""), res.get("question_line", ""), res.get("topic_tag", ""))
        last_cap = cap
        errs = validate_caption(cap, track, factcheck_data=factcheck_data, brief_data=card_data)
        if not errs:
            return cap
        feedback = errs
    raise RuntimeError(f"캡션 검증 실패: {feedback} (마지막 캡션: {last_cap})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="X 게시용 캡션(caption.txt) 생성")
    ap.add_argument("--card-json", required=True, help="brief.json 경로")
    ap.add_argument("--factcheck-json", default="", help="factcheck.json 경로 (선택)")
    ap.add_argument("--out", required=True, help="저장할 caption.txt 경로")
    ap.add_argument("--model", default="", help="Gemini 모델 (기본 env GEMINI_MODEL 또는 gemini-4-hydrogen)")
    ap.add_argument("--usage-json", default="", help="단계별 토큰 사용량을 누적 기록할 usage.json 경로")
    ap.add_argument("--profile", default="", help="비용 프로파일 (기본 A, 시험용 B)")
    ap.add_argument("--reuse", action="store_true", help="이미 생성된 caption.txt 가 있으면 Gemini 를 호출하지 않고 재사용")
    args = ap.parse_args(argv)

    if args.reuse and os.path.exists(args.out):
        print(f"[caption] --reuse: 기존 파일 재사용 (Gemini 호출 0회) -> {args.out}")
        return 0

    with open(args.card_json, encoding="utf-8") as f:
        card_data = json.load(f)

    fc_data = None
    fc_path = args.factcheck_json.strip() or re.sub(r"\.json$", ".factcheck.json", args.card_json)
    if os.path.exists(fc_path):
        with open(fc_path, encoding="utf-8") as f:
            fc_data = json.load(f)

    import gemini_usage as gu

    profile = args.profile.strip() or None
    usage_rec = gu.UsageRecorder(date_str=card_data.get("date", ""), track=card_data.get("track", ""), profile=profile)
    model = args.model.strip() or os.environ.get("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen"
    llm = _GeminiCaptionLLM(model, usage_recorder=usage_rec, profile=profile)
    caption = generate_caption(card_data, llm, factcheck_data=fc_data)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(caption + "\n")
    if args.usage_json.strip():
        usage_rec.save_merge(args.usage_json.strip())
    print(f"[caption] 저장 완료: {args.out} (X 가중치 길이 {x_weighted_len(caption)}/{X_WEIGHTED_MAX})")
    print(caption)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"[caption][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
