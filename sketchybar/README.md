# SketchyBar: системный монитор и AI-квоты

Конфигурация [SketchyBar](https://felixkratz.github.io/SketchyBar/) в виде двух компактных плашек внизу экрана слева и справа от стандартного Dock в macOS (верхний Menu Bar и сам Dock остаются нетронутыми).

## Что отображается

- **Левая плашка (`CPU · RAM`)** — обновляется каждые **3 секунды** скриптом `plugins/system_stats.sh`.
  - **CPU**: суммарная загрузка `user + sys` по второму замеру `top -l 2 -n 0 -s 1` (чтобы не брать среднее с момента загрузки системы).
  - **RAM**: расчёт по `vm_stat`, совпадающий с формулой Activity Monitor (`(active + wired + occupied by compressor) / hw.memsize`).
  - **Клик**: открывает «Мониторинг системы» (`Activity Monitor`).
- **Правая плашка (`5h/7d · Gem · Cl · GPT · DS · Kimi`)** — двухэтажная, обновляется каждые **60 секунд** через `plugins/ai_usage.sh` → `plugins/ai_usage.py` на чистой стандартной библиотеке Python 3.9 (без внешних зависимостей и без CodexBar). Все 4 провайдера опрашиваются параллельно в `ThreadPoolExecutor`:
  - **Верхняя строка (`5h`)**: остаток часового (5h) лимита и время до его сброса (`1h05m`, `17m`, ...).
  - **Нижняя строка (`7d`)**: остаток недельного/долгого лимита и время до его сброса (`6d10h`, ...).
  - **DeepSeek (`DS`)**: отображается по центру одной строкой (баланс в валюте без окна сброса).
  - **Клик**: немедленно запускает обновление квот.

## Как работают провайдеры (`plugins/ai_usage.py`)

Каждый провайдер изолирован в своей функции: при ошибке или отсутствии авторизации конкретного сервиса остальные продолжают обновляться, а недоступный индикатор показывает `—` серым цветом.

1. **Antigravity (`Gem`, `Cl`)**
   - Ищет живой локальный демон по файлам `~/.gemini/antigravity/daemon/hub_*.json` (проверяя `pid` через `os.kill(pid, 0)`).
   - Отправляет POST-запрос на локальный gRPC-Connect эндпоинт `/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary` (`httpPort` или `httpsPort`) с заголовком `X-Codeium-Csrf-Token`.
   - Показывает остаток квоты за 5 часов и за неделю:
     - `Gem`: бакеты `gemini-5h` / `gemini-weekly`
     - `Cl`: бакеты `3p-5h` / `3p-weekly`

2. **Codex / GPT (`GPT`)**
   - Ищет бинарник `codex` (`/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`, `CodexCLI.app`, `/opt/homebrew/bin/codex` или `PATH`).
   - Запускает `codex app-server` с прокси `http://127.0.0.1:1081`, выполняет JSON-RPC handshake (`initialize` → `initialized` → `account/rateLimits/read`) с жёстким таймаутом 10 секунд через `select.select` и гарантированно завершает дочерний процесс в блоке `finally`.
   - Раскладывает окна лимитов по длительности (`<= 360` мин — 5-часовое окно, `>= 1440` мин — недельное) и вычисляет остаток `100 - usedPercent`.

3. **DeepSeek (`DS`)**
   - Читает Chromium Local Storage LevelDB (`.ldb` со Snappy-сжатием и prefix-кодированием ключей + `.log` WAL-журнал) по профилям Google Chrome, Chromium, Arc, Brave, Edge и Yandex Browser.
   - Достаёт актуальный `userToken` для origin `https://platform.deepseek.com` и запрашивает `https://platform.deepseek.com/api/v0/users/get_user_summary`.
   - Суммирует `normal_wallets` и `bonus_wallets` (приоритет валюты: `USD`, затем `CNY`).
   - Запасной вариант: если задана переменная окружения `DEEPSEEK_API_KEY`, запрашивает баланс через `https://api.deepseek.com/user/balance`.

4. **Kimi (`Kimi`)**
   - Извлекает самый свежий `access` JWT из LevelDB-хранилища Kimi Desktop (`~/Library/Application Support/kimi-desktop/Local Storage/leveldb`).
   - Отправляет POST-запрос на `https://www.kimi.com/apiv2/kimi.gateway.billing.v1.BillingService/GetUsages` с `{"scope": ["FEATURE_CODING"]}`.
   - Показывает остаток в процентах за 5 часов (`duration == 300`) и за месяц (`totalQuota`).

## Цветовые пороги

| Метрика | Зелёный (`0xff30d158`) | Жёлтый (`0xffff9f0a`) | Красный (`0xffff453a`) | Недоступно (`0xff8e8e93`) |
| --- | --- | --- | --- | --- |
| Остаток квоты (`Gem`, `Cl`, `GPT`, `Kimi`) | `>= 40%` | `15–39%` | `< 15%` | `—` |
| Баланс DeepSeek (`DS`) | `>= $2.00` | `$0.50–$1.99` | `< $0.50` | `—` |
| Загрузка `CPU` / `RAM` | `< 60%` | `60–84%` | `>= 85%` | `--%` |

## Требования

- macOS + [SketchyBar](https://felixkratz.github.io/SketchyBar/) (`/opt/homebrew/bin/sketchybar`)
- Системный `/usr/bin/python3` (Python 3.9+, дополнительных пакетов не требуется)
- Шрифты `SF Pro`, `SF Mono` и `Menlo` (встроены в macOS)

## Установка

```bash
git clone git@github.com:erasmoperes/tools.git ~/Documents/projects/infra/tools
cd ~/Documents/projects/infra/tools/sketchybar
./install.sh
```

Скрипт `install.sh` идемпотентен:
- при наличии обычной папки `~/.config/sketchybar` переносит её в `~/.config/sketchybar.backup.<timestamp>`;
- создаёт симлинк `~/.config/sketchybar -> ~/Documents/projects/infra/tools/sketchybar`;
- перезагружает SketchyBar (`sketchybar --reload`), если он уже запущен.

Если SketchyBar ещё не установлен:

```bash
brew tap FelixKratz/formulae
brew install sketchybar
brew services start sketchybar
```

## Ручной запуск и диагностика

Принудительно обновить плашку AI-квот из терминала:

```bash
~/.config/sketchybar/plugins/ai_usage.sh
```

Принудительно обновить системную плашку:

```bash
~/.config/sketchybar/plugins/system_stats.sh
```

Проверить текущие значения элементов SketchyBar:

```bash
for item in sys.cpu sys.ram ai.agy_gem.hour ai.agy_gem.week ai.agy_cl.hour ai.agy_cl.week ai.gpt.hour ai.gpt.week ai.ds ai.kimi.hour ai.kimi.week; do
  echo -n "$item: "
  sketchybar --query "$item" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["label"]["value"], d["label"]["color"])'
done
```
