#!/usr/bin/env python3
"""
IT·AI 트랙 전용 4컷 만화 파이프라인 (주인공: 어흥이)

하루 핵심 IT·AI 이슈 1건을 4컷 만화 2장(01.jpg: 1~2컷 / 02.jpg: 3~4컷)으로 생성합니다.
  1) brief.json 상위 1건 + factcheck.json 근거로 4컷 시나리오 생성 (말풍선 15~20자 이내)
  2) 시나리오를 factcheck.json 과 재대조해 사실과 다른 대사·수치 수정
  3) assets/eoheung_character.jpg 참고 이미지를 함께 전달해 어흥이 얼굴·줄무늬·안경 일관성 유지
  4) 밝은 컬러 웹툰 톤 + 컷 테두리/제목 띠 남색(#0E1A2B)·주황(#F28C28) 브랜드 통일 + 타사 로고 금지(이름 배지·일반 아이콘)
  5) 생성 후 Gemini OCR 글자 검사(최대 2회 재생성, 실패 시 needs_review)
  6) 02.jpg 하단에 정확한 숫자·날짜·출처가 담긴 사실 확인 캡션 바 + 고정 브랜드 바(어흥 AI + X/Threads) 합성
"""
import difflib
import io
import json
import os
from typing import Dict, List, Optional, Tuple

from PIL import Image

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_CHARACTER_IMAGE = os.path.join(REPO_ROOT, "assets", "eoheung_character.jpg")

SPEECH_MAX = 20
HEADING_MAX = 22
CAPTION_MAX = 28

PANEL_SCHEMA = {
    "type": "object",
    "properties": {
        "panel_no": {"type": "integer", "description": "컷 번호 (1~4)"},
        "heading": {"type": "string", "description": "컷 상단 소제목 (예: '1. 새 AI 동료 등장', 공백 포함 20자 이내)"},
        "scene": {"type": "string", "description": "장면 묘사 (어흥이와 보조 로봇/직장인 행동, 타사 로고·실존 인물 얼굴 금지)"},
        "speech": {"type": "string", "description": "어흥이 말풍선 대사 (쉬운 말투, 반드시 공백 포함 15~20자 이내)"},
        "caption": {"type": "string", "description": "컷 하단 한 줄 요약 (공백 포함 24자 이내)"},
    },
    "required": ["panel_no", "heading", "scene", "speech", "caption"],
}

COMIC_SCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "main_title": {"type": "string", "description": "만화 상단 메인 제목 (공백 포함 20자 이내)"},
        "subtitle": {"type": "string", "description": "제목 아래 주황/남색 부제 띠 문구 (공백 포함 28자 이내)"},
        "panels": {"type": "array", "minItems": 4, "maxItems": 4, "items": PANEL_SCHEMA},
        "fact_footer": {
            "type": "string",
            "description": "02.jpg 하단 사실 확인 캡션 1줄: 정확한 숫자·날짜·출처를 압축해 명시 (공백 포함 55자 이내)",
        },
    },
    "required": ["main_title", "subtitle", "panels", "fact_footer"],
}

COMIC_FACTCHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "corrected": {"type": "boolean", "description": "사실과 어긋난 부분을 수정했으면 true"},
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "before": {"type": "string"},
                    "after": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["target", "before", "after", "reason"],
            },
        },
        "script": COMIC_SCRIPT_SCHEMA,
    },
    "required": ["corrected", "corrections", "script"],
}

COMIC_OCR_SCHEMA = {
    "type": "object",
    "properties": {
        "main_title": {"type": "string", "description": "상단 메인 제목 그대로"},
        "subtitle": {"type": "string", "description": "제목 아래 부제 띠 문구 그대로"},
        "panels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string", "description": "컷 상단 소제목 그대로"},
                    "speech": {"type": "string", "description": "말풍선 대사 그대로"},
                    "caption": {"type": "string", "description": "컷 하단 요약 문구 그대로"},
                },
                "required": ["heading", "speech", "caption"],
            },
        },
    },
    "required": ["main_title", "subtitle", "panels"],
}

