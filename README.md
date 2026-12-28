# jobsearch — наблюдатель за вакансиями

Скрипт периодически обходит карьерные сайты компаний, публичные Telegram-каналы,
отдельный почтовый ящик с job-алертами (Indeed / StepStone / LinkedIn / XING) и ищет
вакансии по ключевым словам на агрегаторах (StepStone, XING, Workable, SmartRecruiters),
отбирает вакансии по названию (навыки и формат работы — дополнительный контекст) и локации,
запоминает уже виденные в локальной
SQLite-базе и присылает новые вакансии в Telegram-бот одним или несколькими сообщениями.

- **Целевые роли:** QA manager, test manager, QA lead, project manager, program manager,
  technical project manager, technical program manager, transformation manager
  (+ русскоязычные варианты названий).
- **Локация:** remote — из любой точки мира; onsite/hybrid — только Мюнхен и окрестности.
- **Запуск:** раз в несколько часов по расписанию (Task Scheduler / cron / systemd timer).
- **Хранение:** `data/jobs.db` (SQLite, WAL). Серверная БД не нужна.
- **Платформа:** Windows и Linux (Python 3.11+, `pathlib`, без Windows-специфичных API).

---

## 1. Структура проекта

```
jobsearch/
├─ config/config.yaml        # все настройки: фильтры, компании, каналы
├─ src/jobsearch/
│  ├─ cli.py                 # точка входа: jobsearch run ...
│  ├─ runner.py              # обход источников, дедупликация, отправка
│  ├─ matcher.py             # фильтры: название + локация; навыки — контекст
│  ├─ normalize.py           # текст, умлауты, определение формата работы, разбор постов
│  ├─ repository.py          # SQLite: vacancies, runs, channel_state, email_state, meta
│  ├─ notifier.py            # Telegram Bot API (sendMessage, HTML)
│  ├─ lock.py                # защита от одновременного запуска двух копий
│  ├─ http.py                # httpx-клиент с retry
│  ├─ config.py / models.py  # модели конфига и вакансии
│  └─ sources/
│     ├─ greenhouse.py       # Greenhouse Job Board API
│     ├─ ashby.py            # Ashby Posting API
│     ├─ smartrecruiters.py  # SmartRecruiters Postings API
│     ├─ workable.py         # Workable widget API
│     ├─ aggregators.py      # глобальный поиск: StepStone, XING, Workable, SmartRecruiters
│     ├─ telegram_channel.py # публичные каналы через t.me/s/<channel>
│     └─ email_alerts.py     # read-only IMAP: алерты Indeed / StepStone / LinkedIn / XING
├─ tests/                    # pytest (122 теста, сеть не нужна)
├─ deploy/                   # systemd unit/timer и пример cron
├─ scripts/run.ps1, run.sh   # обёртки для планировщика с записью в logs/
├─ requirements.txt
├─ pyproject.toml
└─ .env.example
```

---

## 2. Установка

### Windows

```powershell
cd C:\evg\jobsearch
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item .env.example .env
notepad .env
```

`python` может отсутствовать в PATH — используйте `py` или путь `.\.venv\Scripts\python.exe`.

### Linux (VPS)

```bash
sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
cd /opt/jobsearch        # или любой каталог
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .
cp .env.example .env
nano .env
chmod +x scripts/run.sh
```

Достаточно VPS 1 vCPU / 1 GB RAM: Playwright и браузер не используются.

---

## 3. Telegram-бот

