#!/usr/bin/env python3
"""
오늘의 카드 문구(Card Brief) 생성기 — 트랙 공용 (world: 세계 정세 / it: IT·AI)

※ 이 파일은 두 저장소에 똑같이 들어 있습니다. 한쪽을 고치면 다른 쪽도 같이 고쳐 출력 형식을 맞추세요.
   - starjw2010-cloud/worldwide-morning-briefing  (--track world)
   - starjw2010-cloud/ai-tech-weekly-briefing      (--track it)

수집 결과(raw cache JSON)를 읽어 Gemini가 카드 문구 초안을 직접 쓰고,
  ① 심층 팩트체크(항목별로 원문 기사 대조 + 숫자·날짜·고유명사 재확인, 확인 안 되는 항목은 제외)
  ② 한국어 맞춤법 검사(hunspell-ko 사전 검사 + Gemini 교열 패스, 교열이 숫자·영문 표기를 바꾸면 되돌림)
  ③ 규칙 검증
을 통과한 결과만 card_brief/<track>/YYYY-MM-DD.json 으로 저장합니다. (드라이브 업로드는 scripts/drive_client.py,
카드 이미지는 scripts/make_cards.py 담당) 팩트체크 근거는 card_brief/<track>/YYYY-MM-DD.factcheck.json 에 남깁니다.

출력 형식 (카드 이미지 단계·후속 파이프라인이 읽는 계약, 두 트랙 동일):
{
  "date": "YYYY-MM-DD",
  "track": "world" | "it",
  "items": [
    {
      "title": "한 줄, 공백 포함 20자 이내",
      "summary": "첫째 줄(40자 이내)\\n둘째 줄(40자 이내)",
      "source_name": "언론사명",
      "source_url": "https://..."
    }
  ]
}

검증 규칙 (하나라도 어기면 사유를 Gemini에 돌려주고 재작성, 최대 CARD_MAX_ATTEMPTS 회):
  - items 3~4개, 같은 기사 중복 금지 (팩트체크 탈락으로 마지막 시도까지 3개를 못 채우면 2개 허용)
  - title: 1줄, 1~20자 (공백 포함, NFC 기준 글자 수)
  - summary: 정확히 2줄, 각 1~40자
  - source_name / source_url: Gemini가 만들지 않고, 수집된 후보 기사에서 그대로 가져옴
  - 베끼기 금지: 원문 헤드라인과 공백 제거 후 CARD_COPY_THRESHOLD(기본 12)자 이상 연속 일치하면 불합격
  - 팩트체크: verdict 가 unverified 이거나 확인 불가(unverifiable) 항목이 남은 카드는 제외하고,
              제외된 기사는 다음 시도에서 다시 고르지 못하게 함
  - world 트랙: 편향·단정·감정 표현 금지어(WORLD_BANNED_EXPRESSIONS)가 있으면 불합격
                + 교열 패스에서 중립성 점검(한쪽 입장 편들기·단정 표현을 사실 서술로 수정)

환경 변수:
  GEMINI_API_KEY        (필수, secret)
  GEMINI_MODEL          (선택, 기본 gemini-4-hydrogen)
  CARD_USE_SEARCH       (선택, 기본 1) 1이면 Google 검색 그라운딩으로 기사 맥락을 확인한 뒤 요약
  CARD_FACTCHECK        (선택, 기본 1) 0이면 팩트체크 단계를 건너뜀 (권장하지 않음)
  CARD_MAX_ATTEMPTS     (선택, 기본 3)
  CARD_COPY_THRESHOLD   (선택, 기본 12)
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata

KST = datetime.timezone(datetime.timedelta(hours=9))

TRACKS = ("world", "it")
TITLE_MAX = 20
LINE_MAX = 40
MIN_ITEMS = 3
MIN_ITEMS_AFTER_FACTCHECK = 2
MAX_ITEMS = 4

# 세계 정세 트랙에서 쓰지 않는 표현 (감정·평가·단정). 부분 문자열로 검사합니다.
WORLD_BANNED_EXPRESSIONS = [
    "!", "충격", "경악", "폭탄", "발칵", "망언", "굴욕", "참사", "대참사", "역대급", "초유의",
    "결국", "드디어", "마침내", "어처구니", "황당", "막말", "폭주", "도발적", "오만",
    "반드시", "확실시", "틀림없", "할 것이다", "될 것이다", "뻔하다", "자명하다",
]

ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "candidate_id": {"type": "string", "description": "선택한 후보 기사 ID (예: C3)"},
        "title": {"type": "string", "description": "카드 제목. 한 줄, 공백 포함 20자 이내"},
        "summary_line1": {"type": "string", "description": "요약 첫째 줄. 공백 포함 40자 이내"},
        "summary_line2": {"type": "string", "description": "요약 둘째 줄. 공백 포함 40자 이내"},
    },
    "required": ["candidate_id", "title", "summary_line1", "summary_line2"],
}

WRITE_SCHEMA = {
    "type": "object",
    "properties": {
        "cover_line": {"type": "string", "description": "표지 카드용 오늘의 한 줄 요약 (한 줄, 공백 포함 24자 이내, 따옴표·이모지·느낌표 금지)"},
        "items": {"type": "array", "minItems": MIN_ITEMS, "maxItems": MAX_ITEMS, "items": ITEM_SCHEMA},
    },
    "required": ["cover_line", "items"],
}

FACTCHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidate_id": {"type": "string", "description": "검증 대상 후보 기사 ID"},
                    "verdict": {
                        "type": "string",
                        "enum": ["verified", "corrected", "unverified"],
                        "description": "verified=원문·검색과 일치, corrected=오류 수정 후 확인됨, unverified=원문·검색으로 확인 불가(제외)",
                    },
                    "title": {"type": "string", "description": "검증·수정된 제목 (20자 이내)"},
                    "summary_line1": {"type": "string", "description": "검증·수정된 요약 1줄 (40자 이내)"},
                    "summary_line2": {"type": "string", "description": "검증·수정된 요약 2줄 (40자 이내)"},
                    "checks": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "원문 대조로 확인한 숫자·날짜·고유명사 근거",
                    },
                    "issues": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "불일치하거나 확인되지 않은 사항 (없으면 빈 배열)",
                    },
                },
                "required": ["candidate_id", "verdict", "title", "summary_line1", "summary_line2", "checks", "issues"],
            },
        },
    },
    "required": ["results"],
}

PROOF_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "minItems": MIN_ITEMS_AFTER_FACTCHECK, "maxItems": MAX_ITEMS, "items": ITEM_SCHEMA},
        "corrections": {
            "type": "array",
            "description": "고친 내용 목록. 고칠 것이 없으면 빈 배열",
            "items": {
                "type": "object",
                "properties": {
                    "before": {"type": "string"},
                    "after": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["before", "after", "reason"],
            },
        },
    },
    "required": ["items", "corrections"],
}

_COMMON_WRITER_RULES = f"""규칙:
1. 기사 문장이나 헤드라인을 그대로 옮기지 말고, 내용을 이해한 뒤 당신의 문장으로 새로 요약합니다.
   헤드라인의 어구를 길게(10자 이상) 그대로 이어 쓰지 마세요.