COMIC_WRITER_SYSTEM = f"""당신은 IT·AI 뉴스를 쉬운 4컷 만화로 풀어내는 한국어 스토리보드 작가입니다.
주인공은 안경을 쓴 친근한 주황 호랑이 '어흥이'입니다.

규칙:
1. 오늘의 핵심 IT·AI 뉴스 1건을 기승전결 4컷으로 알기 쉽게 구성합니다.
2. 말풍선 대사(speech)는 반드시 공백 포함 {SPEECH_MAX}자 이내의 짧고 쉬운 한 문장으로 씁니다 (글자 깨짐 방지).
3. 컷 상단 소제목(heading)은 '1. ...' ~ '4. ...' 형식으로 공백 포함 20자 이내, 컷 하단 요약(caption)은 공백 포함 24자 이내로 씁니다.
4. 장면 묘사(scene)에서 어흥이가 해설하고, 보조 캐릭터는 이름표를 단 귀여운 로봇이나 평범한 직장인으로만 설정합니다.
   실존 인물의 얼굴과 타사 공식 로고는 절대 넣지 말고, 회사명은 텍스트 이름 배지나 일반 아이콘(칩·클라우드·문서 등)으로 표현합니다.
5. 팩트체크에서 확인된 사실만 씁니다. 확인되지 않은 숫자·일정·기능을 지어내지 마세요.
6. fact_footer 에는 02.jpg 하단에 따로 표기할 정확한 숫자·날짜·출처를 한 줄(55자 이내)로 정리합니다.
   예: '사실 확인: 2026.12.10 보도 · 핵심 수치/내용 · 출처 전자신문'"""

COMIC_FACTCHECK_SYSTEM = f"""당신은 IT·AI 4컷 만화의 팩트체크 데스크입니다.
작성된 4컷 만화 시나리오(제목·부제·컷별 소제목·말풍선·하단 캡션·fact_footer)를
제공된 브리프(brief.json) 및 팩트체크 근거(factcheck.json)와 대조합니다.

규칙:
1. 숫자, 날짜, 기업/제품명, 인과관계가 팩트체크 근거와 조금이라도 다르거나 과장돼 있으면 사실에 맞게 고칩니다.
2. 고친 뒤에도 말풍선(speech)은 반드시 공백 포함 {SPEECH_MAX}자 이내, 소제목 20자 이내, 캡션 24자 이내, fact_footer 55자 이내를 지킵니다.
3. fact_footer 에 정확한 날짜·핵심 숫자·언론사 출처가 빠짐없이 들어 있는지 확인하고 보완합니다.
4. 고친 내용이 있으면 corrected=true 와 corrections 목록에 남기고, 모두 정확하면 corrected=false 로 원본 script 를 그대로 반환합니다."""

COMIC_OCR_SYSTEM = """당신은 4컷 만화 카드 이미지 속 한국어 글자를 검수하는 정밀 OCR 판독기입니다.
이미지에 실제로 그려진 글자를 오타·중복 글자·누락까지 절대 임의로 고치지 말고 눈에 보이는 그대로 옮겨 적으세요.
상단 메인 제목(페이지 번호 '(1/2)' 등 제외), 부제 띠, 그리고 위 컷과 아래 컷 순서대로 각 컷의 소제목(heading)·말풍선(speech)·하단 캡션(caption)을 JSON 으로 반환하세요."""


def load_character_reference_bytes(path: str = DEFAULT_CHARACTER_IMAGE, max_side: int = 768) -> bytes:
    """어흥이 참고 이미지를 API 전송에 적합한 크기(768px JPEG)로 변환해 바이트로 반환합니다."""
    if not path or not os.path.exists(path):
        raise FileNotFoundError(f"어흥이 캐릭터 참고 이미지가 없습니다: {path}")
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90)
        return buf.getvalue()


def _validate_comic_script(script: dict) -> List[str]:
    errs = []
    panels = script.get("panels") or []
    if len(panels) != 4:
        return [f"panels 는 정확히 4개여야 합니다 (현재 {len(panels)}개)."]
    for idx, p in enumerate(panels, 1):
        sp = (p.get("speech") or "").strip()
        hd = (p.get("heading") or "").strip()
        cp = (p.get("caption") or "").strip()
        if not sp or len(sp) > SPEECH_MAX:
            errs.append(f"{idx}컷 speech '{sp}' 는 1~{SPEECH_MAX}자여야 합니다 (현재 {len(sp)}자).")
        if not hd or len(hd) > HEADING_MAX:
            errs.append(f"{idx}컷 heading '{hd}' 는 1~{HEADING_MAX}자여야 합니다 (현재 {len(hd)}자).")
        if not cp or len(cp) > CAPTION_MAX:
            errs.append(f"{idx}컷 caption '{cp}' 는 1~{CAPTION_MAX}자여야 합니다 (현재 {len(cp)}자).")
    if not (script.get("fact_footer") or "").strip():
        errs.append("fact_footer 가 비어 있습니다.")
    return errs


