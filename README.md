<div align="center">
    <a href="https://www.youtube.com/@avencores/" target="_blank">
      <img src="https://github.com/user-attachments/assets/338bcd74-e3c3-4700-87ab-7985058bd17e" alt="YouTube" height="40">
    </a>
    <a href="https://t.me/avencoresyt" target="_blank">
      <img src="https://github.com/user-attachments/assets/939f8beb-a49a-48cf-89b9-d610ee5c4b26" alt="Telegram" height="40">
    </a>
    <a href="https://vk.ru/avencoresreuploads" target="_blank">
      <img src="https://github.com/user-attachments/assets/dc109dda-9045-4a06-95a5-3399f0e21dc4" alt="VK" height="40">
    </a>
    <a href="https://dzen.ru/avencores" target="_blank">
      <img src="https://github.com/user-attachments/assets/bd55f5cf-963c-4eb8-9029-7b80c8c11411" alt="Dzen" height="40">
    </a>
</div>

# tg_ws_bridge

**Локальный мост MTProto → WebSocket в виде одного файла `.plugin` для exteraGram / AyuGram.**

Порт [Flowseal/tg-ws-proxy v1.12.0](https://github.com/Flowseal/tg-ws-proxy/releases/tag/v1.12.0) (MIT) на Python 3.11 / Chaquopy. Плагин принимает обфусцированные сессии Telegram на `127.0.0.1:1443`, извлекает ID DC из пакета инициализации и передаёт трафик через WebSocket/TLS на `kwsN.web.telegram.org`, с fallback'ами на Cloudflare proxy / Worker / HTTP2 / TCP.

Вся отладка — логи, живая статистика и дамп конфигурации прокси — доступна прямо из настроек плагина. **adb не требуется.**

## Возможности

- Ядро Flowseal в `wsproxy/` с адаптациями для Android и фонового запуска
- Автоматическое включение через API прокси exteraGram с фолбэком на `tg://proxy`
- AES-CTR с цепочкой бэкендов: Java JCE → `cryptography` → чистый Python → OpenSSL
- В комплекте чистые Python-зависимости (wheels) — без компилятора и нативных модулей на устройстве
- Фоновый asyncio-цикл в отдельном потоке: корректный stop/restart и защита от утечек при hot-reload
- Просмотр логов (кольцевой буфер + ротирующийся файл) и экран статуса/статистики внутри плагина
- Опциональная маскировка Fake TLS (`ee`-secret), свои перенаправления DC, поддержка PROXY protocol
- Интерфейс на 26 языках с автовыбором языка клиента; новые языки добавляются отдельными JSON-каталогами

## Установка

1. Скачайте `tg_ws_bridge-*.plugin` из [Releases](../../releases) или соберите файл самостоятельно (см. ниже).
2. Отправьте файл в «Избранное» в exteraGram и откройте его → **Install Plugin**.
3. Откройте настройки плагина. 32-символьный hex-секрет создаётся автоматически.
4. Оставьте **Включено** активным. При включённом **Применять прокси автоматически** плагин использует API прокси клиента; если API недоступен, плагин открывает `tg://proxy` для подтверждения.
5. Откройте **Состояние и статистика**: `ЗАПУЩЕН` означает, что локальный порт открыт, а растущие счётчики `отправлено` / `получено` показывают, что через мост идёт трафик.

Для ручного подключения используйте **Открыть tg://proxy** или **Копировать ссылку tg://proxy**.

### Язык интерфейса

Плагин использует язык, выбранный в exteraGram / AyuGram. Все 100 строк интерфейса
переведены на 26 языков: русский, английский, украинский, белорусский, казахский,
узбекский, кыргызский, таджикский, туркменский, азербайджанский, армянский,
грузинский, румынский, немецкий, французский, испанский, итальянский, португальский,
польский, чешский, словацкий, болгарский, сербский, венгерский, турецкий и нидерландский.
Для неизвестного языка и недостающих строк используется
английский. Язык Android учитывается только тогда, когда API языка клиента недоступен.
После смены языка клиента заново откройте настройки или диалог плагина.

Инструкция по добавлению переводов: [docs/LOCALIZATION.md](docs/LOCALIZATION.md).

## Сборка через GitHub Actions (вручную)

1. Откройте вкладку **Actions** → workflow **build plugin** → **Run workflow**.
2. При желании укажите метку версии (по умолчанию `manual-<номер run'а>`).
3. Скачайте артефакт `tg_ws_bridge-<версия>.plugin` со страницы run'а.
4. Отправьте `.plugin` в «Избранное» в клиенте и откройте файл для установки.

Результат — **один самодостаточный файл**: ядро, слой плагина, ассеты и все
чистые Python-зависимости встроены в него. При импорте плагин распаковывает
бандл в кэш приложения и работает без pip и без adb. Workflow проверяет
метаданные и класс плагина через AST и хранит артефакт 90 дней. По тегу `v*`
workflow `release` публикует `.plugin` в Releases.

## Сборка из исходников

Основной способ (один файл `.plugin`):

```bash
python scripts/build_plugin.py
# builds/tg_ws_bridge-1.1.0.plugin
```

Альтернативный multi-file формат `.elyx` остаётся доступным:

```bash
python scripts/build_elyx.py                    # builds/tg_ws_bridge-1.1.0.elyx
python -c "from scripts.build_elyx import verify; verify()"
```

Обновление bundled wheels (только на ПК, не на устройстве):

```bash
pip download --only-binary=:all: --platform any --python-version 3.11 \
  --implementation cp --abi none --dest wheels \
  "httpx[http2]==0.28.1" certifi sniffio "typing_extensions>=4.16.0"
```

## Структура репозитория

```
refmap.yml          карта компонентов Elyx (main / metainfo / strings / assets / wheels)
metainfo.yml        id, sdk_version >=1.4.5.3, requirements
meta.yml            копия для совместимости со старыми валидаторами Elyx
main.py             TgWsBridgePlugin(BasePlugin)
plugin/             совместимость с SDK, рантайм, мост настроек, хук прокси,
                    лог-шина, дебаг-UI, криптобэкенд
wsproxy/            ядро Flowseal v1.12.0 с адаптациями для Chaquopy
vendor/pyaes/       чистый Python AES (проверен по NIST-векторам)
wheels/             certifi, httpx, httpcore, h11, h2, hpack, hyperframe,
                     anyio, sniffio, idna, typing_extensions (все py3-none-any)
locales/            исходные JSON-каталоги переводов (26 языков)
strings/            автоматически созданные YAML-каталоги для Elyx
assets/cacert.pem   bundled CA-бандл для Chaquopy
docs/PLAN.ru.md     исходный план реализации
tests_port/         портированные тесты ядра + тесты плагина
scripts/            сборка одного .plugin (build_plugin.py), .elyx (build_elyx.py), проверки
```

## Разработка

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests_port -q
```

CI прогоняет тесты на Python 3.11, 3.12 и 3.13.

Проверка переводов и актуальности YAML-каталогов:

```bash
python scripts/localization.py --check
```

### AES-бэкенд

Выбирается автоматически, переопределяется через `TGWS_AES_BACKEND=java|cryptography|pyaes|openssl`:

1. `java` — AES-CTR на базе Java JCE (предпочтительно на Android)
2. `cryptography` — ПК / тесты
3. `pyaes` — встроенный чистый Python (проверен по NIST-векторам)
4. `openssl` — ctypes-обёртка над libcrypto

Все бэкенды используют 128-битный big-endian счётчик, как оригинальный режим CTR.

## Ограничения и примечания

- **Конфигурация прокси** показывает, какой API прокси использован и произошла ли ошибка. При ручном подтверждении `tg://proxy` клиент сам управляет выбранным прокси.
- Doze / убийство процесса может остановить слушатель. Плагин перезапускает его на `START`/`RESUME`; если порт 1443 занят — измените его в настройках.
- HTTP/2 для медиа требует bundled wheels; без них мост автоматически использует WS/CF/TCP.
- Fake TLS требует TLS 1.3 в системном `ssl`; иначе используются случайные размеры ApplicationData.
- Не публикуйте секрет прокси — обращайтесь с ним как с паролем.

## Лицензия

**GNU GPL v3.0** — полный текст в [LICENSE](LICENSE).

Ядро `wsproxy/` является портом MIT-проекта tg-ws-proxy, поэтому оригинальное
MIT-уведомление сохранено в [NOTICE.md](NOTICE.md). Бандл `certifi` распространяется
по MPL-2.0 (текст входит в соответствующий wheel).

---

# 💰 Поддержать автора
+ **SBER**: `2202 2050 1464 4675`
+ **USDT (TRC20)**: `TCcDWRKnafRAjZqzgYYn3ii28RXj2ZpuEA`
+ **USDT (BEP20)**: `0xE1b106D67F986c5367BfC7F83AaC54E8b7259a9b`
