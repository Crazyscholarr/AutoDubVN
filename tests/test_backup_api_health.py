"""Backup API choice skips rate-limited/offline providers and never reuses a failed one."""
from unittest.mock import patch

from autodub.translate import pipeline as P


def _params(cfg, prov):
    return ('k-' + prov, 'm-' + prov, None, 30) if prov in ('custom_api', 'intern', 'nvidia') else (None, None, None, 30)


def test_picks_first_healthy_backup():
    health = {'intern': False, 'nvidia': True}
    with patch('autodub.providers.api_params_for_provider', side_effect=_params), \
         patch.object(P, '_api_healthy', side_effect=lambda prov, *a: health[prov]):
        assert P._pick_backup_api_provider({}, 'custom_api')[0] == 'nvidia'


def test_falls_back_to_configured_order_when_none_healthy():
    with patch('autodub.providers.api_params_for_provider', side_effect=_params), \
         patch.object(P, '_api_healthy', return_value=False):
        assert P._pick_backup_api_provider({}, 'custom_api')[0] == 'intern'


def test_excluded_providers_are_skipped():
    with patch('autodub.providers.api_params_for_provider', side_effect=_params), \
         patch.object(P, '_api_healthy', return_value=True):
        cfg = {'_api_exclude': ['custom_api', 'intern']}
        assert P._pick_backup_api_provider(cfg, 'intern')[0] == 'nvidia'
        assert P._pick_backup_api_provider({'_api_exclude': ['custom_api', 'intern', 'nvidia']}, 'x') is None


def test_health_result_is_cached(monkeypatch):
    monkeypatch.delenv('PYTEST_CURRENT_TEST', raising=False)
    P._HEALTH_CACHE.clear()
    calls = []

    def fake_call(*a, **k):
        calls.append(a)
        raise RuntimeError('HTTP 429')

    with patch.object(P, '_api_call', side_effect=fake_call):
        assert P._api_healthy('intern', 'k', 'm', None, 30) is False
        assert P._api_healthy('intern', 'k', 'm', None, 30) is False
    assert len(calls) == 1
    P._HEALTH_CACHE.clear()


def test_dead_primary_runs_whole_film_on_backup():
    seen = []
    health = {'custom_api': False, 'intern': True, 'nvidia': True}

    def fake_api(**kw):
        seen.append((kw['provider'], kw['api_key']))
        return kw['segments']

    with patch('autodub.providers.api_params_for_provider', side_effect=_params), \
         patch.object(P, '_api_healthy', side_effect=lambda prov, *a: health.get(prov, True)), \
         patch.object(P, '_translate_segments_api', side_effect=fake_api):
        P.translate_segments([], api_key='k-custom_api', model='m', provider='custom_api',
                             translation_cfg={'api_fallback_on_error': True})
    assert seen == [('intern', 'k-intern')]


def test_fully_cached_film_skips_health_probes():
    with patch.object(P, '_all_cached', return_value=True), \
         patch.object(P, '_pick_backup_api_provider') as pick, \
         patch.object(P, '_api_healthy') as probe, \
         patch.object(P, '_translate_segments_api', side_effect=lambda **kw: kw['segments']):
        P.translate_segments([], api_key='k', model='m', provider='custom_api',
                             translation_cfg={'api_fallback_on_error': True})
    pick.assert_not_called()
    probe.assert_not_called()
