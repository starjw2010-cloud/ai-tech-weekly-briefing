"""카드 문구 생성기 / 드라이브 클라이언트 단위 테스트 (네트워크·API 키 불필요)

실행: python3 -m unittest discover -s tests -v
"""
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import drive_client  # noqa: E402
import generate_card_brief as gcb  # noqa: E402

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


class FakeLLM:
    """호출 순서대로 미리 준비한 응답을 돌려주는 가짜 Gemini."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def generate_json(self, system, prompt, schema, use_search):
        self.calls.append({"system": system, "prompt": prompt, "use_search": use_search})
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
        llm = FakeLLM([{"items": GOOD_ITEMS}, {"items": GOOD_ITEMS, "corrections": []}])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertEqual(set(card), {"date", "track", "items"})
        self.assertEqual(card["date"], "2026-12-10")
        self.assertEqual(card["track"], "world")
        self.assertEqual(len(card["items"]), 3)
        first = card["items"][0]
        self.assertEqual(set(first), {"title", "summary", "source_name", "source_url"})
        self.assertEqual(first["source_name"], "연합뉴스")
        self.assertEqual(first["source_url"], "https://n/1")
        for it in card["items"]:
            self.assertLessEqual(len(it["title"]), 20)
            lines = it["summary"].split("\n")
            self.assertEqual(len(lines), 2)
            self.assertTrue(all(0 < len(line) <= 40 for line in lines))
        self.assertTrue(llm.calls[0]["use_search"])
        self.assertFalse(llm.calls[1]["use_search"])  # 교정 패스는 검색 없이

    def test_too_long_title_triggers_rewrite_with_feedback(self):
        bad = [dict(GOOD_ITEMS[0], title="브뤼셀에서 미국 유럽 우크라이나 나토가 전후 안보 논의")] + GOOD_ITEMS[1:]
        llm = FakeLLM([
            {"items": bad}, {"items": bad, "corrections": []},
            {"items": GOOD_ITEMS}, {"items": GOOD_ITEMS, "corrections": []},
        ])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertEqual(len(card["items"]), 3)
        self.assertIn("20자 이내로 줄이세요", llm.calls[2]["prompt"])

    def test_copied_headline_rejected(self):
        copied = [dict(GOOD_ITEMS[0], summary_line1="美·우크라·유럽·나토, 수일 내 브뤼셀서 전후 안보 논의")] + GOOD_ITEMS[1:]
        errors = gcb.validate_items(copied, {c["id"]: c for c in gcb.build_candidates(RAW)}, 12)
        self.assertTrue(any("베끼지" in e for e in errors), errors)

    def test_unknown_candidate_and_duplicates(self):
        cands = {c["id"]: c for c in gcb.build_candidates(RAW)}
        errs = gcb.validate_items([GOOD_ITEMS[0], GOOD_ITEMS[0], dict(GOOD_ITEMS[1], candidate_id="C99")], cands, 12)
        self.assertTrue(any("두 번" in e for e in errs))
        self.assertTrue(any("C99" in e for e in errs))
        self.assertTrue(gcb.validate_items(GOOD_ITEMS[:2], cands, 12))  # 2개는 불합격
        self.assertEqual(gcb.validate_items(GOOD_ITEMS, cands, 12), [])

    def test_gives_up_after_max_attempts(self):
        bad = [dict(GOOD_ITEMS[0], summary_line2="가" * 41)] + GOOD_ITEMS[1:]
        llm = FakeLLM([{"items": bad}, {"items": bad, "corrections": []}] * 2)
        with self.assertRaises(RuntimeError):
            gcb.generate_card_brief(RAW, "2026-12-10", llm, max_attempts=2, log=quiet)

    def test_proofreader_changing_selection_is_ignored(self):
        swapped = [dict(GOOD_ITEMS[0], candidate_id="C2")] + GOOD_ITEMS[1:]
        llm = FakeLLM([{"items": GOOD_ITEMS}, {"items": swapped, "corrections": []}])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertEqual(card["items"][0]["source_url"], "https://n/1")

    def test_proofreader_correction_applied(self):
        typo = [dict(GOOD_ITEMS[2], summary_line1="산유국 증산 가능성에 국제유가가 이틀 연속 내렷다.")]
        draft = GOOD_ITEMS[:2] + typo
        llm = FakeLLM([{"items": draft}, {"items": GOOD_ITEMS, "corrections": [{"before": "내렷다", "after": "내렸다", "reason": "맞춤법"}]}])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, log=quiet)
        self.assertIn("내렸다", card["items"][2]["summary"])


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
        # it 트랙에는 world 금지어 규칙을 적용하지 않음 (과장 표현은 교열 패스에서 처리)
        self.assertFalse(any("중립성" in e for e in gcb.validate_items(biased, cands, 12, track="it")))

    def test_world_neutrality_rewrite_loop(self):
        biased = [dict(GOOD_ITEMS[0], title="충격의 브뤼셀 안보 회의")] + GOOD_ITEMS[1:]
        llm = FakeLLM([
            {"items": biased}, {"items": biased, "corrections": []},
            {"items": GOOD_ITEMS}, {"items": GOOD_ITEMS, "corrections": []},
        ])
        card = gcb.generate_card_brief(RAW, "2026-12-10", llm, track="world", log=quiet)
        self.assertEqual(card["items"][0]["title"], GOOD_ITEMS[0]["title"])
        self.assertIn("중립성", llm.calls[2]["prompt"])
        self.assertIn("중립", llm.calls[0]["system"])
        self.assertIn("중립성", llm.calls[1]["system"])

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
        llm = FakeLLM([{"items": items}, {"items": items, "corrections": []}])
        card = gcb.generate_card_brief(raw_it, "2026-12-10", llm, track="it", log=quiet)
        self.assertEqual(card["track"], "it")
        self.assertEqual(set(card), {"date", "track", "items"})
        self.assertEqual(card["items"][2]["source_name"], "Hugging Face Blog")
        self.assertIn("IT·AI", llm.calls[0]["system"])

    def test_unknown_track_rejected(self):
        with self.assertRaises(ValueError):
            gcb.generate_card_brief(RAW, "2026-12-10", FakeLLM([]), track="sports", log=quiet)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class DriveClientTests(unittest.TestCase):
    def test_upsert_creates_then_updates(self):
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append((req.get_method(), req.full_url))
            if req.full_url.startswith(drive_client.API + "/files?"):
                files = [] if len(calls) == 1 else [{"id": "F1", "name": "2026-12-10.json"}]
                return FakeResp(json.dumps({"files": files}).encode())
            return FakeResp(json.dumps({"id": "F1", "webViewLink": "https://drive/F1"}).encode())

        d = drive_client.Drive("tok")
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            r1 = d.upsert_file("FOLDER", "2026-12-10.json", b"{}", "application/json")
            r2 = d.upsert_file("FOLDER", "2026-12-10.json", b"{}", "application/json")
        self.assertEqual(r1["id"], "F1")
        self.assertEqual(calls[1][0], "POST")  # 첫 번째: 새로 만들기
        self.assertEqual(calls[3][0], "PATCH")  # 두 번째: 같은 파일 덮어쓰기 (중복 생성 없음)
        self.assertIn("/files/F1?", calls[3][1])
        self.assertEqual(r2["webViewLink"], "https://drive/F1")

    def test_track_subfolder_resolution(self):
        d = mock.Mock()
        found = {("ROOT", "02_Card_Brief"): {"id": "CARD"}}
        d.find.side_effect = lambda parent, name, mime=None: found.get((parent, name))
        d.create_folder.side_effect = lambda parent, name: {"id": f"NEW-{name}"}
        with mock.patch.dict(os.environ, {"DRIVE_ROOT_FOLDER_ID": "ROOT"}, clear=True):
            self.assertEqual(drive_client.resolve_card_folder(d, "it"), "NEW-it")
        d.create_folder.assert_called_once_with("CARD", "it")
        with mock.patch.dict(os.environ, {"DRIVE_CARD_FOLDER_ID": "BASE"}, clear=True):
            found[("BASE", "world")] = {"id": "W"}
            self.assertEqual(drive_client.resolve_card_folder(d, "world"), "W")

    def test_missing_secret_message(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(drive_client.DriveError) as ctx:
                drive_client.get_access_token()
        self.assertIn("GDRIVE_OAUTH_CLIENT_ID", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
