"""Tests for the Elyx bridge layer (AES backends, config, logbus, runtime)."""
import asyncio
import logging
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from wsproxy import _aes
from wsproxy.config import proxy_config
from vendor.pyaes import AES
from plugin import config_bridge, elyx_api, telegram_proxy
from plugin.crypto_backend import _JavaCtrStream
from plugin.logbus import LogBus
from plugin.runtime import ProxyRuntime
from main import TgWsBridgePlugin
from scripts.build_plugin import build


class _FakePlugin:
    def __init__(self, **values):
        self._settings = dict(values)
        self.id = 'tg_ws_bridge'

    def get_setting(self, key, default=None):
        return self._settings.get(key, default)

    def set_setting(self, key, value, **kwargs):
        self._settings[key] = value


class AesBackendTest(unittest.TestCase):
    VECTORS = [
        # NIST SP 800-38A, AES-128 CTR, big-endian counter.
        ('2b7e151628aed2a6abf7158809cf4f3c',
         'f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff',
         '6bc1bee22e409f96e93d7e117393172a',
         '874d6191b620e3261bef6864990db6ce'),
    ]

    def test_vendored_aes_known_vectors(self):
        vectors = [
            ('000102030405060708090a0b0c0d0e0f',
             '00112233445566778899aabbccddeeff',
             '69c4e0d86a7b0430d8cdb78070b4c55a'),
            ('000102030405060708090a0b0c0d0e0f1011121314151617',
             '00112233445566778899aabbccddeeff',
             'dda97ca4864cdfe06eaf70a0ec0d7191'),
            ('000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f',
             '00112233445566778899aabbccddeeff',
             '8ea2b7ca516745bfeafc49904b496089'),
        ]
        for key, plain, cipher in vectors:
            aes = AES(bytes.fromhex(key))
            self.assertEqual(aes.encrypt(bytes.fromhex(plain)).hex(), cipher)
            self.assertEqual(aes.decrypt(bytes.fromhex(cipher)).hex(), plain)

    def test_pyaes_ctr_matches_nist_vector(self):
        _aes.set_backend('pyaes')
        key, iv, plain, cipher = self.VECTORS[0]
        got = _aes.Cipher(
            _aes.algorithms.AES(bytes.fromhex(key)),
            _aes.modes.CTR(bytes.fromhex(iv)),
        ).encryptor().update(bytes.fromhex(plain))
        self.assertEqual(got.hex(), cipher)

    @unittest.skipUnless(_aes._CryptoCipher is not None, 'no cryptography')
    def test_pyaes_and_cryptography_agree(self):
        data = os.urandom(4096)
        key, iv = os.urandom(32), os.urandom(16)
        outs = {}
        for name in ('pyaes', 'cryptography'):
            _aes.set_backend(name)
            outs[name] = _aes.Cipher(
                _aes.algorithms.AES(key),
                _aes.modes.CTR(iv),
            ).encryptor().update(data)
        self.assertEqual(outs['pyaes'], outs['cryptography'])

    def test_invalid_key_and_iv(self):
        with self.assertRaises(ValueError):
            _aes.algorithms.AES(b'x' * 15)
        with self.assertRaises(ValueError):
            _aes.modes.CTR(b'x' * 15)

    def test_java_ctr_handles_partial_blocks_and_counter_wrap(self):
        key = bytes(range(32))
        iv = bytes([255]) * 16
        aes = AES(key)

        def encrypt_blocks(counters):
            raw = b''.join(aes.encrypt(counters[i:i + 16]) for i in range(0, len(counters), 16))
            return [value if value < 128 else value - 256 for value in raw]

        _aes.set_backend('pyaes')
        java = _JavaCtrStream(SimpleNamespace(doFinal=encrypt_blocks), iv)
        portable = _aes.Cipher(_aes.algorithms.AES(key), _aes.modes.CTR(iv)).encryptor()
        for data in (b'a' * 3, b'', b'b' * 20, b'c' * 29, b'd' * 17):
            self.assertEqual(java.update(data), portable.update(data))

    def tearDown(self):
        _aes.set_backend(None)


