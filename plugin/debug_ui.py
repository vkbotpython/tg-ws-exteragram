"""Debug screens: log viewer and engine status/statistics.

Everything here is UI-only and must be entered through ``run_on_ui_thread``.
The text is built on the calling thread so the UI thread only creates views.
"""
from __future__ import annotations

import logging
from typing import Optional

from . import elyx_api as sdk
from .config_bridge import log_level_index, setting

log = logging.getLogger('tg-ws-bridge.ui')

_MAX_DIALOG_CHARS = 6000


def notify(text: str, kind: str = 'info') -> None:
    fn = {
        'success': sdk.BulletinHelper.show_success,
        'error': sdk.BulletinHelper.show_error,
    }.get(kind, sdk.BulletinHelper.show_info)
    try:
        sdk.run_on_ui_thread(fn, str(text))
    except Exception:
        log.info('%s: %s', kind, text)


def _activity():
    return sdk.get_activity()


def _text_view(text: str, monospace: bool = True):
    """Build a scrollable TextView; returns None off-device."""
    try:
        from android.widget import TextView, ScrollView
        from android.view import ViewGroup
        from android.util import TypedValue
        from android.graphics import Color

        tv = TextView(_activity())
        tv.setText(text)
        tv.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11)
        if monospace:
            try:
                from android.graphics import Typeface
                tv.setTypeface(Typeface.MONOSPACE)
            except Exception:
                pass
        try:
            tv.setTextColor(Color.rgb(220, 220, 220))
        except Exception:
            pass
        scroll = ScrollView(_activity())
        scroll.addView(tv, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT))
        try:
            scroll.setBackgroundColor(Color.rgb(24, 24, 26))
        except Exception:
            pass
        return scroll, tv
    except Exception as exc:
        log.debug('cannot build native TextView (%r)', exc)
        return None, None


def _builder(title: str, body: str):
    builder = sdk.AlertDialogBuilder(_activity())
    try:
        builder.set_title(title)
    except Exception:
        pass
    view, text = _text_view(body)
    if view is not None:
        try:
            builder.set_view(view)
        except Exception:
            builder.set_message(body[:_MAX_DIALOG_CHARS])
            text = None
    else:
        try:
            builder.set_message(body[:_MAX_DIALOG_CHARS])
        except Exception:
            pass
    return builder, text


def show_logs(plugin, bus, limit: int = 300, level: str = 'INFO') -> None:
    """Show the ring buffer with refresh / copy / clear / level controls."""
    def _render():
        minimum = getattr(logging, level.upper(), logging.INFO)
        body = bus.text(limit=limit, min_level=minimum) or '(журнал пуст)'
        builder, _ = _builder('Журнал моста (%s, последние %d записей)' % (level, limit), body)

        def _refresh(b, _w):
            try:
                b.dismiss()
            except Exception:
                pass
            sdk.run_on_ui_thread(lambda: show_logs(plugin, bus, limit, level))

        def _copy(b, _w):
            sdk.copy_to_clipboard(body)
            try:
                b.dismiss()
            except Exception:
                pass
            notify('Журнал скопирован в буфер обмена', 'success')

        def _clear(b, _w):
            bus.clear()
            try:
                b.dismiss()
            except Exception:
                pass
            sdk.run_on_ui_thread(lambda: show_logs(plugin, bus, limit, level))

        def _toggle(b, _w):
            next_level = 'DEBUG' if level.upper() != 'DEBUG' else 'INFO'
            try:
                b.dismiss()
            except Exception:
                pass
            try:
                plugin.set_setting('log_level', log_level_index(next_level), reload_settings=True)
            except Exception:
                pass
            bus.set_level(next_level)
            sdk.run_on_ui_thread(lambda: show_logs(plugin, bus, limit, next_level))

        builder.set_positive_button('Обновить', _refresh)
        builder.set_negative_button('Закрыть', lambda b, _w: b.dismiss())
        builder.set_neutral_button('Копировать', _copy) if hasattr(builder, 'set_neutral_button') else None
        builder.set_items(['Очистить журнал', 'Переключить отладку / информацию'],
                          lambda b, i: (_clear(b, i) if i == 0 else _toggle(b, i)))
        builder.set_cancelable(True)
        builder.show()

    sdk.run_on_ui_thread(_render)


