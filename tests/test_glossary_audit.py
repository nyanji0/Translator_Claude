import unittest

from src.glossary.audit import audit_glossary, katakana_reading, phonetic_mismatch


class FakeTranslator:
    model = 'fake-hy'

    def translate(self, prompt, progress_callback=None):
        if 'ヒノキ' in prompt:
            return '히노키탕에 몸을 담근다.'
        return '니지오미르나라고 새겨져 있다.'


def document():
    return {'glossary': [
        {'source': 'ヒノキの湯', 'target': '기린의 욕탕', 'category': 'place',
         'status': 'proposed', 'application_mode': 'required'},
        {'source': 'ニジヲミルナ', 'target': '니지오미르나', 'category': 'name',
         'status': 'proposed', 'application_mode': 'required'},
        {'source': '田中井書店', 'target': '다나카이 쇼텐', 'category': 'place',
         'status': 'approved', 'application_mode': 'required'},
    ], 'needs_review': [], 'metadata': {}}


TEXT = 'ヒノキの湯に浸かる。\nニジヲミルナと彫られている。\n田中井書店へ行く。'


class GlossaryAuditTests(unittest.TestCase):
    def test_katakana_reading(self):
        self.assertEqual(katakana_reading('ヒノキ'), '히노키')
        self.assertEqual(katakana_reading('ニジヲ'), '니지오')
        self.assertEqual(phonetic_mismatch('ヒノキの湯', '기린의 욕탕'), '히노키')
        self.assertEqual(phonetic_mismatch('ニジヲミルナ', '니지오미르나'), '')

    def test_conflict_with_phonetic_mismatch_demotes(self):
        records = {}
        result = audit_glossary(document(), TEXT, FakeTranslator(),
                                lambda: None, lambda m: None, records)
        entries = {e['source']: e for e in result['glossary']}
        self.assertEqual(entries['ヒノキの湯']['application_mode'], 'reference')
        self.assertEqual(entries['ニジヲミルナ']['application_mode'], 'required')
        kinds = [i['kind'] for i in result['needs_review']]
        self.assertEqual(kinds, ['glossary_audit'])
        self.assertTrue(result['metadata']['review_required'])

    def test_cache_avoids_second_call(self):
        records = {}
        audit_glossary(document(), TEXT, FakeTranslator(),
                       lambda: None, lambda m: None, records)

        class Exploding:
            model = 'fake-hy'

            def translate(self, prompt, progress_callback=None):
                raise AssertionError('cache miss')

        result = audit_glossary(document(), TEXT, Exploding(),
                                lambda: None, lambda m: None, records)
        entries = {e['source']: e for e in result['glossary']}
        self.assertEqual(entries['ヒノキの湯']['application_mode'], 'reference')


if __name__ == '__main__':
    unittest.main()
