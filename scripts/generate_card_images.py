#!/usr/bin/env python3
"""
카드뉴스 이미지 생성기 + 글자 검사(Eval) + 고정 요소 합성 — 트랙 공용 (world / it)

※ 이 파일은 두 저장소에 똑같이 들어 있습니다. 한쪽을 고치면 다른 쪽도 같이 고쳐 형식을 맞추세요.
   - starjw2010-cloud/worldwide-morning-briefing  (world)
   - starjw2010-cloud/ai-tech-weekly-briefing      (it)

카드 구성:
  - 01.jpg (표지 1장): 오늘의 한 줄 + 큰 평면 에디토리얼 일러스트 + "세계 정세 브리핑 · 날짜" (IT: "IT·AI 브리핑 · 날짜")
  - 02.jpg~ (뉴스 2~3장): 한 장에 뉴스 1건. 위 55~60% 일러스트 + 아래 제목 1줄 + 핵심 2줄
  - 총 장수 상한은 CARD_MAX_IMAGES (기본 4 = 표지 1 + 뉴스 3, 테스트 시 3 = 표지 1 + 뉴스 2)

일러스트 규칙:
  - 남색 #0E1A2B, 주황 #F28C28 중심의 평면 에디토리얼 일러스트 (모든 카드 동일 스타일)
  - 실존 인물 얼굴·실제 회사 로고 금지 (국기·지도·건물·사물·상징으로 표현), 일러스트 안 글자 금지

글자 검사 (Eval):
  - 생성된 이미지를 Gemini 텍스트 모델로 읽어 브리프 JSON 문구와 한 글자 단위로 비교
  - 다르면 최대 2회 재생성, 그래도 다르면 needs_review=true 표시 후 factcheck.json 에 기록

하단 고정 요소 (Pillow 합성):
  - 왼쪽: "어흥 AI" + X 로고 @jwka2026 + Threads 로고 @jee.sol_2023 (assets/ 공식 브랜드 로고, 단색, 글자 높이 맞춤)
  - 오른쪽 2줄: "*발표·보도 기준 · YYYY.MM.DD 기준" / "출처: 언론사명 종합"
  - 가운데 워터마크: "@jwka2026" (불투명도 6%, 추후 CARD_WATERMARK_LOGO 지정 시 로고 PNG 사용)
"""
import argparse
import base64
import difflib
import io
import json
import os
import re
import sys
import time
import unicodedata
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

DEFAULT_IMAGE_MODEL = "gemini-nano-banana-2.1"
DEFAULT_EVAL_MODEL = "gemini-4-hydrogen"
DEFAULT_IMAGE_SIZE = "2K"
DEFAULT_ASPECT_RATIO = "4:5"
DEFAULT_MAX_CARDS = 4  # 표지 1 + 뉴스 3 (IT news4 모드: 표지 없이 뉴스 최대 4장)
DEFAULT_MAX_REGEN = 1  # 불일치 시 최대 1회 재생성 (총 2회 시도)
DEFAULT_IT_CARD_MODE = "news4"  # news4(뉴스별 최대 4장, 기본) | comic(기존 4컷 만화 2장, 롤백용)
VALID_IT_CARD_MODES = ("news4", "comic")

IT_NEWS4_OCR_INSTRUCTION = (
    "이 IT·AI 뉴스 카드 이미지에서 상단 왼쪽 헤더(header), 위쪽 그림 안 어흥이 말풍선(speech), "
    "아래쪽 제목 1줄(title), 핵심 요약 2줄(body)을 오타·줄바꿈 중복 글자까지 고치지 말고 그대로 읽고, "
    "그 외 그림 안에 적힌 모든 글자는 extra_texts 에, 실제 기업/앱의 공식 로고·앱 아이콘 모양이 보이면 "
    "real_logos_detected 에 빠짐없이 JSON 으로 적어 주세요."
)

BRAND_NAME = "어흥 AI"
X_HANDLE = "@jwka2026"
THREADS_HANDLE = "@jee.sol_2023"
WATERMARK_TEXT = "@jwka2026"
WATERMARK_OPACITY = 0.06  # 5~7% 중앙값

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_X_LOGO = os.path.join(REPO_ROOT, "assets", "x-logo.png")
DEFAULT_THREADS_LOGO = os.path.join(REPO_ROOT, "assets", "threads-logo.png")
DEFAULT_WATERMARK_LOGO = os.path.join(REPO_ROOT, "assets", "eoheung_logo.png")

EXACT_KOREAN_INSTRUCTION = (
    "카드 안의 한국어 글자는 아래 문구 그대로, 한 글자도 바꾸지 말고 "
    "또박또박 꾹꾹 눌러서 정확하게 써 주세요."
)

ILLUSTRATION_STYLE_GUIDE = (
    "일러스트 스타일(모든 카드 통일): 남색(#0E1A2B)과 주황색(#F28C28)을 중심으로 하고 "
    "따뜻한 오프화이트(#F7F7F5)·연한 슬레이트 보조색만 절제해 쓰는 현대적 평면 에디토리얼 일러스트(flat editorial vector illustration). "
    "실존 인물의 얼굴과 실제 회사·브랜드 로고는 절대 그리지 말고, 국기·지도·건물·사물·기하학 상징으로만 표현하세요. "
    "일러스트 그림 안에는 어떤 글자·숫자·약어·라벨도 넣지 마세요."
)

TRACK_BADGE = {
    "world": "세계 정세 브리핑",
    "it": "IT·AI 브리핑",
}

FONT_CANDIDATES_BOLD = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_CANDIDATES_REGULAR = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]

OCR_SCHEMA = {
    "type": "object",
    "properties": {
        "header": {"type": "string", "description": "카드 상단 헤더 문구 그대로"},
        "title": {"type": "string", "description": "표지의 '오늘의 한 줄' 또는 뉴스 카드의 제목 문구 그대로"},
        "body": {"type": "string", "description": "뉴스 카드 본문(핵심 2줄) 그대로. 표지 카드면 빈 문자열"},
    },
    "required": ["header", "title", "body"],
}

OCR_SYSTEM = """당신은 카드뉴스 이미지 속 한국어 글자를 검수하는 정밀 OCR 판독기입니다.
이미지에 실제로 그려진 글자를 오타, 중복 글자(예: 줄바꿈에서 같은 글자가 두 번 찍힌 경우),
누락, 띄어쓰기까지 절대 임의로 고치지 말고 눈에 보이는 그대로 정확히 옮겨 적으세요.
상단 오른쪽 페이지 번호('1 / 3' 등)는 제외하고, 상단 왼쪽 헤더·제목(표지는 오늘의 한 줄)·본문만 각각 JSON 필드에 넣으세요."""


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", (s or "").strip())


def normalize_for_char_compare(s: str) -> str:
    """한 글자 단위 비교용 정규화.
    공백·줄바꿈과 줄 시작 불릿(•, ·, -, *)만 제거하고, 모든 한글·영문·숫자·문장부호는 그대로 유지합니다.
    (줄바꿈에서 같은 글자가 중복된 '제기했고 러\\n러 외무부' 같은 오류를 정확히 검출합니다.)
    """
    lines = _nfc(s).splitlines()
    cleaned = []
    for ln in lines:
        ln = re.sub(r"^\s*[•·▪▸\-*]\s*", "", ln)
        cleaned.append(ln)
    joined = "".join(cleaned)
    return re.sub(r"\s+", "", joined)


CONSECUTIVE_WORD_REPEAT_RE = re.compile(r"([가-힣A-Za-z0-9]{2,})(?:[\s,·/]+)\1(?![가-힣A-Za-z0-9])")


def detect_consecutive_word_repeats(text: str) -> List[str]:
    """같은 낱말이 연달아 두 번 나오는 오타(예: '항복과 항복과')를 탐지합니다."""
    if not text:
        return []
    found: List[str] = []
    for m in CONSECUTIVE_WORD_REPEAT_RE.finditer(_nfc(text)):
        phrase = f"{m.group(1)} {m.group(1)}"
        if phrase not in found:
            found.append(phrase)
    return found


def compare_card_text(expected: Dict[str, str], ocr: Dict[str, str]) -> dict:
    """기대 문구와 OCR 판독 문구를 한 글자 단위로 비교 + 연속 중복 낱말 오타를 검사합니다."""
    diffs = []
    for field in ("title", "body"):
        exp_raw = _nfc(expected.get(field, ""))
        if not exp_raw:
            continue
        ocr_raw = _nfc(ocr.get(field, ""))
        repeats = detect_consecutive_word_repeats(ocr_raw)
        if repeats and not detect_consecutive_word_repeats(exp_raw):
            diffs.append({
                "field": field,
                "expected": exp_raw,
                "ocr": ocr_raw,
                "detail": f"같은 낱말 반복 오타 감지({', '.join(repeats)})",
            })
            continue
        exp_norm = normalize_for_char_compare(exp_raw)
        ocr_norm = normalize_for_char_compare(ocr_raw)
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
                "detail": "; ".join(parts[:6]),
            })
    return {"passed": len(diffs) == 0, "diffs": diffs}


def plan_cards(card_data: dict, max_cards: int = DEFAULT_MAX_CARDS) -> List[dict]:
    """표지 1장 + 뉴스 2~3장(한 장당 뉴스 1건)으로 구성을 만듭니다.
    max_cards 로 총 장수 상한을 조절합니다 (예: max_cards=3 -> 표지 1 + 뉴스 2).
    """
    items = card_data.get("items") or []
    if not items:
        raise ValueError("카드에 넣을 뉴스 항목이 없습니다.")
    cap = max(2, min(4, int(max_cards)))
    news_limit = min(len(items), cap - 1)
    selected = list(items[:news_limit])
    cover_line = _nfc(card_data.get("cover_line")) or _nfc(selected[0]["title"])

    pages: List[dict] = [
        {"kind": "cover", "cover_line": cover_line, "items": selected},
    ]
    for it in selected:
        pages.append({"kind": "news", "item": it, "items": [it]})
    return pages


