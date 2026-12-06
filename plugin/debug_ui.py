"""Debug screens: log viewer and engine status/statistics.

Everything here is UI-only and must be entered through ``run_on_ui_thread``.
The text is built on the calling thread so the UI thread only creates views.
"""
from __future__ import annotations

import logging

from . import elyx_api as sdk
from .config_bridge import log_level_index, setting
from .i18n import get_translator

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
        from android.view import View, ViewGroup
        from android.util import TypedValue
        from android.graphics import Color

        tv = TextView(_activity())
        tv.setText(text)
        tv.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11)
        try:
            tv.setTextDirection(View.TEXT_DIRECTION_FIRST_STRONG)
            tv.setTextAlignment(View.TEXT_ALIGNMENT_TEXT_START)
        except Exception:
            pass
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
        t = get_translator().t
        minimum = getattr(logging, level.upper(), logging.INFO)
        body = bus.text(limit=limit, min_level=minimum) or t('logs_empty')
        builder, _ = _builder(t('logs_title', level=t('level_' + level.lower()), limit=limit), body)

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
            notify(t('logs_copied'), 'success')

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

        builder.set_positive_button(t('refresh'), _refresh)
        builder.set_negative_button(t('close'), lambda b, _w: b.dismiss())
        builder.set_neutral_button(t('copy'), _copy) if hasattr(builder, 'set_neutral_button') else None
        builder.set_items([t('logs_clear'), t('logs_toggle_level')],
                          lambda b, i: (_clear(b, i) if i == 0 else _toggle(b, i)))
        builder.set_cancelable(True)
        builder.show()

    sdk.run_on_ui_thread(_render)


def status_text(status: dict, *, language: str | None = None) -> str:
    t = get_translator(language).t

    def hb(n):
        for unit in ('b', 'kib', 'mib', 'gib', 'tib'):
            if abs(n) < 1024 or unit == 'tib':
                return t('bytes_value', value=n, unit=t('unit_' + unit))
            n /= 1024

    def pool(hits, misses):
        total = hits + misses
        return t('pool_ratio', hits=hits, total=total) if total else t('no_data')

    error = t(status['last_error_key']) if status.get('last_error_key') else status['last_error']
    return '\n'.join([
        t('status_engine', state=t('status_running' if status['running'] else 'status_stopped')),
        t('status_uptime', seconds=status['uptime']),
        '',
        t('status_connections', total=status['connections_total'], active=status['connections_active']),
        t('status_routes', ws=status['connections_ws'], h2=status['connections_h2'],
          tcp=status['connections_tcp_fallback'], cf=status['connections_cfproxy'],
          front=status['connections_fronting'], masked=status['connections_masked']),
        t('status_errors', bad=status['connections_bad'], ws_errors=status['ws_errors']),
        t('status_traffic', sent=hb(status['bytes_up']), received=hb(status['bytes_down'])),
        t('status_ws_pool', hits=pool(status['pool_hits'], status['pool_misses'])),
        t('status_cf_pool', hits=pool(status['cf_pool_hits'], status['cf_pool_misses'])),
        t('status_h2', tcp=status['h2_tcp_connections'], requests=status['h2_requests'],
          errors=status['h2_errors']),
        '',
        t('last_error', error=t('no_error') if error == '-' else error),
    ])


def show_status(plugin, runtime, controller=None, *, is_active=lambda: True) -> None:
    def _render():
        translator = get_translator()
        t = translator.t

        def body():
            return status_text(runtime.status(), language=translator.language)

        builder, display = _builder(t('status_title'), body())

        def tick():
            dialog = builder.get_dialog()
            if is_active() and dialog is not None and dialog.isShowing():
                display.setText(body())
                sdk.run_on_ui_thread(tick, delay=5000)

        def _refresh(b, _w):
            try:
                b.dismiss()
            except Exception:
                pass
            sdk.run_on_ui_thread(lambda: show_status(
                plugin, runtime, controller, is_active=is_active))

        def _copy(b, _w):
            sdk.copy_to_clipboard(body())
            try:
                b.dismiss()
            except Exception:
                pass
            notify(t('status_copied'), 'success')

        def _dump(b, _w):
            text = controller.dump(language=translator.language) if controller is not None else t('proxy_no_controller')
            try:
                b.dismiss()
            except Exception:
                pass
            def _show_dump():
                dump_builder, _ = _builder(t('dump'), text)
                dump_builder.set_negative_button(t('close'),
                                                 lambda bb, _w: bb.dismiss())
                dump_builder.show()
            sdk.run_on_ui_thread(_show_dump)

        builder.set_positive_button(t('refresh'), _refresh)
        builder.set_negative_button(t('close'), lambda b, _w: b.dismiss())
        if hasattr(builder, 'set_neutral_button'):
            builder.set_neutral_button(t('copy'), _copy)
        builder.set_items([t('dump')], lambda b, i: _dump(b, i))
        builder.set_cancelable(True)
        builder.show()
        if display is not None and hasattr(builder, 'get_dialog') and setting(plugin, 'status_autorefresh'):
            sdk.run_on_ui_thread(tick, delay=5000)

    sdk.run_on_ui_thread(_render)
