"""카드 문구·팩트체크·카드 이미지·글자 검사(Eval)·드라이브 경로 단위 테스트 (네트워크·API 키 불필요)

실행: python3 -m unittest discover -s tests -v
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import drive_client  # noqa: E402
import generate_card_brief as gcb  # noqa: E402
import generate_card_images as gci  # noqa: E402

RAW = {
    "date": "2026-12-10",
    "deep_dives": [
        {
            "domain": "지정학 및 외교 안보",
            "articles": [
                {"title": "美·우크라·유럽·나토, 수일 내 브뤼셀서 전후 안보 논의", "source": "연합뉴스", "link": "https://n/1", "pub_kst": "12/10 05:00"},
                {"title": "세계 정상 인천으로…부평구 G20 유치 총력", "source": "서울경제TV", "link": "https://n/2", "pub_kst": "12/10 05:10"},
            ],
        },
        {
            "domain": "글로벌 통상 및 규제",
            "articles": [
                {"title": "앤디 김 \"美, 韓에 착취적 정책…투자 요구하며 관세로 발목\"", "source": "KBS 뉴스", "link": "https://n/3", "pub_kst": "12/10 04:00"},
            ],
        },
    ],
    "quick_radar": [
        {"tag": "중동·유가", "article": {"title": "국제유가 이틀째 하락…OPEC+ 증산 우려", "source": "한국경제", "link": "https://n/4", "pub_kst": "12/10 03:00"}},
        {"tag": "미국·금리", "article": None},
    ],
}

GOOD_ITEMS = [
    {"candidate_id": "C1", "title": "브뤼셀서 종전 후 안보 회의", "summary_line1": "미국과 유럽, 우크라이나가 곧 안보 틀을 논의한다.", "summary_line2": "휴전 이후 방위 보장 방식이 핵심 쟁점이다."},
    {"candidate_id": "C3", "title": "앤디 김, 대미 투자 압박 비판", "summary_line1": "미 상원의원이 관세와 비자 규제를 함께 지적했다.", "summary_line2": "한국 기업 대미 투자 여건에 부담이 커질 전망이다."},
    {"candidate_id": "C4", "title": "유가 약세 이어져", "summary_line1": "산유국 증산 가능성에 국제유가가 이틀 연속 내렸다.", "summary_line2": "물가 둔화 기대 속 정유업계 마진은 압박받는다."},
]


def fc_pass(items):
    return {
        "results": [
            {
                "candidate_id": it["candidate_id"],
                "verdict": "verified",
                "title": it["title"],
                "summary_line1": it["summary_line1"],
                "summary_line2": it["summary_line2"],
                "checks": ["원문 일치"],
                "issues": [],
            }
            for it in items
        ]
    }


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def generate_json(self, system, prompt, schema, use_search):
        self.calls.append({"system": system, "prompt": prompt, "use_search": use_search})
        return self.responses.pop(0)


class FakeImageClient:
    def __init__(self, bg=(247, 247, 245), size=(928, 1152)):
        self.bg = bg
        self.size = size
        self.prompts = []

    def generate_image(self, prompt: str) -> bytes:
        self.prompts.append(prompt)
        img = Image.new("RGB", self.size, self.bg)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


class FakeEvaluator:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def read_card_text(self, image_bytes: bytes, kind: str) -> dict:
        self.calls += 1
        return self.responses.pop(0)


def quiet(*_a, **_k):
    pass


class CardBriefTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(gcb, "hunspell_suspects", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def test_candidates_skip_missing_and_number(self):
        cands = gcb.build_candidates(RAW)
        self.assertEqual([c["id"] for c in cands], ["C1", "C2", "C3", "C4"])
        self.assertEqual(cands[3]["source_name"], "한국경제")

    def test_happy_path_output_contract(self):
        llm = FakeLLM([
            {"cover_line": "유럽 안보·대미 통상·유가 점검", "items": GOOD_ITEMS},
            fc_pass(GOOD_ITEMS),
            {"items": GOOD_ITEMS, "corrections": []},
        ])
        report = []
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet, factcheck_report=report)
        self.assertEqual(set(card), {"date", "track", "cover_line", "items"})
        self.assertEqual(card["cover_line"], "유럽 안보·대미 통상·유가 점검")
        self.assertEqual(card["date"], "2026-12-10")
        self.assertEqual(card["track"], "world")
        self.assertEqual(len(card["items"]), 3)
        self.assertEqual(len(report), 3)
        first = card["items"][0]
        self.assertEqual(set(first), {"title", "summary", "source_name", "source_url", "url"})
        self.assertEqual(first["url"], first["source_url"])
        self.assertEqual(first["source_name"], "연합뉴스")
        self.assertEqual(first["source_url"], "https://n/1")
        self.assertTrue(llm.calls[0]["use_search"])
        self.assertTrue(llm.calls[1]["use_search"])
        self.assertFalse(llm.calls[2]["use_search"])

    def test_factcheck_drops_unverified_and_repicks(self):
        fc_drop = fc_pass(GOOD_ITEMS)
        fc_drop["results"][1]["verdict"] = "unverified"
        fc_drop["results"][1]["issues"] = ["발언 수치 원문 미확인"]
        alt_items = [
            GOOD_ITEMS[0],
            {"candidate_id": "C2", "title": "인천 부평구 G20 유치 추진", "summary_line1": "부평구가 국제 정상회의 유치를 위한 준비에 나섰다.", "summary_line2": "지역 인프라와 교통 여건 점검이 함께 진행 중이다."},
            GOOD_ITEMS[2],
        ]
        llm = FakeLLM([
            {"items": GOOD_ITEMS}, fc_drop,
            {"items": alt_items}, fc_pass(alt_items), {"items": alt_items, "corrections": []},
        ])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertEqual(len(card["items"]), 3)
        self.assertNotIn("- C3 |", llm.calls[2]["prompt"])
        self.assertEqual(card["items"][1]["source_name"], "서울경제TV")

    def test_factcheck_final_attempt_allows_two_verified_items(self):
        fc_drop = fc_pass(GOOD_ITEMS)
        fc_drop["results"][1]["verdict"] = "unverified"
        two_items = [GOOD_ITEMS[0], GOOD_ITEMS[2]]
        llm = FakeLLM([{"items": GOOD_ITEMS}, fc_drop, {"items": two_items, "corrections": []}])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, max_attempts=1, log=quiet)
        self.assertEqual(len(card["items"]), 2)

    def test_proofreader_changing_numbers_reverted(self):
        num_items = [
            dict(GOOD_ITEMS[0], summary_line1="미·유럽·우크라가 12일 브뤼셀에서 안보를 논의한다."),
            GOOD_ITEMS[1],
            GOOD_ITEMS[2],
        ]
        altered = [
            dict(GOOD_ITEMS[0], summary_line1="미·유럽·우크라가 15일 브뤼셀에서 안보를 논의한다."),
            GOOD_ITEMS[1],
            GOOD_ITEMS[2],
        ]
        llm = FakeLLM([{"items": num_items}, fc_pass(num_items), {"items": altered, "corrections": []}])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertIn("12일", card["items"][0]["summary"])

    def test_too_long_title_triggers_rewrite_with_feedback(self):
        bad = [dict(GOOD_ITEMS[0], title="브뤼셀에서 미국 유럽 우크라이나 나토가 전후 안보 논의")] + GOOD_ITEMS[1:]
        llm = FakeLLM([
            {"items": bad}, fc_pass(bad), {"items": bad, "corrections": []},
            {"items": GOOD_ITEMS}, fc_pass(GOOD_ITEMS), {"items": GOOD_ITEMS, "corrections": []},
        ])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertEqual(len(card["items"]), 3)
        self.assertIn("20자 이내로 줄이세요", llm.calls[3]["prompt"])

    def test_copied_headline_rejected(self):
        copied = [dict(GOOD_ITEMS[0], summary_line1="美·우크라·유럽·나토, 수일 내 브뤼셀서 전후 안보 논의")] + GOOD_ITEMS[1:]
        errors = gcb.validate_items(copied, {c["id"]: c for c in gcb.build_candidates(RAW)}, 12)
        self.assertTrue(any("베끼지" in e for e in errors), errors)


class TrackTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(gcb, "hunspell_suspects", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def test_world_rejects_loaded_or_assertive_wording(self):
        cands = {c["id"]: c for c in gcb.build_candidates(RAW)}
        biased = [dict(GOOD_ITEMS[1], summary_line2="결국 한국 기업이 손해를 볼 것이다!")] + [GOOD_ITEMS[0], GOOD_ITEMS[2]]
        errs = gcb.validate_items(biased, cands, 12, track="world")
        self.assertTrue(any("중립성" in e for e in errs), errs)
        self.assertFalse(any("중립성" in e for e in gcb.validate_items(biased, cands, 12, track="it")))

    def test_it_track_contract_and_global_feeds(self):
        raw_it = {
            "deep_dives": [{"domain": "AI 모델 · 에이전트 · 오픈 웨이트", "articles": [
                {"title": "OpenAI, 새 추론 모델 공개", "source": "전자신문", "link": "https://i/1", "pub_kst": "12/10 05:00"}]}],
            "quick_radar": [{"tag": "사이버보안", "article": {"title": "대형 랜섬웨어 공격 확산", "source": "보안뉴스", "link": "https://i/2", "pub_kst": "12/10 04:00"}}],
            "global_tech_feeds": [{"title": "Hugging Face releases new open model", "source": "Hugging Face Blog", "link": "https://i/3", "pub_kst": "12/10 03:00"}],
        }
        items = [
            {"candidate_id": "C1", "title": "오픈AI 추론 모델 공개", "summary_line1": "오픈AI가 복잡한 문제 풀이용 새 모델을 내놨다.", "summary_line2": "개발자용 API 제공 일정도 함께 밝혔다."},
            {"candidate_id": "C2", "title": "랜섬웨어 피해 확산", "summary_line1": "여러 기업이 데이터 암호화 공격을 받았다.", "summary_line2": "보안 당국은 백업 점검을 권고했다."},
            {"candidate_id": "C3", "title": "허깅페이스 새 공개 모델", "summary_line1": "허깅페이스가 누구나 쓸 수 있는 모델을 공개했다.", "summary_line2": "오픈 웨이트 생태계 선택지가 늘었다."},
        ]
        llm = FakeLLM([{"cover_line": "AI 추론 모델·보안·오픈소스 동향", "items": items}, fc_pass(items), {"items": items, "corrections": []}])
        card = gcb.generate_card_brief(raw_it, "2026-12-10", llm, track="it", log=quiet)
        self.assertEqual(card["track"], "it")
        self.assertEqual(card["items"][2]["source_name"], "Hugging Face Blog")


class CardImagesAndEvalTests(unittest.TestCase):
    def _sample_card_data(self):
        return {
            "date": "2026-12-10",
            "track": "world",
            "cover_line": "오늘의 세계 정세 핵심 3선",
            "items": [
                {"title": "북한군 5만 파병설…유럽 확전 우려", "summary": "젤렌스키 대통령은 러가 북한군 5만 명 추가 파병을 계획한다고 밝혔다.\n그는 유럽 확전 우려를 제기했고 러 외무부는 파병 보류설을 반박했다.", "source_name": "YTN", "source_url": "https://n/1"},
                {"title": "ASML, 미 대중 규제 확대 우려", "summary": "ASML은 미 의회의 반도체 규제 강화가 역효과를 낼 것이라 밝혔다.\n미 의회는 동맹국 동참 법안을 추진했고 사측은 원자재 보복을 거론했다.", "source_name": "전자신문", "source_url": "https://n/2"},
                {"title": "미 기준금리 인상에도 국채 금리 하락", "summary": "미 연준이 금리를 0.25%p 올렸고 10년물 국채 수익률은 하락했다.\n내년 2차례 추가 긴축 시사로 성장 부담이 거론되며 채권 값이 올랐다.", "source_name": "연합뉴스", "source_url": "https://n/3"},
            ],
        }

    def test_plan_cards_cover_plus_one_news_per_card(self):
        data = self._sample_card_data()
        p3 = gci.plan_cards(data, max_cards=3)
        self.assertEqual([p["kind"] for p in p3], ["cover", "news", "news"])
        self.assertEqual(len(p3[1]["items"]), 1)
        p4 = gci.plan_cards(data, max_cards=4)
        self.assertEqual([p["kind"] for p in p4], ["cover", "news", "news", "news"])

    def test_prompt_has_illustration_palette_and_rules(self):
        data = self._sample_card_data()
        pages = gci.plan_cards(data, max_cards=3)
        cover_p = gci.build_card_prompt("world", "2026-12-10", 1, 3, pages[0])
        news_p = gci.build_card_prompt("world", "2026-12-10", 2, 3, pages[1])
        for p in (cover_p, news_p):
            self.assertIn(gci.EXACT_KOREAN_INSTRUCTION, p)
            self.assertIn("#0E1A2B", p)
            self.assertIn("#F28C28", p)
            self.assertIn("얼굴", p)
            self.assertIn("로고", p)
            self.assertIn("90px", p)
        self.assertIn("1 / 3", cover_p)
        self.assertIn("오늘의 세계 정세 핵심 3선", cover_p)
        self.assertIn("2 / 3", news_p)
        self.assertIn("55~60%", news_p)

    def test_eval_catches_line_wrap_duplicate_char_regression(self):
        """2026-12-10 world 01.jpg 에서 발생한 '러 / 러 외무부' 줄바꿈 중복 회귀 테스트."""
        expected = {
            "title": "북한군 5만 파병설…유럽 확전 우려",
            "body": "젤렌스키 대통령은 러가 북한군 5만 명 추가 파병을 계획한다고 밝혔다.\n그는 유럽 확전 우려를 제기했고 러 외무부는 파병 보류설을 반박했다.",
        }
        buggy_ocr = {
            "header": "세계 정세 브리핑 · 2026.12.10",
            "title": "북한군 5만 파병설…유럽 확전 우려",
            "body": "젤렌스키 대통령은 러가 북한군 5만 명\n추가 파병을 계획한다고 밝혔다.\n그는 유럽 확전 우려를 제기했고 러\n러 외무부는 파병 보류설을 반박했다.",
        }
        res = gci.compare_card_text(expected, buggy_ocr)
        self.assertFalse(res["passed"])
        self.assertEqual(res["diffs"][0]["field"], "body")
        self.assertIn("러", res["diffs"][0]["detail"])

        # 정상 줄바꿈 + 불릿은 통과해야 함
        clean_ocr = {
            "header": "세계 정세 브리핑 · 2026.12.10",
            "title": "북한군 5만 파병설…유럽 확전 우려",
            "body": "• 젤렌스키 대통령은 러가 북한군 5만 명\n추가 파병을 계획한다고 밝혔다.\n• 그는 유럽 확전 우려를 제기했고 러\n외무부는 파병 보류설을 반박했다.",
        }
        self.assertTrue(gci.compare_card_text(expected, clean_ocr)["passed"])

    def test_eval_regenerates_up_to_two_times_and_marks_needs_review(self):
        data = self._sample_card_data()
        # max_cards=2 -> 표지 1 + 뉴스 1
        # 표지: 1회 원본 불일치 -> 2회 원본 통과 + 최종본 통과 (regenerations=1, needs_review=False)
        # 뉴스: 3회 모두 원본 불일치 -> regenerations=2, needs_review=True
        ev = FakeEvaluator([
            {"header": "세계 정세 브리핑", "title": "오늘의 세계 정세 핵심 오타", "body": ""},
            {"header": "세계 정세 브리핑", "title": "오늘의 세계 정세 핵심 3선", "body": ""},
            {"header": "세계 정세 브리핑", "title": "오늘의 세계 정세 핵심 3선", "body": ""},  # 최종본 OCR 통과
            {"header": "세계 정세 브리핑", "title": "북한군 5만 파병설…유럽 확전 우려", "body": "오타1"},
            {"header": "세계 정세 브리핑", "title": "북한군 5만 파병설…유럽 확전 우려", "body": "오타2"},
            {"header": "세계 정세 브리핑", "title": "북한군 5만 파병설…유럽 확전 우려", "body": "오타3"},
        ])
        img_client = FakeImageClient()
        with tempfile.TemporaryDirectory() as tmp:
            paths, evals = gci.generate_cards(data, tmp, img_client, evaluator=ev, max_cards=2, max_regen=2, log=quiet)
            self.assertEqual([os.path.basename(p) for p in paths], ["01.jpg", "02.jpg"])
            self.assertEqual(ev.calls, 6)
            self.assertEqual(evals[0]["regenerations"], 1)
            self.assertFalse(evals[0]["needs_review"])
            self.assertTrue(evals[0]["final_image_passed"])
            self.assertEqual(evals[1]["regenerations"], 2)
            self.assertTrue(evals[1]["needs_review"])
            fc_path = os.path.join(tmp, "factcheck.json")
            gci.record_eval_to_factcheck(fc_path, "2026-12-10", "world", evals)
            with open(fc_path, encoding="utf-8") as f:
                saved_fc = json.load(f)
            self.assertEqual(saved_fc["image_text_eval"]["needs_review_files"], ["02.jpg"])
            self.assertEqual(saved_fc["image_text_eval"]["total_regenerations"], 3)
            with Image.open(paths[0]) as im:
                self.assertEqual(im.format, "JPEG")

    def test_brand_logo_assets_exist_and_overlay_runs(self):
        self.assertTrue(os.path.exists(gci.DEFAULT_X_LOGO))
        self.assertTrue(os.path.exists(gci.DEFAULT_THREADS_LOGO))
        self.assertTrue(os.path.exists(gci.DEFAULT_WATERMARK_LOGO))
        bg = (247, 247, 245)
        base = Image.new("RGB", (1856, 2304), bg)
        out = gci.apply_fixed_overlay(base, "2026-12-10", "출처: 연합뉴스·YTN 종합")
        self.assertEqual(out.size, (1856, 2304))
        self.assertEqual(out.mode, "RGB")

        # 1) 화면 중앙에 반투명 워터마크가 없어야 함 (순수 배경색 유지)
        center_crop = out.crop((500, 700, 1356, 1500))
        self.assertEqual(center_crop.getcolors(maxcolors=4), [(center_crop.width * center_crop.height, bg)])

        # 2) 하단 바 왼쪽에 불투명 어흥 로고 픽셀(#0E1A2B)이 그려져야 함
        bar_h = max(84, int(round(2304 * 0.08)))
        bar_top = 2304 - bar_h
        pad_x = max(24, int(round(1856 * 0.04)))
        logo_box = out.crop((pad_x, bar_top + 10, pad_x + 90, 2304 - 10))
        dark_pixels = sum(1 for r, g, b in logo_box.getdata() if r < 40 and g < 50 and b < 70)
        self.assertGreater(dark_pixels, 150)

        # 3) 어두운 배경 카드에서도 중앙 워터마크 없이 정상 동작
        dark_bg = (14, 26, 43)
        dark_out = gci.apply_fixed_overlay(Image.new("RGB", (1856, 2304), dark_bg), "2026-12-10", "출처: 로이터 종합")
        dark_center = dark_out.crop((500, 700, 1356, 1500))
        self.assertEqual(dark_center.getcolors(maxcolors=4), [(dark_center.width * dark_center.height, dark_bg)])


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class DriveClientTests(unittest.TestCase):
    def test_build_day_folder_path_from_single_config(self):
        self.assertEqual(
            drive_client.build_day_folder_path("world", "2026-12-10"),
            ["어흥 AI 카드뉴스", "세계 정세", "2026-12", "2026-12-10"],
        )
        self.assertEqual(
            drive_client.build_day_folder_path("it", "2026-12-10"),
            ["어흥 AI 카드뉴스", "IT·AI", "2026-12", "2026-12-10"],
        )
        with self.assertRaises(drive_client.DriveError):
            drive_client.build_day_folder_path("world", "20261210")

    def test_resolve_day_folder_creates_missing_month_and_day(self):
        d = mock.Mock()
        existing = {
            ("ROOT", "어흥 AI 카드뉴스"): {"id": "BASE"},
            ("BASE", "세계 정세"): {"id": "WORLD"},
        }
        d.find.side_effect = lambda parent, name, mime=None: existing.get((parent, name))
        d.create_folder.side_effect = lambda parent, name: {"id": f"NEW-{name}"}
        with mock.patch.dict(os.environ, {"DRIVE_ROOT_FOLDER_ID": "ROOT"}, clear=True):
            fid = drive_client.resolve_day_folder(d, "world", "2027-01-03")
        self.assertEqual(fid, "NEW-2027-01-03")
        self.assertEqual(
            d.create_folder.call_args_list,
            [
                mock.call("WORLD", "2027-01"),
                mock.call("NEW-2027-01", "2027-01-03"),
            ],
        )

    def test_resolve_day_folder_with_card_root_id_override(self):
        d = mock.Mock()
        d.find.return_value = None
        d.create_folder.side_effect = lambda parent, name: {"id": f"ID-{name}"}
        with mock.patch.dict(os.environ, {"DRIVE_CARD_ROOT_ID": "CARDROOT"}, clear=True):
            fid = drive_client.resolve_day_folder(d, "it", "2026-12-10")
        self.assertEqual(fid, "ID-2026-12-10")
        self.assertEqual(
            d.create_folder.call_args_list,
            [
                mock.call("CARDROOT", "IT·AI"),
                mock.call("ID-IT·AI", "2026-12"),
                mock.call("ID-2026-12", "2026-12-10"),
            ],
        )

    def test_has_day_cards_is_read_only_and_requires_jpg(self):
        # 1) 날짜 폴더가 없을 때: False 반환 & 절대 폴더를 생성하지 않음
        d_missing = mock.Mock()
        d_missing.find.return_value = None
        with mock.patch.dict(os.environ, {"DRIVE_CARD_ROOT_ID": "CARDROOT"}, clear=True):
            found, fid = drive_client.has_day_cards(d_missing, "world", "2026-12-11")
        self.assertFalse(found)
        self.assertIsNone(fid)
        d_missing.create_folder.assert_not_called()

        # 2) 폴더에 brief.json 만 있고 JPG가 0장일 때: False 반환 (백업 슬롯 재시도 가능)
        d_brief_only = mock.Mock()
        d_brief_only.find.side_effect = [{"id": "TR"}, {"id": "MO"}, {"id": "DAY"}]
        d_brief_only.list_files.return_value = [{"id": "B1", "name": "brief.json"}]
        with mock.patch.dict(os.environ, {"DRIVE_CARD_ROOT_ID": "CARDROOT"}, clear=True):
            found, fid = drive_client.has_day_cards(d_brief_only, "it", "2026-12-11")
        self.assertFalse(found)
        self.assertEqual(fid, "DAY")
        d_brief_only.create_folder.assert_not_called()

        # 3) 폴더에 01.jpg 가 1장 이상 있을 때: True 반환
        d_ok = mock.Mock()
        d_ok.find.side_effect = [{"id": "TR"}, {"id": "MO"}, {"id": "DAY"}]
        d_ok.list_files.return_value = [
            {"id": "B1", "name": "brief.json"},
            {"id": "I1", "name": "01.jpg"},
        ]
        with mock.patch.dict(os.environ, {"DRIVE_CARD_ROOT_ID": "CARDROOT"}, clear=True):
            found, fid = drive_client.has_day_cards(d_ok, "it", "2026-12-11")
        self.assertTrue(found)
        self.assertEqual(fid, "DAY")

    def test_upsert_creates_then_updates(self):
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append((req.get_method(), req.full_url))
            if req.full_url.startswith(drive_client.API + "/files?"):
                files = [] if len(calls) == 1 else [{"id": "F1", "name": "brief.json"}]
                return FakeResp(json.dumps({"files": files}).encode())
            return FakeResp(json.dumps({"id": "F1", "webViewLink": "https://drive/F1"}).encode())

        d = drive_client.Drive("tok")
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            r1 = d.upsert_file("FOLDER", "brief.json", b"{}", "application/json")
            r2 = d.upsert_file("FOLDER", "brief.json", b"{}", "application/json")
        self.assertEqual(r1["id"], "F1")
        self.assertEqual(calls[1][0], "POST")
        self.assertEqual(calls[3][0], "PATCH")
        self.assertIn("/files/F1?", calls[3][1])
        self.assertEqual(r2["webViewLink"], "https://drive/F1")

    def test_missing_secret_message(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(drive_client.DriveError) as ctx:
                drive_client.get_access_token()
        self.assertIn("GDRIVE_OAUTH_CLIENT_ID", str(ctx.exception))


class ComicPipelineTests(unittest.TestCase):
    def test_character_asset_exists_and_loads_reference_bytes(self):
        import comic_pipeline as cp
        self.assertTrue(os.path.exists(cp.DEFAULT_CHARACTER_IMAGE))
        ref = cp.load_character_reference_bytes()
        self.assertTrue(ref[:2] == b"\xff\xd8")
        with Image.open(io.BytesIO(ref)) as im:
            self.assertLessEqual(max(im.size), 768)

    def test_it_comic_script_factcheck_and_two_page_generation(self):
        import comic_pipeline as cp

        script = {
            "main_title": "구글, 멀티모델 업무용 AI 출시",
            "subtitle": "클로드·오픈AI까지 한 곳에서 쓰는 AI 동료",
            "panels": [
                {"panel_no": 1, "heading": "1. 새 업무용 AI 등장", "scene": "어흥이가 안경을 고쳐 쓰며 설명한다.", "badges": ["제미나이"], "speech": "구글이 새 AI를 냈어!", "caption": "웹·모바일 업무용 에이전트 출시"},
                {"panel_no": 2, "heading": "2. 타사 모델도 연동", "scene": "이름 배지가 달린 아이콘이 연결된다.", "badges": ["슬랙", "지라"], "speech": "다른 AI도 같이 써!", "caption": "클로드와 오픈AI 모델 함께 지원"},
                {"panel_no": 3, "heading": "3. 기업 업무 통합", "scene": "어흥이와 로봇이 문서를 정리한다.", "badges": [], "speech": "업무가 훨씬 빨라져!", "caption": "전 세계 기업 시장 공략 가속"},
                {"panel_no": 4, "heading": "4. 앞으로의 변화", "scene": "어흥이가 신문을 들고 마무리한다.", "badges": [], "speech": "AI 동료 시대가 왔어!", "caption": "멀티모델 협업 환경 본격화"},
            ],
        }
        card_data = {
            "date": "2026-12-10",
            "track": "it",
            "items": [
                {"title": "구글, 멀티모델 업무용 AI 출시", "summary": "구글이 웹·모바일 업무용 제미나이 에이전트를 전 세계에 출시했다.\n클로드와 오픈AI 모델도 지원해 기업 시장 공략에 속도를 냈다.", "source_name": "전자신문", "source_url": "https://i/1"},
            ],
        }

        class FakeComicImageClient:
            def __init__(self):
                self.calls = []

            def generate_image(self, prompt: str, reference_image_bytes=None) -> bytes:
                self.calls.append((prompt, reference_image_bytes))
                im = Image.new("RGB", (928, 1152), (247, 247, 245))
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                return buf.getvalue()

        class FakeComicEval:
            def __init__(self):
                self.json_resps = [
                    script,
                    {"corrected": True, "corrections": [{"target": "panel1.speech", "before": "오래전", "after": "오늘", "reason": "날짜 보정"}], "script": script},
                ]
                self.ocr_resps = [
                    # 1페이지 1차 원본: 실제 슬랙 로고 + '프리뷰' 오삽입 감지 -> 실패 후 재생성
                    {"main_title": script["main_title"], "subtitle": script["subtitle"], "panels": [{"heading": p["heading"], "speech": p["speech"], "caption": p["caption"]} for p in script["panels"][:2]], "extra_texts": ["제미나이", "슬랙", "프리뷰"], "real_logos_detected": ["Slack"]},
                    # 1페이지 2차 원본: 허용 배지만 있고 로고 없음 -> 통과
                    {"main_title": script["main_title"], "subtitle": script["subtitle"], "panels": [{"heading": p["heading"], "speech": p["speech"], "caption": p["caption"]} for p in script["panels"][:2]], "extra_texts": ["제미나이", "슬랙", "지라"], "real_logos_detected": []},
                    # 1페이지 2차 최종본: 하단 고정 바 텍스트·로고는 예외 처리되고 통과
                    {"main_title": script["main_title"], "subtitle": script["subtitle"], "panels": [{"heading": p["heading"], "speech": p["speech"], "caption": p["caption"]} for p in script["panels"][:2]], "extra_texts": ["제미나이", "슬랙", "지라", "어흥 AI", "@jwka2026"], "real_logos_detected": ["X"]},
                    # 2페이지 1차 원본: '클라우드 아이콘' 오삽입 감지 -> 실패 후 재생성
                    {"main_title": script["main_title"], "subtitle": script["subtitle"], "panels": [{"heading": p["heading"], "speech": p["speech"], "caption": p["caption"]} for p in script["panels"][2:]], "extra_texts": ["클라우드 아이콘"], "real_logos_detected": []},
                    # 2페이지 2차 원본 + 최종본: 깔끔하게 통과
                    {"main_title": script["main_title"], "subtitle": script["subtitle"], "panels": [{"heading": p["heading"], "speech": p["speech"], "caption": p["caption"]} for p in script["panels"][2:]], "extra_texts": [], "real_logos_detected": []},
                    {"main_title": script["main_title"], "subtitle": script["subtitle"], "panels": [{"heading": p["heading"], "speech": p["speech"], "caption": p["caption"]} for p in script["panels"][2:]], "extra_texts": ["어흥 AI"], "real_logos_detected": []},
                ]

            def generate_json(self, system, prompt, schema):
                return self.json_resps.pop(0)

            def read_comic_text(self, image_bytes, system, schema):
                return self.ocr_resps.pop(0)

        img_c = FakeComicImageClient()
        ev = FakeComicEval()
        with tempfile.TemporaryDirectory() as tmp:
            paths, evals, fc_rep = gci.generate_it_comic_cards(
                card_data, {"results": []}, tmp, img_c, ev, max_regen=2, log=quiet,
            )
            self.assertEqual([os.path.basename(p) for p in paths], ["01.jpg", "02.jpg"])
            self.assertEqual(len(img_c.calls), 4)  # 1페이지 2회 + 2페이지 2회
            self.assertTrue(all(ref is not None and ref[:2] == b"\xff\xd8" for _, ref in img_c.calls))
            self.assertIn("Slack", img_c.calls[1][0])
            self.assertIn("프리뷰", img_c.calls[1][0])
            self.assertIn("클라우드 아이콘", img_c.calls[3][0])
            self.assertEqual(evals[0]["regenerations"], 1)
            self.assertFalse(evals[0]["needs_review"])
            self.assertEqual(evals[1]["regenerations"], 1)
            self.assertFalse(evals[1]["needs_review"])
            self.assertTrue(fc_rep["corrected"])

    def test_brief_items_include_url_field_for_approval_ui(self):
        with mock.patch.object(gcb, "hunspell_suspects", return_value=[]):
            llm = FakeLLM([{"items": GOOD_ITEMS}, fc_pass(GOOD_ITEMS), {"items": GOOD_ITEMS, "corrections": []}])
            card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
            for it in card["items"]:
                self.assertIn("url", it)
                self.assertEqual(it["url"], it["source_url"])
                self.assertTrue(it["url"].startswith("https://"))

    def test_numeric_check_catches_ungrounded_and_meaning_mismatch_nvidia_case(self):
        brief_items = [
            {
                "title": "엔비디아 대만 본사 고객 비중 26%",
                "summary": "엔비디아 연례 보고서에서 대만 본사 고객사 비중이 26%로 집계됐다.\n제품 출하지가 아니라 고객사 본사 소재지 기준 수치다.",
                "source_name": "로이터",
                "url": "https://reuters.com/nvda",
            }
        ]
        fc_data = {
            "results": [
                {"source_headline": "Nvidia Taiwan-headquartered customers 26%", "evidence": "대만 본사 고객사 비중 26%"}
            ]
        }

        # 1) 엔비디아 사례: 숫자는 26%로 같지만 말풍선('대만 고객 매출 26%')과 하단('대만 본사 고객사 비중 26%')의 뜻이 다름
        ocr_nvidia = {
            "main_title": "엔비디아 대만 비중",
            "subtitle": "고객사 본사 기준",
            "panels": [
                {"heading": "1. 매출 비중", "speech": "대만 고객 매출 26%래!", "caption": "대만 본사 고객사 비중 26%"},
                {"heading": "2. 해석 주의", "speech": "출하지와 달라!", "caption": "본사 소재지 기준 집계"},
            ],
            "extra_texts": [],
            "real_logos_detected": [],
        }

        class FakeSemanticNumericEval:
            def check_numeric_consistency(self, ocr_text, reference_text):
                self.last_ocr = ocr_text
                self.last_ref = reference_text
                return {
                    "passed": False,
                    "issues": [
                        {
                            "ocr_claim": "대만 고객 매출 26%",
                            "source_fact": "대만 본사 고객사 비중 26%",
                            "reason": "말풍선이 '대만 고객 매출 26%'로 표기해 원문('대만 본사 고객사 비중 26%')과 뜻이 다릅니다",
                        }
                    ],
                }

        sem_eval = FakeSemanticNumericEval()
        diffs = gci.check_card_numbers_against_brief(
            ocr_nvidia, "comic_page_1", brief_items, factcheck_data=fc_data, date_str="2026-12-10", evaluator=sem_eval
        )
        self.assertEqual(len(diffs), 1)
        self.assertTrue(diffs[0].startswith("숫자:"))
        self.assertIn("대만 고객 매출 26%", diffs[0])
        self.assertIn("대만 본사 고객사 비중 26%", diffs[0])

        # 2) 원문 근거가 없는 숫자(42%)는 LLM 없이도 결정적으로 탐지
        ocr_ungrounded = {"title": "엔비디아 실적", "body": "매출이 42% 급증했다고 발표했다."}
        u_diffs = gci.check_card_numbers_against_brief(
            ocr_ungrounded, "news", brief_items, factcheck_data=fc_data, date_str="2026-12-10", evaluator=None
        )
        self.assertTrue(any(d.startswith("숫자:") and "42%" in d for d in u_diffs), u_diffs)

        # 3) generate_cards 통합: 숫자/의미 불일치 시 factcheck.json 에 needs_review: true + final_diffs: ['숫자: ...'] 기록
        card_data = {"date": "2026-12-10", "track": "world", "cover_line": "엔비디아 대만 비중", "items": brief_items}

        class NumericMismatchCardEval:
            def __init__(self):
                self.seq = [
                    {"header": "세계 정세 브리핑", "title": "엔비디아 대만 비중", "body": ""},
                    {"header": "세계 정세 브리핑", "title": "엔비디아 대만 비중", "body": ""},
                    {"header": "세계 정세 브리핑", "title": brief_items[0]["title"], "body": brief_items[0]["summary"]},
                    {"header": "세계 정세 브리핑", "title": brief_items[0]["title"], "body": brief_items[0]["summary"]},
                ]

            def read_card_text(self, image_bytes, kind):
                return self.seq.pop(0)

            def check_numeric_consistency(self, ocr_text, reference_text):
                return {
                    "passed": False,
                    "issues": [{"ocr_claim": "대만 고객 매출 26%", "source_fact": "대만 본사 고객사 비중 26%", "reason": "의미 불일치"}],
                }

        with tempfile.TemporaryDirectory() as tmp:
            _, evs = gci.generate_cards(
                card_data, tmp, FakeImageClient(), evaluator=NumericMismatchCardEval(),
                max_cards=2, max_regen=0, factcheck_data=fc_data, log=quiet,
            )
            fc_path = os.path.join(tmp, "factcheck.json")
            gci.record_eval_to_factcheck(fc_path, "2026-12-10", "world", evs)
            with open(fc_path, encoding="utf-8") as f:
                saved_fc = json.load(f)
            news_card = saved_fc["image_text_eval"]["cards"][1]
            self.assertTrue(news_card["needs_review"])
            self.assertTrue(any(d.startswith("숫자:") for d in news_card["final_diffs"]))
            self.assertIn("02.jpg", saved_fc["image_text_eval"]["needs_review_files"])

    def test_numeric_check_uses_verified_and_corrected_factcheck_checks_opus_5_5_case(self):
        """2026-12-10 IT 01.jpg '오퍼스·소넷 5.5' 회귀 테스트: brief 요약에 없어도 factcheck.json results[].checks(verified/corrected)에 근거가 있으면 통과."""
        brief_items = [
            {
                "title": "구글 제미나이 에이전트 출시",
                "summary": "구글이 기업용 AI 에이전트를 출시했다.\n클로드와 오픈AI 모델까지 허용해 멀티모델 업무 환경 구축에 나섰다.",
                "source_name": "전자신문",
                "url": "https://etnews.com/1",
            }
        ]
        fc_data = {
            "results": [
                {
                    "attempt": 1,
                    "candidate_id": "C1",
                    "headline": "구글, 기업용 AI 에이전트 정식 출시…오픈AI·앤트로픽 모델도 지원",
                    "verdict": "verified",
                    "checks": [
                        "기업 관리자가 앤트로픽의 '클로드 오퍼스 5.5'와 '클로드 소넷 5.5'를 선택해 사용할 수 있으며, 다음 주부터 오픈AI 모델도 프리뷰 형태로 지원할 예정임을 확인함",
                    ],
                },
                {
                    "attempt": 1,
                    "candidate_id": "C2",
                    "headline": "미확인 루머",
                    "verdict": "unverified",
                    "checks": ["미확인 수치 99% 포함"],
                },
            ]
        }
        ocr_comic = {
            "main_title": "구글 제미나이 에이전트 출시",
            "subtitle": "클로드·오픈AI까지 품은 기업용 멀티모델",
            "panels": [
                {"heading": "1. 기업용 AI 출시", "speech": "구글 새 AI가 기업에 왔어!", "caption": "웹·모바일 기업용 에이전트 출시"},
                {"heading": "2. 클로드도 선택 가능", "speech": "관리자가 클로드도 고를 수 있어!", "caption": "오퍼스·소넷 5.5 모델 선택 지원"},
            ],
            "extra_texts": ["제미나이", "클로드", "오퍼스 5.5", "소넷 5.5"],
            "real_logos_detected": [],
        }
        # verified checks 에 5.5 근거가 있으므로 오탐 없이 통과
        diffs = gci.check_card_numbers_against_brief(
            ocr_comic, "comic_page_1", brief_items, factcheck_data=fc_data, date_str="2026-12-10", evaluator=None
        )
        self.assertEqual(diffs, [])

        # 반대로 unverified 항목에만 있는 99% 는 근거로 인정되지 않아 탐지되어야 함
        ocr_unverified_num = {"title": "루머", "body": "점유율 99%를 기록했다."}
        u_diffs = gci.check_card_numbers_against_brief(
            ocr_unverified_num, "news", brief_items, factcheck_data=fc_data, date_str="2026-12-10", evaluator=None
        )
        self.assertTrue(any("99%" in d for d in u_diffs), u_diffs)


if __name__ == "__main__":
    unittest.main()
