#!/usr/bin/env python3
"""IT·AI 뉴스별 최대 4장 카드(IT_CARD_MODE=news4) 단위 테스트 (100% Mock, Gemini API 호출 0회)."""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import comic_pipeline as cp  # noqa: E402
import gemini_usage as gu  # noqa: E402
import generate_caption as gc  # noqa: E402
import generate_card_images as gci  # noqa: E402
import slack_notify  # noqa: E402


def _make_blank_jpg_bytes(width: int = 800, height: int = 1000, color=(247, 247, 245)) -> bytes:
    im = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _sample_it_brief(count: int = 4) -> dict:
    all_items = [
        {
            "title": "미 하원 AI 안전법 331대 0 통과",
            "summary": "미 하원이 12월 21일 AI 안전 법안을 찬성 331대 0으로 통과시켰습니다.\n이제 대통령 서명만 남겨 두고 있습니다.",
            "source_name": "Reuters",
            "source_url": "https://example.com/news1",
            "url": "https://example.com/news1",
        },
        {
            "title": "오픈AI 새 추론 모델 공개",
            "summary": "오픈AI가 코딩과 수학 성능을 높인 새 추론 모델을 공개했습니다.\n개발자 API 요금도 함께 조정했습니다.",
            "source_name": "TechCrunch",
            "source_url": "https://example.com/news2",
            "url": "https://example.com/news2",
        },
        {
            "title": "앤트로픽 기업용 에이전트 확대",
            "summary": "앤트로픽이 사내 문서와 업무 도구를 잇는 에이전트 기능을 넓혔습니다.\n보안 감사 로그 기능도 강화했습니다.",
            "source_name": "The Verge",
            "source_url": "https://example.com/news3",
            "url": "https://example.com/news3",
        },
        {
            "title": "네이버·카카오 한국어 AI 협업",
            "summary": "국내 플랫폼 업계가 한국어 특화 경량 모델 개발 속도를 높이고 있습니다.\n공공·금융 분야 도입 사례도 늘었습니다.",
            "source_name": "ZDNet Korea",
            "source_url": "https://example.com/news4",
            "url": "https://example.com/news4",
        },
    ]
    return {
        "date": "2026-12-23",
        "track": "it",
        "cover_line": "미 하원 AI 법안 통과와 빅테크 모델 경쟁",
        "items": all_items[:count],
    }


def _sample_factcheck(brief: dict) -> dict:
    return {
        "date": brief["date"],
        "track": "it",
        "results": [
            {
                "candidate_id": i,
                "verdict": "verified",
                "headline": it["title"],
                "checks": [it["summary"].replace("\n", " ")],
            }
            for i, it in enumerate(brief["items"], 1)
        ],
    }