def format_sources_line(page_items: List[dict], all_items: Optional[List[dict]] = None) -> str:
    """하단 오른쪽 둘째 줄 '출처: 언론사명 종합' 문자열을 만듭니다."""
    names: List[str] = []
    for it in page_items:
        name = (it.get("source_name") or "").strip()
        if name and name not in names:
            names.append(name)
    if not names and all_items:
        for it in all_items:
            name = (it.get("source_name") or "").strip()
            if name and name not in names:
                names.append(name)
    if not names:
        return "출처: 주요 언론사 종합"
    return f"출처: {'·'.join(names[:3])} 종합"


def format_single_source_line(item: dict) -> str:
    """IT 뉴스별 카드 하단 오른쪽 둘째 줄 '출처: 언론사명' 문자열을 만듭니다 (해당 카드 언론사만 표기)."""
    name = (item.get("source_name") or "").strip() if isinstance(item, dict) else ""
    if not name:
        return "출처: 주요 언론사"
    return f"출처: {name}"


def build_card_prompt(
    track: str,
    date_str: str,
    page_num: int,
    total_pages: int,
    page_spec: dict,
    retry_feedback: Optional[List[dict]] = None,
) -> str:
    badge = TRACK_BADGE.get(track, TRACK_BADGE["world"])
    date_dot = date_str.replace("-", ".")
    header_text = f"{badge} · {date_dot}"

    lines = [
        EXACT_KOREAN_INSTRUCTION,
        "",
        ILLUSTRATION_STYLE_GUIDE,
        "비율: 4:5 세로형 SNS 카드뉴스 (모바일에서도 글자가 또렷하게 읽히는 깔끔한 산세리프 고딕체).",
        "",
        "상단 헤더:",
        f"- 상단 왼쪽: '{header_text}'",
        f"- 상단 오른쪽: '{page_num} / {total_pages}' 페이지 번호 (남색 #0E1A2B 둥근 배지에 흰 글씨)",
        "",
    ]

    if page_spec["kind"] == "cover":
        topics = ", ".join(it["title"] for it in page_spec["items"])
        lines += [
            "레이아웃 (표지 카드):",
            "- 상단~중앙 65% 영역: 오늘 주요 이슈를 상징하는 크고 인상적인 평면 에디토리얼 일러스트 1점 (남색 #0E1A2B + 주황 #F28C28 중심, 실존 인물 얼굴·회사 로고·그림 속 글자 금지).",
            f"  (일러스트 주제 힌트: {topics})",
            "- 일러스트 아래 본문 영역: 아래 '오늘의 한 줄'을 크고 굵은 남색(#0E1A2B) 고딕체로 정중앙 또는 좌측 정렬 배치.",
            f"  오늘의 한 줄: {page_spec['cover_line']}",
        ]
    else:
        it = page_spec["item"]
        summary_lines = [ln.strip() for ln in (it.get("summary") or "").splitlines() if ln.strip()]
        summary_block = "\n".join(f"    {ln}" for ln in summary_lines)
        lines += [
            "레이아웃 (뉴스 카드 — 1장 1건):",
            "- 위쪽 55~60% 영역: 아래 뉴스 내용을 직관적으로 상징하는 평면 에디토리얼 일러스트 1점 (남색 #0E1A2B + 주황 #F28C28 중심, 국기·지도·건물·사물·상징만 사용, 실존 인물 얼굴·실제 회사 로고·일러스트 안 글자 절대 금지).",
            "- 아래쪽 텍스트 영역 (깨끗한 밝은 배경 위에 높은 대비로 배치):",
            f"  제목 (굵은 1줄): {it['title']}",
            "  핵심 요약 (또렷한 2줄):",
            summary_block,
        ]

    lines += [
        "",
        "필수 제약 (반드시 지키세요):",
        "- 아래쪽 약 90px(이미지 전체 높이의 하단 약 8% 영역)은 완전히 비워 둔 깨끗한 단색 여백으로 남기세요.",
        "- 로고, 계정명(@아이디), 출처, 기준일, 워터마크는 절대 그리지 마세요 (후처리 코드가 합성합니다).",
        "- 위 문구에 없는 추가 글자, 영문 장식, 숫자 라벨을 넣지 마세요.",
        "- 줄바꿈 위치에서 같은 글자가 두 번 반복되거나 오타가 나지 않도록 글자 간격과 크기를 여유 있게 잡으세요.",
    ]

    if retry_feedback:
        lines += ["", "직전 생성 이미지에서 아래 글자 오류가 발견됐습니다. 이번에는 한 글자도 틀리지 않게 다시 그리세요:"]
        for d in retry_feedback:
            lines.append(f"- {d['field']}: 기대 '{d['expected']}' / 직전 오독 '{d['ocr']}' ({d['detail']})")

    return "\n".join(lines)


def _load_font(candidates: List[str], size: int) -> ImageFont.FreeTypeFont:
    for path in candidates:
        if os.path.exists(path):
            if path.endswith(".ttc"):
                for idx in range(5):
                    try:
                        f = ImageFont.truetype(path, size=size, index=idx)
                        if "KR" in " ".join(f.getname()):
                            return f
                    except Exception:
                        break
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_tinted_icon(
    path: Optional[str],
    target_h: int,
    rgba_color: Tuple[int, int, int, int],
    trim: bool = False,
) -> Optional[Image.Image]:
    if not path or not os.path.exists(path):
        return None
    src = Image.open(path).convert("RGBA")
    if trim:
        bbox = src.getbbox()
        if bbox:
            src = src.crop(bbox)
    alpha = src.split()[3]
    scale = target_h / max(1, src.height)
    target_w = max(1, int(round(src.width * scale)))
    alpha = alpha.resize((target_w, target_h), Image.Resampling.LANCZOS)
    r, g, b, a_target = rgba_color
    if a_target < 255:
        alpha = alpha.point(lambda px: int(round(px * (a_target / 255.0))))
    return Image.merge(
        "RGBA",
        (
            Image.new("L", (target_w, target_h), r),
            Image.new("L", (target_w, target_h), g),
            Image.new("L", (target_w, target_h), b),
            alpha,
        ),
    )


def _avg_luminance(img: Image.Image, box: Tuple[int, int, int, int]) -> float:
    crop = img.crop(box).convert("L")
    hist = crop.histogram()
    total = sum(hist) or 1
    return sum(i * c for i, c in enumerate(hist)) / total