2. title: 한 줄, 공백 포함 {TITLE_MAX}자 이내. 핵심을 짧게. 따옴표·이모지·해시태그 금지.
3. summary_line1, summary_line2: 각각 공백 포함 {LINE_MAX}자 이내의 완결된 한 줄. 간결한 뉴스체(~했다)를 씁니다.
4. 사실은 후보 기사와 검색으로 확인한 내용 범위에서만 씁니다. 추측·과장·수치 창작 금지.
5. 서로 다른 분야의 기사를 고르고, 같은 사건을 두 번 고르지 마세요.
6. candidate_id 는 반드시 후보 목록에 있는 ID 그대로 씁니다.
7. 영어 기사도 한국어로 요약합니다. 제품·모델·기업명은 널리 쓰는 표기를 따릅니다."""

WRITER_SYSTEM = {
    "world": f"""당신은 중립적인 한국어 국제·경제 뉴스 카드뉴스 에디터입니다.
후보 기사 목록에서 오늘 아침 독자에게 가장 중요한 세계 정세 기사 {MIN_ITEMS}~{MAX_ITEMS}개를 골라 카드 문구를 씁니다.

{_COMMON_WRITER_RULES}

중립성 규칙 (세계 정세 트랙):
8. 사실 위주로 씁니다. 누가, 무엇을, 언제 했는지/발표했는지를 중심으로 서술합니다.
9. 어느 한쪽 국가·정당·인물의 입장을 편들거나 평가하지 않습니다. 주장은 '~측은 ~라고 밝혔다'처럼 주체를 밝혀 전달하고,
   쟁점이 있으면 가능한 한 양측 입장을 함께 적거나 '쟁점'이라고만 씁니다.