1. Создайте бота у [@BotFather](https://t.me/BotFather) и получите токен.
2. Отправьте боту `/start` (или добавьте его в нужную группу/канал).
3. Узнайте `chat_id`: напишите боту [@userinfobot](https://t.me/userinfobot),
   либо посмотрите `https://api.telegram.org/bot<TOKEN>/getUpdates` после сообщения боту.
   Для группы id отрицательный, например `-1001234567890`.
4. Заполните `.env` (файл в `.gitignore`, в репозиторий не попадает):

```env
TELEGRAM_BOT_TOKEN=123456:AA...
TELEGRAM_CHAT_ID=-1001234567890
```

`chat_id` можно указать и в `config/config.yaml` (`telegram.chat_id`) — тогда `.env`
нужен только для токена. Бот только отправляет сообщения; права администратора не нужны,
если он пишет в личку или в группу, куда его добавили.

---

## 4. Запуск вручную

```powershell
# Проверка без записи в БД и без отправки в Telegram
.\.venv\Scripts\python.exe -m jobsearch run --dry-run

# Только один источник (подстрока имени: greenhouse, jetbrains, ashby, tg, forallqa,
# email, aggregator, stepstone, xing, workable, smartrecruiters, ...)
.\.venv\Scripts\python.exe -m jobsearch run --dry-run --only forallqa
.\.venv\Scripts\python.exe -m jobsearch run --dry-run --only email
.\.venv\Scripts\python.exe -m jobsearch run --dry-run --only aggregator
.\.venv\Scripts\python.exe -m jobsearch run --dry-run --only stepstone

# Боевой запуск: обход источников + отправка новых вакансий
.\.venv\Scripts\python.exe -m jobsearch run

# Подробный лог
.\.venv\Scripts\python.exe -m jobsearch run --verbose
```

На Linux то же самое через `.venv/bin/python -m jobsearch ...`.

Коды возврата: `0` — успех (даже если новых вакансий нет), `1` — были ошибки хотя бы
одного источника (остальные при этом обработаны и вакансии отправлены).

### Как работает первый запуск

- При `run.first_run: notify` (по умолчанию) всё найденное считается новым и отправляется.
- При `run.first_run: silent` найденное запоминается со статусом `baseline` и не отправляется;
  дальше присылаются только появившиеся позже вакансии.
- Telegram-каналы при первом запуске разбирают только последние
  `run.backfill_on_first_run` постов (по умолчанию 20), чтобы не присылать старый backlog.
- Почтовые алерты при первом запуске (или после смены `UIDVALIDITY` ящика) просматривают
  только последние `email_alerts.initial_max_messages` писем (по умолчанию 50), чтобы
  не поднимать старый архив.
- Повторные запуски не шлют уже отправленное (`status = notified`).
- Если Telegram не настроен, найденные совпадения сохраняются как `matched` (pending)
  и будут отправлены на следующем запуске, когда токен появится.
- `--dry-run` базу не создаёт и не изменяет, ничего не отправляет.

---

## 5. Настройка `config/config.yaml`

Все относительные пути считаются от корня проекта (родитель каталога `config/`).

### 5.1. Названия (`titles`)

Регулярные выражения Python (`re.IGNORECASE`), применяются к названию вакансии:

```yaml
titles:
  include:
    - '\bqa\s+(team\s+)?(manager|lead)\b'
    - '\b(test|qa)\s+(team\s+)?manager\b'
    - '\b(test|qa)\s+lead\b'
    - '\blead\s+(qa|test)\b(?!\s+automation)'
    - '\bhead\s+of\s+(qa|quality(\s+assurance)?|test(ing)?)\b'
    - '\bqa\s+director\b'
    - '\bquality\s+(assurance\s+)?(manager|lead)\b'
    - '\bqa\s+(?:automation\s+|manual\s+|test\s+)?engineer\b'
    - '\bquality\s+(?:assurance\s+|control\s+|software\s+)?engineer\b'
    - '\b(technical\s+)?project\s+manager\b'
    - '\b(technical\s+)?program\s+manager\b'
    - '\btransformation\s+manager\b'
    # RU-варианты: руководитель отдела тестирования, менеджер по тестированию,
    # инженер по тестированию/качеству, тестировщик, тест-менеджер/инженер,
    # ведущий QA, лид QA, руководитель/менеджер проектов,
    # технический руководитель проектов, руководитель программ, менеджер по трансформации
  exclude:            # если совпало — вакансия отбрасывается
    - '\bintern(ship)?\b'
    - '\bассистент'
    - '\bassistant\b'
    - '\bconstruction\b'    # не наша область: строительство
    - '\bbau\w*'            # нем.: Bauleiter, Bauprojekt, Bauingenieur
    - '\w*bau\b'            # нем.: Hochbau, Tiefbau, Neubau
    - '\bстроитель'         # строительство, строительный, строитель
```

### 5.2. Навыки (`skills`)

Проверяются по названию + описанию вакансии. Группы — это синонимы одного навыка;
засчитывается максимум одно попадание на группу.

**Навыки не отбрасывают вакансии.** Если название подошло, вакансия проходит в любом случае:

- есть совпадения — в сообщении строка
  `🧩 Навыки: playwright, agile (совпадение скиллов 17%)`;
- нет ни одного совпадения — вакансия всё равно приходит, но с комментарием
  `⚠️ Навыки: совпадений нет (0%)`
  (в `--dry-run`: `skills: нет совпадений (0%), вакансия подходит по названию`);
- жёстно отбрасывает только `skills.exclude` (стоп-слова).

**Процент совпадения скиллов** = доля групп навыков из `skills.groups`, в которых нашёлся
хотя бы один синоним, от общего числа групп, округлённая до целого. Например, в конфиге
16 групп: совпали `test_automation`, `agile`, `tools`, `project_management` (4 из 16) —
`совпадение скиллов 25%`. Процент считается всегда, даже если `mode: any`, и сохраняется
в базе (`skills_percent`), поэтому не теряется у отложенных вакансий.

Группы навыков собраны по резюме `Evgenii_Gvozdev_CV_QA.pdf` (плюс распространённые синонимы):

```yaml
skills:
  mode: any        # когда группы считаются совпавшими: any — хотя бы одна;
                   # all — все группы; min — не меньше min_matches
  min_matches: 1
  exclude: []      # стоп-слова: если встретились — вакансия отбрасывается
  groups:
    test_automation: ["playwright", "selenium", "cypress", "appium", "autotest", "cucumber", "bdd", ...]
    api_testing: ["postman", "rest api", "api testing", "rest assured", "grpc", ...]
    performance_testing: ["jmeter", "k6", "performance testing", "load testing", ...]
    test_management: ["testrail", "zephyr", "zephyr scale", "qase", "alm", "octane", "test strategy", "qa governance", ...]
    functional_testing: ["regression testing", "integration testing", "manual testing", "smoke testing", "uat", ...]
    ci_cd: ["ci/cd", "jenkins", "gitlab ci", "github actions", "teamcity", "static analysis", "sdlc", ...]
    agile: ["agile", "scrum", "kanban", "scaled agile", "safe framework"]
    project_management: ["project management", "program management", "portfolio management", "stakeholder management", ...]
    change_management: ["change management", "digital transformation", "process rollout", "process improvement", ...]
    team_leadership: ["team management", "people management", "coaching", "mentoring", "contractor management", "performance reviews", ...]
    release_delivery: ["release management", "release planning", "release quality", "release-quality", "dashboards", "tool migration", ...]
    domain_banking_crm: ["banking", "fintech", "financial services", "crm", "siebel", "regulated", "compliance", ...]
    data_ai: ["llm", "generative ai", "machine learning", ...]
    tools: ["jira", "jira automation", "confluence", "notion", "git", "github", ...]
    devops_cloud: ["kubernetes", "docker", "terraform", "aws", "azure", "gcp", "devops", ...]
    programming: ["python", "java", "javascript", "typescript", "sql", "c++", ...]
```

Сравнение регистронезависимое, с учётом `ё/е`, умлаутов (`München` = `Muenchen`) и
границ слов (кириллица и латиница). Если `groups` пуст — блок навыков не выводится.

Примеры:

```yaml
skills: {mode: any}                          # любая группа даёт совпадение
skills: {mode: min, min_matches: 2}          # совпадением считается 2+ разные группы
skills: {mode: all}                          # совпадением считаются все группы
skills: {mode: any, exclude: ["sap", "1c"]}  # жёсткий стоп-лист
```

Во всех режимах вакансия с подходящим названием не отбрасывается, а лишь получает или не
получает комментарий об отсутствии совпадений по навыкам.

### 5.3. Локация (`location`)

```yaml
location:
  home_name: Munich
  home_aliases: [munich, münchen, muenchen, munchen, garching, neubiberg, ...]
  remote_allowed: true
  unknown: include            # include (по умолчанию) | flag | exclude
  flag_remote_restrictions: true
```

Логика:

| Формат работы | Локация | Результат |
|---|---|---|
| remote | любая | проходит; если указано ограничение (`Remote work (Poland or Georgia)`, `Remote - United States`), оно попадает в сообщение с пометкой ⚠️ |
| hybrid / onsite | есть `home_aliases` | проходит |
| hybrid / onsite | нет `home_aliases` | отбрасывается |
| unknown | любая | **проходит**; в сообщении указывается локация и пометка `(work mode unknown)`, например `📍 Berlin, Germany (work mode unknown)` или `📍 Munich (work mode unknown)` |

Если формат работы не удалось определить (ни удалёнка, ни офис, ни гибрид), вакансия всегда
проходит — это поведение по умолчанию (`unknown: include`). Параметр `unknown` оставлен для
гибкости: `exclude` вернёт жёсткое отбрасывание, `flag` добавит к пометке ⚠️.

Важно: для структурированных источников (Greenhouse, Ashby, SmartRecruiters, Workable)
локация берётся из поля вакансии, а не из текста описания — вакансия в Берлине не пройдёт
только потому, что в описании упомянут мюнхенский офис. Для Telegram-постов локация
определяется по тексту поста.

Формат работы в структурированных источниках берётся из полей API (`workplaceType`,
`remote`/`hybrid`, `location.name`), а для Telegram — эвристикой по словам
`remote`, `удалённо`, `дистанционно`, `hybrid`, `гибрид`, `on-site`, `офис`, `office`,
`home office`, `vor ort`, `präsenz` и т.п.

### 5.4. Компании (`companies`)

```yaml
companies:
  - name: JetBrains
    source: greenhouse
    board: jetbrains
  - name: Nebius
    source: greenhouse
    board: nebius
  - name: ClickHouse
    source: ashby
    board: clickhouse
  - name: Brainlab
    source: smartrecruiters
    board: brainlab
```

Поддерживаемые `source`:

| source | `board` — это | Где взять |
|---|---|---|
| `greenhouse` | токен доски из `boards-api.greenhouse.io/v1/boards/<board>/jobs` | из URL вакансии Greenhouse / `job-boards.greenhouse.io/<board>` |
| `ashby` | часть URL `jobs.ashbyhq.com/<board>` или `api.ashbyhq.com/posting-api/job-board/<board>` | из URL карьерного сайта |
| `smartrecruiters` | company identifier из `api.smartrecruiters.com/v1/companies/<board>/postings` | из URL `jobs.smartrecruiters.com/<board>` |
| `workable` | аккаунт из `apply.workable.com/api/v1/widget/accounts/<board>` | из URL `apply.workable.com/<board>` |

`enabled: false` — источник выключен. Для SmartRecruiters описание догружается отдельным
запросом только для вакансий, прошедших фильтр по названию.

**Текущий статус источников (проверено 26.12.2026):**

| Компания | Источник | Статус |
|---|---|---|
| JetBrains | Greenhouse | ✅ работает |
| Nebius | Greenhouse | ✅ работает |
| ClickHouse | Ashby | ✅ работает |
| Brainlab | SmartRecruiters | ✅ работает |
| Revolut | Workable | ⛔ выключен: доска Workable отдаёт 0 вакансий, сайт за bot protection |
| Siemens | Avature (`jobs.siemens.com`) | ⛔ адаптер не написан, выключен |
| Infineon / Microsoft / Qualcomm | Eightfold | ⛔ API закрыт `403 Not authorized for PCSX`, рендер на клиенте |
| Google | собственный портал | ⛔ адаптер не написан, выключен |
| Deutsche Bank | `careers.db.com` | ⛔ JS-платформа, не исследован |
| C24 | Power Apps Portals | ⛔ офис Франкфурт — отсекается локацией |
| EPAM | собственный сайт | ⛔ Cloudflare, вероятно нужен браузер |
| Huawei | собственный портал | ⛔ не исследован |

Для включения новой компании достаточно добавить запись с поддерживаемым `source`
(если у компании стандартная ATS) — код менять не нужно. Для остальных нужен отдельный
адаптер в `src/jobsearch/sources/` и регистрация в `SOURCE_TYPES`.

### 5.5. Telegram-каналы (`telegram_channels`)

```yaml
telegram_channels:
  - channel: forallqa
    name: Job for QA
  - channel: cyithr
    name: CY IT HR Vacancy
  - channel: remote_jobs_relocate
    name: Вакансии за рубежом
```

Читаются только **публичные каналы** через веб-превью `https://t.me/s/<channel>`
(без авторизации и без API-ключей). Из каждого поста извлекается название вакансии,
ссылка (приоритет у ссылок на ATS/вакансии, иначе ссылка на пост), формат работы и
текст для проверки навыков.

Ограничения:

- чаты и боты (например `@qa_jobs`, `@cyprusithr`, `@g_jobbot`) через `t.me/s/` недоступны —
  для них нужен `getUpdates`/Telegram-клиент или отдельный сайт;
- превью отдаёт последние ~20 постов, более старые догружаются по `?before=<id>` в пределах
  `run.channel_max_pages`;
- посты без текста (только картинка) пропускаются;
- позиция канала хранится в таблице `channel_state` (`last_message_id`), после первого
  запуска обрабатываются только более новые посты. Новый канал, добавленный позже,
  при первом появлении разберёт последние `backfill_on_first_run` постов.

### 5.6. Почтовые алерты (`email_alerts`)

Отдельный Gmail-ящик только для job-алертов Indeed, StepStone, LinkedIn и XING. Письма могут
быть как прямыми (от рассылки), так и пересланными вручную (внешний `From` —
ваш адрес, исходный отправитель внутри `Forwarded message` / `.gmail_attr`); парсер
понимает оба варианта.

```yaml
email_alerts:
  enabled: true
  imap_host: imap.gmail.com
  imap_port: 993
  user_env: GMAIL_IMAP_USER
  password_env: GMAIL_IMAP_APP_PASSWORD
  folder: INBOX
  initial_max_messages: 50      # первый запуск / смена UIDVALIDITY: только N последних писем
  providers: [indeed, stepstone, linkedin, xing]
```

Настройка (секреты только в `.env`, не в `config.yaml` и не в git):

1. Заведите отдельный Gmail-ящик  и включите
   двухфакторную аутентификацию.
2. Создайте пароль приложения (16 символов) на
   [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
3. Впишите в `.env`:

   ```env
   GMAIL_IMAP_USER=eg.example@gmail.com
   GMAIL_IMAP_APP_PASSWORD=abcd efgh ijkl mnop
   ```

   Пробелы в пароле приложения можно оставлять как есть — клиент их убирает.
   Если `GMAIL_IMAP_USER` или `GMAIL_IMAP_APP_PASSWORD` пусты, источник пропускается
   с предупреждением в логе (ошибкой запуск не считается).
4. Подпишитесь на job-алерты Indeed / StepStone / LinkedIn / XING на этот адрес или пересылайте
   их туда. Папка задаётся `folder` (по умолчанию `INBOX`).

**Только чтение.** Источник использует исключительно `LOGIN`, `EXAMINE`/`SELECT`
в режиме `readonly=True`, `UID SEARCH`, `UID FETCH BODY.PEEK[]` (письмо не помечается
прочитанным) и `LOGOUT`. Никаких `STORE`, `COPY`, `MOVE`, `EXPUNGE`, удаления или смены
флагов — почтовый ящик не изменяется.

Как разбираются письма:

- отправитель/провайдер определяется по заголовкам письма и блока пересылки
  (`indeed.com`, `linkedin.com`, `stepstone.*`, `xing.com`), затем HTML письма парсится
  провайдерским парсером;
- **Indeed:** карточки из таблиц `tbody` (`title` / компания / локация), ID из
  `jk=` в ссылке, для непрозрачных рекламных ссылок — стабильный хеш по содержимому;
- **LinkedIn:** карточки из ссылок `/jobs/view/<job_id>/` (`title` + `Company · Location`),
  ID — числовой `job_id`;
- **StepStone:** основной «Beliebter Job» (полное название, компания, локация, описание
  и ссылка «Ich bin interessiert») плюс блок рекомендаций «Du passt auch gut zu diesen Jobs»;
  ID — стабильный хеш по названию/компании/локации, ссылки — `click.stepstone.de` из письма;
- **XING:** карточки вакансий из писем «new job ads for your search alert» (название,
  компания, локация, зарплата и метки `Career level` / `Full-time`), ID — стабильный хеш
  по названию/компании/локации, ссылки — `xing.com/m/...` из письма; служебные ссылки
  письма (статус соискателя, privacy policy, unsubscribe) отбрасываются;
- описание берётся только из самого письма (у StepStone Featured Job оно полное, у
  Indeed/LinkedIn/XING в алертах обычно только карточка). Страницы вакансий не скачиваются:
  Indeed/StepStone отдают bot protection. Поэтому у LinkedIn/Indeed/XING совпадений по навыкам
  может быть 0% — вакансия всё равно проходит по названию с комментарием
  `⚠️ Навыки: совпадений нет (0%)`;
- позиция чтения хранится в `email_state` по ключу `GMAIL_IMAP_USER:folder`
  (`uidvalidity` + `last_uid`), повторно читаются только новые UID; при смене
  `UIDVALIDITY` курсор сбрасывается и снова берутся последние `initial_max_messages`;
- повторные письма/дайджесты не создают дублей благодаря уникальности
  `(source, source_job_id)` в `vacancies`;
- битое письмо не останавливает разбор остальных: ошибка попадает в `runs.errors` и
  лог, курсор сдвигается дальше.

### 5.7. Глобальный поиск по агрегаторам (`aggregators`)

Помимо вакансий конкретных компаний (`companies`), можно искать **все подходящие
вакансии** по ключевым словам прямо на агрегаторах. Найденные вакансии проходят те же
фильтры названия/локации/навыков, что и остальные источники, и присылаются в Telegram
с префиксом `aggregator:<провайдер>`.

```yaml
aggregators:
  enabled: true
  queries:                  # ключевые слова; можно добавлять русские названия
    - QA Manager
    - Test Manager
    - QA Lead
    - Test Lead
    - QA Engineer
    - Quality Engineer
    - Quality Manager
    - Head of Quality
    - Project Manager
    - Program Manager
    - Transformation Manager
  stepstone:
    enabled: true
    locations: [München]
    radius: 30
    max_pages: 2            # 25 вакансий на страницу
  xing:
    enabled: true
    locations: [München]
    radius: 30
    max_pages: 2            # ~20 вакансий на страницу
  workable:
    enabled: true
    locations: []           # без фильтра по месту; локация проверяется matcher'ом
    max_pages: 2            # 20 вакансий на страницу
    delay_seconds: 1.0      # пауза между запросами (публичный API ограничивает частоту)
  smartrecruiters:
    enabled: true
    max_pages: 1            # поиск отдаёт до 100 релевантных вакансий на запрос
```

Как работают провайдеры:

- **StepStone** — HTML-выдача `stepstone.de/jobs/<keyword>/in-<город>` с радиусом
  `radius`. Данные берутся из встроенного JSON `window.__PRELOADED_STATE__`
  (`searchResults.items`), по 25 вакансий на страницу, `max_pages` ограничивает глубину.
  Описание = сниппет + бенефиты из выдачи.
- **XING** — HTML-выдача `xing.com/jobs/search?keywords=...&location=...`.
  Разбираются карточки `article[data-testid="job-search-result"]` (название, компания,
  локации, краткое описание, занятость/зарплата), ссылки вида `/jobs/...-<id>`.
- **Workable** — публичный кросс-компанийный API `jobs.workable.com/api/v1/jobs`
  (`query`, `limit=20`, пагинация `pageToken`). В выдаче уже есть полное описание,
  компания, локация и формат работы (`workplace`: remote/hybrid/onsite), поэтому
  дополнительные запросы не нужны. Соблюдается `delay_seconds`, при `429` — retry.
- **SmartRecruiters** — публичный поиск `jobs.smartrecruiters.com/sr-jobs/search`
  по запросу в кавычках (`"QA Manager"`). Возвращает до 100 вакансий на запрос
  (`max_pages` фактически ограничен возможностями эндпоинта). Полное описание
  догружается отдельным запросом `api.smartrecruiters.com/v1/companies/<id>/postings/<id>`
  **только для вакансий, прошедших фильтр по названию** (как у компаний SmartRecruiters).

Ограничения и поведение:

- **Indeed** и **LinkedIn** напрямую не опрашиваются: их сайты отдают bot protection /
  `403` / `429` при автоматических запросах. Для них остаются почтовые алерты
  (`email_alerts`, см. 5.6).
- Ошибка одного запроса/провайдера не останавливает остальные: она пишется в лог и
  `runs.errors`, а полученные вакансии обрабатываются. Код возврата при этом `1`.
- Дедупликация — по `(source, source_job_id)` (`aggregator:stepstone:...`,
  `aggregator:xing:...` и т.д.), поэтому одна и та же вакансия не пришлётся дважды,
  даже если попала в выдачу по нескольким ключевым словам.
- При необходимости поиск на отдельных площадках отключается `enabled: false`;
  `--only aggregator:stepstone` / `--only aggregator:workable` / `--only aggregator:smartrecruiters`
  (или `--only aggregator` для всех) запускает только глобальный поиск. Короткий
  `--only smartrecruiters` / `--only workable` может заодно захватить компании
  с таким же типом ATS из `companies`.

### 5.8. Остальные параметры

```yaml
database_path: data/jobs.db
telegram:
  bot_token_env: TELEGRAM_BOT_TOKEN
  chat_id: ""                 # пусто -> TELEGRAM_CHAT_ID из .env
  max_message_length: 3900    # лимит Telegram 4096; используется для батчей
  disable_notification: false # true — приходить без звука

email_alerts:
  enabled: true
  imap_host: imap.gmail.com
  imap_port: 993
  user_env: GMAIL_IMAP_USER
  password_env: GMAIL_IMAP_APP_PASSWORD
  folder: INBOX
  initial_max_messages: 50
  providers: [indeed, stepstone, linkedin, xing]

run:
  first_run: notify           # notify | silent
  max_messages_per_run: 20    # остальные совпадения остаются pending до следующего запуска
  request_timeout: 25
  http_retries: 3
  backfill_on_first_run: 20
  channel_max_pages: 5        # максимум страниц ?before= при догоне канала
```

---

## 6. Расписание

Запуск всегда одноразовый (`jobsearch run`), расписание задаёт внешний планировщик.
Параллельные запуски защищены файловой блокировкой `data/jobs.db.lock`: если предыдущий
запуск ещё идёт, новый сразу завершится с сообщением `another run is in progress`.

### Windows — Task Scheduler

Создайте задачу (пример для каждого дня в 08:00, 11:00, 14:00, 17:00, 20:00):

```powershell
$root = "C:\evg\jobsearch"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$root\scripts\run.ps1`"" `
  -WorkingDirectory $root
$triggers = @("08:00", "11:00", "14:00", "17:00", "20:00") |
  ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
Register-ScheduledTask -TaskName "jobsearch" -Action $action -Trigger $triggers `
  -Description "jobsearch vacancy watcher"

# проверить / запустить вручную:
Get-ScheduledTaskInfo -TaskName "jobsearch"
Start-ScheduledTask -TaskName "jobsearch"
```

Альтернатива — через GUI «Планировщик заданий»: действие «Запуск программы»
`powershell.exe`, аргументы `-NoProfile -ExecutionPolicy Bypass -File "C:\evg\jobsearch\scripts\run.ps1"`,
рабочая папка `C:\evg\jobsearch`, триггер «Ежедневно» с нужным временем (для нескольких
запусков в день проще создать несколько триггеров в одной задаче).

Скрипт `scripts/run.ps1` сам пишет лог в `logs\jobsearch.log` и возвращает код выхода.
Для запуска от имени другого пользователя или без входа в систему убедитесь, что у учётной
записи задачи есть доступ к каталогу проекта и к `.env` (секреты не шифруются EFS и не
хранятся в самом планировщике).

### Linux — systemd timer (рекомендуется)

```bash
sudo useradd -r -m -d /opt/jobsearch jobsearch || true
sudo mkdir -p /opt/jobsearch && sudo chown -R jobsearch:jobsearch /opt/jobsearch
# ... разложить проект и установить зависимости (см. раздел 2) ...
sudo cp /opt/jobsearch/deploy/jobsearch.service /opt/jobsearch/deploy/jobsearch.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now jobsearch.timer

systemctl list-timers jobsearch.timer   # проверить расписание
sudo systemctl start jobsearch.service  # запустить прямо сейчас
journalctl -u jobsearch.service -n 50   # посмотреть лог
```

Таймер в `deploy/jobsearch.timer` срабатывает в 08:00, 11:00, 14:00, 17:00, 20:00 по
часовому поясу сервера; `Persistent=true` догоняет пропущенный запуск после выключения VPS.
Поменяйте время в `OnCalendar`, если нужно.

### Linux — cron

```bash
crontab -e
# добавить строку из deploy/jobsearch.cron:
0 8,11,14,17,20 * * * cd /opt/jobsearch && /opt/jobsearch/.venv/bin/python -m jobsearch run >> /opt/jobsearch/logs/jobsearch.log 2>&1
```

---

## 7. Перенос на VPS

1. Скопируйте проект без `.venv` (например, `git clone` или архив).
2. Установите зависимости (раздел 2).
3. Перенесите `.env` и `data/` (SQLite-базу) — тогда уже отправленные вакансии не придут
   повторно. При необходимости остановите локальные запуски на время переноса.
4. Настройте timer/cron и проверьте `--dry-run`.
5. Удалите или отключите задачу на Windows, чтобы не было дублей.

Пути в конфиге относительные, секреты только в `.env`, Windows-специфичных вызовов нет.

---

## 8. База данных

`data/jobs.db` (SQLite, WAL). Таблицы:

- `vacancies` — все увиденные вакансии: `source`, `source_job_id`, `company`, `title`, `url`,
  - `locations` (JSON), `work_mode`, `description`, `title_rule`, `skills` (JSON),
  `skills_missing` (1 — название совпало, порог по навыкам не достигнут),
  `skills_percent` (0–100 — доля совпавших групп навыков), `location_note`, `flagged`, `status`,
  `first_seen`, `last_seen`, `notified_at`; уникальность по `(source, source_job_id)`.
  Статусы: `unmatched` (не прошла фильтры), `matched` (ждёт отправки), `notified` (отправлена),
  `baseline` (запомнена при `first_run: silent`).
- `runs` — история запусков: время, сколько получено/совпало/новых/отправлено, ошибки.
- `channel_state` — `last_message_id` и счётчик ошибок по каждому Telegram-каналу.
- `email_state` — курсор чтения почтовых алертов: `mailbox` (Gmail-адрес + папка),
  `uidvalidity`, `last_uid`, `last_ok_at`, `consecutive_failures`.
- `meta` — служебные флаги (`first_run_done`).

Полезные запросы:

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('data/jobs.db'); print(c.execute('select status,count(*) from vacancies group by status').fetchall())"
```

Повторно отправить уже отправленную вакансию можно, сбросив ей статус:

```sql
UPDATE vacancies SET status='matched', notified_at=NULL WHERE id = ...;
```

---

## 9. Тесты

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

122 теста без сетевых обращений: фильтры названий/локаций, комментарий об отсутствии навыков,
процент совпадения скиллов, прохождение вакансий с неопределённым форматом работы, нормализация текста,
парсер `t.me/s/`, адаптеры источников (на фикстурах), SQLite, Telegram-нотификатор,
сценарии раннера (первый запуск, `silent`, дедупликация, pending, `--only`, блокировка),
парсеры почтовых алертов Indeed/LinkedIn/StepStone/XING (прямые и пересланные письма) и
read-only IMAP-источник (фейковый IMAP-клиент: только `SELECT readonly` / `SEARCH` /
`FETCH BODY.PEEK[]`, курсоры `UIDVALIDITY`/`last_uid`, инкрементальное чтение, сброс курсора),
глобальный поиск по агрегаторам (StepStone/XING/Workable/SmartRecruiters на фикстурах:
пагинация, дедупликация, догрузка описания SmartRecruiters, ошибки отдельных запросов).
Если в `%TEMP%\tgprobe\forallqa.html` есть сохранённая страница канала, дополнительно
проверяется парсер на реальной разметке.

---

## 10. Частые проблемы

- **`Telegram is not configured`** — не задан `TELEGRAM_BOT_TOKEN` или `chat_id`/`TELEGRAM_CHAT_ID`.
  Совпадения не теряются: они остаются в статусе `matched` и уйдут при следующем запуске,
  даже если вакансия уже исчезла из выдачи источника.
- **Telegram HTTP 400 `chat not found`** — бот не начал диалог с пользователем или неверный
  `chat_id` (для супергрупп id начинается с `-100`).
- **`t.me/s/<channel>: no posts parsed`** — это не публичный канал (чат, бот, приватный)
  либо в канале нет текстовых постов. Проверьте `https://t.me/s/<channel>` в браузере.
- **`email:imap: IMAP login failed`** — проверьте `GMAIL_IMAP_USER` и
  `GMAIL_IMAP_APP_PASSWORD` в `.env`: нужен именно 16-символьный пароль приложения
  (не обычный пароль Gmail), а в самом ящике должна быть включена двухфакторная
  аутентификация. Если переменные пусты, источник тихо пропускается с предупреждением.
- **Почтовые алерты дают 0% навыков** — это нормально для Indeed/LinkedIn/XING: в письме только
  карточка вакансии (название/компания/локация), а описания страниц не скачиваются.
  Вакансия проходит по названию с комментарием `⚠️ Навыки: совпадений нет (0%)`;
  у StepStone в письме с Featured Job описание полное.
- **Агрегатор не отвечает / `HTTP 429`** — публичные выдачи Workable и SmartRecruiters
  ограничивают частоту запросов. Уменьшите число `queries`, увеличьте `delay_seconds`
  (Workable) или запускайте реже; ошибка попадёт в `runs.errors`, остальные источники
  продолжат работу.
- **Кракозябры в консоли Windows** — используйте `scripts/run.ps1` (выставляет
  `PYTHONIOENCODING=utf-8`); CLI также сам переключает stdout на UTF-8.
- **Источник отвалился** — запуск не падает целиком: ошибка попадёт в лог, `runs.errors`
  и код возврата будет `1`, остальные источники обработаются.

---

## 11. Как расширять

- **Новая компания на стандартной ATS** — добавьте запись в `companies` (см. таблицу 5.4).
- **Новый тип источника** — создайте класс-наследник `CompanySource` в
  `src/jobsearch/sources/` с методом `list_jobs()` (и при необходимости
  `fetch_description(job)`), зарегистрируйте его в `SOURCE_TYPES`
  в `sources/__init__.py`.
- **Новый агрегатор** — создайте класс-наследник `AggregatorSource` в
  `src/jobsearch/sources/aggregators.py`, зарегистрируйте в `AGGREGATOR_TYPES`
  и добавьте описание площадки в `AggregatorsConfig` (`config.py`) и `config.yaml`.
- **Фильтры** — правятся в `config/config.yaml` без изменения кода; после правки удобно
  прогнать `jobsearch run --dry-run` и посмотреть, что попадает в выдачу.