class _FakeNews4Evaluator:
    """장면 기획 + 팩트체크 + OCR + 숫자 의미 대조를 모두 Mock 처리하는 평가기."""

    def __init__(self, brief: dict, ocr_override=None, numeric_override=None, fc_correction=False):
        self.brief = brief
        self.ocr_override = ocr_override or {}
        self.numeric_override = numeric_override or {}
        self.fc_correction = fc_correction
        self.json_stages = []
        self.ocr_calls = []
        self.numeric_calls = []
        self._card_ocr_seq = 0

    def generate_json(self, system: str, prompt: str, schema: dict, stage: str = "comic_script") -> dict:
        self.json_stages.append(stage)
        items = self.brief["items"]
        if schema is cp.IT_NEWS4_SCRIPT_SCHEMA:
            return {
                "cards": [
                    {
                        "item_index": idx,
                        "scene": f"어흥이가 안경을 고쳐 쓰며 {it['title']} 소식을 설명하는 밝은 웹툰 장면",
                        "speech": f"{idx}번 핵심 정리해 드려요",
                        "badges": [],
                    }
                    for idx, it in enumerate(items, 1)
                ]
            }
        if schema is cp.IT_NEWS4_FACTCHECK_SCHEMA:
            cards = [
                {
                    "item_index": idx,
                    "scene": f"어흥이가 안경을 고쳐 쓰며 {it['title']} 소식을 설명하는 밝은 웹툰 장면",
                    "speech": f"{idx}번 팩트체크 완료예요" if (self.fc_correction and idx == 2) else f"{idx}번 핵심 정리해 드려요",
                    "badges": [],
                }
                for idx, it in enumerate(items, 1)
            ]
            corrections = (
                [{"target": "card2.speech", "before": "2번 핵심 정리해 드려요", "after": "2번 팩트체크 완료예요", "reason": "원문 사실 반영"}]
                if self.fc_correction and len(items) >= 2
                else []
            )
            return {"corrected": bool(corrections), "corrections": corrections, "cards": cards}
        if schema is cp.COMIC_SCRIPT_SCHEMA:
            return {
                "main_title": "AI 안전법 하원 통과",
                "subtitle": "찬성 331대 0으로 통과",
                "panels": [
                    {"panel_no": i, "heading": f"{i}. 핵심 장면", "scene": "어흥이 해설", "badges": [], "speech": f"{i}컷 말풍선 대사예요", "caption": f"{i}컷 요약 캡션입니다"}
                    for i in range(1, 5)
                ],
            }
        if schema is cp.COMIC_FACTCHECK_SCHEMA:
            script = self.generate_json(system, prompt, cp.COMIC_SCRIPT_SCHEMA, stage="comic_script")
            return {"corrected": False, "corrections": [], "script": script}
        return {"passed": True, "issues": []}

    def read_comic_text(self, image_bytes: bytes, system: str, schema: dict, instruction: str = None) -> dict:
        self.ocr_calls.append({"schema": schema, "instruction": instruction, "size": len(image_bytes)})
        if schema is cp.COMIC_OCR_SCHEMA:
            # 1페이지 / 2페이지 구분을 호출 순서로 반환
            page = 1 if len(self.ocr_calls) <= 2 else 2
            p_start = 1 if page == 1 else 3
            return {
                "main_title": "AI 안전법 하원 통과",
                "subtitle": "찬성 331대 0으로 통과",
                "panels": [
                    {"heading": f"{i}. 핵심 장면", "speech": f"{i}컷 말풍선 대사예요", "caption": f"{i}컷 요약 캡션입니다"}
                    for i in range(p_start, p_start + 2)
                ],
                "extra_texts": [],
                "real_logos_detected": [],
            }

        idx = self._card_ocr_seq
        if idx in self.ocr_override:
            val = self.ocr_override[idx]
            self._card_ocr_seq += 1
            return val() if callable(val) else val

        # 기본: 현재 카드에 일치하는 정상 OCR 반환 (raw+final 2회당 1카드 진행)
        card_pos = min(idx // 2, len(self.brief["items"]) - 1)
        it = self.brief["items"][card_pos]
        speech = f"{card_pos + 1}번 팩트체크 완료예요" if (self.fc_correction and card_pos == 1) else f"{card_pos + 1}번 핵심 정리해 드려요"
        self._card_ocr_seq += 1
        return {
            "header": f"IT·AI 브리핑 · {self.brief['date'].replace('-', '.')}",
            "speech": speech,
            "title": it["title"],
            "body": it["summary"],
            "extra_texts": [],
            "real_logos_detected": [],
        }

    def check_numeric_consistency(self, ocr_text: str, reference_text: str) -> dict:
        self.numeric_calls.append((ocr_text, reference_text))
        if callable(self.numeric_override):
            return self.numeric_override(ocr_text, reference_text)
        return {"passed": True, "issues": []}


class _FakeImageClient:
    def __init__(self, fail_on_calls=None):
        self.fail_on_calls = set(fail_on_calls or [])
        self.calls = []
        self._img_bytes = _make_blank_jpg_bytes()

    def generate_image(self, prompt: str, reference_image_bytes=None, stage: str = "image_gen") -> bytes:
        call_no = len(self.calls) + 1
        self.calls.append({"call_no": call_no, "prompt": prompt, "has_ref": bool(reference_image_bytes), "stage": stage})
        if call_no in self.fail_on_calls:
            raise RuntimeError(f"모의 이미지 생성 오류 (call {call_no})")
        return self._img_bytes


class ItFourCardsTests(unittest.TestCase):
    def test_news4_four_items_produces_four_cards_no_cover_single_source_and_factcheck(self):
        brief = _sample_it_brief(4)
        fc = _sample_factcheck(brief)
        img_client = _FakeImageClient()
        evaluator = _FakeNews4Evaluator(brief, fc_correction=True)

        with tempfile.TemporaryDirectory() as tmp:
            saved, evals, script_fc, failed = gci.generate_it_news4_cards(
                brief,
                fc,
                tmp,
                img_client,
                evaluator=evaluator,
                max_cards=4,
                max_regen=1,
                log=lambda *_: None,
            )
            self.assertEqual([os.path.basename(p) for p in saved], ["01.jpg", "02.jpg", "03.jpg", "04.jpg"])
            self.assertEqual(failed, [])
            self.assertEqual(len(evals), 4)
            self.assertEqual([e["page_badge"] for e in evals], ["1 / 4", "2 / 4", "3 / 4", "4 / 4"])
            # 각 카드는 해당 뉴스의 언론사 이름만 표기 ('종합' 금지)
            self.assertEqual(
                [e["sources_line"] for e in evals],
                ["출처: Reuters", "출처: TechCrunch", "출처: The Verge", "출처: ZDNet Korea"],
            )
            for e in evals:
                self.assertNotIn("종합", e["sources_line"])
                self.assertTrue(e["passed"])
                self.assertFalse(e["needs_review"])

            # 전 카드(4장) 시나리오 기획 + 팩트체크 수행 확인
            self.assertEqual(script_fc["mode"], "news4")
            self.assertEqual(script_fc["card_count"], 4)
            self.assertTrue(script_fc["corrected"])
            self.assertEqual(evals[1]["expected"]["speech"], "2번 팩트체크 완료예요")
            self.assertIn("comic_script", evaluator.json_stages)
            self.assertIn("comic_factcheck", evaluator.json_stages)

            # 프롬프트 규칙 검증: 'IT·AI 브리핑 · 2026.12.23', '4컷' 금지, 어흥이 참고 이미지 전달, 순서 보존
            self.assertEqual(len(img_client.calls), 4)
            for idx, call in enumerate(img_client.calls):
                self.assertTrue(call["has_ref"])
                self.assertIn("IT·AI 브리핑 · 2026.12.23", call["prompt"])
                self.assertIn("'4컷'이라는 단어는 절대 넣지 마세요", call["prompt"])
                self.assertNotIn("IT·AI 4컷 브리핑", call["prompt"])
                self.assertIn(brief["items"][idx]["title"], call["prompt"])
                self.assertEqual(call["stage"], "image_gen")

            # 카드 1(331대 0, 12월 21일 포함)에 대해 숫자 대조가 실행되었는지 확인
            self.assertGreaterEqual(len(evaluator.numeric_calls), 1)
            self.assertIn("말풍선:", evaluator.numeric_calls[0][0])

            # factcheck.json 병합 기록 확인
            fc_path = os.path.join(tmp, "factcheck.json")
            gci.record_eval_to_factcheck(fc_path, brief["date"], "it", evals, comic_script_factcheck=script_fc, it_card_mode="news4")
            with open(fc_path, encoding="utf-8") as f:
                saved_fc = json.load(f)
            self.assertEqual(saved_fc["image_text_eval"]["total_cards"], 4)
            self.assertEqual(saved_fc["image_text_eval"]["it_card_mode"], "news4")

    def test_news4_three_items_produces_three_cards_never_pads(self):
        brief = _sample_it_brief(3)
        fc = _sample_factcheck(brief)
        img_client = _FakeImageClient()
        evaluator = _FakeNews4Evaluator(brief)

        with tempfile.TemporaryDirectory() as tmp:
            saved, evals, script_fc, failed = gci.generate_it_news4_cards(
                brief,
                fc,
                tmp,
                img_client,
                evaluator=evaluator,
                max_cards=4,
                log=lambda *_: None,
            )
            self.assertEqual([os.path.basename(p) for p in saved], ["01.jpg", "02.jpg", "03.jpg"])
            self.assertEqual([e["page_badge"] for e in evals], ["1 / 3", "2 / 3", "3 / 3"])
            self.assertEqual(script_fc["card_count"], 3)
            self.assertEqual(len(img_client.calls), 3)
            self.assertEqual(failed, [])

    def test_news4_ocr_checks_4cut_header_logo_extra_text_regen_limit_and_numeric_mismatch(self):
        brief = _sample_it_brief(2)
        fc = _sample_factcheck(brief)
        img_client = _FakeImageClient()
        it0, it1 = brief["items"][0], brief["items"][1]

        # 카드 1: 1차 원본 OCR에 '4컷' 헤더 + 실제 로고 + 없는 글자 감지 -> 1회 재생성 후 2차 통과
        # 카드 2: 1차·2차 모두 말풍선 오타 -> max_regen=1 한도 도달 후 needs_review=True
        ocr_map = {
            0: {
                "header": "IT·AI 4컷 브리핑 · 2026.12.23",
                "speech": "1번 핵심 정리해 드려요",
                "title": it0["title"],
                "body": it0["summary"],
                "extra_texts": ["프리뷰"],
                "real_logos_detected": ["Slack"],
            },
            1: {
                "header": "IT·AI 브리핑 · 2026.12.23",
                "speech": "1번 핵심 정리해 드려요",
                "title": it0["title"],
                "body": it0["summary"],
                "extra_texts": [],
                "real_logos_detected": [],
            },
            2: {
                "header": "IT·AI 브리핑 · 2026.12.23",
                "speech": "1번 핵심 정리해 드려요",
                "title": it0["title"],
                "body": it0["summary"],
                "extra_texts": [],
                "real_logos_detected": [],
            },
            3: {
                "header": "IT·AI 브리핑 · 2026.12.23",
                "speech": "2번 오타 오타 말풍선",
                "title": it1["title"],
                "body": it1["summary"],
                "extra_texts": [],
                "real_logos_detected": [],
            },
            4: {
                "header": "IT·AI 브리핑 · 2026.12.23",
                "speech": "2번 또 오타 말풍선",
                "title": it1["title"],
                "body": it1["summary"],
                "extra_texts": [],
                "real_logos_detected": [],
            },
        }
        evaluator = _FakeNews4Evaluator(brief, ocr_override=ocr_map)

        with tempfile.TemporaryDirectory() as tmp:
            saved, evals, _, _ = gci.generate_it_news4_cards(
                brief,
                fc,
                tmp,
                img_client,
                evaluator=evaluator,
                max_cards=4,
                max_regen=1,
                log=lambda *_: None,
            )
            self.assertEqual(len(saved), 2)
            # 카드 1은 1회 재생성 후 통과 (stage='image_regen' 확인)
            self.assertTrue(evals[0]["passed"])
            self.assertEqual(evals[0]["regenerations"], 1)
            self.assertEqual(img_client.calls[1]["stage"], "image_regen")
            # 카드 2는 max_regen=1 후에도 실패 -> needs_review=True, 총 이미지 호출 2+2=4회
            self.assertFalse(evals[1]["passed"])
            self.assertTrue(evals[1]["needs_review"])
            self.assertEqual(evals[1]["regenerations"], 1)
            self.assertEqual(len(img_client.calls), 4)

        # 말풍선 속 근거 없는 숫자(99%) 검출 확인
        num_issues = gci.check_card_numbers_against_brief(
            {"speech": "매출이 99% 급증했대요", "title": it1["title"], "body": it1["summary"]},
            "it_news_2",
            [it1],
            factcheck_data=fc,
            date_str=brief["date"],
        )
        self.assertTrue(any("99%" in msg for msg in num_issues))

    def test_partial_failure_saves_succeeded_cards_and_renumbers_page_badges_zero_extra_calls(self):
        brief = _sample_it_brief(4)
        fc = _sample_factcheck(brief)
        # 2번 카드 생성 실패 -> 1, 3, 4번 3장만 성공
        img_client = _FakeImageClient(fail_on_calls={2})

        # OCR은 성공한 1, 3, 4번 카드 순서(각 raw+final 2회)로 맞춰 응답
        succeeded_indices = [0, 2, 3]
        ocr_map = {}
        seq = 0
        for ci in succeeded_indices:
            it = brief["items"][ci]
            payload = {
                "header": "IT·AI 브리핑 · 2026.12.23",
                "speech": f"{ci + 1}번 핵심 정리해 드려요",
                "title": it["title"],
                "body": it["summary"],
                "extra_texts": [],
                "real_logos_detected": [],
            }
            ocr_map[seq] = payload
            ocr_map[seq + 1] = payload
            seq += 2
        evaluator = _FakeNews4Evaluator(brief, ocr_override=ocr_map)

        with tempfile.TemporaryDirectory() as tmp:
            # 이전 실행의 잔여 04.jpg가 남아 있어도 정리되는지 함께 검증
            with open(os.path.join(tmp, "04.jpg"), "wb") as f:
                f.write(b"stale")

            saved, evals, script_fc, failed = gci.generate_it_news4_cards(
                brief,
                fc,
                tmp,
                img_client,
                evaluator=evaluator,
                max_cards=4,
                max_regen=1,
                log=lambda *_: None,
            )
            # 성공한 3장만 저장되고 stale 04.jpg는 제거됨
            self.assertEqual(sorted(os.listdir(tmp)), ["01.jpg", "02.jpg", "03.jpg"])
            self.assertEqual([os.path.basename(p) for p in saved], ["01.jpg", "02.jpg", "03.jpg"])
            # 페이지 표시 N이 실제 성공 장수(3)에 맞춰 재조정됨 (추가 Gemini 호출 0회!)
            self.assertEqual([e["page_badge"] for e in evals], ["1 / 3", "2 / 3", "3 / 3"])
            self.assertEqual([e["source_name"] for e in evals], ["Reuters", "The Verge", "ZDNet Korea"])
            self.assertEqual(len(img_client.calls), 4)
            self.assertEqual(len(failed), 1)
            self.assertEqual(failed[0]["item_index"], 2)

            # 상단 오른쪽에 남색(#0E1A2B) 페이지 배지 픽셀이 실제 합성됐는지 확인
            with Image.open(saved[0]) as im:
                badge_region = im.crop((int(im.width * 0.78), 0, im.width, int(im.height * 0.10)))
                px_iter = badge_region.get_flattened_data() if hasattr(badge_region, "get_flattened_data") else badge_region.getdata()
                navy_pixels = sum(1 for r, g, b in px_iter if r < 35 and g < 45 and b < 65)
                self.assertGreater(navy_pixels, 100)

            # factcheck.json에 failed_cards 기록 확인
            fc_path = os.path.join(tmp, "factcheck.json")
            gci.record_eval_to_factcheck(
                fc_path, brief["date"], "it", evals, comic_script_factcheck=script_fc, it_card_mode="news4", failed_cards=failed
            )
            with open(fc_path, encoding="utf-8") as f:
                saved_fc = json.load(f)
            self.assertEqual(saved_fc["image_text_eval"]["total_cards"], 3)
            self.assertEqual(len(saved_fc["image_text_eval"]["failed_cards"]), 1)

    def test_total_failure_notifies_slack_and_raises(self):
        brief = _sample_it_brief(4)
        fc = _sample_factcheck(brief)
        img_client = _FakeImageClient(fail_on_calls={1, 2, 3, 4})
        evaluator = _FakeNews4Evaluator(brief)
        slack_msgs = []

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError) as ctx:
                gci.generate_it_news4_cards(
                    brief,
                    fc,
                    tmp,
                    img_client,
                    evaluator=evaluator,
                    max_cards=4,
                    notify_fn=slack_msgs.append,
                    log=lambda *_: None,
                )
            self.assertIn("모두 실패", str(ctx.exception))
            self.assertEqual(len(slack_msgs), 1)
            self.assertIn("[IT·AI] 2026-12-23 실패: 이미지 생성", slack_msgs[0])
            self.assertEqual([f for f in os.listdir(tmp) if f.endswith(".jpg")], [])

    def test_it_card_mode_default_news4_and_rollback_comic(self):
        brief = _sample_it_brief(4)
        fc = _sample_factcheck(brief)

        with tempfile.TemporaryDirectory() as tmp:
            card_path = os.path.join(tmp, "brief.json")
            fc_path = os.path.join(tmp, "factcheck.json")
            with open(card_path, "w", encoding="utf-8") as f:
                json.dump(brief, f, ensure_ascii=False)
            with open(fc_path, "w", encoding="utf-8") as f:
                json.dump(fc, f, ensure_ascii=False)

            # 1) 기본값(IT_CARD_MODE 미설정) -> news4 (4장)
            out_news4 = os.path.join(tmp, "out_news4")
            usage_path = os.path.join(tmp, "usage.json")
            fake_img = _FakeImageClient()
            fake_eval = _FakeNews4Evaluator(brief)
            with mock.patch.dict(os.environ, {"IT_CARD_MODE": "", "SLACK_WEBHOOK_URL": ""}, clear=False), \
                 mock.patch.object(gci, "GeminiImageClient", return_value=fake_img), \
                 mock.patch.object(gci, "GeminiTextEvaluator", return_value=fake_eval):
                rc = gci.main(["--card-json", card_path, "--factcheck-json", fc_path, "--usage-json", usage_path, "--out-dir", out_news4])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(os.listdir(out_news4)), ["01.jpg", "02.jpg", "03.jpg", "04.jpg"])
            self.assertTrue(os.path.exists(usage_path))

            # 2) 롤백(IT_CARD_MODE=comic) -> 기존 4컷 만화 2장
            out_comic = os.path.join(tmp, "out_comic")
            fake_img_comic = _FakeImageClient()
            fake_eval_comic = _FakeNews4Evaluator(brief)
            with mock.patch.dict(os.environ, {"IT_CARD_MODE": "comic", "SLACK_WEBHOOK_URL": ""}, clear=False), \
                 mock.patch.object(gci, "GeminiImageClient", return_value=fake_img_comic), \
                 mock.patch.object(gci, "GeminiTextEvaluator", return_value=fake_eval_comic):
                rc2 = gci.main(["--card-json", card_path, "--factcheck-json", fc_path, "--out-dir", out_comic])
            self.assertEqual(rc2, 0)
            self.assertEqual(sorted(os.listdir(out_comic)), ["01.jpg", "02.jpg"])

            # 3) 잘못된 IT_CARD_MODE -> 즉시 ValueError
            with mock.patch.dict(os.environ, {"IT_CARD_MODE": "invalid_mode"}, clear=False):
                with self.assertRaises(ValueError):
                    gci.main(["--card-json", card_path, "--out-dir", os.path.join(tmp, "out_bad")])

    def test_multi_news_caption_and_validation(self):
        brief = _sample_it_brief(4)
        fc = _sample_factcheck(brief)
        prompts = []

        class FakeCapLLM:
            def generate_json(self, system, prompt, schema, stage="caption"):
                prompts.append(prompt)
                return {
                    "core_line": (
                        "미 하원이 AI 안전법을 찬성 331대 0으로 통과시켰습니다\n"
                        "오픈AI 새 추론 모델과 앤트로픽 기업용 에이전트 경쟁도 빨라졌다"
                    ),
                    "question_line": "오늘 가장 눈에 띄는 변화는 뭔가요?",
                    "topic_tag": "AI뉴스",
                }

        cap = gc.generate_caption(brief, FakeCapLLM(), factcheck_data=fc)
        self.assertEqual(len(prompts), 1)
        self.assertIn("서로 다른 뉴스 2건 이상", prompts[0])
        lines = [ln for ln in cap.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], "🐯 어흥! 오늘의 IT·AI 배달 왔어요")
        self.assertEqual(lines[-1], "#어흥AI #AI뉴스")
        self.assertEqual(gc.validate_caption(cap, "it", factcheck_data=fc, brief_data=brief), [])

    def test_usage_json_profile_a_default_slack_summary_and_reuse_zero_calls(self):
        with mock.patch.dict(os.environ, {"GEMINI_COST_PROFILE": ""}, clear=False):
            self.assertEqual(gu.get_active_profile(), "A")
        self.assertEqual(gu.get_active_profile("B"), "B")

        with tempfile.TemporaryDirectory() as tmp:
            usage_path = os.path.join(tmp, "usage.json")
            r1 = gu.UsageRecorder(date_str="2026-12-23", track="it", profile="A")
            r1.record("news_select", "gemini-4-hydrogen", {"usage": {"total_input_tokens": 5000, "total_output_tokens": 600}})
            r1.save_merge(usage_path)

            r2 = gu.UsageRecorder(date_str="2026-12-23", track="it", profile="A")
            r2.record("image_gen", "gemini-nano-banana-2.1", {"usage": {"total_input_tokens": 1200, "total_output_tokens": 0}}, image_count=4, image_size="2K")
            merged = r2.save_merge(usage_path)

            self.assertEqual(merged["profile"], "A")
            self.assertEqual(merged["totals"]["image_count"], 4)
            self.assertGreater(merged["totals"]["estimated_krw"], 0)
            usage_line = gu.format_slack_usage_line(merged)
            self.assertIn("프로파일 A", usage_line)
            self.assertIn("이미지 4장", usage_line)

            msg = slack_notify.format_ready_message(
                "it", "2026-12-23", 4, "4장 완료 (재생성 0회, 검수 필요: 없음)", "https://drive.google.com/drive/folders/test", usage_summary=usage_line
            )
            self.assertIn("[IT·AI] 2026-12-23 카드 4장 준비됐어요", msg)
            self.assertIn("• API 사용량:", msg)

            # --reuse 시 기존 JPG가 있으면 Gemini 호출 0회
            out_dir = os.path.join(tmp, "cards")
            os.makedirs(out_dir, exist_ok=True)
            for i in range(1, 5):
                with open(os.path.join(out_dir, f"{i:02d}.jpg"), "wb") as f:
                    f.write(_make_blank_jpg_bytes())
            card_path = os.path.join(tmp, "brief.json")
            with open(card_path, "w", encoding="utf-8") as f:
                json.dump(_sample_it_brief(4), f, ensure_ascii=False)

            with mock.patch.object(gci, "GeminiImageClient", side_effect=AssertionError("reuse에서 Gemini 호출 금지")), \
                 mock.patch.object(gci, "GeminiTextEvaluator", side_effect=AssertionError("reuse에서 Gemini 호출 금지")):
                rc = gci.main(["--card-json", card_path, "--out-dir", out_dir, "--reuse"])
            self.assertEqual(rc, 0)

    def test_daily_it_workflow_ready_for_news4_and_rollback(self):
        wf_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "daily-it-card-brief.yml")
        )
        with open(wf_path, encoding="utf-8") as f:
            yml = f.read()

        # 임시 push 트리거 없음 + 평일 06:09 KST 기본·백업 슬롯 유지
        self.assertNotIn("\n  push:", yml)
        self.assertIn("cron: '9 21 * * 0-4'", yml)
        self.assertIn("cron: '39 21 * * 0-4'", yml)
        self.assertIn("cron: '17 22 * * 0-4'", yml)
        self.assertIn("cron: '17 0 * * 1-5'", yml)
        # 기본 news4 + IT_CARD_MODE 롤백 + 프로파일 A 기본 + usage.json 업로드·슬랙 한 줄 요약
        self.assertIn("IT_CARD_MODE: ${{ inputs.it_card_mode || vars.IT_CARD_MODE || 'news4' }}", yml)
        self.assertIn("--it-card-mode \"${IT_CARD_MODE}\"", yml)
        self.assertIn("GEMINI_COST_PROFILE: ${{ vars.GEMINI_COST_PROFILE || 'A' }}", yml)
        self.assertIn("--usage-json \"card_brief/it/${D}.usage.json\"", yml)
        self.assertIn("--remote-name usage.json", yml)


if __name__ == "__main__":
    unittest.main()