10. 단정하지 않습니다. 결과를 예언하지 말고, 전망은 출처가 있을 때만 '~라는 관측이 나온다', '~가능성이 거론된다'처럼 씁니다.
11. 감정·평가어(충격, 굴욕, 망언, 참사, 역대급 등)와 느낌표를 쓰지 않습니다.
12. summary_line1 은 무슨 일이 있었는지, summary_line2 는 배경·일정·수치·각 측 입장 같은 맥락을 씁니다.""",
    "it": f"""당신은 한국어 IT·AI 뉴스 카드뉴스 에디터입니다.
후보 기사 목록에서 오늘 아침 독자에게 가장 중요한 IT·AI 기사 {MIN_ITEMS}~{MAX_ITEMS}개를 골라 카드 문구를 씁니다.

{_COMMON_WRITER_RULES}
8. summary_line1 은 무슨 일이 있었는지(발표·출시·투자·규제 등), summary_line2 는 업계에 갖는 의미나 맥락을 씁니다.
9. 홍보 문구처럼 과장하지 말고(혁명적, 압도적 등 금지) 확인된 사양·수치·일정 위주로 씁니다.""",
}

_COMMON_PROOF_RULES = f"""규칙:
1. 의미와 사실은 바꾸지 않습니다. 고유명사(인명·기업명·지명·약어)는 표준 표기일 때 그대로 둡니다.
2. 고친 뒤에도 title 은 공백 포함 {TITLE_MAX}자 이내, 각 summary 줄은 {LINE_MAX}자 이내여야 합니다.
3. candidate_id 와 항목 순서는 바꾸지 않습니다.
4. '사전 미등재 단어' 목록은 자동 사전 검사기가 의심한 단어입니다. 실제 오류일 때만 고치고,
   고유명사나 정상 표기이면 그대로 둡니다.
5. 고친 내용은 corrections 에 before/after/reason 으로 남깁니다. 고칠 것이 없으면 빈 배열입니다."""

PROOF_SYSTEM = {
    "world": f"""당신은 한국어 교열 기자이자 공정성 담당 데스크입니다. 카드 문구의 맞춤법, 띄어쓰기, 문장부호,
외래어 표기를 국립국어원 표준 규범에 맞게 고치고, 중립성을 점검합니다.

{_COMMON_PROOF_RULES}
6. 중립성: 한쪽 입장을 편들거나 평가하는 표현, 결과를 단정하는 표현('~할 것', '확실시' 등),
   감정·평가어, 느낌표가 있으면 사실 서술로 고칩니다. 주장은 주체를 밝혀 '~측은 ~라고 밝혔다' 형태로 바꿉니다.
   중립성 수정도 corrections 에 reason='중립성' 으로 남깁니다.""",
    "it": f"""당신은 한국어 교열 기자입니다. 카드 문구의 맞춤법, 띄어쓰기, 문장부호, 외래어 표기를
국립국어원 표준 규범에 맞게 고칩니다.

{_COMMON_PROOF_RULES}
6. 과장된 홍보성 표현은 담백한 사실 서술로 고치고 corrections 에 남깁니다.""",
}

FACTCHECK_SYSTEM = f"""당신은 뉴스 데스크의 심층 팩트체커입니다.
카드 문구 초안의 각 항목을 원문 기사(헤드라인·언론사·발행시각) 및 Google 검색 결과와 꼼꼼히 대조하여 검증합니다.

검증 항목:
1. 숫자·비율·금액·단위가 원문 보도와 정확히 일치하는지 확인합니다.
2. 날짜·시점(어제/오늘/분기/연도/일정)이 기준일과 어긋나지 않는지 확인합니다.
3. 고유명사(인명·기업명·국가·기관·모델명·법안명)의 표기와 소속·직함이 정확한지 확인합니다.
4. 인과관계나 주체가 원문보다 과장·왜곡되지 않았는지 확인합니다.

판정 기준 (verdict):
- verified: 원문 기사 및 검색으로 숫자·날짜·고유명사·핵심 사실이 모두 확인됨.
- corrected: 일부 오류(숫자·날짜·고유명사·표현)를 원문 근거에 맞게 고쳐서 확인됨. 고친 뒤에도 title 은 {TITLE_MAX}자 이내, summary 각 줄은 {LINE_MAX}자 이내, 헤드라인 베끼기 금지 규칙을 지켜야 합니다.
- unverified: 원문·검색으로 사실 여부를 확인할 수 없거나, 보도와 정면으로 어긋나 수정해도 신뢰하기 어려움 → 이 항목은 최종 카드에서 제외합니다.

