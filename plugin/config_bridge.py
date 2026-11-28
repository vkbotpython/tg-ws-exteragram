"""Translation layer: plugin settings -> wsproxy.proxy_config."""
from __future__ import annotations

import re
import secrets
from typing import Dict, List, Tuple
from urllib.parse import urlencode

from wsproxy.config import ProxyConfig, proxy_config, coerce_domain_list, parse_dc_ip_list

LOG_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR')

DEFAULTS: Dict[str, object] = {
    'enabled': True,
    'listen_host': '127.0.0.1',
    'listen_port': 1443,
    'secret': '',
    'pool_size': 4,
    'buf_kb': 256,
    'dc_ips': '2:149.154.167.220, 4:149.154.167.220',
    'fake_tls_domain': '',
    'force_test_dc': False,
    'proxy_protocol': False,
    'fallback_cfproxy': True,
    'cfproxy_domains': '',
    'cfproxy_worker_domains': '',
    'h2_enabled': True,
    'disable_secure': False,
    'auto_apply_proxy': True,
    'restore_proxy_on_unload': True,
    'log_level': 'INFO',
    'log_buffer': 500,
    'status_autorefresh': False,
    'offline': False,
}


def setting(plugin, key: str, default=None):
    if default is None:
        default = DEFAULTS.get(key)
    try:
        value = plugin.get_setting(key, default)
    except Exception:
        value = default
    return default if value is None else value


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def _as_int(value, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def log_level_index(value) -> int:
    if isinstance(value, int) and 0 <= value < len(LOG_LEVELS):
        return value
    name = str(value).upper()
    return LOG_LEVELS.index(name) if name in LOG_LEVELS else LOG_LEVELS.index('INFO')


def valid_secret(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{32}', value.strip()) is not None


def new_secret() -> str:
    return secrets.token_hex(16)


def ensure_secret(plugin) -> str:
    """Load the secret from settings, generating and persisting one if absent."""
    value = str(setting(plugin, 'secret', '') or '').strip()
    if not valid_secret(value):
        value = new_secret()
        try:
            plugin.set_setting('secret', value)
        except Exception:
            pass
    return value.lower()


def parse_dc_ips(text: str) -> Tuple[Dict[int, str], List[str]]:
    entries = [e.strip() for e in str(text or '').replace(';', ',').split(',')
               if e.strip()]
    try:
        return parse_dc_ip_list(entries), []
    except ValueError as exc:
        return {}, [str(exc)]


def read_config(plugin) -> Tuple[ProxyConfig, List[str]]:
    """Validate settings without altering a running listener."""
    errors: List[str] = []
    dc_redirects, dc_errors = parse_dc_ips(setting(plugin, 'dc_ips'))
    errors.extend(dc_errors)

    port = _as_int(setting(plugin, 'listen_port'), 1443)
    if not 1 <= port <= 65535:
        errors.append('invalid listen port; using 1443')
        port = 1443
    pool_size = max(0, _as_int(setting(plugin, 'pool_size'), 4))
    buf_kb = max(4, _as_int(setting(plugin, 'buf_kb'), 256))

    cfg = ProxyConfig(
        host=str(setting(plugin, 'listen_host')).strip() or '127.0.0.1',
        port=port,
        secret=ensure_secret(plugin),
        pool_size=pool_size,
        buffer_size=buf_kb * 1024,
        force_test_dc=_as_bool(setting(plugin, 'force_test_dc')),
        proxy_protocol=_as_bool(setting(plugin, 'proxy_protocol')),
        fallback_cfproxy=_as_bool(setting(plugin, 'fallback_cfproxy')),
        cfproxy_user_domains=coerce_domain_list(setting(plugin, 'cfproxy_domains')),
        cfproxy_worker_domains=coerce_domain_list(setting(plugin, 'cfproxy_worker_domains')),
        cfproxy_h2_media=_as_bool(setting(plugin, 'h2_enabled')),
        disable_secure=_as_bool(setting(plugin, 'disable_secure')),
        offline=_as_bool(setting(plugin, 'offline')),
    )
    if dc_redirects:
        cfg.dc_redirects = dc_redirects
    domain = str(setting(plugin, 'fake_tls_domain')).strip().rstrip('.')
    if domain:
        try:
            hostname = domain.encode('idna').decode('ascii').lower()
            labels = hostname.split('.')
            if not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                       for label in labels) or len(hostname) > 253:
                raise ValueError('invalid hostname')
            cfg.fake_tls_domain = hostname
        except (UnicodeError, ValueError):
            errors.append('invalid Fake TLS domain; using the standard MTProto secret')
    return cfg, errors


def apply_config(plugin) -> Tuple[ProxyConfig, List[str]]:
    cfg, errors = read_config(plugin)
    vars(proxy_config).update(vars(cfg))
    return proxy_config, errors


def build_deeplink(config=None) -> str:
    """tg://proxy link for the current configuration (dd / ee secret form)."""
    cfg = config or proxy_config
    host = cfg.host
    host = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host)
    secret = 'dd' + cfg.secret
    if cfg.fake_tls_domain:
        secret = 'ee' + cfg.secret + cfg.fake_tls_domain.encode('idna').hex()
    return 'tg://proxy?' + urlencode({'server': host, 'port': cfg.port, 'secret': secret})


def safe_link(config=None) -> str:
    """Censored variant for logs: keep the host/port, hide the secret."""
    link = build_deeplink(config)
    return link.split('&secret=')[0] + '&secret=<redacted>'


def describe(config=None) -> str:
    cfg = config or proxy_config
    return ('host=%s port=%d pool=%d buf=%dKiB dc=%s fake_tls=%s '
            'cf=%s workers=%s h2=%s secure=%s' % (
                cfg.host, cfg.port, cfg.pool_size, cfg.buffer_size // 1024,
                ','.join('%d:%s' % (k, v) for k, v in sorted(
                    cfg.dc_redirects.items(), key=lambda i: i[0])),
                cfg.fake_tls_domain or '-',
                cfg.fallback_cfproxy,
                ','.join(cfg.cfproxy_worker_domains) or '-',
                cfg.cfproxy_h2_media,
                not cfg.disable_secure,
            ))
