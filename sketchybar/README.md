# SketchyBar: системный монитор, КБЖУ и AI-квоты

Конфигурация [SketchyBar](https://felixkratz.github.io/SketchyBar/) в виде компактных плашек внизу экрана слева (`CPU · RAM`, `К · Б · Ж · У`) и справа (`AI-квоты`) от стандартного Dock в macOS (верхний Menu Bar и сам Dock остаются нетронутыми).

## Что отображается

- **Левая плашка (`CPU · RAM`)** — Telemetry Bars с Retina `@2x` иконками (`cpu.png`, `ram.png`) и прогресс-барами загрузки, обновляется каждые **3 секунды** скриптом `plugins/system_stats.sh` + `plugins/telemetry_render.py`.
  - **CPU**: суммарная загрузка `user + sys` по второму замеру `top -l 2 -n 0 -s 1` (чтобы не брать среднее с момента загрузки системы).
  - **RAM**: расчёт по `vm_stat`, совпадающий с формулой Activity Monitor (`(active + wired + occupied by compressor) / hw.memsize`).
  - **Клик**: открывает «Мониторинг системы» (`Activity Monitor`).
- **Вторая левая плашка (`К · Б · Ж · У`)** — Telemetry Bars (4B) с сегодняшним КБЖУ из `https://health.adrofa.ru/api/food`, обновляется каждые **60 секунд** скриптом `plugins/health_macros.sh` → `plugins/health_macros.py`:
  - **К** (ккал, amber), **Б** (белки, blue), **Ж** (жиры, green), **У** (углеводы, purple): векторные `@2x` градиентные иконки (`flame`, `meat`, `drop`, `wheat` — `macro_{k,b,j,u}.png`), `факт/норма` + процент от нормы и полоса прогресса (`> 105%` ккал или `> 115%` жиров подсвечиваются красным).
  - **Клик**: обновляет данные и открывает `https://health.adrofa.ru/food-log`.
- **Правая плашка (`↻ · Gem(AGY) · Cl(AGY) · GPT · DS · Kimi`)** — Telemetry Bars (4B), рендерится в `@2x` Retina-тайлы через `plugins/telemetry_render.py` и обновляется каждые **60 секунд** через `plugins/ai_usage.sh` → `plugins/ai_usage.py` (все 4 провайдера опрашиваются параллельно в `ThreadPoolExecutor`):
  - **Gemini & Claude (`Antigravity`)**: иконки моделей с круглым саб-бейджем Antigravity и двумя шкалами прогресса (`5h` сверху, `7d` снизу).
  - **GPT (`GPT`)**: одна шкала прогресса (недельный остаток с временем сброса, т.к. OpenAI Pro отдаёт только 7d-окно).
  - **DeepSeek (`DS`)**: баланс в валюте без шкалы прогресса.
  - **Kimi (`Kimi`)**: две шкалы прогресса (`5h` и долгое окно).
  - **Клик**: `↻` запускает 24-кадровый 30 FPS нейтральный спиннер ожидания и немедленно обновляет квоты; клик по нейронке открывает соответствующее приложение (`Antigravity`, `ChatGPT`, `DeepSeek Harness`, `Kimi`).

- **Автоскрытие на узких экранах и всплытие из углов поверх Dock (`plugins/corner_hover.swift` + `plugins/corner_hover.sh`)**:
  - На широких экранах (где слева и справа от Dock достаточно места, например `3440×1440`) все 3 плашки всегда видимы и при наведении на второй экран не перерисовываются (без мерцания).
  - На узких или конфликтующих с Dock экранах (например `1024×666`) перекрывающие плашки скрыты, а при наведении в нижний угол (`120×28pt`, мгновенно при 40 Hz) появляется нативный оверлей (`NSPanel`, `layer=25`) поверх Dock: левый угол → `CPU/RAM + КБЖУ` (`884pt`), правый угол → `AI-квоты` (`807pt`).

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
   - Раскладывает окна лимитов по длительности (`<= 360` мин — 5-часовое окно, `>= 1440` мин — недельное), вычисляет остаток `100 - usedPercent` и показывает недельный лимит одной строкой (с фолбэком на короткое окно, если недельного нет).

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
- Системный `/usr/bin/python3` (Python 3.9+ и Pillow для рендера `@2x` Telemetry Bars)
- Xcode Command Line Tools (`swiftc` — для компиляции `plugins/corner_hover.swift`)
- Шрифты `SF Pro`, `SF Mono` (встроены в macOS)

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

Принудительно обновить плашку КБЖУ:

```bash
~/.config/sketchybar/plugins/health_macros.sh
```

Принудительно обновить системную плашку:

```bash
~/.config/sketchybar/plugins/system_stats.sh
```

Проверить текущие значения элементов SketchyBar:

```bash
for item in sys.cpu sys.ram health.kcal health.protein health.fat health.carbs ai.refresh ai.agy_gem ai.agy_cl ai.gpt ai.ds ai.kimi; do
  echo -n "$item: "
  sketchybar --query "$item" | python3 -c 'import json,sys; d=json.load(sys.stdin); img=d["geometry"]["background"]["image"]; print(img["value"], img["drawing"], img["scale"])'
done
```