class ConfigBridgeTest(unittest.TestCase):
    def test_secret_generation_and_validation(self):
        plugin = _FakePlugin()
        secret = config_bridge.ensure_secret(plugin)
        self.assertEqual(len(secret), 32)
        self.assertTrue(config_bridge.valid_secret(secret))
        self.assertEqual(plugin._settings['secret'], secret)
        self.assertFalse(config_bridge.valid_secret('zz' * 16))

    def test_apply_config_maps_all_fields(self):
        plugin = _FakePlugin(
            secret='ab' * 16,
            listen_host='127.0.0.1',
            listen_port=2443,
            pool_size=7,
            buf_kb=64,
            dc_ips='2:1.2.3.4; 4:5.6.7.8',
            fake_tls_domain='example.com',
            force_test_dc=True,
            fallback_cfproxy=False,
            cfproxy_worker_domains='w1.example, w2.example',
            h2_enabled=False,
            disable_secure=True,
            offline=True,
        )
        cfg, errors = config_bridge.apply_config(plugin)
        self.assertEqual(errors, [])
        self.assertEqual(cfg.port, 2443)
        self.assertEqual(cfg.pool_size, 7)
        self.assertEqual(cfg.buffer_size, 64 * 1024)
        self.assertEqual(cfg.dc_redirects, {2: '1.2.3.4', 4: '5.6.7.8'})
        self.assertEqual(cfg.fake_tls_domain, 'example.com')
        self.assertTrue(cfg.force_test_dc)
        self.assertFalse(cfg.fallback_cfproxy)
        self.assertEqual(cfg.cfproxy_worker_domains,
                         ['w1.example', 'w2.example'])
        self.assertTrue(cfg.disable_secure)
        self.assertTrue(cfg.offline)

    def test_bad_dc_entry_is_reported_without_crash(self):
        plugin = _FakePlugin(dc_ips='not-a-dc')
        cfg, errors = config_bridge.apply_config(plugin)
        self.assertTrue(errors)

    def test_deeplink_dd_and_ee(self):
        plugin = _FakePlugin(secret='ab' * 16, listen_port=1443)
        cfg, _ = config_bridge.apply_config(plugin)
        link = config_bridge.build_deeplink(cfg)
        self.assertTrue(link.startswith('tg://proxy?server=127.0.0.1&port=1443'))
        self.assertTrue(link.endswith('&secret=dd' + 'ab' * 16))
        cfg.fake_tls_domain = 'example.com'
        ee = config_bridge.build_deeplink(cfg)
        self.assertIn('&secret=ee' + 'ab' * 16 + b'example.com'.hex(), ee)
        self.assertNotIn('ab' * 16, config_bridge.safe_link(cfg))

    def test_reading_link_does_not_mutate_active_listener_settings(self):
        before = vars(proxy_config).copy()
        cfg, errors = config_bridge.read_config(_FakePlugin(
            listen_host='::', listen_port='2443', fake_tls_domain='пример.рф'))
        self.assertEqual(vars(proxy_config), before)
        self.assertEqual(errors, [])
        self.assertEqual(cfg.fake_tls_domain, 'xn--e1afmkfd.xn--p1ai')
        self.assertIn('server=%3A%3A1&port=2443&secret=ee', config_bridge.build_deeplink(cfg))


class LogBusTest(unittest.TestCase):
    def test_ring_buffer_and_levels(self):
        bus = LogBus(capacity=20)
        handler = bus._handler
        handler.setFormatter(logging.Formatter('%(levelname)s %(message)s'))
        logger = logging.getLogger('logbus-test')
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        try:
            logger.info('hello world')
            logger.debug('detail line')
            self.assertEqual(len(bus.records()), 2)
            self.assertEqual(len(bus.records(min_level=logging.INFO)), 1)
            bus.set_capacity(1)  # clamped to the 50-record minimum
            self.assertEqual(bus.capacity, 50)
            for i in range(60):
                logger.debug('line %d', i)
            self.assertEqual(len(bus.records()), 50)
            bus.clear()
            self.assertEqual(bus.text(), '')
        finally:
            logger.removeHandler(handler)


class RuntimeTest(unittest.TestCase):
    def test_status_snapshot_is_plain_types(self):
        runtime = ProxyRuntime('test-owner')
        status = runtime.status()
        self.assertIn('running', status)
        self.assertIn('summary', status)
        self.assertFalse(status['running'])

    def test_stop_before_start_is_safe(self):
        runtime = ProxyRuntime('test-owner-2')
        self.assertTrue(runtime.stop(timeout=0.2))

    def test_start_waits_for_bound_socket_and_reports_bind_errors(self):
        runtime = ProxyRuntime('test-listener')
        self.addCleanup(runtime.stop)
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            port = busy.getsockname()[1]
            with patch.multiple(proxy_config, host='127.0.0.1', port=port,
                                pool_size=0, offline=True, fallback_cfproxy=False,
                                fake_tls_domain='', cfproxy_worker_domains=[]):
                self.assertFalse(runtime.start())
                self.assertIsNotNone(runtime.last_error())
                busy.close()
                self.assertTrue(runtime.start())
                with socket.create_connection(('127.0.0.1', port), timeout=1):
                    self.assertTrue(runtime.is_running())
                self.assertTrue(runtime.restart())
                self.assertTrue(runtime.stop())
                self.assertFalse(runtime.is_running())
                with self.assertRaises(OSError):
                    socket.create_connection(('127.0.0.1', port), timeout=1)