def build_it_comic_script(
    card_data: dict,
    factcheck_data: Optional[dict],
    llm,
    log=print,
) -> Tuple[dict, dict]:
    """오늘의 1위 IT·AI 이슈로 4컷 만화 시나리오를 작성하고 factcheck.json 과 대조·보정합니다."""
    items = card_data.get("items") or []
    if not items:
        raise ValueError("만화로 만들 IT·AI 기사가 없습니다.")
    top_item = items[0]
    date_str = card_data["date"]
    fc_entries = (factcheck_data or {}).get("results") or []

    feedback: List[str] = []
    script: dict = {}
    for attempt in range(1, 3):
        prompt_lines = [
            f"기준일: {date_str} (KST)",
            "아래 IT·AI 핵심 기사 1건을 어흥이 주인공 4컷 만화 시나리오로 작성하세요.",
            "",
            json.dumps({"top_item": top_item, "factcheck_evidence": fc_entries[:6]}, ensure_ascii=False, indent=2),
        ]
        if feedback:
            prompt_lines += ["", "직전 시나리오가 아래 기준을 어겼습니다. 모두 고쳐 다시 작성하세요:"]
            prompt_lines += [f"- {e}" for e in feedback]
        log(f"[comic] 4컷 시나리오 작성 시도 {attempt}/2 (주제: {top_item['title']})")
        script = llm.generate_json(COMIC_WRITER_SYSTEM, "\n".join(prompt_lines), COMIC_SCRIPT_SCHEMA)
        errs = _validate_comic_script(script)
        if not errs:
            break
        feedback = errs
        log("[comic][WARN] 시나리오 길이/구조 보완 필요: " + " / ".join(errs))

    # 시나리오 팩트체크 대조 패스
    log("[comic] 시나리오 vs factcheck.json 사실 대조 시작")
    fc_prompt = "\n".join([
        f"기준일: {date_str} (KST)",
        "아래 4컷 만화 시나리오가 브리프 및 팩트체크 근거와 일치하는지 대조하고, 사실과 다른 대사·수치·날짜가 있으면 고치세요.",
        "",
        json.dumps(
            {"script": script, "brief_item": top_item, "factcheck_evidence": fc_entries[:6]},
            ensure_ascii=False,
            indent=2,
        ),
    ])
    checked = llm.generate_json(COMIC_FACTCHECK_SYSTEM, fc_prompt, COMIC_FACTCHECK_SCHEMA)
    final_script = checked.get("script") or script
    # 팩트체크 수정 후에도 말풍선 길이 초과 시 안전하게 원본 또는 절단 방지 확인
    if _validate_comic_script(final_script):
        log("[comic][WARN] 팩트체크 수정본이 길이 규칙을 벗어나 핵심 필드만 안전 보정합니다.")
        for p in final_script.get("panels") or []:
            if len((p.get("speech") or "").strip()) > SPEECH_MAX:
                p["speech"] = p["speech"].strip()[:SPEECH_MAX]
    corrections = checked.get("corrections") or []
    for c in corrections:
        log(f"[comic][factcheck] 수정({c.get('target')}): '{c.get('before')}' → '{c.get('after')}' ({c.get('reason')})")

    report = {
        "topic": top_item["title"],
        "source_name": top_item.get("source_name", ""),
        "corrected": bool(checked.get("corrected")),
        "corrections": corrections,
        "fact_footer": final_script.get("fact_footer", ""),
    }
    return final_script, report


