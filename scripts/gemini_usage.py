#!/usr/bin/env python3
"""
Gemini API 단계별 설정(모델·생각 수준·최대 출력 토큰) 및 토큰 사용량 기록(usage.json).

공식 문서 확인 기준일: 2026-12-12 (Google GenAI Python SDK `client.interactions.create`)
- generation_config 파라미터:
  - `thinking_level`: "minimal" | "low" | "medium" | "high" | "xhigh"
  - `max_output_tokens`: int
- 응답 토큰 사용량(`interaction.usage`):
  - `total_input_tokens`, `total_output_tokens`, `total_thought_tokens`,
    `total_cached_tokens`, `total_tokens`

기본 정책:
- 기본 프로파일(`GEMINI_COST_PROFILE`, 기본값 "A")은 현재 운영 설정과 100% 동일하게 유지합니다
  (`thinking_level=None`, `max_output_tokens=None` → API 에 `generation_config` 미전달).
- 후보 단계(`caption`, `ocr_check`, `card_text`, `comic_script`)의 생각 수준을 낮춘
  `COST_TUNING_PRESET_B` 는 `GEMINI_COST_PROFILE=B` 로 명시 지정할 때만 활성화됩니다.
- `news_select`, `factcheck`, `comic_factcheck`, `history_research` 는 B 프로파일에서도 그대로 유지합니다.
"""
import copy
import datetime
import json
import os
from typing import Any, Dict, List, Optional

KST = datetime.timezone(datetime.timedelta(hours=9))

VALID_THINKING_LEVELS = ("minimal", "low", "medium", "high", "xhigh")

# 단계 이름 목록
STAGES = (
    "news_select",
    "factcheck",
    "card_text",
    "caption",
    "ocr_check",
    "image_gen",
    "image_regen",
    "comic_script",
    "comic_factcheck",
    "history_research",
)

# 프로파일 A (기본값): 현재 운영 설정 그대로 (model=None -> 호출부 기본 모델 유지, thinking_level=None -> 미전달)
DEFAULT_STAGE_CONFIGS: Dict[str, Dict[str, Any]] = {
    stage: {"model": None, "thinking_level": None, "max_output_tokens": None}
    for stage in STAGES
}

# 프로파일 B (비용 절감 A/B 시험용 프리셋):
# - 낮춰 볼 후보 단계만 thinking_level="low" 로 조정 (JSON 잘림 방지를 위해 max_output_tokens 는 기본값 유지)
# - news_select, factcheck, comic_factcheck, history_research 는 그대로 유지
COST_TUNING_PRESET_B: Dict[str, Dict[str, Any]] = {
    "news_select": {"model": None, "thinking_level": None, "max_output_tokens": None},
    "factcheck": {"model": None, "thinking_level": None, "max_output_tokens": None},
    "card_text": {"model": None, "thinking_level": "low", "max_output_tokens": None},
    "caption": {"model": None, "thinking_level": "low", "max_output_tokens": None},
    "ocr_check": {"model": None, "thinking_level": "low", "max_output_tokens": None},
    "image_gen": {"model": None, "thinking_level": None, "max_output_tokens": None},
    "image_regen": {"model": None, "thinking_level": None, "max_output_tokens": None},
    "comic_script": {"model": None, "thinking_level": "low", "max_output_tokens": None},
    "comic_factcheck": {"model": None, "thinking_level": None, "max_output_tokens": None},
    "history_research": {"model": None, "thinking_level": None, "max_output_tokens": None},
}

# 2026-12-12 실제 결제 내역 기반 대략 단가 (원화 추정용, 실제 청구서와 소폭 차이 가능)
# - 텍스트 모델 출력(생각 포함): ~₩10.1 / 1,000 tokens
# - 텍스트 모델 입력: ~₩1.5 / 1,000 tokens
# - 이미지 모델(Nano Banana 2.1): 2K 장당 ~₩140, 1K 장당 ~₩95
KRW_PER_1K_INPUT_TOKENS = 1.5
KRW_PER_1K_OUTPUT_TOKENS = 10.1
KRW_PER_IMAGE_2K = 140.0
KRW_PER_IMAGE_1K = 95.0


def get_active_profile(profile: Optional[str] = None) -> str:
    raw = (profile if profile is not None else os.environ.get("GEMINI_COST_PROFILE", "")).strip().upper()
    return raw if raw in ("A", "B") else "A"


