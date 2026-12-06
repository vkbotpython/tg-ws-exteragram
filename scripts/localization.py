"""Validate JSON catalogs and generate Elyx YAML compatibility catalogs.

    python scripts/localization.py          # validate and generate
    python scripts/localization.py --check  # CI / build verification

Only locales/*.json should be edited by translators. Partial catalogs are
supported; generated YAML includes parent-locale and English fallbacks.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from string import Formatter

ROOT = Path(__file__).resolve().parent.parent


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate translation key: ' + key)
        result[key] = value
    return result


def placeholders(template):
    fields = []
    for _, field, spec, conversion in Formatter().parse(template):
        if field is not None:
            if not re.fullmatch(r'[a-z][a-z0-9_]*', field):
                raise ValueError('Use simple named placeholders: ' + repr(field))
            if conversion not in (None, 's', 'r', 'a') or '{' in spec or '}' in spec:
                raise ValueError('Invalid conversion or nested format specification: ' + repr(field))
            fields.append((field, spec, conversion))
    return Counter(fields)


def load_catalogs(root=ROOT):
    catalogs = {}
    for path in sorted((Path(root) / 'locales').glob('*.json')):
        if not re.fullmatch(r'[a-z]{2,8}(?:-[a-z0-9]{1,8})*', path.stem):
            raise ValueError('Use lowercase BCP 47 locale filenames: ' + path.name)
        data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or not data:
            raise ValueError('Expected a nonempty JSON object: ' + path.name)
        for key, value in data.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'{path.name}: {key} must be a nonempty string')
            try:
                placeholders(value)
            except ValueError as exc:
                raise ValueError(f'{path.name}: {key}: {exc}') from exc
        catalogs[path.stem] = data
    if 'en' not in catalogs:
        raise ValueError('locales/en.json is required')
    english = catalogs['en']
    for language, catalog in catalogs.items():
        for key, value in catalog.items():
            if key not in english:
                raise ValueError(f'{language}: unknown translation key {key}')
            if placeholders(value) != placeholders(english[key]):
                raise ValueError(f'{language}: placeholder mismatch for {key}')
    return catalogs


def generated_yaml(catalogs, language):
    merged = dict(catalogs['en'])
    parts = language.split('-')
    for i in range(1, len(parts) + 1):
        merged.update(catalogs.get('-'.join(parts[:i]), {}))
    # JSON strings are valid YAML scalars. No PyYAML dependency in the builder.
    return '# Generated from locales/*.json by scripts/localization.py. Do not edit.\n' + ''.join(
        json.dumps(key) + ': ' + json.dumps(value, ensure_ascii=False) + '\n'
        for key, value in merged.items())


def sync_catalogs(root=ROOT, *, check=False):
    root = Path(root)
    catalogs = load_catalogs(root)
    strings = root / 'strings'
    for language in catalogs:
        path = strings / ('strings_' + language + '.yml')
        expected = generated_yaml(catalogs, language)
        if check:
            if not path.is_file() or path.read_text(encoding='utf-8') != expected:
                raise ValueError(f'{path.name} is outdated; run python scripts/localization.py')
        else:
            strings.mkdir(parents=True, exist_ok=True)
            path.write_text(expected, encoding='utf-8', newline='\n')
    return catalogs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    catalogs = sync_catalogs(check=args.check)
    print(f'Localization verified: {len(catalogs)} languages, {len(catalogs["en"])} keys')


if __name__ == '__main__':
    main()
