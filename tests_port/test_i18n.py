"""Language detection, fallbacks and UI integration without an Android device."""
import ast
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from main import TgWsBridgePlugin
from plugin import debug_ui, elyx_api as sdk, i18n
from plugin.logbus import LogBus
from plugin.runtime import ProxyRuntime
from plugin.telegram_proxy import ProxyController
from scripts.localization import ROOT, load_catalogs, placeholders, sync_catalogs


@pytest.fixture
def catalogs_dir(tmp_path):
    (tmp_path / 'en.json').write_text((i18n.LOCALES_DIR / 'en.json').read_text(encoding='utf-8'), encoding='utf-8')
    with patch.object(i18n, 'LOCALES_DIR', tmp_path):
        i18n.available_languages.cache_clear()
        i18n._catalog.cache_clear()
        yield tmp_path
    i18n.available_languages.cache_clear()
    i18n._catalog.cache_clear()


@pytest.mark.parametrize(('codes', 'expected'), [
    (('ru',), 'Включено'),
    (('RU_ru',), 'Включено'),
    (('en-GB',), 'Enabled'),
    (('custom-pack', 'ru'), 'Включено'),
    (('de-DE',), 'Aktiviert'),
    (('ja-JP',), 'Enabled'),
    (('',), 'Enabled'),
    (('../../ru',), 'Enabled'),
])
def test_client_language_resolution(codes, expected):
    with patch.object(sdk, 'client_language_codes', return_value=codes):
        assert i18n.t('enabled') == expected


@pytest.mark.parametrize('use_method', [True, False])
def test_telegram_language_has_priority_over_android(use_method):
    info = SimpleNamespace(langCode='custom-pack', baseLangCode='ru')
    controller = SimpleNamespace()
    if use_method:
        controller.getCurrentLocaleInfo = lambda: info
    else:
        controller.currentLocaleInfo = info
    telegram = SimpleNamespace(getInstance=lambda: controller)
    android = Mock()
    with patch.object(sdk, 'find_class', side_effect=lambda name: telegram if name.endswith('LocaleController') else android):
        assert sdk.client_language_codes() == ('custom-pack', 'ru')
        assert i18n.t('enabled') == 'Включено'
        info.langCode, info.baseLangCode = 'ja', None
        assert i18n.t('enabled') == 'Enabled'
    android.getDefault.assert_not_called()


def test_android_language_used_when_client_api_is_unavailable():
    android = SimpleNamespace(getDefault=lambda: SimpleNamespace(toLanguageTag=lambda: 'ru-RU'))
    with patch.object(sdk, 'find_class', side_effect=lambda name: android if name == 'java.util.Locale' else None):
        assert sdk.client_language_codes() == ('ru-RU',)
        assert i18n.t('enabled') == 'Включено'
    with patch.object(sdk, 'find_class', side_effect=RuntimeError('no Java')):
        assert sdk.client_language_codes() == ('en',)


def test_current_client_locale_is_used_when_locale_info_is_unavailable():
    controller = SimpleNamespace(currentLocale=SimpleNamespace(toLanguageTag=lambda: 'ru-RU'))
    with patch.object(sdk, 'find_class', return_value=SimpleNamespace(getInstance=lambda: controller)):
        assert sdk.client_language_codes() == ('ru-RU',)
        assert i18n.t('enabled') == 'Включено'


def test_new_screens_follow_language_changes_without_changing_settings():
    plugin = TgWsBridgePlugin()
    plugin.set_setting('log_level', 'WARNING')
    plugin.set_setting('listen_port', '2443')
    for code, enabled, warning in [('en', 'Enabled', 'Warnings'), ('ru', 'Включено', 'Предупреждения')]:
        with patch.object(sdk, 'client_language_codes', return_value=(code,)):
            rows = {row.key: row for row in plugin.create_settings() if hasattr(row, 'key')}
            assert rows['enabled'].text == enabled
            assert rows['log_level'].items[2] == warning
            assert rows['log_level'].default == 2
            assert rows['listen_port'].default == '2443'
    assert plugin.get_setting('log_level') == 'WARNING'


def test_regional_and_per_key_fallbacks(catalogs_dir):
    (catalogs_dir / 'pt.json').write_text(json.dumps({'enabled': 'Ativado', 'close': 'Fechar'}), encoding='utf-8')
    (catalogs_dir / 'pt-br.json').write_text(json.dumps({'enabled': 'Ligado'}), encoding='utf-8')
    tr = i18n.get_translator('pt-BR')
    assert tr.t('enabled') == 'Ligado'
    assert tr.t('close') == 'Fechar'
    assert tr.t('stop') == 'Stop'
    assert tr.t('unknown_key') == 'unknown_key'


def test_adding_twenty_languages_requires_only_catalogs(catalogs_dir):
    codes = [f'q{chr(ord("a") + i)}' for i in range(20)]
    for code in codes:
        (catalogs_dir / (code + '.json')).write_text(json.dumps({'enabled': code}), encoding='utf-8')
    for code in codes:
        with patch.object(sdk, 'client_language_codes', return_value=(code,)):
            assert i18n.t('enabled') == code
            assert i18n.t('close') == 'Close'


@pytest.mark.parametrize('contents', ['{broken', '[]', '{"enabled": null}', '{"enabled": ""}'])
def test_broken_catalog_falls_back_to_english(catalogs_dir, contents):
    (catalogs_dir / 'fr.json').write_text(contents, encoding='utf-8')
    assert i18n.get_translator('fr').t('enabled') == 'Enabled'


def test_bad_translated_placeholder_does_not_break_ui(catalogs_dir):
    (catalogs_dir / 'fr.json').write_text(json.dumps({'status_uptime': '{missing}'}), encoding='utf-8')
    assert i18n.get_translator('fr').t('status_uptime', seconds=3.5) == 'Uptime: 3.5 s'


