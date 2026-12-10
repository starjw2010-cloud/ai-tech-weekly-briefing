#!/usr/bin/env python3
"""
카드뉴스 이미지 생성기 — 트랙 공용 (world: 세계 정세 / it: IT·AI)

※ 이 파일은 두 저장소에 똑같이 들어 있습니다. 한쪽을 고치면 다른 쪽도 같이 고쳐 형식을 맞추세요.
   - starjw2010-cloud/worldwide-morning-briefing  (world)
   - starjw2010-cloud/ai-tech-weekly-briefing      (it)

카드 문구 JSON (card_brief/<track>/YYYY-MM-DD.json) 을 읽어:
  1) 뉴스 양에 따라 2~4장(한 장에 1~2건, --max-cards 로 상한 조정 가능)으로 페이지 구성
  2) Gemini 이미지 모델(기본 gemini-nano-banana-2.1, 2K)로 카드 생성
     - Pro 모델(gemini-3-pro-image)은 GEMINI_IMAGE_MODEL 설정값으로만 전환
  3) Pillow 후처리로 고정 요소 합성 후 JPG 저장:
     - 하단 왼쪽: '어흥 AI @jwka2026'
     - 하단 오른쪽 2줄: '*발표·보도 기준 · YYYY.MM.DD 기준' / '출처: 언론사명 종합'
     - 가운데 아주 옅은 워터마크 (불투명도 6%; 로고 PNG 미지정 시 '@jwka2026' 글자 워터마크)

환경 변수:
  GEMINI_API_KEY              (필수, secret)
  GEMINI_IMAGE_MODEL          (선택, 기본 gemini-nano-banana-2.1 / Pro 전환: gemini-3-pro-image)
  GEMINI_IMAGE_SIZE           (선택, 기본 2K / 1K, 2K, 4K)
  GEMINI_IMAGE_ASPECT_RATIO   (선택, 기본 4:5)
  CARD_MAX_IMAGES             (선택, 기본 4 / 테스트 시 2 등으로 제한 가능)
  CARD_WATERMARK_LOGO         (선택, 추후 어흥이 로고 PNG 경로 지정 시 글자 대신 이미지 워터마크 사용)
"""
import argparse
import base64
import io
import json
import os
import sys
import time
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

DEFAULT_IMAGE_MODEL = "gemini-nano-banana-2.1"
DEFAULT_IMAGE_SIZE = "2K"
DEFAULT_ASPECT_RATIO = "4:5"
DEFAULT_MAX_CARDS = 4

BRAND_LEFT_TEXT = "어흥 AI @jwka2026"
WATERMARK_TEXT = "@jwka2026"
WATERMARK_OPACITY = 0.06  # 5~7% 범위 중앙값 (6%)

EXACT_KOREAN_INSTRUCTION = (
    "카드 안의 한국어 글자는 아래 문구 그대로, 한 글자도 바꾸지 말고 "
    "또박또박 꾹꾹 눌러서 정확하게 써 주세요."
)