def _edge_bg_color(img: Image.Image) -> Tuple[int, int, int]:
    """이미지 네 모서리의 중앙값 색상으로 여백 배경색을 자연스럽게 맞춥니다."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    pts = [(2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3), (w // 2, 2)]
    samples = [rgb.getpixel((max(0, min(w - 1, x)), max(0, min(h - 1, y)))) for x, y in pts]
    return tuple(sorted(c[i] for c in samples)[len(samples) // 2] for i in range(3))


def apply_fixed_overlay(
    img: Image.Image,
    date_str: str,
    sources_line: str,
    watermark_logo_path: Optional[str] = None,
    watermark_opacity: float = WATERMARK_OPACITY,
    x_logo_path: str = DEFAULT_X_LOGO,
    threads_logo_path: str = DEFAULT_THREADS_LOGO,
    fact_caption: Optional[str] = None,
    page_badge: Optional[str] = None,
) -> Image.Image:
    """원본 이미지를 상단 92%에 비율 유지로 축소 배치하고 하단 8%에 고정 바를 합성합니다 (겹침 0%).
    화면 중앙 워터마크는 넣지 않고, 하단 바 왼쪽 '어흥 AI' 앞에 불투명 소형 로고(assets/eoheung_logo.png)를 배치합니다.
    page_badge(예: '1 / 4')가 지정되면 상단 오른쪽 모서리에 남색 둥근 페이지 배지를 합성합니다.
    """
    _ = watermark_opacity, fact_caption  # 하위 호환 시그니처 유지
    src = img.convert("RGBA")
    w, h = src.size

    bar_h = max(84, int(round(h * 0.08)))
    bar_top = h - bar_h  # 상단 92% 전용 콘텐츠 영역
    pad_x = max(24, int(round(w * 0.04)))

    bg_rgb = _edge_bg_color(src)
    base = Image.new("RGBA", (w, h), (*bg_rgb, 255))

    # 원본 이미지를 상단 92%(w x bar_top) 안에 비율 유지로 축소 배치 -> 하단 8%와 절대 겹치지 않음
    scale = min(w / max(1, w), bar_top / max(1, h))
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    fitted = src.resize((new_w, new_h), Image.Resampling.LANCZOS)
    paste_x = (w - new_w) // 2
    paste_y = (bar_top - new_h) // 2
    base.alpha_composite(fitted, (paste_x, paste_y))

    bg_lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    is_dark_bottom = bg_lum < 128

    if is_dark_bottom:
        bar_fill = (14, 26, 43, 255)  # #0E1A2B
        divider_color = (255, 255, 255, 45)
        left_color = (242, 245, 250, 245)
        right_color = (205, 212, 224, 230)
    else:
        bar_fill = (*bg_rgb, 255)
        divider_color = (14, 26, 43, 40)
        left_color = (14, 26, 43, 245)  # #0E1A2B
        right_color = (78, 88, 104, 235)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 0) 선택적 상단 오른쪽 페이지 번호 배지 (예: '1 / 4', 일부 실패 시 '1 / 3'으로 즉시 재합성)
    if page_badge:
        badge_txt = str(page_badge).strip()
        if badge_txt:
            badge_size = max(16, int(round(h * 0.022)))
            badge_font = _load_font(FONT_CANDIDATES_BOLD, badge_size)
            bb = draw.textbbox((0, 0), badge_txt, font=badge_font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            bpx = max(14, int(round(badge_size * 0.7)))
            bpy = max(7, int(round(badge_size * 0.38)))
            pill_w = tw + bpx * 2
            pill_h = th + bpy * 2
            pill_x2 = w - pad_x
            pill_x1 = max(pad_x, pill_x2 - pill_w)
            pill_y1 = max(16, int(round(h * 0.024)))
            pill_y2 = pill_y1 + pill_h
            draw.rounded_rectangle(
                [(pill_x1, pill_y1), (pill_x2, pill_y2)],
                radius=max(6, pill_h // 2),
                fill=(14, 26, 43, 255),
            )
            tx = pill_x1 + (pill_w - tw) // 2 - bb[0]
            ty = pill_y1 + (pill_h - th) // 2 - bb[1]
            draw.text((tx, ty), badge_txt, font=badge_font, fill=(255, 255, 255, 255))

    # 1) 하단 고정 바 + 구분선 (전용 하단 8% 영역, 화면 중앙 워터마크 없음)
    draw.rectangle([(0, bar_top), (w, h)], fill=bar_fill)
    draw.line([(pad_x, bar_top), (w - pad_x, bar_top)], fill=divider_color, width=max(1, int(round(h / 1000))))

    # 2) 하단 왼쪽: [어흥 로고] "어흥 AI" + [X 로고] @jwka2026 + [Threads 로고] @jee.sol_2023
    #    오른쪽 2줄과 겹치지 않도록 최대 폭(전체 폭의 ~58%) 안에 맞춰 폰트 크기 자동 조정
    brand_logo_path = watermark_logo_path if watermark_logo_path is not None else (
        DEFAULT_WATERMARK_LOGO if os.path.exists(DEFAULT_WATERMARK_LOGO) else None
    )
    brand_logo_color = (left_color[0], left_color[1], left_color[2], 255)  # 불투명

    max_left_w = int(round((w - 2 * pad_x) * 0.58))
    left_size = max(14, int(round(bar_h * 0.22)))

    def measure_left(sz: int):
        f_brand = _load_font(FONT_CANDIDATES_BOLD, sz)
        f_handle = _load_font(FONT_CANDIDATES_REGULAR, max(12, int(round(sz * 0.92))))
        b_brand = draw.textbbox((0, 0), BRAND_NAME, font=f_brand)
        b_x = draw.textbbox((0, 0), X_HANDLE, font=f_handle)
        b_t = draw.textbbox((0, 0), THREADS_HANDLE, font=f_handle)
        brand_h = max(14, int(round((b_brand[3] - b_brand[1]) * 1.15)))  # 하단 바 글자 높이 정도
        cap_h = max(12, b_x[3] - b_x[1])  # 글자 높이에 맞춘 SNS 로고 높이
        icon_brand = _load_tinted_icon(brand_logo_path, brand_h, brand_logo_color, trim=True)
        icon_x = _load_tinted_icon(x_logo_path, cap_h, left_color)
        icon_t = _load_tinted_icon(threads_logo_path, cap_h, left_color)
        gap_seg = max(8, int(round(sz * 0.52)))
        gap_icon = max(4, int(round(sz * 0.22)))
        total_w = (
            (icon_brand.width + gap_icon if icon_brand else 0)
            + (b_brand[2] - b_brand[0])
            + gap_seg
            + (icon_x.width + gap_icon if icon_x else 0)
            + (b_x[2] - b_x[0])
            + gap_seg
            + (icon_t.width + gap_icon if icon_t else 0)
            + (b_t[2] - b_t[0])
        )
        return total_w, f_brand, f_handle, b_brand, b_x, b_t, icon_brand, icon_x, icon_t, gap_seg, gap_icon

    while left_size > 11:
        m = measure_left(left_size)
        if m[0] <= max_left_w:
            break
        left_size -= 2
    total_lw, f_brand, f_handle, b_brand, b_x, b_t, icon_brand, icon_x, icon_t, gap_seg, gap_icon = measure_left(left_size)

    center_y = bar_top + bar_h // 2
    cx = pad_x

    # [어흥 로고] + 어흥 AI
    if icon_brand:
        overlay.alpha_composite(icon_brand, (cx, center_y - icon_brand.height // 2))
        cx += icon_brand.width + gap_icon
    bh = b_brand[3] - b_brand[1]
    draw.text((cx - b_brand[0], center_y - bh // 2 - b_brand[1]), BRAND_NAME, font=f_brand, fill=left_color)
    cx += (b_brand[2] - b_brand[0]) + gap_seg

    # X 로고 + @jwka2026
    if icon_x:
        overlay.alpha_composite(icon_x, (cx, center_y - icon_x.height // 2))
        cx += icon_x.width + gap_icon
    xh = b_x[3] - b_x[1]
    draw.text((cx - b_x[0], center_y - xh // 2 - b_x[1]), X_HANDLE, font=f_handle, fill=left_color)
    cx += (b_x[2] - b_x[0]) + gap_seg

    # Threads 로고 + @jee.sol_2023
    if icon_t:
        overlay.alpha_composite(icon_t, (cx, center_y - icon_t.height // 2))
        cx += icon_t.width + gap_icon
    th = b_t[3] - b_t[1]
    draw.text((cx - b_t[0], center_y - th // 2 - b_t[1]), THREADS_HANDLE, font=f_handle, fill=left_color)

    # 3) 하단 오른쪽 2줄: "*발표·보도 기준 · YYYY.MM.DD 기준" / "출처: ..."
    date_dot = date_str.replace("-", ".")
    line1 = f"*발표·보도 기준 · {date_dot} 기준"
    line2 = sources_line

    right_size = max(13, int(round(bar_h * 0.19)))
    right_font = _load_font(FONT_CANDIDATES_REGULAR, right_size)
    max_right_w = max(100, w - pad_x - (pad_x + total_lw + int(round(w * 0.03))))
    while right_size > 10:
        b1 = draw.textbbox((0, 0), line1, font=right_font)
        b2 = draw.textbbox((0, 0), line2, font=right_font)
        if max(b1[2] - b1[0], b2[2] - b2[0]) <= max_right_w:
            break
        right_size -= 2
        right_font = _load_font(FONT_CANDIDATES_REGULAR, right_size)

    b1 = draw.textbbox((0, 0), line1, font=right_font)
    b2 = draw.textbbox((0, 0), line2, font=right_font)
    h1, h2 = b1[3] - b1[1], b2[3] - b2[1]
    gap_r = max(4, int(round(bar_h * 0.09)))
    top_y = bar_top + (bar_h - (h1 + gap_r + h2)) // 2

    draw.text((w - pad_x - (b1[2] - b1[0]) - b1[0], top_y - b1[1]), line1, font=right_font, fill=right_color)
    draw.text((w - pad_x - (b2[2] - b2[0]) - b2[0], top_y + h1 + gap_r - b2[1]), line2, font=right_font, fill=right_color)

    return Image.alpha_composite(base, overlay).convert("RGB")


class GeminiImageClient:
    """google-genai SDK (Interactions API) 이미지 생성 래퍼."""

    def __init__(
        self,
        model: str = DEFAULT_IMAGE_MODEL,
        image_size: str = DEFAULT_IMAGE_SIZE,
        aspect_ratio: str = DEFAULT_ASPECT_RATIO,
        usage_recorder=None,
        profile: Optional[str] = None,
    ):
        from google import genai

        if not os.environ.get("GEMINI_API_KEY"):
            raise RuntimeError("GEMINI_API_KEY 가 비어 있습니다.")
        self.client = genai.Client()
        self.model = model
        self.image_size = image_size
        self.aspect_ratio = aspect_ratio
        self.usage_recorder = usage_recorder
        self.profile = profile

    def generate_image(
        self,
        prompt: str,
        reference_image_bytes: Optional[bytes] = None,
        stage: str = "image_gen",
    ) -> bytes:
        import gemini_usage as gu

        stage_cfg = gu.get_stage_config(stage, default_model=self.model, profile=self.profile)
        model_name = stage_cfg.get("model") or self.model
        gen_cfg = gu.build_generation_config(stage_cfg)

        if reference_image_bytes:
            mime = "image/jpeg" if reference_image_bytes[:2] == b"\xff\xd8" else "image/png"
            inp = [
                {"type": "text", "text": prompt},
                {
                    "type": "image",
                    "data": base64.b64encode(reference_image_bytes).decode("utf-8"),
                    "mime_type": mime,
                },
            ]
        else:
            inp = prompt
        kwargs = dict(
            model=model_name,
            input=inp,
            response_format={
                "type": "image",
                "aspect_ratio": self.aspect_ratio,
                "image_size": self.image_size,
            },
            store=False,
        )
        if gen_cfg:
            kwargs["generation_config"] = gen_cfg

        last_exc = None
        for attempt in range(1, 4):
            try:
                interaction = self.client.interactions.create(**kwargs)
                if self.usage_recorder is not None:
                    self.usage_recorder.record(
                        stage,
                        model_name,
                        interaction,
                        image_count=1,
                        image_size=self.image_size,
                        thinking_level=stage_cfg.get("thinking_level"),
                        max_output_tokens=stage_cfg.get("max_output_tokens"),
                    )
                out_img = getattr(interaction, "output_image", None)
                data = getattr(out_img, "data", None) if out_img is not None else None
                if not data:
                    raise RuntimeError("Gemini 응답에 output_image.data 가 없습니다.")
                return data if isinstance(data, bytes) else base64.b64decode(data)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                wait = (20 if "429" in str(exc) else 5) * attempt
                print(f"[image][WARN] 생성 실패 ({attempt}/3): {exc} → {wait}s 후 재시도", file=sys.stderr)
                time.sleep(wait)
        raise RuntimeError(f"Gemini 이미지 생성이 3회 연속 실패했습니다: {last_exc}")


class GeminiTextEvaluator:
    """생성된 카드 이미지 속 한국어 텍스트 판독(OCR) 및 시나리오 작성/검증 클라이언트."""

    def __init__(self, model: str = DEFAULT_EVAL_MODEL, usage_recorder=None, profile: Optional[str] = None):
        from google import genai

        if not os.environ.get("GEMINI_API_KEY"):
            raise RuntimeError("GEMINI_API_KEY 가 비어 있습니다.")
        self.client = genai.Client()
        self.model = model
        self.usage_recorder = usage_recorder
        self.profile = profile

    def generate_json(self, system: str, prompt: str, schema: dict, stage: str = "comic_script") -> dict:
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
                interaction = self.client.interactions.create(**kwargs)
                if self.usage_recorder is not None:
                    self.usage_recorder.record(
                        stage,
                        model_name,
                        interaction,
                        thinking_level=stage_cfg.get("thinking_level"),
                        max_output_tokens=stage_cfg.get("max_output_tokens"),
                    )
                return json.loads(interaction.output_text or "{}")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                wait = (20 if "429" in str(exc) else 5) * attempt
                print(f"[text][WARN] 호출 실패 ({attempt}/3): {exc} → {wait}s 후 재시도", file=sys.stderr)
                time.sleep(wait)
        raise RuntimeError(f"Gemini 텍스트 호출 3회 실패: {last_exc}")

    def read_card_text(self, image_bytes: bytes, kind: str) -> dict:
        import gemini_usage as gu

        stage = "ocr_check"
        stage_cfg = gu.get_stage_config(stage, default_model=self.model, profile=self.profile)
        model_name = stage_cfg.get("model") or self.model
        gen_cfg = gu.build_generation_config(stage_cfg)

        b64 = base64.b64encode(image_bytes).decode("utf-8")
        mime = "image/jpeg" if image_bytes[:2] == b"\xff\xd8" else "image/png"
        instruction = (
            "이 표지 카드 이미지에서 상단 헤더와 '오늘의 한 줄'(title)을 보이는 그대로 JSON 으로 읽어 주세요. body 는 빈 문자열입니다."
            if kind == "cover"
            else "이 뉴스 카드 이미지에서 상단 헤더, 제목(title), 본문 2줄(body)을 오타·중복 글자까지 고치지 말고 보이는 그대로 JSON 으로 읽어 주세요."
        )
        kwargs = dict(
            model=model_name,
            system_instruction=OCR_SYSTEM,
            input=[
                {"type": "text", "text": instruction},
                {"type": "image", "data": b64, "mime_type": mime},
            ],
            response_format={"type": "text", "mime_type": "application/json", "schema": OCR_SCHEMA},
            store=False,
        )
        if gen_cfg:
            kwargs["generation_config"] = gen_cfg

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
                return json.loads(interaction.output_text or "{}")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                wait = (20 if "429" in str(exc) else 5) * attempt
                print(f"[eval][WARN] OCR 호출 실패 ({attempt}/3): {exc} → {wait}s 후 재시도", file=sys.stderr)
                time.sleep(wait)
        raise RuntimeError(f"카드 글자 검사(OCR) 3회 실패: {last_exc}")

    def read_comic_text(
        self,
        image_bytes: bytes,
        system: str,
        schema: dict,
        instruction: Optional[str] = None,
    ) -> dict:
        import gemini_usage as gu

        stage = "ocr_check"
        stage_cfg = gu.get_stage_config(stage, default_model=self.model, profile=self.profile)
        model_name = stage_cfg.get("model") or self.model
        gen_cfg = gu.build_generation_config(stage_cfg)

        b64 = base64.b64encode(image_bytes).decode("utf-8")
        mime = "image/jpeg" if image_bytes[:2] == b"\xff\xd8" else "image/png"
        prompt_text = instruction or (
            "이 4컷 만화 페이지 이미지에서 상단 메인 제목, 부제 띠, 위·아래 컷의 소제목(heading)·말풍선(speech)·하단 캡션(caption)을 "
            "오타·중복 글자까지 고치지 말고 그대로 읽고, 그 외 그림 안에 적힌 모든 글자는 extra_texts 에, "
            "실제 기업/앱의 공식 로고·앱 아이콘 모양이 보이면 real_logos_detected 에 빠짐없이 JSON 으로 적어 주세요."
        )
        kwargs = dict(
            model=model_name,
            system_instruction=system,
            input=[
                {"type": "text", "text": prompt_text},
                {"type": "image", "data": b64, "mime_type": mime},
            ],
            response_format={"type": "text", "mime_type": "application/json", "schema": schema},
            store=False,
        )
        if gen_cfg:
            kwargs["generation_config"] = gen_cfg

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
                return json.loads(interaction.output_text or "{}")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                wait = (20 if "429" in str(exc) else 5) * attempt
                print(f"[eval][WARN] OCR 호출 실패 ({attempt}/3): {exc} → {wait}s 후 재시도", file=sys.stderr)
                time.sleep(wait)
        raise RuntimeError(f"카드 글자 검사(OCR) 3회 실패: {last_exc}")

    def check_numeric_consistency(self, ocr_text: str, reference_text: str) -> dict:
        prompt = (
            "[카드 최종 이미지 OCR 텍스트]\n"
            f"{ocr_text}\n\n"
            "[기사 요약 및 팩트체크 원문 근거]\n"
            f"{reference_text}\n\n"
            "위 카드 이미지 속 모든 숫자·퍼센트·금액·날짜 표현을 뽑아 기사 요약·원문 근거와 대조하세요. "
            "원문에 없는 수치이거나, 숫자는 같더라도 주어·범위·뜻이 다르면(예: '대만 고객 매출 26%' vs '대만 본사 고객사 비중 26%') "
            "issues 에 빠짐없이 기록하고 passed=false 로 답하세요."
        )
        return self.generate_json(NUMERIC_CHECK_SYSTEM, prompt, NUMERIC_CHECK_SCHEMA, stage="factcheck")


NUMERIC_CHECK_SYSTEM = """당신은 카드뉴스 최종 이미지의 숫자·사실 정밀 검수자입니다.
카드 이미지(말풍선·제목·본문·캡션)에서 읽힌 숫자·퍼센트·금액·날짜 표현이 기사 요약·원문 근거와 정확히 일치하는지 검사합니다.
단순히 숫자 문자열만 같은지 보지 말고, 그 숫자가 가리키는 대상·주어·단위·범위·의미가 원문과 일치하는지 반드시 확인하세요.
예: 원문이 '대만 본사 고객사 비중 26%'인데 말풍선이 '대만 고객 매출 26%'로 썼다면 의미가 다르므로 불일치(passed=false)입니다.
카드 상단 날짜(YYYY.MM.DD), 페이지 번호(1/4, 1/2 등), 컷 번호(1., 2., 3., 4.), '4컷' 표현은 검사 대상에서 제외하세요.
모든 수치와 의미가 원문 근거에 부합하면 passed=true, issues=[] 로 답하세요."""

NUMERIC_CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ocr_claim": {"type": "string"},
                    "source_fact": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["ocr_claim", "source_fact", "reason"],
            },
        },
    },
    "required": ["passed", "issues"],
}

NUMERIC_TOKEN_RE = re.compile(
    r"(?:\$|₩|€|£)?\d+(?:[.,]\d+)*(?:\s*(?:%p|%|조\s*원|억\s*달러|만\s*달러|억\s*원|만\s*원|조|억|만|천|원|달러|유로|엔|배|명|건|개|위|년|월|일|분기|시간|분|초|GB|TB|MB|nm|GW|MW))?",
    re.IGNORECASE,
)


def _ocr_to_plain_text(ocr_dict: dict, kind: str) -> str:
    """OCR 결과 딕셔너리에서 카드/만화 본문 텍스트를 평문으로 모읍니다."""
    if not isinstance(ocr_dict, dict):
        return ""
    parts: List[str] = []
    if kind.startswith("comic_"):
        for k in ("main_title", "subtitle"):
            if ocr_dict.get(k):
                parts.append(f"{k}: {ocr_dict[k]}")
        for idx, p in enumerate(ocr_dict.get("panels") or [], 1):
            if not isinstance(p, dict):
                continue
            for pk, label in (("heading", "컷제목"), ("speech", "말풍선"), ("caption", "하단캡션")):
                if p.get(pk):
                    parts.append(f"컷{idx} {label}: {p[pk]}")
        for ex in ocr_dict.get("extra_texts") or []:
            if ex:
                parts.append(f"그림내글자: {ex}")
    elif kind.startswith("it_news"):
        for k, label in (("speech", "말풍선"), ("title", "제목"), ("body", "본문")):
            if ocr_dict.get(k):
                parts.append(f"{label}: {ocr_dict[k]}")
        for ex in ocr_dict.get("extra_texts") or []:
            if ex:
                parts.append(f"그림내글자: {ex}")
    else:
        for k, label in (("title", "제목"), ("body", "본문")):
            if ocr_dict.get(k):
                parts.append(f"{label}: {ocr_dict[k]}")
    return "\n".join(parts)


def extract_numeric_tokens(text: str, date_str: str = "") -> List[str]:
    """텍스트에서 의미 있는 숫자·퍼센트·금액·날짜 토큰을 추출합니다 (컷 번호·카드 날짜·SNS 핸들 제외)."""
    cleaned = text or ""
    if date_str:
        cleaned = cleaned.replace(date_str, " ").replace(date_str.replace("-", "."), " ")
    # SNS 핸들(@jwka2026, @jee.sol_2023 등) 및 컷/페이지 번호, '4컷' 제외
    cleaned = re.sub(r"@[A-Za-z0-9._-]+", " ", cleaned)
    cleaned = re.sub(r"\b\d+\s*/\s*\d+\b", " ", cleaned)
    cleaned = re.sub(r"(?:^|\n)\s*컷?\d+\s*(?:[.:]|컷제목|말풍선|하단캡션)", "\n", cleaned)
    cleaned = re.sub(r"\b4컷\b", " ", cleaned)

    tokens: List[str] = []
    for m in NUMERIC_TOKEN_RE.finditer(cleaned):
        tok = m.group(0).strip()
        if not tok:
            continue
        bare = re.sub(r"[^0-9.]", "", tok)
        # 단위 없는 1자리 단순 숫자(예: '1', '2', '3')는 컷/목록 번호 오탐 방지를 위해 제외
        if tok == bare and len(bare) == 1:
            continue
        if tok not in tokens:
            tokens.append(tok)
    return tokens


def _build_numeric_reference_text(brief_items: List[dict], factcheck_data: Optional[dict]) -> str:
    lines: List[str] = []
    for it in brief_items or []:
        if not isinstance(it, dict):
            continue
        title = it.get("title", "")
        summary = it.get("summary", "")
        src = it.get("source_name", "")
        lines.append(f"[기사요약] {title} | {summary} (출처: {src})")
    if isinstance(factcheck_data, dict):
        for r in factcheck_data.get("results") or []:
            if not isinstance(r, dict):
                continue
            verdict = str(r.get("verdict") or "").strip().lower()
            if verdict and verdict not in ("verified", "corrected"):
                continue
            hl = r.get("headline") or r.get("source_headline") or r.get("title") or ""
            checks = r.get("checks") or []
            check_parts = [str(c).strip() for c in checks if str(c).strip()] if isinstance(checks, list) else []
            ev = r.get("evidence") or r.get("verified_summary") or r.get("reason") or ""
            if ev and ev not in check_parts:
                check_parts.append(str(ev).strip())
            if hl or check_parts:
                lines.append(f"[팩트체크원문] {hl} | {' / '.join(check_parts)}")
    return "\n".join(lines)


def check_card_numbers_against_brief(
    ocr_dict: dict,
    kind: str,
    brief_items: List[dict],
    factcheck_data: Optional[dict] = None,
    date_str: str = "",
    evaluator=None,
) -> List[str]:
    """최종 이미지 OCR 속 숫자·퍼센트·금액·날짜를 brief.json·원문과 대조합니다.
    원문 근거가 없거나 뜻이 다르면 ['숫자: ...', ...] 목록을 반환합니다.
    """
    ocr_text = _ocr_to_plain_text(ocr_dict, kind)
    tokens = extract_numeric_tokens(ocr_text, date_str=date_str)
    if not tokens:
        return []

    ref_text = _build_numeric_reference_text(brief_items, factcheck_data)
    ref_compact = re.sub(r"[\s,]+", "", ref_text)
    issues: List[str] = []

    # 1) 결정적 수치 근거 검사 (brief.json / factcheck.json 에 숫자 자체가 없는 경우)
    for tok in tokens:
        bare = re.sub(r"[^0-9.]", "", tok)
        if not bare:
            continue
        if bare not in ref_compact:
            msg = f"숫자: '{tok}' — 기사 요약·원문에 근거 없음"
            if msg not in issues:
                issues.append(msg)

    # 2) 의미·주어·범위 일치 LLM 검사 (예: '대만 고객 매출 26%' vs '대만 본사 고객사 비중 26%')
    if evaluator is not None and hasattr(evaluator, "check_numeric_consistency"):
        try:
            res = evaluator.check_numeric_consistency(ocr_text, ref_text)
            if isinstance(res, dict) and not res.get("passed", True):
                for item in res.get("issues") or []:
                    if not isinstance(item, dict):
                        continue
                    claim = (item.get("ocr_claim") or "").strip()
                    reason = (item.get("reason") or "").strip()
                    src_fact = (item.get("source_fact") or "").strip()
                    if src_fact:
                        msg = f"숫자: '{claim}' — {reason} (원문: {src_fact})"
                    else:
                        msg = f"숫자: '{claim}' — {reason}"
                    if msg not in issues:
                        issues.append(msg)
        except Exception as exc:  # noqa: BLE001
            issues.append(f"숫자: 대조 검사 오류 ({type(exc).__name__})")

    return issues


def _expected_fields(page_spec: dict) -> Dict[str, str]:
    if page_spec["kind"] == "cover":
        return {"title": page_spec["cover_line"], "body": ""}
    it = page_spec["item"]
    return {"title": it["title"], "body": it["summary"]}


def generate_cards(
    card_data: dict,
    out_dir: str,
    image_client,
    evaluator=None,
    max_cards: int = DEFAULT_MAX_CARDS,
    max_regen: int = DEFAULT_MAX_REGEN,
    watermark_logo_path: Optional[str] = None,
    x_logo_path: str = DEFAULT_X_LOGO,
    threads_logo_path: str = DEFAULT_THREADS_LOGO,
    factcheck_data: Optional[dict] = None,
    log=print,
) -> Tuple[List[str], List[dict]]:
    date_str = card_data["date"]
    track = card_data["track"]
    all_items = card_data["items"]

    pages = plan_cards(card_data, max_cards=max_cards)
    total = len(pages)
    os.makedirs(out_dir, exist_ok=True)
    log(f"[cards:{track}] 표지 1 + 뉴스 {total - 1} = 총 {total}장 구성 (상한 {max_cards}장)")

    saved: List[str] = []
    eval_results: List[dict] = []

    for idx, page_spec in enumerate(pages, 1):
        fname = f"{idx:02d}.jpg"
        expected = _expected_fields(page_spec)
        sources_line = format_sources_line(page_spec["items"], all_items=all_items)
        retry_feedback = None
        final_bytes = None
        final_size = (0, 0)
        last_ocr: dict = {}
        last_cmp: dict = {"passed": True, "diffs": []}
        final_passed = True
        final_diffs: List[str] = []
        attempts = 0

        for attempt in range(1, max_regen + 2):  # 1회 기본 + 최대 max_regen회 재생성
            attempts = attempt
            prompt = build_card_prompt(track, date_str, idx, total, page_spec, retry_feedback=retry_feedback)
            log(f"[cards:{track}] {idx}/{total}장 ({page_spec['kind']}) 생성 시도 {attempt}/{max_regen + 1}...")
            img_stage = "image_gen" if attempt == 1 else "image_regen"
            try:
                raw_bytes = image_client.generate_image(prompt, stage=img_stage)
            except TypeError:
                raw_bytes = image_client.generate_image(prompt)

            img = Image.open(io.BytesIO(raw_bytes))
            final_img = apply_fixed_overlay(
                img,
                date_str=date_str,
                sources_line=sources_line,
                watermark_logo_path=watermark_logo_path,
                x_logo_path=x_logo_path,
                threads_logo_path=threads_logo_path,
            )
            buf = io.BytesIO()
            final_img.save(buf, format="JPEG", quality=92, optimize=True)
            final_bytes = buf.getvalue()
            final_size = (final_img.width, final_img.height)

            if evaluator is None:
                break

            # 1차: 원본 글자 검사
            last_ocr = evaluator.read_card_text(raw_bytes, page_spec["kind"])
            last_cmp = compare_card_text(expected, last_ocr)
            if not last_cmp["passed"]:
                detail_str = " | ".join(f"{d['field']}: {d['detail']}" for d in last_cmp["diffs"])
                log(f"[eval:{track}] {fname} 원본 글자 불일치 (시도 {attempt}/{max_regen + 1}): {detail_str}")
                retry_feedback = last_cmp["diffs"]
                final_passed = False
                continue

            # 2차: 하단 바 합성 후 최종본 검사 (캡션 가림·잘림 확인)
            final_ocr = evaluator.read_card_text(final_bytes, page_spec["kind"])
            final_cmp = compare_card_text(expected, final_ocr)
            last_ocr = final_ocr
            last_cmp = final_cmp
            final_passed = final_cmp["passed"]
            if final_passed:
                log(f"[eval:{track}] {fname} 원본+최종본 글자 검사 통과 (시도 {attempt}회)")
                break
            detail_str = " | ".join(f"{d['field']}: {d['detail']}" for d in final_cmp["diffs"])
            log(f"[eval:{track}] {fname} 최종본 가림/잘림 감지 (시도 {attempt}/{max_regen + 1}): {detail_str}")
            retry_feedback = final_cmp["diffs"]

        if evaluator is not None and not final_passed and last_cmp.get("diffs"):
            final_diffs.extend(f"{d['field']}: {d['detail']}" for d in last_cmp["diffs"])

        # 3차: 그림 속 숫자·퍼센트·금액·날짜 대조 (brief.json 기사 요약·원문)
        if evaluator is not None and page_spec["kind"] != "cover":
            num_diffs = check_card_numbers_against_brief(
                last_ocr,
                page_spec["kind"],
                page_spec["items"] or all_items,
                factcheck_data=factcheck_data,
                date_str=date_str,
                evaluator=evaluator,
            )
            if num_diffs:
                log(f"[eval:{track}][WARN] {fname} 숫자/의미 대조 불일치: {' | '.join(num_diffs)}")
                final_diffs.extend(num_diffs)
                final_passed = False

        passed_all = last_cmp["passed"] and final_passed and (not final_diffs)
        needs_review = (evaluator is not None) and (not passed_all)
        if needs_review:
            log(f"[eval:{track}][WARN] {fname} 검수 필요 → needs_review 표시")

        out_path = os.path.join(out_dir, fname)
        with open(out_path, "wb") as f:
            f.write(final_bytes)
        log(f"[cards:{track}] 저장 완료: {out_path} ({final_size[0]}x{final_size[1]})")
        saved.append(out_path)

        eval_results.append({
            "file": fname,
            "kind": page_spec["kind"],
            "attempts": attempts,
            "regenerations": max(0, attempts - 1),
            "passed": passed_all,
            "final_image_passed": final_passed,
            "needs_review": needs_review,
            "expected": expected,
            "ocr": last_ocr,
            "diffs": last_cmp["diffs"],
            "final_diffs": final_diffs,
        })

    return saved, eval_results


def generate_it_comic_cards(
    card_data: dict,
    factcheck_data: Optional[dict],
    out_dir: str,
    image_client,
    evaluator,
    character_image_path: Optional[str] = None,
    max_regen: int = DEFAULT_MAX_REGEN,
    watermark_logo_path: Optional[str] = None,
    x_logo_path: str = DEFAULT_X_LOGO,
    threads_logo_path: str = DEFAULT_THREADS_LOGO,
    run_ocr_eval: bool = True,
    log=print,
) -> Tuple[List[str], List[dict], dict]:
    """IT·AI 트랙 롤백용(IT_CARD_MODE=comic): 어흥이 주인공 4컷 만화 2장(01.jpg 1~2컷 / 02.jpg 3~4컷)을 생성합니다."""
    import comic_pipeline as cp

    date_str = card_data["date"]
    top_item = card_data["items"][0]
    char_path = character_image_path or cp.DEFAULT_CHARACTER_IMAGE
    ref_bytes = cp.load_character_reference_bytes(char_path)

    script, script_fc_report = cp.build_it_comic_script(card_data, factcheck_data, evaluator, log=log)
    os.makedirs(out_dir, exist_ok=True)
    log(f"[comic:it] 어흥이 4컷 만화 2장 생성 시작 (주제: {script['main_title']})")

    saved: List[str] = []
    eval_results: List[dict] = []
    sources_line = format_sources_line([top_item], all_items=card_data["items"])

    for page_num in (1, 2):
        fname = f"{page_num:02d}.jpg"
        retry_feedback = None
        final_bytes = None
        final_size = (0, 0)
        last_ocr: dict = {}
        last_cmp: dict = {"passed": True, "diffs": []}
        final_passed = True
        attempts = 0

        for attempt in range(1, max_regen + 2):
            attempts = attempt
            prompt = cp.build_comic_page_prompt(
                script,
                date_str,
                page_num,
                exact_korean_instruction=EXACT_KOREAN_INSTRUCTION,
                retry_feedback=retry_feedback,
            )
            log(f"[comic:it] {page_num}/2장 생성 시도 {attempt}/{max_regen + 1} (어흥이 참고 이미지 포함)...")
            img_stage = "image_gen" if attempt == 1 else "image_regen"
            try:
                raw_bytes = image_client.generate_image(prompt, reference_image_bytes=ref_bytes, stage=img_stage)
            except TypeError:
                raw_bytes = image_client.generate_image(prompt, reference_image_bytes=ref_bytes)

            img = Image.open(io.BytesIO(raw_bytes))
            final_img = apply_fixed_overlay(
                img,
                date_str=date_str,
                sources_line=sources_line,
                watermark_logo_path=watermark_logo_path,
                x_logo_path=x_logo_path,
                threads_logo_path=threads_logo_path,
            )
            buf = io.BytesIO()
            final_img.save(buf, format="JPEG", quality=92, optimize=True)
            final_bytes = buf.getvalue()
            final_size = (final_img.width, final_img.height)

            if not run_ocr_eval or evaluator is None:
                break

            # 1차: 원본 글자·로고 검사
            last_ocr = evaluator.read_comic_text(raw_bytes, cp.COMIC_OCR_SYSTEM, cp.COMIC_OCR_SCHEMA)
            last_cmp = cp.compare_comic_page_text(script, page_num, last_ocr, normalize_for_char_compare, is_final=False)
            if not last_cmp["passed"]:
                detail_str = " | ".join(f"{d['field']}: {d['detail']}" for d in last_cmp["diffs"])
                log(f"[eval:it] {fname} 원본 글자/로고 불일치 (시도 {attempt}/{max_regen + 1}): {detail_str}")
                retry_feedback = last_cmp["diffs"]
                final_passed = False
                continue

            # 2차: 하단 바 합성 후 최종본 검사 (캡션 가림·잘림 확인)
            final_ocr = evaluator.read_comic_text(final_bytes, cp.COMIC_OCR_SYSTEM, cp.COMIC_OCR_SCHEMA)
            final_cmp = cp.compare_comic_page_text(script, page_num, final_ocr, normalize_for_char_compare, is_final=True)
            last_ocr = final_ocr
            last_cmp = final_cmp
            final_passed = final_cmp["passed"]
            if final_passed:
                log(f"[eval:it] {fname} 원본+최종본 글자/로고 검사 통과 (시도 {attempt}회)")
                break
            detail_str = " | ".join(f"{d['field']}: {d['detail']}" for d in final_cmp["diffs"])
            log(f"[eval:it] {fname} 최종본 가림/잘림 감지 (시도 {attempt}/{max_regen + 1}): {detail_str}")
            retry_feedback = final_cmp["diffs"]

        final_diffs: List[str] = []
        if run_ocr_eval and evaluator is not None and not final_passed and last_cmp.get("diffs"):
            final_diffs.extend(f"{d['field']}: {d['detail']}" for d in last_cmp["diffs"])

        # 3차: 그림 속 숫자·퍼센트·금액·날짜 대조 (brief.json 기사 요약·원문)
        if run_ocr_eval and evaluator is not None:
            num_diffs = check_card_numbers_against_brief(
                last_ocr,
                f"comic_page_{page_num}",
                [top_item],
                factcheck_data=factcheck_data,
                date_str=date_str,
                evaluator=evaluator,
            )
            if num_diffs:
                log(f"[eval:it][WARN] {fname} 숫자/의미 대조 불일치: {' | '.join(num_diffs)}")
                final_diffs.extend(num_diffs)
                final_passed = False

        passed_all = last_cmp["passed"] and final_passed and (not final_diffs)
        needs_review = run_ocr_eval and (evaluator is not None) and (not passed_all)
        if needs_review:
            log(f"[eval:it][WARN] {fname} 검수 필요 → needs_review 표시")

        out_path = os.path.join(out_dir, fname)
        with open(out_path, "wb") as f:
            f.write(final_bytes)
        log(f"[comic:it] 저장 완료: {out_path} ({final_size[0]}x{final_size[1]})")
        saved.append(out_path)

        eval_results.append({
            "file": fname,
            "kind": f"comic_page_{page_num}",
            "attempts": attempts,
            "regenerations": max(0, attempts - 1),
            "passed": passed_all,
            "final_image_passed": final_passed,
            "needs_review": needs_review,
            "expected": {
                "main_title": script.get("main_title", ""),
                "subtitle": script.get("subtitle", ""),
                "panels": script["panels"][0:2] if page_num == 1 else script["panels"][2:4],
            },
            "ocr": last_ocr,
            "diffs": last_cmp["diffs"],
            "final_diffs": final_diffs,
        })

    return saved, eval_results, script_fc_report


def _read_news4_ocr(evaluator, image_bytes: bytes, cp) -> dict:
    try:
        return evaluator.read_comic_text(
            image_bytes,
            cp.IT_NEWS4_OCR_SYSTEM,
            cp.IT_NEWS4_OCR_SCHEMA,
            instruction=IT_NEWS4_OCR_INSTRUCTION,
        )
    except TypeError:
        return evaluator.read_comic_text(image_bytes, cp.IT_NEWS4_OCR_SYSTEM, cp.IT_NEWS4_OCR_SCHEMA)


def generate_it_news4_cards(
    card_data: dict,
    factcheck_data: Optional[dict],
    out_dir: str,
    image_client,
    evaluator=None,
    character_image_path: Optional[str] = None,
    max_cards: int = DEFAULT_MAX_CARDS,
    max_regen: int = DEFAULT_MAX_REGEN,
    watermark_logo_path: Optional[str] = None,
    x_logo_path: str = DEFAULT_X_LOGO,
    threads_logo_path: str = DEFAULT_THREADS_LOGO,
    run_ocr_eval: bool = True,
    notify_fn=None,
    log=print,
) -> Tuple[List[str], List[dict], dict, List[dict]]:
    """IT·AI 기본 모드(IT_CARD_MODE=news4): brief.json items 순서대로 뉴스 1건당 1장(표지 없음, 최대 4장)을 생성합니다.

    안전장치:
      - 팩트체크를 통과한 뉴스가 4건 미만이면 그 수만큼만 생성 (억지로 채우지 않음)
      - 일부 카드 이미지 생성이 실패해도 성공한 카드만 저장하고 페이지 표시(k / N)를 실제 성공 장수 N에 맞춰 재합성
      - 전체 카드가 모두 실패(0장)하면 슬랙 실패 알림(notify_fn 지정 시) 후 RuntimeError 발생
    """
    import comic_pipeline as cp

    date_str = card_data["date"]
    char_path = character_image_path or cp.DEFAULT_CHARACTER_IMAGE
    ref_bytes = cp.load_character_reference_bytes(char_path)

    if evaluator is not None and hasattr(evaluator, "generate_json"):
        planned_specs, script_fc_report = cp.build_it_news4_scenes(
            card_data,
            factcheck_data,
            evaluator,
            max_cards=max_cards,
            log=log,
        )
    else:
        selected = cp.plan_it_news4_items(card_data, max_cards=max_cards)
        planned_specs = [
            {
                "item_index": idx,
                "item": it,
                "scene": f"어흥이가 안경을 고쳐 쓰며 {it.get('title', '')} 관련 장면을 해설하는 밝은 웹툰 한 컷",
                "speech": (it.get("title") or "핵심 소식이에요")[: cp.SPEECH_MAX],
                "badges": [],
            }
            for idx, it in enumerate(selected, 1)
        ]
        script_fc_report = {
            "mode": "news4",
            "card_count": len(planned_specs),
            "topics": [it.get("title", "") for it in selected],
            "corrected": False,
            "corrections": [],
        }

    planned_total = len(planned_specs)
    os.makedirs(out_dir, exist_ok=True)
    log(f"[it-news4] 표지 없이 뉴스별 {planned_total}장 생성 시작 (어흥이 1컷 + 제목·요약 2줄)")

    succeeded: List[dict] = []
    failed_cards: List[dict] = []

    for idx, spec in enumerate(planned_specs, 1):
        item = spec["item"]
        fname_log = f"{idx:02d}.jpg"
        sources_line = format_single_source_line(item)
        tentative_badge = f"{idx} / {planned_total}"
        retry_feedback = None
        last_raw_bytes: Optional[bytes] = None
        last_final_bytes: Optional[bytes] = None
        last_final_size = (0, 0)
        last_ocr: dict = {}
        last_cmp: dict = {"passed": True, "diffs": []}
        final_passed = True
        final_diffs: List[str] = []
        attempts = 0
        card_error: Optional[str] = None

        for attempt in range(1, max_regen + 2):
            attempts = attempt
            prompt = cp.build_it_news4_card_prompt(
                date_str=date_str,
                page_num=idx,
                total_pages=planned_total,
                card_spec=spec,
                exact_korean_instruction=EXACT_KOREAN_INSTRUCTION,
                retry_feedback=retry_feedback,
            )
            log(f"[it-news4] {idx}/{planned_total}장 생성 시도 {attempt}/{max_regen + 1} (주제: {item.get('title', '')})...")
            img_stage = "image_gen" if attempt == 1 else "image_regen"
            try:
                try:
                    raw_bytes = image_client.generate_image(prompt, reference_image_bytes=ref_bytes, stage=img_stage)
                except TypeError:
                    raw_bytes = image_client.generate_image(prompt, reference_image_bytes=ref_bytes)

                img = Image.open(io.BytesIO(raw_bytes))
                final_img = apply_fixed_overlay(
                    img,
                    date_str=date_str,
                    sources_line=sources_line,
                    watermark_logo_path=watermark_logo_path,
                    x_logo_path=x_logo_path,
                    threads_logo_path=threads_logo_path,
                    page_badge=tentative_badge,
                )
                buf = io.BytesIO()
                final_img.save(buf, format="JPEG", quality=92, optimize=True)
                final_bytes = buf.getvalue()
                last_raw_bytes = raw_bytes
                last_final_bytes = final_bytes
                last_final_size = (final_img.width, final_img.height)
                card_error = None
            except Exception as exc:  # noqa: BLE001
                card_error = str(exc)
                log(f"[it-news4][WARN] {idx}/{planned_total}장 생성 실패 (시도 {attempt}/{max_regen + 1}): {exc}")
                if last_raw_bytes is not None:
                    final_passed = False
                    final_diffs.append(f"regen_error: {exc}")
                break

            if not run_ocr_eval or evaluator is None:
                break

            try:
                # 1차: 원본 글자·로고 검사
                last_ocr = _read_news4_ocr(evaluator, raw_bytes, cp)
                last_cmp = cp.compare_it_news4_card_text(
                    expected_speech=spec["speech"],
                    expected_title=item["title"],
                    expected_body=item["summary"],
                    allowed_badges=spec.get("badges") or [],
                    ocr=last_ocr,
                    normalize_fn=normalize_for_char_compare,
                    repeat_fn=detect_consecutive_word_repeats,
                    is_final=False,
                )
                if not last_cmp["passed"]:
                    detail_str = " | ".join(f"{d['field']}: {d['detail']}" for d in last_cmp["diffs"])
                    log(f"[eval:it] {fname_log} 원본 글자/로고 불일치 (시도 {attempt}/{max_regen + 1}): {detail_str}")
                    retry_feedback = last_cmp["diffs"]
                    final_passed = False
                    continue

                # 2차: 하단 바·페이지 배지 합성 후 최종본 검사
                final_ocr = _read_news4_ocr(evaluator, final_bytes, cp)
                final_cmp = cp.compare_it_news4_card_text(
                    expected_speech=spec["speech"],
                    expected_title=item["title"],
                    expected_body=item["summary"],
                    allowed_badges=spec.get("badges") or [],
                    ocr=final_ocr,
                    normalize_fn=normalize_for_char_compare,
                    repeat_fn=detect_consecutive_word_repeats,
                    is_final=True,
                )
                last_ocr = final_ocr
                last_cmp = final_cmp
                final_passed = final_cmp["passed"]
                if final_passed:
                    log(f"[eval:it] {fname_log} 원본+최종본 글자/로고 검사 통과 (시도 {attempt}회)")
                    break
                detail_str = " | ".join(f"{d['field']}: {d['detail']}" for d in final_cmp["diffs"])
                log(f"[eval:it] {fname_log} 최종본 가림/잘림 감지 (시도 {attempt}/{max_regen + 1}): {detail_str}")
                retry_feedback = final_cmp["diffs"]
            except Exception as exc:  # noqa: BLE001
                log(f"[eval:it][WARN] {fname_log} OCR 검사 오류: {exc}")
                final_passed = False
                final_diffs.append(f"ocr_error: {exc}")
                break

        if last_raw_bytes is None or last_final_bytes is None:
            failed_cards.append({
                "item_index": idx,
                "title": item.get("title", ""),
                "source_name": item.get("source_name", ""),
                "error": card_error or "이미지 생성 실패",
            })
            continue

        if run_ocr_eval and evaluator is not None and not final_passed and last_cmp.get("diffs"):
            final_diffs.extend(f"{d['field']}: {d['detail']}" for d in last_cmp["diffs"])

        # 3차: 그림 속(말풍선·제목·본문) 숫자·퍼센트·금액·날짜 대조 (brief.json 기사 요약·원문)
        if run_ocr_eval and evaluator is not None:
            num_diffs = check_card_numbers_against_brief(
                last_ocr,
                f"it_news_{idx}",
                [item],
                factcheck_data=factcheck_data,
                date_str=date_str,
                evaluator=evaluator,
            )
            if num_diffs:
                log(f"[eval:it][WARN] {fname_log} 숫자/의미 대조 불일치: {' | '.join(num_diffs)}")
                final_diffs.extend(num_diffs)
                final_passed = False

        passed_all = last_cmp["passed"] and final_passed and (not final_diffs)
        needs_review = run_ocr_eval and (evaluator is not None) and (not passed_all)
        if needs_review:
            log(f"[eval:it][WARN] {fname_log} 검수 필요 → needs_review 표시")

        succeeded.append({
            "raw_bytes": last_raw_bytes,
            "final_bytes": last_final_bytes,
            "final_size": last_final_size,
            "sources_line": sources_line,
            "eval": {
                "file": fname_log,
                "item_index": idx,
                "kind": f"it_news_{idx}",
                "source_name": item.get("source_name", ""),
                "sources_line": sources_line,
                "page_badge": tentative_badge,
                "attempts": attempts,
                "regenerations": max(0, attempts - 1),
                "passed": passed_all,
                "final_image_passed": final_passed,
                "needs_review": needs_review,
                "expected": {
                    "speech": spec["speech"],
                    "title": item["title"],
                    "body": item["summary"],
                    "badges": spec.get("badges") or [],
                },
                "ocr": last_ocr,
                "diffs": last_cmp["diffs"],
                "final_diffs": final_diffs,
            },
        })

    if not succeeded:
        err_summary = "; ".join(
            f"{fc['item_index']}번({fc['title'][:15]}): {fc['error']}" for fc in failed_cards[:4]
        ) or "알 수 없는 오류"
        if notify_fn is not None:
            try:
                import slack_notify  # noqa: E402
                notify_fn(
                    slack_notify.format_fail_message(
                        "it",
                        date_str,
                        "이미지 생성",
                        f"전체 {planned_total}장 생성 실패 — {err_summary}",
                    )
                )
            except Exception as exc:  # noqa: BLE001
                log(f"[it-news4][WARN] 전체 실패 슬랙 알림 전송 오류: {type(exc).__name__}")
        raise RuntimeError(f"IT·AI 카드 {planned_total}장 생성이 모두 실패했습니다: {err_summary}")

    # 이전 잔여 JPG 정리 (일부 실패 시 남은 고번호 파일 업로드 방지)
    for old_name in os.listdir(out_dir):
        if old_name.lower().endswith(".jpg"):
            try:
                os.remove(os.path.join(out_dir, old_name))
            except OSError:
                pass

    actual_total = len(succeeded)
    partial_failed = actual_total < planned_total
    if partial_failed:
        log(
            f"[it-news4][WARN] 일부 실패({len(failed_cards)}/{planned_total}장) → "
            f"성공한 {actual_total}장만 저장하고 페이지 표시를 1 / {actual_total}~{actual_total} / {actual_total}로 맞춥니다."
        )

    saved: List[str] = []
    eval_results: List[dict] = []
    for new_idx, entry in enumerate(succeeded, 1):
        new_fname = f"{new_idx:02d}.jpg"
        new_badge = f"{new_idx} / {actual_total}"
        if partial_failed:
            re_img = apply_fixed_overlay(
                Image.open(io.BytesIO(entry["raw_bytes"])),
                date_str=date_str,
                sources_line=entry["sources_line"],
                watermark_logo_path=watermark_logo_path,
                x_logo_path=x_logo_path,
                threads_logo_path=threads_logo_path,
                page_badge=new_badge,
            )
            buf = io.BytesIO()
            re_img.save(buf, format="JPEG", quality=92, optimize=True)
            out_bytes = buf.getvalue()
            out_size = (re_img.width, re_img.height)
        else:
            out_bytes = entry["final_bytes"]
            out_size = entry["final_size"]

        out_path = os.path.join(out_dir, new_fname)
        with open(out_path, "wb") as f:
            f.write(out_bytes)
        log(f"[it-news4] 저장 완료: {out_path} ({out_size[0]}x{out_size[1]}, 배지 {new_badge}, {entry['sources_line']})")
        saved.append(out_path)

        ev = entry["eval"]
        ev["file"] = new_fname
        ev["page_badge"] = new_badge
        eval_results.append(ev)

    return saved, eval_results, script_fc_report, failed_cards


def record_eval_to_factcheck(
    factcheck_path: str,
    date_str: str,
    track: str,
    eval_results: List[dict],
    comic_script_factcheck: Optional[dict] = None,
    it_card_mode: Optional[str] = None,
    failed_cards: Optional[List[dict]] = None,
) -> None:
    """글자 검사(Eval) 및 시나리오 팩트체크 결과를 factcheck.json 에 병합 기록합니다."""
    if os.path.exists(factcheck_path):
        with open(factcheck_path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {"date": date_str, "track": track, "results": []}
    if comic_script_factcheck is not None:
        data["comic_script_factcheck"] = comic_script_factcheck
    eval_block = {
        "total_cards": len(eval_results),
        "passed_cards": sum(1 for r in eval_results if r["passed"]),
        "total_regenerations": sum(r["regenerations"] for r in eval_results),
        "needs_review_files": [r["file"] for r in eval_results if r["needs_review"]],
        "cards": eval_results,
    }
    if it_card_mode:
        eval_block["it_card_mode"] = it_card_mode
    if failed_cards:
        eval_block["failed_cards"] = failed_cards
    data["image_text_eval"] = eval_block
    os.makedirs(os.path.dirname(factcheck_path) or ".", exist_ok=True)
    with open(factcheck_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="카드뉴스 JPG 생성 + 글자 검사(Eval) + Pillow 고정 요소 합성")
    ap.add_argument("--card-json", required=True, help="카드 문구 JSON 경로")
    ap.add_argument("--out-dir", required=True, help="JPG 저장 디렉토리")
    ap.add_argument("--factcheck-json", default="", help="Eval 결과를 기록할 factcheck.json 경로")
    ap.add_argument("--model", default="", help="이미지 모델 (기본 env GEMINI_IMAGE_MODEL 또는 gemini-nano-banana-2.1)")
    ap.add_argument("--eval-model", default="", help="글자 검사용 모델 (기본 env GEMINI_MODEL 또는 gemini-4-hydrogen)")
    ap.add_argument("--image-size", default="", help="해상도 (기본 env GEMINI_IMAGE_SIZE 또는 2K; it 트랙은 2K 고정)")
    ap.add_argument("--aspect-ratio", default="", help="비율 (기본 env GEMINI_IMAGE_ASPECT_RATIO 또는 4:5)")
    ap.add_argument("--max-cards", type=int, default=0, help="총 카드 장수 상한 (IT news4 최대 4, world 표지 포함 2~4)")
    ap.add_argument("--max-regen", type=int, default=DEFAULT_MAX_REGEN, help="글자 불일치 시 최대 재생성 횟수 (기본 1)")
    ap.add_argument("--no-eval", action="store_true", help="글자 검사 건너뛰기")
    ap.add_argument("--watermark-logo", default="", help="워터마크 PNG 경로")
    ap.add_argument("--character-image", default="", help="IT 카드 주인공 어흥이 참고 이미지 경로")
    ap.add_argument(
        "--it-card-mode",
        default="",
        help="IT 카드 모드 (기본 env IT_CARD_MODE 또는 news4; 롤백 시 comic)",
    )
    ap.add_argument("--usage-json", default="", help="단계별 토큰 사용량을 누적 기록할 usage.json 경로")
    ap.add_argument("--profile", default="", help="비용 프로파일 (기본 A, 시험용 B)")
    ap.add_argument("--reuse", action="store_true", help="이미 생성된 JPG 가 있으면 Gemini 를 호출하지 않고 재사용")
    args = ap.parse_args(argv)

    if args.reuse and os.path.isdir(args.out_dir):
        existing = sorted(f for f in os.listdir(args.out_dir) if f.lower().endswith(".jpg"))
        if existing:
            print(f"[cards] --reuse: 기존 JPG {len(existing)}장 재사용 (Gemini 호출 0회) -> {args.out_dir}")
            gh_out = os.environ.get("GITHUB_OUTPUT")
            if gh_out:
                with open(gh_out, "a", encoding="utf-8") as f:
                    f.write(f"count={len(existing)}\n")
                    f.write(f"out_dir={args.out_dir}\n")
                    f.write("regenerations=0\n")
                    f.write("needs_review=\n")
            return 0

    with open(args.card_json, encoding="utf-8") as f:
        card_data = json.load(f)

    fc_path = args.factcheck_json.strip() or re.sub(r"\.json$", ".factcheck.json", args.card_json)
    factcheck_data = None
    if os.path.exists(fc_path):
        with open(fc_path, encoding="utf-8") as f:
            factcheck_data = json.load(f)

    track = card_data.get("track", "world")
    it_card_mode = (
        args.it_card_mode.strip()
        or os.environ.get("IT_CARD_MODE", "").strip()
        or DEFAULT_IT_CARD_MODE
    ).lower()
    if track == "it" and it_card_mode not in VALID_IT_CARD_MODES:
        raise ValueError(f"지원하지 않는 IT_CARD_MODE 입니다: '{it_card_mode}' (허용: {', '.join(VALID_IT_CARD_MODES)})")

    model = args.model.strip() or os.environ.get("GEMINI_IMAGE_MODEL", "").strip() or DEFAULT_IMAGE_MODEL
    eval_model = args.eval_model.strip() or os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_EVAL_MODEL
    # IT 카드는 어흥이 말풍선 가독성을 위해 2K 유지
    if track == "it":
        image_size = "2K"
    else:
        image_size = args.image_size.strip() or os.environ.get("GEMINI_IMAGE_SIZE", "").strip() or DEFAULT_IMAGE_SIZE
    aspect_ratio = args.aspect_ratio.strip() or os.environ.get("GEMINI_IMAGE_ASPECT_RATIO", "").strip() or DEFAULT_ASPECT_RATIO
    env_max = os.environ.get("CARD_MAX_IMAGES", "").strip()
    max_cards = args.max_cards or (int(env_max) if env_max else DEFAULT_MAX_CARDS)
    wm_logo = args.watermark_logo.strip() or os.environ.get("CARD_WATERMARK_LOGO", "").strip() or None

    import gemini_usage as gu

    profile = args.profile.strip() or None
    usage_rec = gu.UsageRecorder(date_str=card_data.get("date", ""), track=track, profile=profile)

    mode_info = f", it_mode={it_card_mode}" if track == "it" else ""
    print(f"[cards:{track}] model={model}, eval={eval_model}, size={image_size}, ratio={aspect_ratio}, profile={usage_rec.profile}{mode_info}")
    client = GeminiImageClient(
        model=model,
        image_size=image_size,
        aspect_ratio=aspect_ratio,
        usage_recorder=usage_rec,
        profile=profile,
    )
    evaluator = GeminiTextEvaluator(model=eval_model, usage_recorder=usage_rec, profile=profile)

    script_fc_report = None
    failed_cards: List[dict] = []
    # GitHub Actions 에서는 워크플로의 단일 Notify Slack 스텝이 실패 알림을 담당(중복 방지),
    # 단독 CLI 실행 시에는 여기서 직접 슬랙 실패 알림 전송
    standalone_notify_fn = None
    if os.environ.get("GITHUB_ACTIONS", "").lower() != "true" and os.environ.get("SLACK_WEBHOOK_URL", "").strip():
        import slack_notify as _sn  # noqa: E402
        standalone_notify_fn = _sn.send_slack

    try:
        if track == "it" and it_card_mode == "comic":
            saved, eval_results, script_fc_report = generate_it_comic_cards(
                card_data,
                factcheck_data,
                args.out_dir,
                client,
                evaluator=evaluator,
                character_image_path=args.character_image.strip() or None,
                max_regen=args.max_regen,
                watermark_logo_path=wm_logo,
                run_ocr_eval=not args.no_eval,
            )
        elif track == "it":
            saved, eval_results, script_fc_report, failed_cards = generate_it_news4_cards(
                card_data,
                factcheck_data,
                args.out_dir,
                client,
                evaluator=evaluator,
                character_image_path=args.character_image.strip() or None,
                max_cards=max_cards,
                max_regen=args.max_regen,
                watermark_logo_path=wm_logo,
                run_ocr_eval=not args.no_eval,
                notify_fn=standalone_notify_fn,
            )
        else:
            saved, eval_results = generate_cards(
                card_data,
                args.out_dir,
                client,
                evaluator=None if args.no_eval else evaluator,
                max_cards=max_cards,
                max_regen=args.max_regen,
                watermark_logo_path=wm_logo,
                factcheck_data=factcheck_data,
            )
    finally:
        if args.usage_json.strip():
            usage_rec.save_merge(args.usage_json.strip())
            print(f"[usage] 토큰 사용량 기록: {args.usage_json.strip()}")

    record_eval_to_factcheck(
        fc_path,
        card_data["date"],
        track,
        eval_results,
        comic_script_factcheck=script_fc_report,
        it_card_mode=it_card_mode if track == "it" else None,
        failed_cards=failed_cards or None,
    )
    print(f"[eval] 결과 기록 완료: {fc_path}")

    needs_review_files = [r["file"] for r in eval_results if r["needs_review"]]
    if needs_review_files and os.environ.get("SLACK_WEBHOOK_URL", "").strip():
        try:
            import slack_notify  # noqa: E402
            slack_notify.send_slack(
                slack_notify.format_needs_review_message(track, card_data["date"], needs_review_files)
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[eval][WARN] needs_review 슬랙 알림 실패: {type(exc).__name__}", file=sys.stderr)

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"count={len(saved)}\n")
            f.write(f"out_dir={args.out_dir}\n")
            f.write(f"regenerations={sum(r['regenerations'] for r in eval_results)}\n")
            f.write(f"needs_review={','.join(needs_review_files)}\n")
            if track == "it":
                f.write(f"it_card_mode={it_card_mode}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"[cards][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