def build_comic_page_prompt(
    script: dict,
    date_str: str,
    page_num: int,
    exact_korean_instruction: str,
    retry_feedback: Optional[List[dict]] = None,
) -> str:
    """4컷 만화의 1페이지(1~2컷) 또는 2페이지(3~4컷) 이미지 프롬프트를 만듭니다."""
    panels = script["panels"][0:2] if page_num == 1 else script["panels"][2:4]
    date_dot = date_str.replace("-", ".")
    bottom_margin = (
        "아래쪽 약 13%(약 140px 이상)은 비워 둔 깨끗한 단색 여백으로 남기세요 (후처리 코드가 사실 확인 캡션과 브랜드 바를 합성합니다)."
        if page_num == 2
        else "아래쪽 약 9%(약 90px 이상)은 비워 둔 깨끗한 단색 여백으로 남기세요 (후처리 코드가 하단 브랜드 바를 합성합니다)."
    )

    lines = [
        exact_korean_instruction,
        "",
        "형식: 세로형 4:5 IT·AI 4컷 인포그래픽 웹툰 카드뉴스 (한 장에 위·아래 2컷 배치).",
        "그림체와 색감:",
        "- 컷 안쪽은 밝고 친근한 컬러 웹툰/인포그래픽 만화 스타일 (깨끗한 선화, 따뜻한 밝은 배경).",
        "- 브랜드 통일 요소: 상단 제목 띠, 컷 번호 배지, 컷 테두리 포인트는 반드시 남색(#0E1A2B)과 주황색(#F28C28)을 중심으로 통일하세요.",
        "- 주인공 캐릭터(필수): 함께 첨부한 참고 이미지의 주황 호랑이 캐릭터 '어흥이'(둥근 검은 테 안경, 이마·볼의 짙은 갈색 줄무늬, 밝은 아이보리 볼과 귀 안쪽, 친근한 표정)를 얼굴·줄무늬·안경까지 동일하게 유지해 해설 주인공으로 그리세요.",
        "- 보조 캐릭터: 이름표를 단 귀여운 미니 로봇 또는 평범한 직장인 캐릭터만 사용하세요. 실존 인물의 얼굴은 절대 그리지 마세요.",
        "- 타사 브랜드 로고 금지: 특정 기업 로고 대신 깔끔한 영문/한글 이름 배지나 일반 아이콘(반도체 칩, 구름, 문서, 그래프 등)으로 표현하세요.",
        "",
        "상단 헤더 구성:",
        f"- 상단 왼쪽 작은 라벨: 'IT·AI 4컷 브리핑 · {date_dot}'",
        f"- 상단 오른쪽 페이지 배지: '{page_num} / 2' (남색 #0E1A2B 둥근 배지에 흰 글씨)",
        f"- 큰 메인 제목 (굵은 남색 #0E1A2B 고딕체): {script['main_title']}",
        f"- 제목 바로 아래 주황(#F28C28) 또는 남색(#0E1A2B) 둥근 부제 띠 (흰 글씨): {script['subtitle']}",
        "",
        "위·아래 2개 만화 컷 구성 (각 컷은 남색 #0E1A2B 테두리 박스, 상단 소제목 띠 + 중앙 만화 장면과 말풍선 + 하단 한 줄 요약 캡션):",
    ]

    for pos, p in enumerate(panels, 1):
        slot = "위쪽 컷" if pos == 1 else "아래쪽 컷"
        lines += [
            f"[{slot} — 컷 {p['panel_no']}]",
            f"  - 컷 상단 소제목 띠: {p['heading']}",
            f"  - 만화 장면 묘사: {p['scene']}",
            f"  - 말풍선 대사 (딱 1개, 크고 또렷한 검은 고딕체): {p['speech']}",
            f"  - 컷 하단 한 줄 캡션: {p['caption']}",
        ]

    lines += [
        "",
        "필수 제약 (반드시 지키세요):",
        f"- {bottom_margin}",
        "- 로고, 계정명(@아이디), 출처, 기준일, 워터마크는 절대 그리지 마세요 (후처리 코드가 합성합니다).",
        "- 위 지정 문구 외의 불필요한 글자, 깨진 영어, 임의의 숫자를 말풍선이나 배경에 넣지 마세요.",
        "- 모든 한국어 글자(제목·부제·컷 소제목·말풍선·하단 캡션)는 줄바꿈 시 글자 중복이나 오타 없이 또박또박 정확히 쓰세요.",
    ]

    if retry_feedback:
        lines += ["", "직전 생성 이미지에서 아래 글자 오류가 발견됐습니다. 이번에는 한 글자도 틀리지 않게 다시 그리세요:"]
        for d in retry_feedback:
            lines.append(f"- {d['field']}: 기대 '{d['expected']}' / 직전 오독 '{d['ocr']}' ({d['detail']})")

    return "\n".join(lines)


def compare_comic_page_text(script: dict, page_num: int, ocr: dict, normalize_fn) -> dict:
    """만화 한 페이지(제목·부제 + 2개 컷의 소제목/말풍선/캡션)를 한 글자 단위로 비교합니다."""
    panels = script["panels"][0:2] if page_num == 1 else script["panels"][2:4]
    ocr_panels = ocr.get("panels") or []

    checks = [
        ("main_title", script.get("main_title", ""), ocr.get("main_title", "")),
        ("subtitle", script.get("subtitle", ""), ocr.get("subtitle", "")),
    ]
    for idx, p in enumerate(panels):
        op = ocr_panels[idx] if idx < len(ocr_panels) and isinstance(ocr_panels[idx], dict) else {}
        pno = p["panel_no"]
        checks.append((f"panel{pno}.heading", p.get("heading", ""), op.get("heading", "")))
        checks.append((f"panel{pno}.speech", p.get("speech", ""), op.get("speech", "")))
        checks.append((f"panel{pno}.caption", p.get("caption", ""), op.get("caption", "")))

    diffs = []
    for field, exp_raw, ocr_raw in checks:
        exp_norm = normalize_fn(exp_raw)
        ocr_norm = normalize_fn(ocr_raw)
        if exp_norm != ocr_norm:
            sm = difflib.SequenceMatcher(None, exp_norm, ocr_norm)
            parts = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "equal":
                    continue
                parts.append(f"{tag}: 기대 '{exp_norm[i1:i2]}' vs 실제 '{ocr_norm[j1:j2]}'")
            diffs.append({
                "field": field,
                "expected": exp_raw,
                "ocr": ocr_raw,
                "detail": "; ".join(parts[:5]),
            })
    return {"passed": len(diffs) == 0, "diffs": diffs}