def load_stage_configs(profile: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """단계별 설정(model, thinking_level, max_output_tokens)을 로드합니다.

    우선순위:
    1. 프로파일 기본값 (A=현재 운영 기본값, B=후보 단계 thinking_level 축소 프리셋)
    2. 환경변수 `GEMINI_STAGE_CONFIG_JSON` (JSON 객체)
    3. 단계별 개별 환경변수:
       - `GEMINI_STAGE_<STAGE>_MODEL`
       - `GEMINI_STAGE_<STAGE>_THINKING_LEVEL`
       - `GEMINI_STAGE_<STAGE>_MAX_OUTPUT_TOKENS`
    """
    prof = get_active_profile(profile)
    base = COST_TUNING_PRESET_B if prof == "B" else DEFAULT_STAGE_CONFIGS
    configs = copy.deepcopy(base)

    json_override = os.environ.get("GEMINI_STAGE_CONFIG_JSON", "").strip()
    if json_override:
        parsed = json.loads(json_override)
        if isinstance(parsed, dict):
            for st, cfg in parsed.items():
                if not isinstance(cfg, dict):
                    continue
                target = configs.setdefault(st, {"model": None, "thinking_level": None, "max_output_tokens": None})
                for key in ("model", "thinking_level", "max_output_tokens"):
                    if key in cfg:
                        target[key] = cfg[key]

    for stage in list(configs.keys()):
        prefix = f"GEMINI_STAGE_{stage.upper()}_"
        m = os.environ.get(prefix + "MODEL", "").strip()
        if m:
            configs[stage]["model"] = m
        tl = os.environ.get(prefix + "THINKING_LEVEL", "").strip().lower()
        if tl:
            if tl not in VALID_THINKING_LEVELS:
                raise ValueError(f"유효하지 않은 thinking_level({stage}): {tl} (허용: {VALID_THINKING_LEVELS})")
            configs[stage]["thinking_level"] = tl
        mot = os.environ.get(prefix + "MAX_OUTPUT_TOKENS", "").strip()
        if mot:
            configs[stage]["max_output_tokens"] = int(mot)

    return configs


def get_stage_config(stage: str, default_model: str = "", profile: Optional[str] = None) -> Dict[str, Any]:
    configs = load_stage_configs(profile=profile)
    cfg = dict(configs.get(stage, {"model": None, "thinking_level": None, "max_output_tokens": None}))
    if not cfg.get("model") and default_model:
        cfg["model"] = default_model
    return cfg


def build_generation_config(stage_cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Interactions API `generation_config` 딕셔너리를 만듭니다.
    설정값이 모두 비어 있으면 None 을 반환해 기존 호출과 100% 동일하게 동작합니다.
    """
    gc: Dict[str, Any] = {}
    tl = stage_cfg.get("thinking_level")
    if tl:
        if tl not in VALID_THINKING_LEVELS:
            raise ValueError(f"유효하지 않은 thinking_level: {tl}")
        gc["thinking_level"] = tl
    mot = stage_cfg.get("max_output_tokens")
    if mot is not None and int(mot) > 0:
        gc["max_output_tokens"] = int(mot)
    return gc or None


def extract_usage_from_interaction(interaction: Any) -> Dict[str, int]:
    """`interaction.usage` 에서 토큰 수치를 안전하게 추출합니다."""
    usage = getattr(interaction, "usage", None)
    if usage is None:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "thought_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 0,
        }

    def _get(attr: str) -> int:
        val = usage.get(attr, 0) if isinstance(usage, dict) else getattr(usage, attr, 0)
        try:
            return int(val or 0)
        except (TypeError, ValueError):
            return 0

    inp = _get("total_input_tokens") or _get("input_tokens")
    out = _get("total_output_tokens") or _get("output_tokens")
    thought = _get("total_thought_tokens") or _get("thought_tokens")
    cached = _get("total_cached_tokens") or _get("cached_tokens")
    total = _get("total_tokens") or (inp + out + thought)
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "thought_tokens": thought,
        "cached_tokens": cached,
        "total_tokens": total,
    }


def estimate_krw(
    input_tokens: int,
    output_tokens: int,
    thought_tokens: int,
    image_count: int = 0,
    image_size: str = "2K",
) -> float:
    text_in = (max(0, input_tokens) / 1000.0) * KRW_PER_1K_INPUT_TOKENS
    # Gemini 과금 기준 thought 토큰도 출력 토큰 단가로 청구됨
    text_out = (max(0, output_tokens + thought_tokens) / 1000.0) * KRW_PER_1K_OUTPUT_TOKENS
    per_img = KRW_PER_IMAGE_1K if str(image_size).upper() == "1K" else KRW_PER_IMAGE_2K
    img_cost = max(0, image_count) * per_img
    return round(text_in + text_out + img_cost, 1)


class UsageRecorder:
    """단계별 Gemini API 토큰·이미지 사용량을 누적하고 `usage.json` 으로 저장합니다."""

    def __init__(self, date_str: str = "", track: str = "", profile: Optional[str] = None):
        self.date_str = date_str
        self.track = track
        self.profile = get_active_profile(profile)
        self.calls: List[Dict[str, Any]] = []

    def record(
        self,
        stage: str,
        model: str,
        interaction: Any = None,
        *,
        usage_dict: Optional[Dict[str, int]] = None,
        image_count: int = 0,
        image_size: str = "2K",
        thinking_level: Optional[str] = None,
        max_output_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        u = dict(usage_dict) if usage_dict is not None else extract_usage_from_interaction(interaction)
        entry = {
            "stage": stage,
            "model": model,
            "input_tokens": int(u.get("input_tokens", 0)),
            "output_tokens": int(u.get("output_tokens", 0)),
            "thought_tokens": int(u.get("thought_tokens", 0)),
            "cached_tokens": int(u.get("cached_tokens", 0)),
            "total_tokens": int(u.get("total_tokens", 0)),
            "image_count": int(image_count),
            "image_size": image_size if image_count else "",
            "thinking_level": thinking_level,
            "max_output_tokens": max_output_tokens,
            "estimated_krw": estimate_krw(
                u.get("input_tokens", 0),
                u.get("output_tokens", 0),
                u.get("thought_tokens", 0),
                image_count=image_count,
                image_size=image_size,
            ),
            "recorded_at": datetime.datetime.now(KST).isoformat(timespec="seconds"),
        }
        self.calls.append(entry)
        return entry

    def to_dict(self) -> Dict[str, Any]:
        return summarize_calls(self.calls, date_str=self.date_str, track=self.track, profile=self.profile)

    def save_merge(self, path: str) -> Dict[str, Any]:
        """기존 `usage.json` 이 있으면 기존 calls 뒤에 현재 calls 를 이어 붙여 병합 저장합니다."""
        existing_calls: List[Dict[str, Any]] = []
        date_str = self.date_str
        track = self.track
        profile = self.profile
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    prev = json.load(f)
                if isinstance(prev, dict):
                    existing_calls = list(prev.get("calls") or [])
                    date_str = date_str or prev.get("date", "")
                    track = track or prev.get("track", "")
                    profile = prev.get("profile") or profile
            except Exception:  # noqa: BLE001
                existing_calls = []

        merged = summarize_calls(
            existing_calls + self.calls,
            date_str=date_str,
            track=track,
            profile=profile,
        )
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
            f.write("\n")
        return merged


def summarize_calls(
    calls: List[Dict[str, Any]],
    date_str: str = "",
    track: str = "",
    profile: str = "A",
) -> Dict[str, Any]:
    by_stage: Dict[str, Dict[str, Any]] = {}
    tot_in = tot_out = tot_thought = tot_cached = tot_all = tot_imgs = 0
    tot_krw = 0.0

    for c in calls:
        st = c.get("stage", "unknown")
        inp = int(c.get("input_tokens", 0))
        out = int(c.get("output_tokens", 0))
        th = int(c.get("thought_tokens", 0))
        ca = int(c.get("cached_tokens", 0))
        tt = int(c.get("total_tokens", 0)) or (inp + out + th)
        ic = int(c.get("image_count", 0))
        krw = float(c.get("estimated_krw", 0.0))

        tot_in += inp
        tot_out += out
        tot_thought += th
        tot_cached += ca
        tot_all += tt
        tot_imgs += ic
        tot_krw += krw

        agg = by_stage.setdefault(
            st,
            {
                "calls": 0,
                "model": c.get("model", ""),
                "thinking_level": c.get("thinking_level"),
                "input_tokens": 0,
                "output_tokens": 0,
                "thought_tokens": 0,
                "cached_tokens": 0,
                "total_tokens": 0,
                "image_count": 0,
                "estimated_krw": 0.0,
            },
        )
        agg["calls"] += 1
        agg["input_tokens"] += inp
        agg["output_tokens"] += out
        agg["thought_tokens"] += th
        agg["cached_tokens"] += ca
        agg["total_tokens"] += tt
        agg["image_count"] += ic
        agg["estimated_krw"] = round(agg["estimated_krw"] + krw, 1)

    return {
        "date": date_str,
        "track": track,
        "profile": profile,
        "updated_at": datetime.datetime.now(KST).isoformat(timespec="seconds"),
        "totals": {
            "calls": len(calls),
            "input_tokens": tot_in,
            "output_tokens": tot_out,
            "thought_tokens": tot_thought,
            "cached_tokens": tot_cached,
            "total_tokens": tot_all,
            "image_count": tot_imgs,
            "estimated_krw": round(tot_krw, 1),
        },
        "by_stage": by_stage,
        "calls": calls,
    }


def format_slack_usage_line(usage_doc: Dict[str, Any]) -> str:
    """슬랙 요약 알림에 붙일 하루 합계 한 줄을 만듭니다."""
    t = (usage_doc or {}).get("totals") or {}
    inp = int(t.get("input_tokens", 0))
    out = int(t.get("output_tokens", 0))
    th = int(t.get("thought_tokens", 0))
    imgs = int(t.get("image_count", 0))
    krw = int(round(float(t.get("estimated_krw", 0.0))))
    prof = (usage_doc or {}).get("profile", "A")
    return f"입력 {inp:,} / 출력 {out:,} (생각 {th:,}) 토큰 · 이미지 {imgs}장 · 예상 약 ₩{krw:,} (프로파일 {prof})"