TRACK_STYLE = {
    "world": {
        "badge": "세계 정세 브리핑",
        "palette": (
            "차분하고 신뢰감 있는 에디토리얼 뉴스 카드 디자인. "
            "깔끔한 오프화이트(#F8F9FA) 배경에 딥 네이비(#14213D) 포인트와 절제된 슬레이트 그레이 보조색. "
            "정치적 편향이나 과장 없는 절제된 미니멀 아이콘/인포그래픽 요소만 살짝 배치."
        ),
    },
    "it": {
        "badge": "IT·AI 브리핑",
        "palette": (
            "세련되고 깔끔한 테크 에디토리얼 뉴스 카드 디자인. "
            "깔끔한 화이트/라이트 그레이(#F7F9FC) 배경에 딥 인디고(#1E293B)와 블루(#2563EB) 포인트. "
            "모던하고 정돈된 미니멀 테크 아이콘/그래픽 요소만 살짝 배치."
        ),
    },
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


def plan_cards(items: List[dict], max_cards: int = DEFAULT_MAX_CARDS) -> List[List[dict]]:
    """뉴스 건수에 맞춰 2~4장(한 장당 1~2건)으로 카드를 유동 분배합니다."""
    if not items:
        raise ValueError("카드에 넣을 뉴스 항목이 없습니다.")
    cap = max(1, min(4, int(max_cards)))
    # 한 장당 최대 2건이므로 cap*2건을 넘는 항목은 상위 항목만 사용
    selected = list(items[: cap * 2])
    n = len(selected)
    if n <= cap:
        return [[it] for it in selected]

    # cap 장에 1~2건씩 균형 배분 (예: 3건/2장 -> [2, 1], 4건/2장 -> [2, 2], 4건/3장 -> [2, 1, 1])
    two_item_cards = n - cap
    pages: List[List[dict]] = []
    idx = 0
    for i in range(cap):
        take = 2 if i < two_item_cards else 1
        pages.append(selected[idx : idx + take])
        idx += take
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
    shown = "·".join(names[:3])
    return f"출처: {shown} 종합"


def build_card_prompt(
    track: str,
    date_str: str,
    page_num: int,
    total_pages: int,
    page_items: List[dict],
) -> str:
    style = TRACK_STYLE.get(track, TRACK_STYLE["world"])
    date_dot = date_str.replace("-", ".")
    item_blocks = []
    for idx, it in enumerate(page_items, 1):
        lines = [ln.strip() for ln in (it.get("summary") or "").splitlines() if ln.strip()]
        summary_block = "\n".join(f"    {ln}" for ln in lines)
        prefix = f"[뉴스 {idx}]" if len(page_items) > 1 else "[핵심 뉴스]"
        item_blocks.append(
            f"{prefix}\n"
            f"  제목: {it['title']}\n"
            f"  요약:\n{summary_block}"
        )

    layout_hint = (
        "한 장에 뉴스 2건이 들어가므로 위·아래 두 개의 깔끔한 카드 블록으로 나누어 넉넉한 여백과 높은 가독성을 유지하세요."
        if len(page_items) > 1
        else "한 장에 뉴스 1건이 들어가므로 제목을 크고 또렷하게, 요약 2줄을 읽기 편한 행간으로 중앙에 배치하세요."
    )

    return "\n".join(
        [
            EXACT_KOREAN_INSTRUCTION,
            "",
            f"스타일: {style['palette']}",
            f"비율: 4:5 세로형 SNS 카드뉴스 (고대비, 모바일 화면에서 글자가 선명하게 읽히도록 산세리프 고딕체 사용).",
            "",
            "상단 헤더 구성:",
            f"- 상단 왼쪽: '{style['badge']} · {date_dot}'",
            f"- 상단 오른쪽: '{page_num} / {total_pages}' 페이지 표시 (작고 깔끔한 배지 또는 텍스트)",
            "",
            f"본문 구성 ({layout_hint}):",
            *item_blocks,
            "",
            "필수 제약 (반드시 지키세요):",
            "- 아래쪽 약 90px(이미지 전체 높이의 하단 약 8% 영역)은 완전히 비워 둔 깨끗한 단색 여백으로 남기세요.",
            "- 로고, 계정명(@아이디), 출처, 기준일, 워터마크는 절대 그리지 마세요 (후처리 코드가 합성합니다).",
            "- 위 문구에 없는 추가 글자, 영문 장식 문구, 임의의 숫자나 그래프 라벨을 넣지 마세요.",
            "- 한국어 글자가 뭉개지거나 오타가 나지 않도록 자간과 크기를 넉넉하게 잡으세요.",
        ]
    )


def _load_font(candidates: List[str], size: int) -> ImageFont.FreeTypeFont:
    for path in candidates:
        if os.path.exists(path):
            # NotoSansCJK .ttc 에는 JP/KR/SC/TC/HK 가 들어 있어 KR 페이스를 우선 선택
            if path.endswith(".ttc"):
                for idx in range(5):
                    try:
                        f = ImageFont.truetype(path, size=size, index=idx)
                        name = " ".join(f.getname())
                        if "KR" in name:
                            return f
                    except Exception:
                        break
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _avg_luminance(img: Image.Image, box: Tuple[int, int, int, int]) -> float:
    crop = img.crop(box).convert("L")
    hist = crop.histogram()
    total = sum(hist) or 1
    return sum(i * c for i, c in enumerate(hist)) / total


def apply_fixed_overlay(
    img: Image.Image,
    date_str: str,
    sources_line: str,
    watermark_logo_path: Optional[str] = None,
    watermark_opacity: float = WATERMARK_OPACITY,
) -> Image.Image:
    """생성된 카드 이미지에 고정 하단 정보와 가운데 옅은 워터마크를 합성합니다."""
    base = img.convert("RGBA")
    w, h = base.size

    # 하단 영역 (~8%, 1K 기준 약 90px / 2K 기준 약 184px)
    bar_h = max(84, int(round(h * 0.08)))
    bar_top = h - bar_h
    pad_x = max(24, int(round(w * 0.045)))

    # 하단 영역 밝기에 맞춰 글자색·구분선 자동 선택
    bottom_lum = _avg_luminance(base, (0, bar_top, w, h))
    is_dark_bottom = bottom_lum < 128

    if is_dark_bottom:
        bar_fill = (16, 20, 28, 220)
        divider_color = (255, 255, 255, 45)
        left_color = (242, 245, 250, 240)
        right_color = (205, 212, 224, 225)
    else:
        bar_fill = (248, 249, 251, 232)
        divider_color = (20, 33, 61, 35)
        left_color = (28, 36, 52, 235)
        right_color = (82, 92, 108, 225)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 1) 가운데 아주 옅은 워터마크 (불투명도 5~7%, 기본 6%)
    op = max(0.05, min(0.07, float(watermark_opacity)))
    center_lum = _avg_luminance(base, (w // 4, h // 4, w * 3 // 4, h * 3 // 4))
    wm_alpha = int(round(255 * op))

    if watermark_logo_path and os.path.exists(watermark_logo_path):
        logo = Image.open(watermark_logo_path).convert("RGBA")
        target_w = int(round(w * 0.36))
        ratio = target_w / max(1, logo.width)
        target_h = max(1, int(round(logo.height * ratio)))
        logo = logo.resize((target_w, target_h), Image.Resampling.LANCZOS)
        r, g, b, a = logo.split()
        a = a.point(lambda px: int(round(px * op)))
        logo = Image.merge("RGBA", (r, g, b, a))
        lx = (w - target_w) // 2
        ly = (bar_top - target_h) // 2
        overlay.alpha_composite(logo, (lx, ly))
    else:
        wm_size = max(36, int(round(w * 0.095)))
        wm_font = _load_font(FONT_CANDIDATES_BOLD, wm_size)
        wm_rgb = (255, 255, 255) if center_lum < 128 else (15, 23, 42)
        bbox = draw.textbbox((0, 0), WATERMARK_TEXT, font=wm_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        wx = (w - tw) // 2 - bbox[0]
        wy = (bar_top - th) // 2 - bbox[1]
        draw.text((wx, wy), WATERMARK_TEXT, font=wm_font, fill=(*wm_rgb, wm_alpha))

    # 2) 하단 고정 바 + 구분선
    draw.rectangle([(0, bar_top), (w, h)], fill=bar_fill)
    line_w = max(1, int(round(h / 1000)))
    draw.line([(pad_x, bar_top), (w - pad_x, bar_top)], fill=divider_color, width=line_w)

    # 3) 하단 왼쪽: '어흥 AI @jwka2026'
    left_size = max(16, int(round(bar_h * 0.27)))
    left_font = _load_font(FONT_CANDIDATES_BOLD, left_size)
    lb = draw.textbbox((0, 0), BRAND_LEFT_TEXT, font=left_font)
    lh = lb[3] - lb[1]
    ly = bar_top + (bar_h - lh) // 2 - lb[1]
    draw.text((pad_x, ly), BRAND_LEFT_TEXT, font=left_font, fill=left_color)

    # 4) 하단 오른쪽 2줄: '*발표·보도 기준 · YYYY.MM.DD 기준' / '출처: 언론사명 종합'
    date_dot = date_str.replace("-", ".")
    line1 = f"*발표·보도 기준 · {date_dot} 기준"
    line2 = sources_line

    right_size = max(13, int(round(bar_h * 0.21)))
    right_font = _load_font(FONT_CANDIDATES_REGULAR, right_size)

    # 오른쪽 텍스트가 왼쪽 브랜드와 겹치지 않도록 최대 폭 확인 후 필요 시 폰트 축소
    left_right_edge = pad_x + (lb[2] - lb[0]) + int(round(w * 0.04))
    max_right_w = max(100, w - pad_x - left_right_edge)
    while right_size > 11:
        b1 = draw.textbbox((0, 0), line1, font=right_font)
        b2 = draw.textbbox((0, 0), line2, font=right_font)
        if max(b1[2] - b1[0], b2[2] - b2[0]) <= max_right_w:
            break
        right_size -= 2
        right_font = _load_font(FONT_CANDIDATES_REGULAR, right_size)

    b1 = draw.textbbox((0, 0), line1, font=right_font)
    b2 = draw.textbbox((0, 0), line2, font=right_font)
    h1, h2 = b1[3] - b1[1], b2[3] - b2[1]
    gap = max(4, int(round(bar_h * 0.09)))
    total_rh = h1 + gap + h2
    top_y = bar_top + (bar_h - total_rh) // 2

    x1 = w - pad_x - (b1[2] - b1[0]) - b1[0]
    x2 = w - pad_x - (b2[2] - b2[0]) - b2[0]
    draw.text((x1, top_y - b1[1]), line1, font=right_font, fill=right_color)
    draw.text((x2, top_y + h1 + gap - b2[1]), line2, font=right_font, fill=right_color)

    merged = Image.alpha_composite(base, overlay)
    return merged.convert("RGB")


class GeminiImageClient:
    """google-genai SDK (Interactions API) 이미지 생성 래퍼."""

    def __init__(self, model: str, image_size: str = DEFAULT_IMAGE_SIZE, aspect_ratio: str = DEFAULT_ASPECT_RATIO):
        from google import genai

        if not os.environ.get("GEMINI_API_KEY"):
            raise RuntimeError("GEMINI_API_KEY 가 비어 있습니다. GitHub Actions secret 을 확인하세요.")
        self.client = genai.Client()
        self.model = model
        self.image_size = image_size
        self.aspect_ratio = aspect_ratio

    def generate_image(self, prompt: str) -> bytes:
        last_exc = None
        for attempt in range(1, 4):
            try:
                interaction = self.client.interactions.create(
                    model=self.model,
                    input=prompt,
                    response_format={
                        "type": "image",
                        "aspect_ratio": self.aspect_ratio,
                        "image_size": self.image_size,
                    },
                    store=False,
                )
                out_img = getattr(interaction, "output_image", None)
                data = getattr(out_img, "data", None) if out_img is not None else None
                if not data:
                    raise RuntimeError("Gemini 응답에 output_image.data 가 없습니다.")
                if isinstance(data, bytes):
                    return data
                return base64.b64decode(data)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                wait = (20 if "429" in str(exc) else 5) * attempt
                print(f"[image][WARN] 생성 실패 ({attempt}/3): {exc} → {wait}s 후 재시도", file=sys.stderr)
                time.sleep(wait)
        raise RuntimeError(f"Gemini 이미지 생성이 3회 연속 실패했습니다: {last_exc}")


def generate_cards(
    card_data: dict,
    out_dir: str,
    image_client,
    max_cards: int = DEFAULT_MAX_CARDS,
    watermark_logo_path: Optional[str] = None,
    log=print,
) -> List[str]:
    date_str = card_data["date"]
    track = card_data["track"]
    items = card_data["items"]

    pages = plan_cards(items, max_cards=max_cards)
    total = len(pages)
    os.makedirs(out_dir, exist_ok=True)
    log(f"[cards:{track}] 총 {len(items)}건 → {total}장 구성 (상한 {max_cards}장)")

    saved: List[str] = []
    for idx, page_items in enumerate(pages, 1):
        prompt = build_card_prompt(track, date_str, idx, total, page_items)
        log(f"[cards:{track}] {idx}/{total}장 생성 중 ({len(page_items)}건 포함)...")
        raw_bytes = image_client.generate_image(prompt)
        img = Image.open(io.BytesIO(raw_bytes))
        sources_line = format_sources_line(page_items, all_items=items)
        final_img = apply_fixed_overlay(
            img,
            date_str=date_str,
            sources_line=sources_line,
            watermark_logo_path=watermark_logo_path,
        )
        out_path = os.path.join(out_dir, f"{idx:02d}.jpg")
        final_img.save(out_path, format="JPEG", quality=92, optimize=True)
        log(f"[cards:{track}] 저장 완료: {out_path} ({final_img.width}x{final_img.height})")
        saved.append(out_path)
    return saved


def main() -> int:
    ap = argparse.ArgumentParser(description="카드뉴스 JPG 이미지 생성 (Gemini + Pillow 고정 요소 오버레이)")
    ap.add_argument("--card-json", required=True, help="카드 문구 JSON 경로")
    ap.add_argument("--out-dir", required=True, help="JPG 저장 디렉토리 (예: cards/world/2026-12-10)")
    ap.add_argument("--model", default="", help="이미지 모델 (기본 env GEMINI_IMAGE_MODEL 또는 gemini-nano-banana-2.1)")
    ap.add_argument("--image-size", default="", help="해상도 (기본 env GEMINI_IMAGE_SIZE 또는 2K)")
    ap.add_argument("--aspect-ratio", default="", help="비율 (기본 env GEMINI_IMAGE_ASPECT_RATIO 또는 4:5)")
    ap.add_argument("--max-cards", type=int, default=0, help="최대 카드 장수 (1~4, 미지정 시 env CARD_MAX_IMAGES 또는 4)")
    ap.add_argument("--watermark-logo", default="", help="워터마크 PNG 경로 (미지정 시 '@jwka2026' 텍스트)")
    args = ap.parse_args()

    with open(args.card_json, encoding="utf-8") as f:
        card_data = json.load(f)

    model = args.model.strip() or os.environ.get("GEMINI_IMAGE_MODEL", "").strip() or DEFAULT_IMAGE_MODEL
    image_size = args.image_size.strip() or os.environ.get("GEMINI_IMAGE_SIZE", "").strip() or DEFAULT_IMAGE_SIZE
    aspect_ratio = args.aspect_ratio.strip() or os.environ.get("GEMINI_IMAGE_ASPECT_RATIO", "").strip() or DEFAULT_ASPECT_RATIO
    env_max = os.environ.get("CARD_MAX_IMAGES", "").strip()
    max_cards = args.max_cards or (int(env_max) if env_max else DEFAULT_MAX_CARDS)
    wm_logo = args.watermark_logo.strip() or os.environ.get("CARD_WATERMARK_LOGO", "").strip() or None

    print(f"[cards] model={model}, size={image_size}, ratio={aspect_ratio}, max_cards={max_cards}")
    client = GeminiImageClient(model=model, image_size=image_size, aspect_ratio=aspect_ratio)
    saved = generate_cards(
        card_data,
        args.out_dir,
        client,
        max_cards=max_cards,
        watermark_logo_path=wm_logo,
    )

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"count={len(saved)}\n")
            f.write(f"out_dir={args.out_dir}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"[cards][ERROR] {e}", file=sys.stderr)
        sys.exit(1)