@pytest.mark.parametrize(('language', 'state', 'unit', 'managed'), [
    ('ru', 'ЗАПУЩЕН', 'КиБ', 'да'),
    ('en', 'RUNNING', 'KiB', 'yes'),
])
def test_statistics_and_proxy_dump_are_localized(language, state, unit, managed):
    runtime = ProxyRuntime('i18n-test')
    status = runtime.status()
    status.update(running=True, bytes_up=1024, h2_requests=17)
    body = debug_ui.status_text(status, language=language)
    assert state in body
    assert '1.0 ' + unit in body
    assert '=17' in body
    assert ('total=' in body) == (language == 'en')
    controller = ProxyController(None)
    controller._active = object()
    controller._last_method = 'proxy_method_telegram'
    dump = controller.dump(language=language)
    assert managed in dump
    assert i18n.get_translator(language).t('proxy_method_telegram') in dump
    status.update(last_error='raw timeout', last_error_key='listener_timeout')
    assert i18n.get_translator(language).t('listener_timeout') in debug_ui.status_text(status, language=language)


@pytest.mark.parametrize('language', sorted(path.stem for path in (ROOT / 'locales').glob('*.json')))
def test_dialogs_and_notifications_use_catalogs(language):
    plugin = TgWsBridgePlugin()
    runtime = ProxyRuntime('i18n-dialogs')
    builder = Mock()
    t = i18n.get_translator(language).t
    with patch.object(sdk, 'client_language_codes', return_value=(language,)), \
            patch.object(sdk, 'AlertDialogBuilder', return_value=builder), \
            patch.object(debug_ui, '_text_view', return_value=(None, None)), \
            patch.object(sdk, 'copy_to_clipboard', return_value=True), \
            patch.object(debug_ui, 'notify') as notify:
        plugin._action_controls(None)
        builder.set_title.assert_called_with(t('controls_title'))
        assert builder.set_items.call_args.args[0] == [t('start'), t('stop'), t('restart')]
        debug_ui.show_logs(plugin, LogBus())
        builder.set_message.assert_called_with(t('logs_empty'))
        builder.set_neutral_button.call_args.args[1](builder, 0)
        notify.assert_called_with(t('logs_copied'), 'success')
        debug_ui.show_status(plugin, runtime, plugin.controller)
        builder.set_title.assert_called_with(t('status_title'))
        builder.set_neutral_button.call_args.args[1](builder, 0)
        notify.assert_called_with(t('status_copied'), 'success')
        plugin._action_dump(None)
        builder.set_title.assert_called_with(t('dump'))


def test_catalogs_are_complete_and_generated_files_are_current():
    catalogs = sync_catalogs(check=True)
    for language, catalog in catalogs.items():
        assert catalog.keys() == catalogs['en'].keys(), language
    for path in [ROOT / 'main.py', *(ROOT / 'plugin').glob('*.py')]:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 't' and node.args:
                key = node.args[0]
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    assert key.value in catalogs['en'], (path, key.value)


@pytest.mark.parametrize('language', sorted(path.stem for path in (ROOT / 'locales').glob('*.json')))
def test_all_shipped_languages_render_without_fallback(language):
    catalog = json.loads((ROOT / 'locales' / (language + '.json')).read_text(encoding='utf-8'))
    translator = i18n.get_translator(language)
    for key, template in catalog.items():
        values = {field: 12.5 if spec == '.1f' else 17 for field, spec, _ in placeholders(template)}
        assert translator.t(key, **values) == template.format(**values), (language, key)
    with patch.object(sdk, 'client_language_codes', return_value=(language.upper() + '_XX',)):
        assert i18n.get_translator().language == language
        plugin = TgWsBridgePlugin()
        rows = {row.key: row for row in plugin.create_settings() if hasattr(row, 'key')}
        assert rows['enabled'].text == catalog['enabled']
        status = ProxyRuntime('translation-' + language).status()
        body = debug_ui.status_text(status)
        assert catalog['status_stopped'] in body
        assert catalog['status_connections'].format(total=status['connections_total'], active=status['connections_active']) in body


@pytest.mark.parametrize('bad_catalog', [
    '{"typo_key": "value"}',
    '{"status_uptime": "Time: {wrong:.1f}"}',
    '{"enabled": "one", "enabled": "two"}',
    '{"enabled": ""}',
    '{"enabled": "unclosed {"}',
    '{"status_uptime": "{seconds!x}"}',
    '{"status_uptime": "{seconds:{width}}"}',
])
def test_validator_rejects_translation_errors(tmp_path, bad_catalog):
    locales = tmp_path / 'locales'
    locales.mkdir()
    (locales / 'en.json').write_text((ROOT / 'locales/en.json').read_text(encoding='utf-8'), encoding='utf-8')
    (locales / 'fr.json').write_text(bad_catalog, encoding='utf-8')
    with pytest.raises(ValueError):
        load_catalogs(tmp_path)


def test_generated_regional_yaml_inherits_parent_and_english(tmp_path):
    locales = tmp_path / 'locales'
    locales.mkdir()
    for code, data in [('en', {'enabled': 'Enabled', 'close': 'Close'}),
                       ('pt', {'close': 'Fechar'}), ('pt-br', {'enabled': 'Ligado'})]:
        (locales / (code + '.json')).write_text(json.dumps(data), encoding='utf-8')
    sync_catalogs(tmp_path)
    import yaml
    generated = yaml.safe_load((tmp_path / 'strings/strings_pt-br.yml').read_text(encoding='utf-8'))
    assert generated == {'enabled': 'Ligado', 'close': 'Fechar'}
    sync_catalogs(tmp_path, check=True)
