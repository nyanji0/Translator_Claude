import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.models import ElementType
from src.run_preflight import instruction_model
from src.second_pass import build_prompt, diff_signals, run_shadow


def element(eid, source, group=None):
    return SimpleNamespace(element_id=eid, element_type=ElementType.TEXT,
                           content=source, source_content=source,
                           metadata={'paragraph_group_id': group} if group else {})


class FakeTranslator:
    calls = 0
    def translate(self, prompt):
        type(self).calls += 1
        return '탐사자는 이성을 1D6 잃는다.'


class FailingTranslator:
    def translate(self, prompt):
        raise ConnectionError('down')


class SecondPassTests(unittest.TestCase):
    def test_prompt_has_no_context_and_uses_glossary(self):
        prompt = build_prompt('探索者は正気度を失う。',
                              [{'source': '正気度', 'target': '이성'}])['messages'][0]['content']
        self.assertIn('[Source Text]', prompt)
        self.assertIn('正気度 => 이성', prompt)

    def test_diff_signals(self):
        signals, similarity = diff_signals(
            '正気度を1D6失う。', '이성을 1D6 잃는다.', '정신력을 잃습니다.',
            [{'source': '正気度', 'target': '이성'}])
        self.assertIn('숫자·주사위 차이', signals)
        self.assertTrue(any('용어집' in s for s in signals))
        self.assertIn('존댓말 여부 차이', signals)
        self.assertLess(similarity, 1.0)

    def test_terminal_punctuation_is_not_sentence_difference(self):
        signals, _ = diff_signals('・『休憩スペース』', '・『휴식 공간』', '・휴식 공간.', [])
        self.assertNotIn('문장 수 차이', signals)
        signals, _ = diff_signals('行こうぜ！！！！', '『온천, 가자!!!!』', '온천, 가자!!!', [])
        self.assertNotIn('문장 수 차이', signals)

    def test_polite_difference_needs_divergence(self):
        signals, similarity = diff_signals(
            '部屋の窓を見やると、外は虹色の霧に覆われています。',
            '방 창밖을 보니, 밖은 무지갯빛 안개로 뒤덮여 있습니다.',
            '방의 창을 바라보니, 밖은 무지개색 안개에 덮여 있다.', [])
        self.assertLess(similarity, 0.80)
        self.assertIn('존댓말 여부 차이', signals)
        signals, similarity = diff_signals(
            '気が付きます。', '글자가 새겨져 있는 것을 발견합니다.',
            '글자가 새겨져 있는 것을 발견한다.', [])
        self.assertGreaterEqual(similarity, 0.80)
        self.assertNotIn('존댓말 여부 차이', signals)

    def test_shadow_does_not_mutate_and_caches(self):
        FakeTranslator.calls = 0
        elements = [element('a', '探索者は正気度を1D6失う。')]
        translations = {'a': '탐사자는 이성을 1D6 잃는다.'}
        with tempfile.TemporaryDirectory() as folder:
            for _ in range(2):
                result = run_shadow(elements, translations, Path(folder), 'hy-mt3',
                                    [{'source': '正気度', 'target': '이성'}],
                                    lambda: None, lambda *a: None,
                                    translator_factory=FakeTranslator)
            self.assertEqual(translations, {'a': '탐사자는 이성을 1D6 잃는다.'})
            self.assertEqual(FakeTranslator.calls, 1)
            saved = json.loads((Path(folder) / 'second_pass_shadow.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['units'], 1)
            self.assertTrue(result['records'][0]['cached'])

    def test_failure_is_recorded_not_raised(self):
        elements = [element('a', '探索者は正気度を失う。')]
        with tempfile.TemporaryDirectory() as folder:
            result = run_shadow(elements, {'a': '탐사자는 이성을 잃는다.'}, Path(folder),
                                'hy-mt3', [], lambda: None, lambda *a: None,
                                translator_factory=FailingTranslator)
            self.assertEqual(result['failures'], 1)

    def test_translation_models_are_not_instruction_models(self):
        self.assertFalse(instruction_model('hf.co/tencent/Hy-MT3-7B-GGUF:Q8_0'))
        self.assertFalse(instruction_model('hf.co/IndexTeam/Index-Translate-9B-GGUF:Q8_0'))
        self.assertTrue(instruction_model('qwen3:14b'))


if __name__ == '__main__':
    unittest.main()