def status_text(status: dict) -> str:
    def hb(n):
        for unit in ('Б', 'КиБ', 'МиБ', 'ГиБ'):
            if abs(n) < 1024:
                return '%.1f%s' % (n, unit)
            n /= 1024
        return '%.1fТиБ' % n

    pool_total = status['pool_hits'] + status['pool_misses']
    cf_total = status['cf_pool_hits'] + status['cf_pool_misses']
    return '\n'.join([
        'Состояние:      %s' % ('ЗАПУЩЕН' if status['running'] else 'ОСТАНОВЛЕН'),
        'Время работы:   %.1f с' % status['uptime'],
        '',
        'Соединения:     всего=%d активных=%d' % (
            status['connections_total'], status['connections_active']),
        'Маршруты:       WS=%d HTTP/2=%d резервный TCP=%d Cloudflare=%d фронтинг=%d маскировка=%d' % (
            status['connections_ws'], status['connections_h2'],
            status['connections_tcp_fallback'], status['connections_cfproxy'],
            status['connections_fronting'], status['connections_masked']),
        'Ошибки рукопожатия: %d   Ошибки WS: %d' % (
            status['connections_bad'], status['ws_errors']),
        'Трафик:         отправлено=%s получено=%s' % (
            hb(status['bytes_up']), hb(status['bytes_down'])),
        'Попадания в пул WS: %s' % (
            '%d/%d' % (status['pool_hits'], pool_total) if pool_total else 'нет данных'),
        'Попадания в пул Cloudflare: %s' % (
            '%d/%d' % (status['cf_pool_hits'], cf_total) if cf_total else 'нет данных'),
        '',
        'Последняя ошибка: %s' % status['last_error'],
        '',
        'Техническая сводка:',
        status['summary'],
    ])


def show_status(plugin, runtime, controller=None, *, is_active=lambda: True) -> None:
    def _render():
        builder, display = _builder('Состояние и статистика моста', status_text(runtime.status()))

        def tick():
            dialog = builder.get_dialog()
            if is_active() and dialog is not None and dialog.isShowing():
                display.setText(status_text(runtime.status()))
                sdk.run_on_ui_thread(tick, delay=5000)

        def _refresh(b, _w):
            try:
                b.dismiss()
            except Exception:
                pass
            sdk.run_on_ui_thread(lambda: show_status(
                plugin, runtime, controller, is_active=is_active))

        def _copy(b, _w):
            sdk.copy_to_clipboard(status_text(runtime.status()))
            try:
                b.dismiss()
            except Exception:
                pass
            notify('Состояние скопировано в буфер обмена', 'success')

        def _dump(b, _w):
            text = controller.dump() if controller is not None else 'Контроллер прокси недоступен'
            try:
                b.dismiss()
            except Exception:
                pass
            def _show_dump():
                dump_builder, _ = _builder('Конфигурация прокси', text)
                dump_builder.set_negative_button('Закрыть',
                                                 lambda bb, _w: bb.dismiss())
                dump_builder.show()
            sdk.run_on_ui_thread(_show_dump)

        builder.set_positive_button('Обновить', _refresh)
        builder.set_negative_button('Закрыть', lambda b, _w: b.dismiss())
        if hasattr(builder, 'set_neutral_button'):
            builder.set_neutral_button('Копировать', _copy)
        builder.set_items(['Конфигурация прокси'], lambda b, i: _dump(b, i))
        builder.set_cancelable(True)
        builder.show()
        if display is not None and hasattr(builder, 'get_dialog') and setting(plugin, 'status_autorefresh'):
            sdk.run_on_ui_thread(tick, delay=5000)

    sdk.run_on_ui_thread(_render)
