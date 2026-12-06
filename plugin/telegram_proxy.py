"""Apply the bridge through Telegram's native proxy API or open its dialog."""
from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlsplit

from . import elyx_api as sdk
from .config_bridge import build_deeplink
from .i18n import get_translator

log = logging.getLogger('tg-ws-bridge.proxy')


class _ClientProxy:
    def __init__(self):
        self.cm = sdk.find_class('org.telegram.tgnet.ConnectionsManager')
        self.info = sdk.find_class('org.telegram.messenger.SharedConfig$ProxyInfo')
        messages = sdk.find_class('org.telegram.messenger.MessagesController')
        if any(cls is None for cls in (self.cm, self.info, messages)):
            raise RuntimeError('Telegram proxy API unavailable')
        self.preferences = messages.getGlobalMainSettings()
        self.settings = sdk.find_class('org.telegram.utils.proxy.ProxySettings')
        if self.settings is not None:
            controller = sdk.find_class('com.exteragram.messenger.proxy.ProxyController')
            if controller is None:
                raise RuntimeError('exteraGram proxy controller unavailable')
            self.controller = controller.getInstance()
        else:
            self.controller = sdk.find_class('org.telegram.messenger.SharedConfig')
            self.controller.loadProxyList()

    def current(self):
        enabled = self.preferences.getBoolean('proxy_enabled', False)
        if self.settings is not None:
            return enabled, self.controller.getCurrentProxy(), self.settings.fromSharedPreferences(self.preferences)
        return enabled, self.controller.currentProxy, (
            self.preferences.getString('proxy_ip', ''),
            self.preferences.getInt('proxy_port', 1080),
            self.preferences.getString('proxy_user', ''),
            self.preferences.getString('proxy_pass', ''),
            self.preferences.getString('proxy_secret', ''),
        )

    def prepare(self, link):
        if self.settings is not None:
            from android.net import Uri
            settings = self.settings.fromUri(Uri.parse(link))
            if settings is None or not settings.isValid():
                raise ValueError('Invalid local MTProto proxy')
            info = self.info(settings)
        else:
            params = parse_qs(urlsplit(link).query)
            settings = (params['server'][0], int(params['port'][0]), '', '', params['secret'][0])
            info = self.info(*settings)
        return True, self.controller.addProxy(info), settings

    def commit(self, state):
        enabled, info, settings = state
        editor = self.preferences.edit()
        editor.putBoolean('proxy_enabled', enabled)
        if self.settings is not None:
            settings.toSharedPreferences(editor)
            self.cm.setProxySettings(enabled, settings)
            self.controller.setCurrentProxy(info)
        else:
            address, port, user, password, secret = settings
            editor.putString('proxy_ip', address).putInt('proxy_port', port)
            editor.putString('proxy_user', user).putString('proxy_pass', password)
            editor.putString('proxy_secret', secret)
            self.cm.setProxySettings(enabled, *settings)
            self.controller.currentProxy = info
        editor.apply()

    @staticmethod
    def notify_changed():
        def notify():
            from org.telegram.messenger import NotificationCenter
            NotificationCenter.getGlobalInstance().postNotificationName(NotificationCenter.proxySettingsChanged)

        sdk.run_on_ui_thread(notify)


class ProxyController:
    def __init__(self, plugin):
        self.plugin = plugin
        self._snapshot = None
        self._active = None
        self._last_error = None
        self._last_method = None

    def dump(self, *, language: str | None = None) -> str:
        t = get_translator(language).t
        method = t(self._last_method) if self._last_method else '-'
        return '\n'.join((
            t('proxy_managed', managed=t('yes' if self._active is not None else 'no')),
            t('proxy_method', method=method),
            t('last_error', error=self._last_error or t('no_error')),
        ))

    def apply(self, config) -> bool:
        self._last_error = None
        try:
            api = _ClientProxy()
            current = api.current()
            state = api.prepare(build_deeplink(config))
            try:
                api.commit(state)
            except Exception:
                api.commit(current)
                raise
            if self._active is None or current[::2] != self._active:
                self._snapshot = current
            self._active = state[::2]
            self._last_method = 'proxy_method_exteragram' if api.settings is not None else 'proxy_method_telegram'
        except Exception as exc:
            self._last_error = type(exc).__name__
            return False
        self._notify_changed(api)
        return True

    def restore(self) -> bool:
        if self._snapshot is None:
            return False
        try:
            api = _ClientProxy()
            if api.current()[::2] != self._active:
                # The user selected or disabled a proxy after we applied ours.
                self._active = self._snapshot = None
                return False
            api.commit(self._snapshot)
        except Exception as exc:
            self._last_error = type(exc).__name__
            return False
        self._active = self._snapshot = None
        self._notify_changed(api)
        return True

    @staticmethod
    def _notify_changed(api):
        try:
            api.notify_changed()
        except Exception:
            log.debug('Unable to refresh client proxy UI', exc_info=True)

    def open_link(self, link: str, *, is_current=lambda: True):
        def _open():
            if not is_current():
                return
            try:
                from android.content import Intent
                from android.net import Uri
                activity = sdk.get_activity()
                context = activity if activity is not None else sdk.get_context()
                if context is None:
                    raise RuntimeError('No Android context')
                intent = Intent(Intent.ACTION_VIEW, Uri.parse(link))
                intent.setPackage(context.getPackageName())
                if activity is None:
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
            except Exception as exc:
                self._last_error = type(exc).__name__
                log.warning('Unable to open the local proxy dialog: %s', self._last_error)

        return sdk.run_on_ui_thread(_open)
