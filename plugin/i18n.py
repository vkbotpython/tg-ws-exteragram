"""JSON-backed translations, independent of the client's plugin loader.

Catalogs are discovered automatically. Translators capture a language for one
screen; requesting a new translator observes changes to the client language.
"""
from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from . import elyx_api as sdk

log = logging.getLogger('tg-ws-bridge.i18n')
LOCALES_DIR = Path(__file__).resolve().parent.parent / 'locales'
DEFAULT_LANGUAGE = 'en'


def normalize_language(code: str) -> str:
    code = str(code or '').strip().replace('_', '-').lower()
    return code if re.fullmatch(r'[a-z]{2,8}(?:-[a-z0-9]{1,8})*', code) else ''


@lru_cache(maxsize=1)
def available_languages() -> tuple[str, ...]:
    return tuple(sorted(path.stem for path in LOCALES_DIR.glob('*.json')
                        if normalize_language(path.stem) == path.stem))


def language_chain(code: str) -> tuple[str, ...]:
    """Most specific locale first: zh-hant-tw, zh-hant, zh."""
    parts = normalize_language(code).split('-')
    return tuple('-'.join(parts[:i]) for i in range(len(parts), 0, -1)
                 if parts[0])


@lru_cache(maxsize=None)
def _catalog(language: str) -> dict[str, str]:
    if language not in available_languages():
        return {}
    try:
        data = json.loads((LOCALES_DIR / (language + '.json')).read_text(encoding='utf-8'))
        if isinstance(data, dict):
            return {key: value for key, value in data.items()
                    if isinstance(value, str) and value.strip()}
    except (OSError, ValueError):
        log.warning('Cannot load translation catalog: %s', language, exc_info=True)
    return {}


class Translator:
    def __init__(self, language: str):
        self.language = normalize_language(language) or DEFAULT_LANGUAGE
        self._catalogs = [_catalog(code) for code in language_chain(self.language)]
        self._english = _catalog(DEFAULT_LANGUAGE)

    def t(self, key: str, **values) -> str:
        # A partial regional catalog inherits from its parent and then English.
        for catalog in (*self._catalogs, self._english):
            template = catalog.get(key)
            if template:
                try:
                    return template.format(**values)
                except (KeyError, ValueError, IndexError, AttributeError):
                    log.warning('Invalid translation parameters: %s/%s', self.language, key)
        return key


def get_translator(language: str | None = None) -> Translator:
    if language is not None:
        return Translator(language)
    # Custom Telegram language packs can declare a base language. Respect the
    # client's choice even when the Android system language is different.
    candidates = sdk.client_language_codes()
    for candidate in candidates:
        for code in language_chain(candidate):
            if code in available_languages():
                return Translator(code)
    return Translator(DEFAULT_LANGUAGE)


def t(key: str, **values) -> str:
    return get_translator().t(key, **values)
