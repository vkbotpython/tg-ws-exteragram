# -*- coding: utf-8 -*-
"""tg_ws_bridge - local MTProto WebSocket bridge for exteraGram / AyuGram.

Port of Flowseal's tg-ws-proxy (MIT) into an Elyx plugin. The proxy engine
runs on a private asyncio loop in a background thread; all client-facing work
(settings, proxy activation, debug UI) stays on the SDK's threads.
"""
from __future__ import annotations

import logging
import threading
from typing import List

from plugin import elyx_api as sdk
from plugin import config_bridge, crypto_backend, debug_ui
from plugin.logbus import get_bus, reset_bus
from plugin.runtime import get_runtime, release_runtime
from plugin.telegram_proxy import ProxyController

BasePlugin = sdk.BasePlugin
log = logging.getLogger('tg-ws-bridge.plugin')


class TgWsBridgePlugin(BasePlugin):
    """Main plugin class discovered by the Elyx loader."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.id = getattr(self, 'id', 'tg_ws_bridge') or 'tg_ws_bridge'
        self.runtime = get_runtime(self.id)
        self.controller = ProxyController(self)
        self.bus = None
        self._lock = threading.RLock()
        self._loaded = False
        self._paused = False
        self._last_prompt = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_plugin_load(self) -> None:
        try:
            crypto_backend.install_java_backend()
            capacity = config_bridge._as_int(
                config_bridge.setting(self, 'log_buffer'), 500)
            self.bus = get_bus(capacity=capacity, min_level=self._log_level())
            self.bus.install()
            self._loaded = True
            config_bridge.ensure_secret(self)
            if self._enabled():
                self._start_bridge()
        except Exception as exc:
            log.exception('on_plugin_load failed: %s', exc)
            debug_ui.notify('Ошибка загрузки tg_ws_bridge', 'error')

    def on_plugin_unload(self) -> None:
        with self._lock:
            self._loaded = False
            if config_bridge.setting(self, 'restore_proxy_on_unload'):
                self.controller.restore()
            release_runtime(self.id)
            reset_bus()
            self.bus = None

    def _enabled(self):
        return config_bridge._as_bool(config_bridge.setting(self, 'enabled'))

    def _log_level(self):
        index = config_bridge.log_level_index(config_bridge.setting(self, 'log_level'))
        return config_bridge.LOG_LEVELS[index]

    def _submit(self, action):
        def work():
            with self._lock:
                if self._loaded:
                    action()

        return sdk.run_on_queue(work)

    def on_app_event(self, event) -> None:
        """START / STOP / PAUSE / RESUME from the client lifecycle."""
        try:
            name = getattr(event, 'name', None) or str(event)
            name = str(name).upper()
        except Exception:
            return
        if name == 'STOP':
            self._submit(self._stop_bridge)
        elif name in ('START', 'RESUME'):
            self._submit(self._start_if_enabled)

    def _start_if_enabled(self):
        if self._enabled() and not self._paused:
            self._start_bridge()

    def on_settings_change(self, key: str, value) -> None:
        self._submit(lambda: self._setting_changed(key, value))

    def _setting_changed(self, key, value):
        if key in ('listen_port', 'listen_host', 'secret', 'pool_size',
                   'buf_kb', 'dc_ips', 'fake_tls_domain', 'force_test_dc',
                   'proxy_protocol', 'fallback_cfproxy', 'cfproxy_domains',
                   'cfproxy_worker_domains', 'h2_enabled', 'disable_secure',
                   'offline'):
            if self.runtime.is_running():
                self._restart_bridge()
        elif key == 'enabled':
            self._paused = not config_bridge._as_bool(value)
            if self._paused:
                self._stop_bridge()
            else:
                self._start_bridge()
        elif key == 'auto_apply_proxy' and self.runtime.is_running():
            if config_bridge._as_bool(value):
                self._apply_proxy(config_bridge.proxy_config)
            else:
                self.controller.restore()
                self._last_prompt = None
        elif key == 'log_level':
            if self.bus is not None:
                self.bus.set_level(config_bridge.LOG_LEVELS[config_bridge.log_level_index(value)])
        elif key == 'log_buffer':
            if self.bus is not None:
                self.bus.set_capacity(config_bridge._as_int(value, 500))

    # ------------------------------------------------------------------
    # Proxy integration
    # ------------------------------------------------------------------

    def _apply_proxy(self, cfg):
        if self.controller.apply(cfg):
            self._last_prompt = None
            return
        link = config_bridge.build_deeplink(cfg)
        if sdk.is_device() and self._last_prompt != link:
            log.info('Opening proxy dialog: %s', config_bridge.safe_link(cfg))
            self._last_prompt = link
            self.controller.open_link(link, is_current=lambda: (
                self._loaded and self.runtime.is_running() and self._last_prompt == link))

    def _start_bridge(self, *, apply_proxy=True):
        if self.runtime.is_running():
            return True
        if not self.runtime.stop():
            log.error('Previous bridge is still stopping')
            return False
        cfg, errors = config_bridge.apply_config(self)
        for error in errors:
            log.warning('config: %s', error)
        if not self.runtime.start():
            self.controller.restore()
            log.error('Bridge failed to start: %s', self.runtime.last_error())
            debug_ui.notify('Не удалось запустить мост', 'error')
            return False
        log.info('Bridge started: %s', config_bridge.describe(cfg))
        if apply_proxy and config_bridge._as_bool(config_bridge.setting(self, 'auto_apply_proxy')):
            self._apply_proxy(cfg)
        return True

    def _stop_bridge(self):
        self._last_prompt = None
        self.controller.restore()
        return self.runtime.stop()

    def _restart_bridge(self):
        current = config_bridge.build_deeplink()
        pending, _ = config_bridge.read_config(self)
        endpoint_changed = not self.runtime.is_running() or config_bridge.build_deeplink(pending) != current
        if not self.runtime.stop():
            debug_ui.notify('Предыдущий экземпляр моста ещё останавливается', 'error')
            return False
        return self._start_bridge(apply_proxy=endpoint_changed)

    # ------------------------------------------------------------------
    # Settings screen
    # ------------------------------------------------------------------

    def create_settings(self) -> List[object]:
        s = sdk

        def on_change(key):
            return lambda value: self.on_settings_change(key, value)

        def switch(key, text, **kwargs):
            return s.Switch(key=key, text=text,
                            default=config_bridge._as_bool(config_bridge.setting(self, key)),
                            on_change=on_change(key), **kwargs)

        def text_input(key, text, **kwargs):
            value = config_bridge.ensure_secret(self) if key == 'secret' else config_bridge.setting(self, key)
            return s.Input(key=key, text=text, default=str(value), on_change=on_change(key), **kwargs)

        return [
            s.Header(text='tg_ws_bridge — мост MTProto через WebSocket'),
            switch('enabled', 'Включено', subtext='Запускать локальный прокси при запуске приложения'),
            text_input('listen_host', 'Адрес прослушивания'),
            text_input('listen_port', 'Порт прослушивания'),
            text_input('secret', 'Секрет (32 шестнадцатеричных символа)', subtext='Секрет MTProxy; не передавайте его другим'),
            s.Text(text='Создать новый секрет',
                   subtext='Текущая ссылка tg://proxy станет недействительной',
                   on_click=self._regenerate_secret),
            s.Text(text='Запуск / Остановка / Перезапуск',
                   subtext='Управление мостом без перезагрузки плагина',
                   on_click=self._action_controls),
            s.Divider(),

            s.Header(text='Транспорт'),
            text_input('pool_size', 'Размер пула WS для каждого дата-центра'),
            text_input('buf_kb', 'Буфер сокета (КиБ)'),
            text_input('dc_ips', 'Перенаправления дата-центров (DC:IP, ...)'),
            text_input('fake_tls_domain', 'Домен Fake TLS (необязательно)', subtext='Включает маскировку с секретом ee'),
            switch('force_test_dc', 'Принудительно использовать тестовые дата-центры'),
            switch('proxy_protocol', 'Принимать протокол PROXY v1'),
            s.Divider(),

            s.Header(text='Резервные подключения'),
            switch('fallback_cfproxy', 'Резервное подключение через прокси Cloudflare'),
            text_input('cfproxy_domains', 'Домены прокси Cloudflare (через запятую)'),
            text_input('cfproxy_worker_domains', 'Домены Cloudflare Worker (через запятую)'),
            switch('h2_enabled', 'HTTP/2 для медиа через Cloudflare'),
            switch('disable_secure', 'Использовать порт 80 (без TLS)'),
            switch('offline', 'Автономный режим', subtext='Использовать встроенные домены Cloudflare без обновления с GitHub'),
            s.Divider(),

            s.Header(text='Подключение'),
            switch('auto_apply_proxy', 'Применять прокси автоматически'),
            switch('restore_proxy_on_unload', 'Восстанавливать предыдущий прокси при выгрузке'),
            s.Text(text='Открыть tg://proxy',
                   subtext='Открыть диалог подтверждения прокси в клиенте',
                   on_click=self._action_open_link),
            s.Text(text='Копировать ссылку tg://proxy', on_click=self._action_copy_link),
            s.Divider(),

            s.Header(text='Отладка (без adb)'),
            s.Selector(key='log_level', text='Уровень журнала',
                       items=['Отладка', 'Информация', 'Предупреждения', 'Ошибки'],
                       default=config_bridge.log_level_index(config_bridge.setting(self, 'log_level')),
                       on_change=on_change('log_level')),
            text_input('log_buffer', 'Размер буфера журнала'),
            switch('status_autorefresh', 'Автоматически обновлять состояние'),
            s.Text(text='Журнал', on_click=self._action_logs),
            s.Text(text='Состояние и статистика', on_click=self._action_status),
            s.Text(text='Конфигурация прокси', on_click=self._action_dump),
        ]

    # ------------------------------------------------------------------
    # Setting actions
    # ------------------------------------------------------------------

    def _regenerate_secret(self, _view):
        def regenerate():
            self.set_setting('secret', config_bridge.new_secret(), reload_settings=True)
            if not self.runtime.is_running() or self._restart_bridge():
                debug_ui.notify('Новый секрет создан', 'success')

        self._submit(regenerate)

    def _action_start(self):
        self._paused = False
        if self._start_bridge():
            debug_ui.notify('Мост запущен', 'success')

    def _action_stop(self):
        self._paused = True
        if self._stop_bridge():
            debug_ui.notify('Мост остановлен', 'info')
        else:
            debug_ui.notify('Мост ещё останавливается', 'error')

    def _action_restart(self):
        self._paused = False
        if self._restart_bridge():
            debug_ui.notify('Мост перезапущен', 'success')

    def _action_controls(self, _view):
        def _show():
            builder = sdk.AlertDialogBuilder(sdk.get_activity())
            builder.set_title('Управление мостом')
            actions = (self._action_start, self._action_stop, self._action_restart)
            builder.set_items(
                ['Запустить', 'Остановить', 'Перезапустить'],
                lambda b, i: self._submit(actions[i]) if 0 <= i < len(actions) else None)
            builder.set_negative_button('Закрыть', lambda b, w: b.dismiss())
            builder.show()
        sdk.run_on_ui_thread(_show)

    def _link(self):
        with self._lock:
            if self.runtime.is_running():
                return config_bridge.build_deeplink()
            cfg, _ = config_bridge.read_config(self)
            return config_bridge.build_deeplink(cfg)

    def _action_open_link(self, _view):
        self.controller.open_link(self._link())

    def _action_copy_link(self, _view):
        if not sdk.copy_to_clipboard(self._link()):
            debug_ui.notify('Не удалось скопировать ссылку прокси', 'error')

    def _action_logs(self, _view):
        if self.bus is not None:
            debug_ui.show_logs(
                self, self.bus,
                limit=config_bridge._as_int(
                    config_bridge.setting(self, 'log_buffer'), 500),
                level=self._log_level())

    def _action_status(self, _view):
        debug_ui.show_status(self, self.runtime, self.controller,
                             is_active=lambda: self._loaded)

    def _action_dump(self, _view):
        text = self.controller.dump()
        def _show():
            builder = sdk.AlertDialogBuilder(sdk.get_activity())
            builder.set_title('Конфигурация прокси')
            builder.set_message(text[:6000])
            builder.set_negative_button('Закрыть', lambda b, w: b.dismiss())
            builder.show()
        sdk.run_on_ui_thread(_show)
