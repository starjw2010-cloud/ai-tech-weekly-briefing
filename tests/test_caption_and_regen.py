#!/usr/bin/env python3
"""지시서 v0.1 2절(캡션 말투 규칙 + 그림 다시 그리기 최대 1회) 단위 테스트."""
import os
import sys
import unittest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_caption as gc  # noqa: E402
import generate_card_images as gci  # noqa: E402
import slack_notify  # noqa: E402


class CaptionToneAndMaxRegenTests(unittest.TestCase):
    def test_comma_and_single_ending_rejected_2026_12_14_regression(self):
        # 2026-12-14 실제 실패 사례: 쉼표 + ~요 어미 1종류
        bad = (
            "🐯 어흥! 오늘의 IT·AI 배달 왔어요\n"
            "중국 저가 AI가 시장을 흔들고, 칩 규제와 전력 확보 경쟁도 치열해요.\n"
            "가장 눈에 띄는 AI 업계 변화는 무엇인가요?\n"
            "#어흥AI #AI인프라"
        )
        errs = gc.validate_caption(bad, "it")
        self.assertTrue(any("쉼표" in e for e in errs))
        self.assertTrue(any("어미" in e for e in errs))

        # 수정본(5줄, 쉼표 0개, ~요·~습니다·~죠 3종류)은 통과
        fixed = (
            "🐯 어흥! 오늘의 IT·AI 배달 왔어요\n"
            "값싼 중국 AI 모델로 사람들이 확 몰리고 있습니다\n"
            "칩 수출 통제는 더 세지고 MS 부산 데이터센터는 전력에 막혀 일본행까지 검토됐대요\n"
            "요즘 AI 판 진짜 빨리 바뀌죠\n"
            "#어흥AI #AI인프라"
        )
        self.assertEqual(gc.validate_caption(fixed, "it"), [])

    def test_ai_speak_hh_limit_and_single_rewrite(self):
        ai_bad = (
            "🐯 어흥! 오늘의 IT·AI 배달 왔어요\n"
            "주목할 만한 AI 칩 변화가 이어집니다\n"
            "어떻게 보시나요?\n"
            "#어흥AI #AI칩"
        )
        self.assertTrue(any("주목할 만한" in e for e in gc.validate_caption(ai_bad, "it")))

        calls = []

        class FakeLLM:
            def generate_json(self, system, prompt, schema):
                calls.append(prompt)
                if len(calls) == 1:
                    return {
                        "core_line": "중국 저가 AI가 시장을 흔들고, 칩 규제도 치열해요",
                        "question_line": "가장 눈에 띄는 변화는 무엇인가요?",
                        "topic_tag": "AI인프라",
                    }
                return {
                    "core_line": "값싼 중국 AI 모델로 수요가 빠르게 몰리고 있습니다",
                    "question_line": "요즘 AI 판 진짜 빨리 바뀌죠",
                    "topic_tag": "AI인프라",
                }

        brief = {
            "date": "2026-12-14",
            "track": "it",
            "items": [{"title": "중국 저가 AI 확산", "summary": "값싼 중국 AI 모델로 수요가 몰리고 있습니다."}],
        }
        cap = gc.generate_caption(brief, FakeLLM())
        self.assertEqual(len(calls), 2)
        self.assertEqual(gc.validate_caption(cap, "it", brief_data=brief), [])

    def test_default_max_regen_is_one_and_needs_review_slack_format(self):
        self.assertEqual(gci.DEFAULT_MAX_REGEN, 1)
        msg = slack_notify.format_needs_review_message("it", "2026-12-14", ["01.jpg"])
        self.assertIn("사람 확인 필요", msg)
        self.assertIn("01.jpg", msg)
        self.assertIn("1회 다시 그리기", msg)

    def test_daily_it_schedule_time_guard_0600_to_1200_kst(self):
        import subprocess

        wf_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "daily-it-card-brief.yml")
        )
        with open(wf_path, encoding="utf-8") as f:
            yml = f.read()
        self.assertIn('"$((10#$KST_HM))" -lt 600', yml)
        self.assertIn('"$((10#$KST_HM))" -gt 1200', yml)

        def eval_guard(event_name: str, kst_hm: str) -> str:
            cmd = (
                f'EVENT="{event_name}"; KST_HM="{kst_hm}"; '
                'if [ "$EVENT" = "schedule" ] && { [ "$((10#$KST_HM))" -lt 600 ] || [ "$((10#$KST_HM))" -gt 1200 ]; }; '
                'then echo skip; else echo run; fi'
            )
            return subprocess.check_output(["bash", "-c", cmd], text=True).strip()

        self.assertEqual(eval_guard("schedule", "0023"), "skip")
        self.assertEqual(eval_guard("schedule", "0559"), "skip")
        self.assertEqual(eval_guard("schedule", "0600"), "run")
        self.assertEqual(eval_guard("schedule", "0917"), "run")
        self.assertEqual(eval_guard("schedule", "1200"), "run")
        self.assertEqual(eval_guard("schedule", "1201"), "skip")
        # workflow_dispatch 는 시간 제한 없음
        self.assertEqual(eval_guard("workflow_dispatch", "0023"), "run")
        self.assertEqual(eval_guard("workflow_dispatch", "2355"), "run")


if __name__ == "__main__":
    unittest.main()
