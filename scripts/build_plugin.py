"""Build a self-contained single-file .plugin from this repository.

Standalone exteraGram/AyuGram plugins are a single Python file with literal
metadata constants at the top and a BasePlugin subclass. Everything else
(wsproxy core, plugin layer, vendored AES, strings, CA bundle and the pure
Python wheels) is packed into one embedded, base64-encoded zip which is
unpacked into a writable cache directory when the plugin is imported.

No eval()/exec() is used, so the result passes exteraStore's static checks.

Usage:
    python scripts/build_plugin.py [output.plugin]
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sys
import zipfile

if __package__:
    from .localization import sync_catalogs
else:
    from localization import sync_catalogs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

with open(os.path.join(ROOT, 'locales', 'en.json'), encoding='utf-8') as _fh:
    _english = json.load(_fh)

INCLUDE_FILES = (
    'main.py', 'metainfo.yml', 'LICENSE', 'NOTICE.md',
)
INCLUDE_DIRS = (
    'plugin', 'wsproxy', 'vendor', 'strings', 'locales', 'assets',
)
WHEELS_DIR = 'wheels'

META = {
    'id': 'tg_ws_bridge',
    'name': _english['plugin_name'],
    'description': _english['plugin_description'],
    'author': '@avencores',
    'version': '1.1.0',
    'icon': 'exteraPlugins/1',
    'app_version': '>=12.5.1',
    'sdk_version': '>=1.4.5.3',
    'category': 'integrations',
    'requirements': [],
}


def _py_literal(value) -> str:
    """Render a value as a valid Python literal (AST-parsable)."""
    return repr(value)


def _iter_bundle_files():
    for name in INCLUDE_FILES:
        path = os.path.join(ROOT, name)
        if os.path.isfile(path):
            yield path, name.replace('\\', '/')
    for dirname in INCLUDE_DIRS:
        base = os.path.join(ROOT, dirname)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d != '__pycache__')
            for filename in sorted(filenames):
                if filename.endswith(('.pyc', '.pyo')):
                    continue
                full = os.path.join(dirpath, filename)
                rel = os.path.relpath(full, ROOT).replace('\\', '/')
                yield full, rel

    # Unpack pure-Python wheels into the bundle so imports work without pip.
    wheels = os.path.join(ROOT, WHEELS_DIR)
    if os.path.isdir(wheels):
        for wheel in sorted(os.listdir(wheels)):
            if not wheel.endswith('.whl'):
                continue
            with zipfile.ZipFile(os.path.join(wheels, wheel)) as zf:
                for member in zf.namelist():
                    if member.endswith('/'):
                        continue
                    yield wheel, 'wheels/' + member, zf.read(member)


def make_bundle_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        seen = set()
        for item in _iter_bundle_files():
            if len(item) == 3:
                _, rel, data = item
            else:
                full, rel = item
                with open(full, 'rb') as fh:
                    data = fh.read()
                if rel.endswith('.py'):
                    relative = b'..' if '/' in rel else b'.'
                    data = re.sub(rb'(?m)^([ \t]*from )(?=(?:plugin|wsproxy|vendor)(?:[. ]))',
                                  lambda match: match[1] + relative, data)
                rel = 'source/' + rel
            if rel in seen:
                continue
            seen.add(rel)
            zf.writestr(zipfile.ZipInfo(rel), data, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def render_plugin() -> str:
    sync_catalogs(check=True)
    payload = make_bundle_bytes()
    digest = hashlib.sha256(payload).hexdigest()[:24]
    bundle = base64.b64encode(payload).decode('ascii')
    chunks = [bundle[i:i + 96] for i in range(0, len(bundle), 96)]

    lines = [
        '# -*- coding: utf-8 -*-',
        '"""tg_ws_bridge - single-file standalone plugin (generated)."""',
        '',
    ]
    for key in ('id', 'name', 'description', 'author', 'version', 'icon',
                'app_version', 'sdk_version', 'category', 'requirements'):
        lines.append('__%s__ = %s' % (key, _py_literal(META[key])))
    lines += [
        '',
        'import base64 as _b64',
        'from importlib import import_module as _import_module',
        'import io as _io',
        'import os as _os',
        'import sys as _sys',
        'import tempfile as _tempfile',
        'from types import ModuleType as _ModuleType',
        'import zipfile as _zipfile',
        '',
        '_PACKAGE_NAME = ' + repr('_tg_ws_bridge_' + digest),
        '_BUNDLE_B64 = (',
    ]
    lines += ['    %s' % _py_literal(chunk) for chunk in chunks]
    lines += [
        ')',
        '',
        '',
        'def _writable_root():',
        '    """Prefer the Android app cache dir; fall back to tempdir."""',
        '    for module_name in (\'android_utils\', \'client_utils\'):',
        '        try:',
        '            module = __import__(module_name)',
        '            getter = getattr(module, \'get_context\', None) or \\',
        '                getattr(module, \'get_application_context\', None)',
        '            context = getter() if getter is not None else None',
        '            if context is not None:',
        '                for method in (\'getCacheDir\', \'getFilesDir\'):',
        '                    try:',
        '                        directory = getattr(context, method)()',
        '                        path = str(directory.getAbsolutePath())',
        '                        if path and _os.path.isdir(path):',
        '                            return path',
        '                    except Exception:',
        '                        continue',
        '        except Exception:',
        '            continue',
        '    try:',
        '        from org.telegram.messenger import ApplicationLoader',
        '        return str(ApplicationLoader.applicationContext.getCacheDir().getAbsolutePath())',
        '    except Exception:',
        '        pass',
        '    return _tempfile.gettempdir()',
        '',
        '',
        'def _unpack_bundle():',
        '    root = _writable_root()',
        '    destination = _os.path.join(root, _PACKAGE_NAME)',
        '    marker = _os.path.join(destination, \'.ready\')',
        '    if not _os.path.isfile(marker):',
        '        payload = _b64.b64decode(_BUNDLE_B64)',
        '        with _tempfile.TemporaryDirectory(dir=root) as staging:',
        '            unpacked = _os.path.join(staging, \'bundle\')',
        '            with _zipfile.ZipFile(_io.BytesIO(payload)) as archive:',
        '                archive.extractall(unpacked)',
        '            with open(_os.path.join(unpacked, \'.ready\'), \'w\'):',
        '                pass',
        '            try:',
        '                _os.rename(unpacked, destination)',
        '            except OSError:',
        '                if not _os.path.isfile(marker):',
        '                    raise',
        '    wheels = _os.path.join(destination, \'wheels\')',
        '    if wheels not in _sys.path:',
        '        _sys.path.append(wheels)',
        '    return destination',
        '',
        '',
        '_BUNDLE_DIR = _unpack_bundle()',
        '_package = _ModuleType(_PACKAGE_NAME)',
        '_package.__path__ = [_os.path.join(_BUNDLE_DIR, \'source\')]',
        '_sys.modules.setdefault(_PACKAGE_NAME, _package)',
        '_implementation = _import_module(_PACKAGE_NAME + \'.main\')',
        'BasePlugin = _implementation.TgWsBridgePlugin',
        '',
        '',
        'class TgWsBridgePlugin(BasePlugin):',
        '    """Standalone entry point; implementation lives in the bundle."""',
        '',
        'del BasePlugin  # The SDK discovers the first BasePlugin subclass in this module.',
        '',
    ]
    return '\n'.join(lines)


def build(output=None) -> str:
    output = output or os.path.join(ROOT, 'builds', f"tg_ws_bridge-{META['version']}.plugin")
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    with open(output, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(render_plugin())
    return output


def main():
    output = build(sys.argv[1] if len(sys.argv) > 1 else None)
    print('wrote', output, '(%d bytes)' % os.path.getsize(output))


if __name__ == '__main__':
    main()
