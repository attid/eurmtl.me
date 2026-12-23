# Conventions

## Code Style

- Python 3.12, 4 spaces, explicit types where practical.
- Naming: `snake_case` modules/functions, `PascalCase` classes, `UPPER_SNAKE_CASE` constants.
- Keep files focused; avoid mixing transport, business logic, and integration code.
- Prefer explicit data structures and validation at system boundaries.

## Existing Tooling Baseline

- Format check: `just fmt` (`ruff format --check`).
- Format: `just format` (`ruff format`).
- Lint: `just lint` (`ruff check`).
- Types: `just types` (`pyright`).
- Tests: `just test` (`pytest`).
- Core tests (sign tools, D2 — marker `core`): `just test-core`, for frequent runs
  while iterating; a new test gets `core` only when the owner calls the feature
  primary, otherwise ask.
- Full suite without live: `just test` / `just test-fast` (`--maxfail=1`), before commit.
- Architecture checks: `just arch-test`.
- Changed-file checks: `just check-changed`.
- Full gate: `just check`.

## Preferred Development Pattern

For behavior changes:

1. Add or update test first.
2. Implement minimal change.
3. Run focused tests (`just test-core` while iterating).
4. Run full relevant checks (`lint`, `types`, `test`).

Тесты: подменять результат функции запрещено (см. `AGENTS.md`, раздел 5 —
правило категоричное, разрешение только в чате, plan-файл не считается).

External API boundary (Horizon, Soroban RPC, сторонние HTTP API):

- Подменять результат функции нельзя (см. `AGENTS.md`, раздел 5). Вместо этого
  внешний сервис эмулируется локальным сервером на 127.0.0.1: реальный клиент,
  SDK и разбор ответа выполняются как в бою (`tests/fixtures/horizon.py`,
  `tests/fixtures/d2_stand.py`).
- `just test`, `just test-fast`, `just test-core` и `just check` не выходят во внешнюю сеть. Код,
  который дёргает внешний API, проверяется автоматическими тестами через
  эмулятор; исключение — владелец признал функционал необязательным и оставил
  для него только живой смок (пример: импорт подписей отправленной транзакции,
  `tests/routers/test_sign_tools_published.py`).
- Живой ответ Horizon (только чтение, без `submit`) смотрим смок-тестами
  вручную: маркер `live` + `RUN_LIVE_TESTS=1` / `just test-live`, по умолчанию
  пропускаются, например `tests/live/test_lab_horizon_live.py`. Разделение
  постоянное.
- Юнит-тесты на валидацию/форматирование пишутся как обычные вызовы реальных
  функций, а не через подменённый транспорт.

For docs/process changes:

1. Create or update an execution plan in `docs/exec-plans/active/`.
2. Update source-of-truth docs.
3. Run at least syntax/style checks relevant to changed files.

Execution plan trigger:

- If there is doubt whether an execution plan is required, ask the user before editing.
- If a change touches 2+ source code, test, template, or script files and is not pure formatting, an execution plan is required.
- Markdown-only changes do not require an execution plan by themselves.
- Pure formatting means no behavior, contract, documentation, test, workflow, or architecture change.

## Scope и действия (решение владельца 2026-11-28)

Повод: в задаче предпросмотра D2 защита от «пользователь без Telegram-username»
была добавлена по замечанию ревьюера без согласования, а после реплики
владельца «таких не бывает» — снята тоже без согласования. Оба действия
неверны: первое — функционал, которого не просили; второе — реакция на
констатацию как на просьбу.

- Ничего сверх согласованного. Без прямой просьбы или явного «да» владельца
  не добавлять ни код, ни защиты, валидации, ограничения «на всякий случай».
  Любая проверка в коде — тоже функционал, даже если её советует ревьюер:
  находку ревью, требующую нового функционала, выносим владельцу вопросом, а
  не чиним молча.
- Действия — только по просьбе или как шаг согласованного плана: запуск
  тестов, линтеров, `just check`, ревью, коммит, push. Реплика-констатация
  («так не бывает», «это не актуально») — не просьба менять код; что делать —
  один пронумерованный вопрос.
- Запись куда-либо выше каталога проекта (домашняя директория, глобальные
  инструкции агента, внешние хранилища памяти) по умолчанию запрещена; только
  по явному разрешению владельца на конкретную запись. Правила для агентов
  записываются локально: в этот файл и в `AGENTS.md`.
- Молчание и «продолжай» — не согласие (как и для подмен в тестах).
- Сообщение коммита — только что и почему. Без «как проверено»: ни прогонов,
  ни тестов, ни цифр и покрытия. Отчёт о проверках — в plan-файле (раздел
  «Верификация») или в чате, не в git log.

## Touched-File Policy

- Every touched file follows non-degradation: no new lint, formatting, or boundary violations.
- Every touched file should get at least one small improvement toward target architecture.
- Local legacy cleanup is expected when it is cheap and directly adjacent to the change.
- Avoid broad cleanup in unrelated files; migrate incrementally by touch.

## Schema Changes (решение владельца 2026-12-13)

- Схему при старте контейнера (и в `/updatedb`) приводит в порядок
  `db/schema.py::ensure_schema`: `create_all` создаёт только отсутствующие
  таблицы и не меняет существующие, поэтому колонки и индексы в старых таблицах
  добавляются датированными правками из `PATCHES`.
- Новая правка — в конец `PATCHES`, своей транзакцией, с проверкой «уже применено»
  по рефлексии БД (не по тексту ошибки драйвера); ошибка правки логируется и не
  прерывает старт — повторный старт повторит попытку. Правки старше месяца считаются
  применёнными на сервере и вырезаются; при сомнении — спросить оператора.
- Колонка в `db/sql_models.py` и правка описывают одно и то же: индекс правка берёт
  из метаданных модели по имени, тип колонки компилируется под диалект движка.

## ENV (решение владельца 2026-12-23)

- Изменения ENV на проде запрещены. Новый параметр конфигурации появляется только
  со значением по умолчанию в коде; ENV читается, но никогда не заполняется. Любое
  изменение настройки — правкой кода и деплоем.
- Спрашивать «добавить параметр в ENV?» не нужно: ответ всегда нет. Значение по
  умолчанию — продовое; тестовая сеть или иной режим включается переопределением
  ENV только в локальном запуске.
- Сам файл `.env` агент не редактирует.

## Web/UI Conventions

- Preserve current template patterns and structure unless migration is explicitly requested.
- In templates, prefer explicit inline handler style (`onclick`, `onsubmit`, `oninput`, etc.) so behavior is visible in HTML.
- Do not introduce `addEventListener` in templates when the same behavior can be expressed with inline handlers.
- `addEventListener` is allowed only when inline handlers are genuinely insufficient, and only after multiple failed attempts to express the behavior with explicit HTML handlers.
- Keep JS behavior deterministic and avoid hidden global mutations.
- Any user-triggered action must provide visible feedback in the UI.
- If the end result may look unchanged, show a distinct transient state first so the user can see that the action really ran.
- Кнопку меню «…» → «Опубликовать повторно» на странице вопроса (`templates/d2_question.html`) не удалять и не предлагать удалять: это единственный способ восстановить пост, удалённый в канале Telegram — она отправляет заново сохранённый в Grist текст.
- Кнопки не дублируют действия: если действие уже выполняет одна кнопка, вторая кнопка «то же самое плюс ещё одно» не добавляется (решение владельца).

## Anti-Patterns

- Direct cross-layer calls that bypass use-case boundaries.
- Dynamic imports for core business paths.
- Silent exception swallowing.
- Massive formatting-only diffs unrelated to task intent.