class ProxyControllerTest(unittest.TestCase):
    def test_dump_and_restore_are_safe_off_device(self):
        controller = telegram_proxy.ProxyController(_FakePlugin())
        self.assertIsInstance(controller.dump(), str)
        self.assertFalse(controller.restore())

    def test_proxy_restores_original_after_restart_but_preserves_manual_change(self):
        api = Mock()
        previous = (False, object(), 'previous')
        first = (True, object(), 'first')
        second = (True, object(), 'second')
        chosen = (True, object(), 'chosen outside the bridge')
        cfg, _ = config_bridge.read_config(_FakePlugin(secret='ab' * 16))
        with patch.object(telegram_proxy, '_ClientProxy', return_value=api):
            controller = telegram_proxy.ProxyController(_FakePlugin())
            api.current.side_effect = [previous, first, second, previous, chosen]
            api.prepare.side_effect = [first, second, first]
            self.assertTrue(controller.apply(cfg))
            self.assertTrue(controller.apply(cfg))
            self.assertTrue(controller.restore())
            api.commit.assert_called_with(previous)
            self.assertTrue(controller.apply(cfg))
            self.assertFalse(controller.restore())
            api.commit.assert_called_with(first)
            self.assertEqual(api.commit.call_count, 4)
            self.assertNotIn(cfg.secret, controller.dump())


class SdkCompatibilityTest(unittest.TestCase):
    def test_rows_use_exteragram_callback_signatures(self):
        plugin = TgWsBridgePlugin()
        plugin.set_setting('log_level', 'WARNING')  # Stored by the old release.
        plugin.on_settings_change = Mock()
        plugin.controller = Mock()
        rows = plugin.create_settings()
        entries = {row.key: row for row in rows if hasattr(row, 'key')}
        self.assertEqual(entries['log_level'].default, 2)
        self.assertIsInstance(entries['listen_port'].default, str)
        entries['log_level'].on_change(0)
        plugin.on_settings_change.assert_called_once_with('log_level', 0)
        next(row for row in rows if getattr(row, 'on_click', None) == plugin._action_open_link).on_click(object())
        self.assertTrue(plugin.controller.open_link.call_args.args[0].startswith('tg://proxy?'))

    def test_queue_uses_sdk_default_queue(self):
        task = Mock()

        def post(fn, queue='pluginsQueue', delay=0):
            self.assertEqual(queue, 'pluginsQueue')
            self.assertEqual(delay, 0)
            fn()

        with patch.object(elyx_api, '_import', return_value=post):
            elyx_api.run_on_queue(task)
        task.assert_called_once_with()

    def test_standalone_bundle_loads_without_pip_or_global_project_module_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = build(os.path.join(tmp, 'tg_ws_bridge.plugin'))
            code = '''
import importlib.machinery, importlib.util, inspect, sys, tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

tempfile.tempdir = sys.argv[2]
for name in ('main', 'wsproxy', 'plugin', 'vendor'):
    sys.modules[name] = ModuleType(name)
loader = importlib.machinery.SourceFileLoader('tg_ws_bridge', sys.argv[1])
module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(module)
assert module.__requirements__ == []
assert [name for name, obj in inspect.getmembers(module, inspect.isclass)
        if name.endswith('Plugin')] == ['TgWsBridgePlugin']
import anyio, httpx, h2
assert all(Path(dep.__file__).is_relative_to(sys.argv[2]) for dep in (httpx, h2))
plugin = module.TgWsBridgePlugin()
assert all(isinstance(row.default, int) for row in plugin.create_settings()
           if getattr(row, 'key', '') == 'log_level')
sdk = module._implementation.sdk
original_find_class = sdk.find_class
language_info = SimpleNamespace(langCode='ru_RU', baseLangCode=None)
controller = SimpleNamespace(getCurrentLocaleInfo=lambda: language_info)
sdk.find_class = lambda name: SimpleNamespace(getInstance=lambda: controller)
assert next(row for row in plugin.create_settings() if getattr(row, 'key', '') == 'enabled').text == 'Включено'
language_info.langCode = 'en-US'
assert next(row for row in plugin.create_settings() if getattr(row, 'key', '') == 'enabled').text == 'Enabled'
assert 'Plugin manages' in plugin.controller.dump()
language_info.langCode = 'ru'
assert 'Плагин управляет' in plugin.controller.dump()
from importlib import import_module
i18n = import_module(module._PACKAGE_NAME + '.plugin.i18n')
for language in i18n.available_languages():
    language_info.langCode = language
    assert next(row for row in plugin.create_settings() if getattr(row, 'key', '') == 'enabled').text == i18n.get_translator(language).t('enabled')
sdk.find_class = original_find_class
import socket
with socket.socket() as available:
    available.bind(('127.0.0.1', 0))
    port = available.getsockname()[1]
for key, value in {'listen_port': port, 'pool_size': 0, 'offline': True,
                   'fallback_cfproxy': False, 'auto_apply_proxy': False}.items():
    plugin.set_setting(key, value)
plugin.on_plugin_load()
try:
    assert plugin.runtime.is_running(), plugin.runtime.last_error()
    with socket.create_connection(('127.0.0.1', port), timeout=1):
        pass
finally:
    plugin.on_plugin_unload()
assert not plugin.runtime.is_running()
'''
            subprocess.run([sys.executable, '-I', '-S', '-B', '-c', code, output, tmp],
                           cwd=tmp, check=True, timeout=20)


if __name__ == '__main__':
    unittest.main()
