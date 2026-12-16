import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autodub.providers import (INTERN_CATALOG, INTERN_DEFAULT_BASE_URL,
                               INTERN_DEFAULT_MODEL, api_params_for_provider)
from autodub.server import config_api
from autodub.translate import api


class InternProviderTests(unittest.TestCase):
    def test_every_catalog_model_reaches_provider_without_alias_changes(self):
        self.assertEqual(len(INTERN_CATALOG), 11)
        self.assertEqual(len({m['id'] for m in INTERN_CATALOG}), 11)
        for model in INTERN_CATALOG:
            with self.subTest(model=model['id']):
                self.assertEqual(api_params_for_provider(
                    dict(intern_api_key='test-key', intern_model=model['id']), 'intern'),
                    ('test-key', model['id'], INTERN_DEFAULT_BASE_URL, 120))

    def test_config_round_trip_preserves_other_provider_and_yaml_comments(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config.yaml'
            path.write_text('# keep comments\ntranslation:\n  provider: xkiro\n'
                            '  xkiro_api_key: existing-key\n', encoding='utf-8')
            with patch.object(config_api, 'CONFIG_PATH', str(path)):
                try:
                    config_api._save_translation_cfg(dict(provider='intern', intern_api_key='test-key',
                        intern_model='glm-5.3', intern_base_url=INTERN_DEFAULT_BASE_URL, intern_timeout=5))
                    cfg = config_api._translation_cfg_for_gui()
                    self.assertEqual(cfg['provider'], 'intern')
                    self.assertEqual(cfg['intern_model'], 'glm-5.3')
                    self.assertEqual(cfg['intern_timeout'], 30)
                    self.assertEqual(cfg['intern_api_key'], 'test-key')
                    self.assertEqual(cfg['xkiro_api_key'], 'existing-key')
                    self.assertIn('# keep comments', path.read_text(encoding='utf-8'))
                finally:
                    config_api._invalidate_cfg_cache()

    def test_real_request_shape_uses_exact_endpoint_and_enforced_deadline(self):
        response = dict(choices=[dict(message=dict(content='["Xin chào"]'))])
        with patch.object(api, '_urlopen_deadline', return_value=dict(data=json.dumps(response).encode())) as send:
            result = api._api_call('Dịch 你好 sang tiếng Việt.', 'test-key', '', .1,
                                   'intern', api_timeout=45, api_retries=1)
        self.assertEqual(result, '["Xin chào"]')
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, INTERN_DEFAULT_BASE_URL + '/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-key')
        body = json.loads(request.data)
        self.assertEqual(body['model'], INTERN_DEFAULT_MODEL)
        self.assertNotIn('thinking', body)
        self.assertEqual(body['reasoning_effort'], 'low')
        self.assertEqual(body['max_tokens'], 4096)
        self.assertNotIn('stream_options', body)
        self.assertEqual(send.call_args.kwargs, dict(wall=45, idle=45, stream=False))

    def test_model_specific_reasoning_and_semantic_token_budget(self):
        response = dict(data=b'{"choices":[{"message":{"content":"ok"}}]}')
        for model in ('Agents-A1', 'kimi-k2.6', 'deepseek-v4-pro-0813', 'glm-5.3'):
            with self.subTest(model=model), patch.object(api, '_urlopen_deadline', return_value=response) as send:
                api._api_call('[AUTODUB_SEMANTIC_V1]\n{}', 'test-key', model, .2, 'intern')
                body = json.loads(send.call_args.args[0].data)
                self.assertEqual(body['max_tokens'], 8192)
                if model == 'glm-5.3':
                    self.assertEqual(body['thinking'], dict(type='enabled'))
                else:
                    self.assertNotIn('thinking', body)
                if model.startswith(('deepseek', 'glm')):
                    self.assertEqual(body['reasoning_effort'], 'low')
                else:
                    self.assertNotIn('reasoning_effort', body)

    def test_connection_button_validates_json_and_language(self):
        with patch('autodub.translate._api_call', return_value='["Xin chào"]') as send:
            result = config_api._test_translation_api(dict(provider='intern', intern_api_key='test-key',
                intern_model='kimi-k2.6', intern_base_url=INTERN_DEFAULT_BASE_URL))
        self.assertTrue(result['ok'])
        self.assertEqual(send.call_args.args[4:6], ('intern', INTERN_DEFAULT_BASE_URL))
        with patch('autodub.translate._api_call', return_value='["你好"]'):
            self.assertFalse(config_api._test_translation_api(
                dict(provider='intern', intern_api_key='test-key'))['ok'])


if __name__ == '__main__':
    unittest.main()
