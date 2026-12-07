import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "app" / "transcription_quality.py"
SPEC = importlib.util.spec_from_file_location("transcription_quality", MODULE_PATH)
quality = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(quality)


def segment(start, end, text, **scores):
    return {"start": start, "end": end, "text": text, **scores}


class TranscriptionQualityTests(unittest.TestCase):
    def test_screenshot_style_hallucination_burst_is_removed(self):
        segments = [
            segment(1500, 1502, "應該是可以"),
            segment(1638, 1648, "這張圖片是一張照片拍攝的照片。"),
            segment(1648, 1658, "這張圖片是一張照片拍攝的照片。"),
            segment(1658, 1664, "這裡就是可能會給他其他東西吃的地方。"),
            segment(1664, 1670, "這裡是中國的外面，就在這裡。"),
            segment(1670, 1676, "這裡是中國的外面，就在這裡。"),
            segment(1676, 1682, "這裡是中國的外面，就在這裡。"),
            segment(1682, 1692, "在這裡面，我們可以看到一大堆木材。"),
            segment(1692, 1702, "在這裡面，我們可以看到一大堆木材。"),
            segment(1702, 1743, "中文字幕志願者 李宗盛"),
            segment(1743, 1784, "中文字幕志願者 李宗盛"),
            segment(1816, 1821, "好"),
            segment(1821, 1825, "好"),
            segment(1825, 1829, "好"),
            segment(1829, 1833, "好"),
            segment(1833, 1837, "好"),
            segment(1837, 1841, "好"),
        ]

        filtered, report = quality.filter_transcription_hallucinations(segments)

        self.assertEqual([item["text"] for item in filtered], ["應該是可以"])
        self.assertEqual(report["removed_count"], len(segments) - 1)

    def test_single_repeated_meeting_sentence_keeps_first_copy(self):
        segments = [
            segment(0, 4, "預算要在星期五以前確認。"),
            segment(4, 8, "預算要在星期五以前確認。"),
            segment(8, 12, "接著討論施工排程。"),
        ]

        filtered, report = quality.filter_transcription_hallucinations(segments)

        self.assertEqual(
            [item["text"] for item in filtered],
            ["預算要在星期五以前確認。", "接著討論施工排程。"],
        )
        self.assertEqual(report["reasons"]["repetition"], 1)

    def test_known_credit_and_low_confidence_non_speech_are_removed(self):
        segments = [
            segment(0, 2, "字幕由 Amara.org 社群提供"),
            segment(2, 4, "模糊背景聲", no_speech_prob=0.92, avg_logprob=-1.2),
            segment(4, 8, "王小姐會整理報價單", no_speech_prob=0.15, avg_logprob=-0.2),
        ]

        filtered, report = quality.filter_transcription_hallucinations(segments)

        self.assertEqual([item["text"] for item in filtered], ["王小姐會整理報價單"])
        self.assertEqual(report["reasons"]["known_artifact"], 1)
        self.assertEqual(report["reasons"]["low_confidence"], 1)

    def test_three_short_acknowledgements_collapse_to_one_outside_a_burst(self):
        segments = [segment(index, index + 1, "好") for index in range(3)]

        filtered, _ = quality.filter_transcription_hallucinations(segments)

        self.assertEqual(len(filtered), 1)


if __name__ == "__main__":
    unittest.main()