규칙:
- 모든 입력 항목에 대해 빠짐없이 candidate_id 그대로 results 에 반환합니다.
- checks 에는 실제로 대조·확인한 숫자/날짜/고유명사 근거를 간단히 적습니다.
- issues 에는 불일치·미확인 사유를 적습니다 (없으면 빈 배열).
- 확인되지 않은 사실을 추측해서 채워 넣지 마세요."""


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", (s or "").strip())


def char_len(s: str) -> int:
    return len(nfc(s))


# --------------------------------------------------------------------------------------
# 후보 기사 (두 저장소의 raw cache 형식을 모두 지원)
#   deep_dives[].articles[], quick_radar[].article, global_tech_feeds[] (IT 트랙)
# --------------------------------------------------------------------------------------
def build_candidates(raw: dict) -> list:
    cands = []
    seen_links = set()

    def add(art, category):
        if not art or not art.get("title") or not art.get("link"):
            return
        if art["link"] in seen_links:
            return
        seen_links.add(art["link"])
        cands.append(
            {
                "id": f"C{len(cands) + 1}",
                "category": category,
                "headline": nfc(art["title"]),
                "source_name": nfc(art.get("source") or ""),
                "source_url": art["link"],
                "published_kst": art.get("pub_kst", ""),
            }
        )

    for d in raw.get("deep_dives", []):
        for art in d.get("articles", []):
            add(art, d.get("domain", ""))
    for r in raw.get("quick_radar", []):
        add(r.get("article"), r.get("tag", ""))
    for g in raw.get("global_tech_feeds", []) or []:
        add(g, "글로벌 테크 피드")
    return cands


# --------------------------------------------------------------------------------------
# 검증
# --------------------------------------------------------------------------------------
def _compact(s: str) -> str:
    return re.sub(r"[\s\"'“”‘’·…,.!?()\[\]<>《》「」-]", "", nfc(s)).lower()


def longest_common_substring(a: str, b: str) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def validate_items(items: list, cand_by_id: dict, copy_threshold: int, track: str = "world",
                   min_items: int = MIN_ITEMS) -> list:
    errors = []
    if not isinstance(items, list) or not (min_items <= len(items) <= MAX_ITEMS):
        return [f"items 는 {min_items}~{MAX_ITEMS}개여야 합니다 (현재 {len(items) if isinstance(items, list) else '없음'}개)."]
    used = set()
    for idx, it in enumerate(items, 1):
        tag = f"{idx}번 항목"
        cid = (it.get("candidate_id") or "").strip()
        if cid not in cand_by_id:
            errors.append(f"{tag}: candidate_id '{cid}' 는 후보 목록에 없습니다.")
            continue
        if cid in used:
            errors.append(f"{tag}: 같은 기사({cid})를 두 번 골랐습니다.")
        used.add(cid)

        title = nfc(it.get("title"))
        lines = [nfc(it.get("summary_line1")), nfc(it.get("summary_line2"))]
        if not title or "\n" in title:
            errors.append(f"{tag}: title 은 비어 있지 않은 한 줄이어야 합니다.")
        elif char_len(title) > TITLE_MAX:
            errors.append(f"{tag}: title '{title}' 이 {char_len(title)}자입니다 ({TITLE_MAX}자 이내로 줄이세요).")
        for n, line in enumerate(lines, 1):
            if not line or "\n" in line:
                errors.append(f"{tag}: summary {n}번째 줄은 비어 있지 않은 한 줄이어야 합니다.")
            elif char_len(line) > LINE_MAX:
                errors.append(f"{tag}: summary {n}번째 줄 '{line}' 이 {char_len(line)}자입니다 ({LINE_MAX}자 이내로 줄이세요).")

        headline = _compact(cand_by_id[cid]["headline"])
        for label, text in (("title", title), ("summary 1번째 줄", lines[0]), ("summary 2번째 줄", lines[1])):
            overlap = longest_common_substring(_compact(text), headline)
            if overlap >= copy_threshold:
                errors.append(
                    f"{tag}: {label} 가 원문 헤드라인과 {overlap}자 연속 일치합니다. 헤드라인을 베끼지 말고 새로 쓰세요."
                )

        if track == "world":
            joined = " ".join([title] + lines)
            hits = [w for w in WORLD_BANNED_EXPRESSIONS if w in joined]
            if hits:
                errors.append(
                    f"{tag}: 중립성 위반 표현 {hits} 이(가) 있습니다. 감정·평가·단정 표현 없이 사실 위주로 다시 쓰세요."
                )
    return errors


# --------------------------------------------------------------------------------------
# 맞춤법 사전 검사 (hunspell-ko)
# --------------------------------------------------------------------------------------
def hunspell_suspects(texts: list) -> list:
    if not shutil.which("hunspell"):
        print("[spell][WARN] hunspell 이 설치되어 있지 않아 사전 검사를 건너뜁니다 (Gemini 교열만 수행).", file=sys.stderr)
        return []
    joined = "\n".join(nfc(t) for t in texts)
    try:
        out = subprocess.run(
            ["hunspell", "-d", "ko_KR", "-l"],
            input=joined,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[spell][WARN] hunspell 실행 실패: {exc}", file=sys.stderr)
        return []
    if out.returncode != 0 and not out.stdout:
        print(f"[spell][WARN] hunspell 오류: {out.stderr.strip()}", file=sys.stderr)
        return []
    words = []
    for w in out.stdout.split():
        w = w.strip()
        # 영문 약어/숫자는 제외 (OPEC, AI, 3분기 등)
        if not w or re.fullmatch(r"[A-Za-z0-9.%+\-]+", w):
            continue
        if w not in words:
            words.append(w)
    return words


def item_texts(items: list) -> list:
    out = []
    for it in items:
        out += [it.get("title", ""), it.get("summary_line1", ""), it.get("summary_line2", "")]
    return out


# --------------------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------------------
class GeminiClient:
    """google-genai SDK (Interactions API) 래퍼. 테스트에서는 같은 인터페이스의 가짜 객체로 대체합니다."""

    def __init__(self, model: str, usage_recorder=None, profile: str = None):
        from google import genai  # 런타임에만 필요 (GitHub Actions 에서 pip 설치)

        if not os.environ.get("GEMINI_API_KEY"):
            raise RuntimeError("GEMINI_API_KEY 가 비어 있습니다. GitHub Actions secret 을 확인하세요.")
        self.client = genai.Client()
        self.model = model
        self.usage_recorder = usage_recorder
        self.profile = profile

    def generate_json(self, system: str, prompt: str, schema: dict, use_search: bool, stage: str = "card_text") -> dict:
        import gemini_usage as gu

        stage_cfg = gu.get_stage_config(stage, default_model=self.model, profile=self.profile)
        model_name = stage_cfg.get("model") or self.model
        gen_cfg = gu.build_generation_config(stage_cfg)

        kwargs = dict(
            model=model_name,
            input=prompt,
            system_instruction=system,
            response_format={"type": "text", "mime_type": "application/json", "schema": schema},
            store=False,
        )
        if gen_cfg:
            kwargs["generation_config"] = gen_cfg
        if use_search:
            kwargs["tools"] = [{"type": "google_search"}]
        last_exc = None
        for attempt in range(1, 4):
            try:
                interaction = self.client.interactions.create(**kwargs)
                if self.usage_recorder is not None:
                    self.usage_recorder.record(
                        stage,
                        model_name,
                        interaction,
                        thinking_level=stage_cfg.get("thinking_level"),
                        max_output_tokens=stage_cfg.get("max_output_tokens"),
                    )
                text = interaction.output_text or ""
                return json.loads(text)
            except Exception as exc:  # noqa: BLE001 - API/파싱 오류 모두 재시도
                last_exc = exc
                wait = (20 if "429" in str(exc) else 5) * attempt
                print(f"[gemini][WARN] 호출 실패 ({attempt}/3): {exc} → {wait}s 후 재시도", file=sys.stderr)
                time.sleep(wait)
        raise RuntimeError(f"Gemini 호출이 3회 연속 실패했습니다: {last_exc}")


def _call_llm_json(llm, system: str, prompt: str, schema: dict, use_search: bool, stage: str) -> dict:
    """stage 파라미터를 지원하는 클라이언트에는 stage 를 전달하고, 기존 테스트 mock 과도 호환합니다."""
    if isinstance(llm, GeminiClient):
        return llm.generate_json(system, prompt, schema, use_search, stage=stage)
    try:
        return llm.generate_json(system, prompt, schema, use_search, stage=stage)
    except TypeError:
        return llm.generate_json(system, prompt, schema, use_search)


def candidates_block(cands: list) -> str:
    rows = []
    for c in cands:
        rows.append(
            f"- {c['id']} | 분야: {c['category']} | 헤드라인: {c['headline']} | 출처: {c['source_name']} | 시각: {c['published_kst']}"
        )
    return "\n".join(rows)


def write_prompt(date_str: str, cands: list, feedback: list) -> str:
    p = [
        f"오늘은 {date_str} (KST) 입니다. 아래는 오늘 아침 자동 수집된 후보 기사입니다.",
        "가능하면 최근 24시간 안의 기사를 고르세요. 필요하면 Google 검색으로 기사 내용을 확인한 뒤, 카드 문구를 JSON 으로 작성하세요.",
        "",
        candidates_block(cands),
    ]
    if feedback:
        p += ["", "직전 작성본이 아래 검증에서 떨어졌습니다. 모두 고쳐서 다시 작성하세요:"]
        p += [f"- {e}" for e in feedback]
    return "\n".join(p)


def factcheck_prompt(date_str: str, items: list, cand_by_id: dict) -> str:
    payload = []
    for it in items:
        cid = it.get("candidate_id", "")
        c = cand_by_id.get(cid, {})
        payload.append(
            {
                "candidate_id": cid,
                "draft": {
                    "title": it.get("title", ""),
                    "summary_line1": it.get("summary_line1", ""),
                    "summary_line2": it.get("summary_line2", ""),
                },
                "source_article": {
                    "category": c.get("category", ""),
                    "headline": c.get("headline", ""),
                    "source_name": c.get("source_name", ""),
                    "source_url": c.get("source_url", ""),
                    "published_kst": c.get("published_kst", ""),
                },
            }
        )
    return "\n".join(
        [
            f"기준일: {date_str} (KST)",
            "아래 카드 문구 초안을 원문 기사 및 Google 검색으로 심층 팩트체크하세요.",
            "숫자·날짜·고유명사·주체가 원문과 다르면 corrected 로 고치고, 확인이 안 되는 항목은 반드시 unverified 로 표시하세요.",
            "",
            json.dumps({"items": payload}, ensure_ascii=False, indent=2),
        ]
    )


def proof_prompt(items: list, suspects: list) -> str:
    return "\n".join(
        [
            "다음 카드 문구를 교열하세요.",
            "",
            json.dumps({"items": items}, ensure_ascii=False, indent=2),
            "",
            "사전 미등재 단어(자동 검사기 의심 목록): " + (", ".join(suspects) if suspects else "(없음)"),
        ]
    )


def _extract_numbers(it: dict) -> list:
    joined = " ".join([it.get("title", ""), it.get("summary_line1", ""), it.get("summary_line2", "")])
    return re.findall(r"\d+(?:[.,]\d+)?", joined)


# --------------------------------------------------------------------------------------
# 파이프라인
# --------------------------------------------------------------------------------------
def generate_card_brief(raw: dict, date_str: str, llm, track: str = "world", use_search: bool = True,
                        factcheck: bool = True, max_attempts: int = 3, copy_threshold: int = 12,
                        log=print, factcheck_report: list = None) -> dict:
    if track not in TRACKS:
        raise ValueError(f"track 은 {TRACKS} 중 하나여야 합니다: {track}")
    all_cands = build_candidates(raw)
    if len(all_cands) < MIN_ITEMS:
        raise RuntimeError(f"후보 기사가 {len(all_cands)}건뿐이라 카드 {MIN_ITEMS}개를 만들 수 없습니다.")
    cand_by_id = {c["id"]: c for c in all_cands}

    feedback = []
    excluded_ids = set()
    for attempt in range(1, max_attempts + 1):
        cands = [c for c in all_cands if c["id"] not in excluded_ids]
        if len(cands) < MIN_ITEMS_AFTER_FACTCHECK:
            raise RuntimeError(f"팩트체크 제외 후 남은 후보 기사가 {len(cands)}건뿐입니다.")
        log(f"[card:{track}] 작성 시도 {attempt}/{max_attempts} (후보 {len(cands)}건)")
        draft = _call_llm_json(llm, WRITER_SYSTEM[track], write_prompt(date_str, cands, feedback), WRITE_SCHEMA, use_search, "news_select")
        items = draft.get("items", [])

        pre_errors = validate_items(items, cand_by_id, copy_threshold, track)
        if pre_errors and any("candidate_id" in e or "items 는" in e for e in pre_errors):
            feedback = pre_errors
            log("[card] 초안 구조 오류 → 재작성: " + " / ".join(pre_errors))
            continue

        # 1) 심층 팩트체크 (원문 대조 · 숫자/날짜/고유명사 재확인 · 미확인 항목 제외)
        min_allowed = MIN_ITEMS
        if factcheck:
            log(f"[factcheck:{track}] {len(items)}건 원문 대조·수치·고유명사 검증 시작")
            fc = _call_llm_json(llm, FACTCHECK_SYSTEM, factcheck_prompt(date_str, items, cand_by_id), FACTCHECK_SCHEMA, use_search, "factcheck")
            fc_by_id = {r.get("candidate_id"): r for r in (fc.get("results") or []) if isinstance(r, dict)}
            kept = []
            dropped_msgs = []
            for it in items:
                cid = it["candidate_id"]
                res = fc_by_id.get(cid)
                if not res:
                    log(f"[factcheck][WARN] {cid} 판정 누락 → 제외")
                    excluded_ids.add(cid)
                    dropped_msgs.append(f"{cid}: 팩트체크 응답 누락")
                    continue
                verdict = res.get("verdict")
                checks = res.get("checks") or []
                issues = res.get("issues") or []
                if factcheck_report is not None:
                    factcheck_report.append({
                        "attempt": attempt,
                        "candidate_id": cid,
                        "headline": cand_by_id[cid]["headline"],
                        "verdict": verdict,
                        "checks": checks,
                        "issues": issues,
                    })
                if verdict == "unverified":
                    reason = "; ".join(issues) or "원문 확인 불가"
                    log(f"[factcheck] 제외({cid}): {reason}")
                    excluded_ids.add(cid)
                    dropped_msgs.append(f"{cid} 제외({reason})")
                    continue
                if verdict == "corrected":
                    log(f"[factcheck] 수정({cid}): {'; '.join(issues) or '원문 대조 보정'}")
                    kept.append({
                        "candidate_id": cid,
                        "title": res.get("title") or it["title"],
                        "summary_line1": res.get("summary_line1") or it["summary_line1"],
                        "summary_line2": res.get("summary_line2") or it["summary_line2"],
                    })
                else:
                    log(f"[factcheck] 통과({cid}): {', '.join(checks[:3]) or '확인 완료'}")
                    kept.append(it)

            if len(kept) < MIN_ITEMS:
                if attempt < max_attempts:
                    feedback = [
                        f"팩트체크에서 미확인 항목이 제외되어 {len(kept)}건만 남았습니다: " + ", ".join(dropped_msgs),
                        "제외된 기사 대신 사실 확인이 명확한 다른 후보 기사를 골라 3~4건으로 다시 작성하세요.",
                    ]
                    log("[factcheck] 유효 항목 부족 → 다른 기사로 재작성")
                    continue
                if len(kept) < MIN_ITEMS_AFTER_FACTCHECK:
                    feedback = [f"팩트체크 통과 항목이 {len(kept)}건뿐입니다: " + ", ".join(dropped_msgs)]
                    continue
                min_allowed = MIN_ITEMS_AFTER_FACTCHECK
                log(f"[factcheck] 마지막 시도: 검증 통과 {len(kept)}건으로 진행합니다.")
            items = kept

        # 2) 한국어 맞춤법 검사 (hunspell-ko + Gemini 교열)
        suspects = hunspell_suspects(item_texts(items))
        log(f"[spell] hunspell-ko 의심 단어: {suspects or '없음'}")
        proofed = _call_llm_json(llm, PROOF_SYSTEM[track], proof_prompt(items, suspects), PROOF_SCHEMA, False, "card_text")
        p_items = proofed.get("items", [])
        for c in proofed.get("corrections", []) or []:
            log(f"[spell] 교정: '{c.get('before')}' → '{c.get('after')}' ({c.get('reason')})")
        # 교열 패스가 항목/기사 선택을 바꿨다면 교열 결과를 버리고 팩트체크 결과를 유지
        if [i.get("candidate_id") for i in p_items] != [i.get("candidate_id") for i in items]:
            log("[spell][WARN] 교열 결과가 항목 구성을 바꿔 무시합니다.")
            p_items = items
        else:
            # 교열이 검증된 숫자를 바꿨다면 해당 항목만 팩트체크 결과로 되돌림
            for idx, (orig, edited) in enumerate(zip(items, p_items)):
                if _extract_numbers(orig) != _extract_numbers(edited):
                    log(f"[spell][WARN] {orig['candidate_id']} 교열이 숫자를 변경({_extract_numbers(orig)} → {_extract_numbers(edited)})해 팩트체크 문구를 유지합니다.")
                    p_items[idx] = orig

        errors = validate_items(p_items, cand_by_id, copy_threshold, track, min_items=min_allowed)
        if errors:
            feedback = errors
            log("[card] 검증 실패 → 재작성: " + " / ".join(errors))
            continue

        remaining = hunspell_suspects(item_texts(p_items))
        if remaining:
            log(f"[spell] 교열 후에도 사전에 없는 단어(고유명사 등으로 판단되어 유지): {remaining}")

        cover_line = nfc(draft.get("cover_line")) or nfc(p_items[0]["title"])
        if len(cover_line) > 28 or "\n" in cover_line:
            cover_line = nfc(p_items[0]["title"])

        return {
            "date": date_str,
            "track": track,
            "cover_line": cover_line,
            "items": [
                {
                    "title": nfc(it["title"]),
                    "summary": nfc(it["summary_line1"]) + "\n" + nfc(it["summary_line2"]),
                    "source_name": cand_by_id[it["candidate_id"]]["source_name"],
                    "source_url": cand_by_id[it["candidate_id"]]["source_url"],
                    "url": cand_by_id[it["candidate_id"]]["source_url"],
                }
                for it in p_items
            ],
        }
    raise RuntimeError(f"{max_attempts}회 시도했지만 검증을 통과하지 못했습니다. 마지막 사유: {feedback}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="오늘의 카드 문구 JSON 생성")
    ap.add_argument("--track", required=True, choices=TRACKS)
    ap.add_argument("--raw", required=True, help="수집 결과 raw cache JSON 경로")
    ap.add_argument("--date", default=datetime.datetime.now(KST).strftime("%Y-%m-%d"), help="YYYY-MM-DD (기본: 오늘 KST)")
    ap.add_argument("--out-dir", default="card_brief", help="출력 루트 (실제 파일: <out-dir>/<track>/<date>.json)")
    ap.add_argument("--usage-json", default="", help="단계별 토큰 사용량을 누적 기록할 usage.json 경로")
    ap.add_argument("--profile", default="", help="비용 프로파일 (기본 A, 시험용 B)")
    ap.add_argument("--reuse", action="store_true", help="이미 생성된 출력 JSON 이 있으면 Gemini 를 호출하지 않고 재사용")
    args = ap.parse_args(argv)

    out_dir = os.path.join(args.out_dir, args.track)
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{args.date}.json")

    if args.reuse and os.path.exists(out_path):
        print(f"[card:{args.track}] --reuse: 기존 파일 재사용 (Gemini 호출 0회) -> {out_path}")
        gh_out = os.environ.get("GITHUB_OUTPUT")
        if gh_out:
            with open(gh_out, "a", encoding="utf-8") as f:
                f.write(f"path={out_path}\n")
        return 0

    with open(args.raw, encoding="utf-8") as f:
        raw = json.load(f)

    import gemini_usage as gu

    profile = args.profile.strip() or None
    usage_rec = gu.UsageRecorder(date_str=args.date, track=args.track, profile=profile)
    llm = GeminiClient(
        os.environ.get("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen",
        usage_recorder=usage_rec,
        profile=profile,
    )
    fc_report = []
    card = generate_card_brief(
        raw,
        args.date,
        llm,
        track=args.track,
        use_search=os.environ.get("CARD_USE_SEARCH", "1").strip() != "0",
        factcheck=os.environ.get("CARD_FACTCHECK", "1").strip() != "0",
        max_attempts=int(os.environ.get("CARD_MAX_ATTEMPTS", "3")),
        copy_threshold=int(os.environ.get("CARD_COPY_THRESHOLD", "12")),
        factcheck_report=fc_report,
    )

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(card, f, ensure_ascii=False, indent=2)
        f.write("\n")
    if fc_report:
        fc_path = os.path.join(out_dir, f"{args.date}.factcheck.json")
        with open(fc_path, "w", encoding="utf-8") as f:
            json.dump({"date": args.date, "track": args.track, "results": fc_report}, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"[factcheck] 리포트 저장: {fc_path}")
    usage_path = args.usage_json.strip() or os.path.join(out_dir, f"{args.date}.usage.json")
    usage_rec.save_merge(usage_path)
    print(f"[usage] 토큰 사용량 기록: {usage_path}")
    print(f"[card] 저장 완료: {out_path}")
    print(json.dumps(card, ensure_ascii=False, indent=2))

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"path={out_path}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"[card][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
