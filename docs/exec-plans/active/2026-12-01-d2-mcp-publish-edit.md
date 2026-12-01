# 2026-12-01 — D2: публикация и правка через MCP, окно 7 дней, лог версий

Статус: **реализовано, аги-ревью — 3 круга, вердикт «коммитить», `just check`
зелёный — см. «Верификацию». Не закоммичено.** Решения владельца — чат 2026-12-01
(два раунда: 2.1–2.13 и 1.1–1.7). Прод- Grist (колонка, таблица) владелец
создаёт перед деплоем — список в разделе «Grist»; без них код в проде
получает 400 от Grist на каждом сохранении.

## Контекст

MCP фазы 1 (план `2026-11-04-api-tokens-mcp.md`) — только черновики:
`d2_update_draft` отвергает опубликованное чтение (`routers/mcp.py:360`),
публикации нет (решение 3 того плана: «publish — фаза 2»). Агенты
протестированы, без публикации смысла нет. Веб при этом шире описанной
модели: правка любого вопроса орги доступна любому подписанту
(`user_weight = _d2_edit_allowed(org)`, `routers/decision.py:786`), автор
строки не проверяется; публикация — секретарь или автор черновика.

Отметки «последней правки» нет: в `D2_QUESTION_DATA` только `CREATED_AT`
(`other/dev_stand.py:31-47`). Окно «7 дней после последнего сохранения»
не из чего считать — нужна колонка.

## Решения владельца (2026-12-01)

1. Веб: правка чтения — секретарь орги **или автор строки** (`CREATED_BY`);
   `/d2/preview` — тот же предикат (та же форма). Чужое для не-секретаря —
   как несуществующее (404).
2. Колонка `UPDATED_AT` (Text, UTC ISO) в `D2_QUESTION_DATA`. Пишут веб и
   MCP при создании (`/d2/add`, `d2_create_draft`), при каждом сохранении и
   при публикации. У старых строк пустая — часы от `CREATED_AT` (старые
   вопросы агент не правит, пока человек не сохранит через веб).
3. Редактирование = тело, тема, теги, статус того же чтения → окно 7 дней от
   `UPDATED_AT`. Перенос = новое чтение (новый пост), старое → `☑️ #next`
   со ссылкой → без окна. Других переносов нет.
4. Любое сохранение (и агента) перезапускает окно.
5. Гранул токена один — `d2`: у кого есть право в вебе, у того и агент.
   `/token` не меняется.
6. В MCP у секретаря нет особых прав: публикует и правит **только своё**;
   републикация удалённого поста (секретарская) через MCP недоступна.
   Расширение — по отдельному запросу секретарей.
7. Перенос чтения — только свой вопрос (веб и MCP); секретарь — через веб.
8. Лимиты MCP: в памяти процесса (один воркер, `start.py:155`), сброс при
   ребуте, сутки по UTC, счётчик по `tg_id` владельца токена. Публикация
   нового поста (новый вопрос или перенос) — 4 в сутки; правка
   опубликованного — 10 в сутки; черновики без лимита.
9. Лог версий: таблица `D2_QUESTION_LOG` — старая версия перед каждым
   сохранением, где тело или тема реально изменились (веб и MCP, черновик и
   опубликованное). Создание не пишется: первая версия попадает в лог при
   первой правке — история полная. Назначение — ручное восстановление
   текста, если агент его уничтожил (история правок в Telegram — 2 дня).
10. `d2_get_question` отдаёт права заранее: `is_owner`, `can_update`,
    `can_publish`, `updated_at`, `editable_until`.
11. Автор — по username (без `@`, нижний регистр); `CREATED_BY_TG` не вводим.
12. Tools — вариант A: `d2_create_draft` (+ `parent_uuid` → черновик
    следующего чтения того же вопроса), `d2_publish`, `d2_update_draft`
    (теперь правит и опубликованное в окне). Имена не меняем — скилы фазы 1
    живут. Итого 7 tools.
13. Оркестрация Grist + Telegram — один сервис; веб и MCP зовут его; тесты —
    на сервисе по стенду (Grist-двойник + Telegram-двойник), без моков.

## Дизайн

### Сервис `services/d2_readings.py` (новый)

Единственное место, где вопрос публикуется, правится и переносится.
Хелперы поста и доступа к данным (`_d2_send_rich`, `_d2_edit_rich`,
`_d2_send_legacy`, `get_full_text`, `_question_links`, `_row_is_published`,
`resolve_channel`, `tags_from_cell`, `_readings_int`, `_d2_invalidate_cache`,
`_org_readings`) остаются в `routers/decision.py`; сервис берёт их лениво
внутри функций — тот же приём, что `routers/mcp.py`, без цикла импортов.
Поэтому `patch("routers.decision._d2_send_rich")` в legacy-тестах остаётся
действующим.

```python
@dataclass(frozen=True)
class Actor:            # кто делает: сессия веба или владелец токена
    tg_id: int
    username: str       # без '@', любой регистр
    source: str         # "web" | "mcp" — в лог
    def by(self) -> str  # "@username" — CREATED_BY / EDITED_BY

class QuestionOpError(Exception)  # code + details; маршруты переводят в flash/ToolError
EDIT_WINDOW = timedelta(days=7)
```

Предикаты (чистые, `now` — параметр — тестируются фиксированным временем):

- `normalize_username(v)`, `is_owner(row, username)`.
- `can_edit_row(is_secretary, row, username)` — веб: секретарь или автор.
- `can_publish_web(is_secretary, row)` — как сейчас: секретарь или автор
  черновика.
- `can_publish_mcp(row, username)` — автор черновика (уже опубликованное —
  «уже опубликовано», републикации в MCP нет).
- `can_update_mcp(row, username, now) -> (bool, reason)` — автор; для
  опубликованного — окно открыто.
- `can_open_next_mcp(row, username)` — автор строки, от которой переносят.
- `clock_of(row)` — `UPDATED_AT` или `CREATED_AT` (наивное время = UTC);
  `editable_until(row)` — `None` для черновика, иначе часы + 7 дней.

Операции (Grist + Telegram + лог):

- `create_question(org, number, title, body, status, tags, reading,
  as_draft, actor)` — `/d2/add` и `d2_create_draft`: проверка номера и
  диапазона чтения (ошибки кодами), строки `QUESTIONS` + `QUESTION_DATA`
  (`UPDATED_AT` = now), пост, если не черновик.
- `create_next_reading_draft(row, body, title, status, tags, reading,
  actor)` — черновик следующего чтения того же вопроса: чтение в диапазоне
  орги, опубликованного чтения там нет, черновик там не существует (иначе —
  ошибка с uuid существующего). Автор нового чтения — actor.
- `publish_reading(row, actor)` — черновик → пост (rich → legacy), запись
  `TELEGRAM_LINK` и `UPDATED_AT`; `D2_QUESTIONS.READING` = чтение строки.
  Если у вопроса есть опубликованное чтение с меньшим номером и оно
  `❗️ #active` — `☑️ #next` и правка его поста (ссылка на новое в подвале).
  Не-черновик — републикация (веб, секретарь): edit → resend. Сбой TG —
  `message_id=None`, строка остаётся черновиком.
- `save_reading(row, body, status, tags, title, actor)` — правка того же
  чтения: лог старой версии (если `BODY`/`TITLE` изменились), патч
  `BODY`/`STATUS`/`TAGS`/`UPDATED_AT`, тема вопроса, для опубликованного —
  edit поста (rich → legacy), исход `telegram_updated`.
- `open_next_reading(row, body, status, tags, title, reading, as_draft,
  actor)` — перенос: `as_draft` → `create_next_reading_draft` (с
  переиспользованием существующего черновика-строки, как в вебе); иначе —
  новая строка + `publish_reading`.

Часы пишутся всегда `datetime.now(timezone.utc).isoformat()`.

### Лог `D2_QUESTION_LOG`

Колонки: `UUID` (чтение — по нему `/d2/<uuid>`), `QUESTION_ID`, `BODY`
(старый текст), `TITLE` (старая тема), `EDITED_BY` (`@username`),
`EDITED_AT`, `SOURCE` (`web` / `mcp`). Пишется в `save_reading` и при
обновлении черновика-строки в `create_next_reading_draft`, только если тело
или тема изменились. Статус и теги не логируются — они в посту Telegram.
Константа `MTLGrist.D2_QUESTION_LOG` (`other/grist_tools.py`), схема — в
`other/dev_stand.py` (`_D2_SCHEMAS`), таблица в `STAND_TABLES` фикстуры.

### Веб (`routers/decision.py`)

- `cmd_d2_show` POST: гейт `can_edit_row` (вместо `_d2_edit_allowed`);
  то же чтение → `save_reading`; смена чтения → `open_next_reading`.
  Флеш-сообщения и редиректы прежние, по исходам сервиса.
- `cmd_d2_show` GET: `user_weight` = `can_edit_row` → форма чужого вопроса
  не-секретарю отключена (шаблон не меняется: `disable_fields` уже есть).
- `cmd_d2_preview`: гейт `can_edit_row`.
- `cmd_d2_publish`: гейт `can_publish_web`, вызов `publish_reading`.
- `cmd_d2_add`: `create_question`.
- `_is_row_creator` → `is_owner` сервиса (одна нормализация).

### MCP (`routers/mcp.py`)

- `d2_create_draft`: без `parent_uuid` — как сейчас, через `create_question`
  (та же валидация, те же тексты ошибок). С `parent_uuid` —
  `create_next_reading_draft`: `body` обязателен, `title` по умолчанию — тема
  вопроса, `status` — `❗️ #active`, `reading` — следующее. Не автор
  `parent_uuid` — «не найдено» (существование чужого не палим).
- `d2_publish(uuid)`: не найден / не автор → «не найдено»; опубликовано →
  «уже опубликовано»; лимит → «лимит публикаций исчерпан (4 в сутки)»; сбой
  TG → `isError` «Публикация в Telegram не прошла» (строка — черновик).
  Результат: `uuid`, `telegram_link`, `previous_reading` (`reading`,
  `status`) или `null`, `previous_post_updated`.
- `d2_update_draft`: теперь только автор (чужой черновик — «не найдено»; в
  фазе 1 мог править любой редактор орги — меняется по решению 6).
  Опубликованное: окно закрыто → `isError` с датой («окно правки закрыто
  {editable_until}; продлить — сохраните вопрос через веб»); лимит →
  `isError`. Результат: `updated`, для опубликованного
  `telegram_updated` (`false` = Grist сохранён, пост в TG не изменён — как
  флеш веба).
- `d2_get_question`: по каждому чтению `updated_at`, `editable_until`
  (`null` у черновика), `is_owner`, `can_update`, `can_publish`; в корне —
  `next_reading` (номер или `null`) и `can_open_next_reading` по последнему
  чтению.
- Лимиты: `MCP_PUBLISH_PER_DAY = 4`, `MCP_EDIT_PUBLISHED_PER_DAY = 10`,
  класс `DailyCounter(tg_id → (дата, счётчик))`, метод `take(tg_id, now)`
  (счёт успешных операций; `now` — параметр для тестов).
- Описания tools: права (только своё; секретарь — через веб), окно 7 дней,
  перенос без окна, лимиты, «перед публикацией — `d2_preview`».

### `templates/llm.txt`

Раздел MCP: убрать «Drafts only», добавить `d2_publish`, `parent_uuid`,
права, окно, лимиты, новые поля `d2_get_question`.

## Grist (ручные шаги владельца, до деплоя)

Док `3Fk4hjCv847GBx8ZTCPN2Y`.

1. `D2_QUESTION_DATA`: колонка `UPDATED_AT` (Text).
2. Таблица `D2_QUESTION_LOG`, колонки: `UUID` (Text), `QUESTION_ID`
   (Integer), `BODY` (Text), `TITLE` (Text), `EDITED_BY` (Text),
   `EDITED_AT` (Text), `SOURCE` (Text).

Порядок: колонка и таблица → деплой. Код, пишущий `UPDATED_AT` и лог, без
колонки/таблицы в проде получает 400 от Grist на каждом сохранении —
деплоить только после их создания. Двойник (`_D2_SCHEMAS`) отвергает
неизвестные поля так же, как настоящий Grist, — расхождение ловится тестами.

## Файлы

1. `services/d2_readings.py` — новый (предикаты, операции, лог, часы).
2. `routers/decision.py` — гейты 2.1, вызовы сервиса, `UPDATED_AT`,
   `_is_row_creator` → `is_owner`.
3. `routers/mcp.py` — `d2_publish`, `parent_uuid`, `d2_update_draft`,
   `d2_get_question`, лимиты, описания, `TOOLS_LIST`.
4. `other/grist_tools.py` — `MTLGrist.D2_QUESTION_LOG`.
5. `other/dev_stand.py` — `UPDATED_AT`, `D2_QUESTION_LOG` в `_D2_SCHEMAS`.
6. `tests/fixtures/d2_stand.py` — Telegram-двойник стенда на том же порту
   (`register_tg_mock` + сессия `skynet_bot` на него + сброс `TG_CALL_LOG`),
   `D2_QUESTION_LOG` в `STAND_TABLES`, хелпер чтения журнала TG.
7. `tests/fixtures/d2_stand_seed.json` — опубликованное чтение с автором
   `@other` (чужое), подписант без секретарства для проверки гейта.
8. `tests/services/test_d2_readings.py` — новый, стенд: предикаты (нормализация
   автора, окно с фиксированным `now`), `create_question` (черновик/пост в
   `tg-log`), `publish_reading` (простая; следующего чтения → старый пост
   `#next` + `editMessageText`), `save_reading` (строка лога со старым
   текстом, `UPDATED_AT`, `editMessageText` только для опубликованного),
   `open_next_reading` (черновик, публикация, переиспользование
   черновика-строки, «чтение уже существует»).
9. `tests/routers/test_mcp_publish.py` — новый, стенд: публикация своего
   черновика; чужое/несуществующее — «не найдено» и ничего не изменилось;
   повторная — «уже опубликовано»; правка опубликованного в окне → пост и
   лог, вне окна → ошибка с датой; чужой черновик → «не найдено»; статус в
   окне; `d2_get_question` отдаёт права; `parent_uuid` → публикация →
   старый пост `#next`; лимит 5-й публикации; `DailyCounter` — смена суток.
10. `tests/routers/test_d2_edit_rights.py` — новый, стенд: не-автор и
    не-секретарь POST `/d2/<uuid>` и `/d2/preview` → 404 и ничего не
    изменилось; автор — сохранено; секретарь — чужое сохранено.
11. `tests/routers/test_mcp.py` — `d2_publish` в наборе tools;
    `test_mcp_update_published_reading_rejected` заменяется (поведение
    меняется); затронутые legacy-тесты — точечные правки (набор полей,
    счётчики вызовов), без массовой миграции.
12. `tests/routers/test_d2_publish.py`, `tests/routers/test_reading_autostatus.py`
    — точечные правки затронутых счётчиков (лог-запись при изменении тела).
13. `templates/llm.txt` — раздел MCP.
14. Этот план.

## Тесты — без моков

Стенд: Grist-двойник + Telegram-двойник (`tg_mock_record` уже отвечает
aiogram-схемам `sendMessage` / `editMessageText` / `sendRichMessage`).
Проверки — по фактам: строки двойника, записи `tg-log` (метод, `message_id`,
число rich-блоков), `TELEGRAM_LINK`, `UPDATED_AT`; отказы — «снимок таблиц
не изменился». Тело/тема в тестах разные, лог проверяется по старому тексту,
а не по тому, что тест сам же записал в ожидание.

Покрытие по операциям — пункты 8–10 «Файлов».

## Порядок

1. Сервис + стенд с TG-двойником + тесты сервиса; веб-роуты зовут сервис.
   Поведение веба неизменно, кроме: публикация черновика следующего чтения
   переводит старый пост в `#next` (сейчас — не переводит; вопрос владельцу
   в чате).
2. Веб: гейт «свои/чужие», `UPDATED_AT`, лог; тесты прав.
3. MCP: `d2_publish`, `parent_uuid`, `d2_update_draft`, `d2_get_question`,
   лимиты, `llm.txt`, тесты.

Сделано в один проход (шаги 1–2 слились: веб-роуты сразу позвали сервис, а
права/часы/лог живут в сервисе), `just check` — зелёный. Деплой — один,
после раздела «Grist».

## Backlog (не в этом плане)

- Хелперы поста и данных остаются в `routers/decision.py`, сервис берёт их
  лениво (services → routers). Вынести в `services/` отдельным шагом.
- Legacy-тесты publish-пути с моками (`test_d2_publish.py` 19,
  `test_reading_autostatus.py` 8) — переводить на стенд по мере касания.
- Telegram-двойник: режим «следующий вызов падает» для проверки веток сбоя
  без моков.
- Расширение MCP для секретарей (чужие вопросы) — по запросу.

## Что изменилось сверх плана (поведение; все — следствие одного сервиса)

1. Кнопка «Опубликовать» на черновике следующего чтения переводит прошлое
   чтение в `☑️ #next` со ссылкой — решение 1.7 (раньше — только мгновенная
   смена чтения).
2. «Added by» поста нового чтения — кто создал чтение (сессия/владелец
   токена), как и `CREATED_BY` строки. Раньше пост получал автора прошлого
   чтения, строка — сессию (рассинхрон).
3. Смена чтения при существующем черновике этого чтения обновляет и (без
   `as_draft`) публикует его — дубль-строка больше не остаётся (веб и MCP).
4. Автостатус прошлого чтения — только когда новый пост реально опубликован;
   раньше Grist уходил в `#next` даже при сбое Telegram.
5. `D2_QUESTIONS.READING` двигается только вперёд (публикация чтения младше
   текущего не понижает).
6. `cmd_d2_add` при отсутствии канала: вопрос сохраняется без поста (как
   раньше), флеш — прежний «Error with telegram publishing».
7. `channel_missing` на практике недостижим: `resolve_channel` падает в
   хардкод фонда. Ветка покрыта legacy-тестом с моком
   (`test_d2_anon_view::test_publish_without_channel_flashes`), на стенде —
   не проверить.

## Верификация

- `just check` — зелёный: fmt-check, lint, types (0 errors), **1107 passed,
  8 skipped** (было 1083: +24 — `tests/services/test_d2_readings.py` 11,
  `tests/routers/test_mcp_publish.py` 10, `tests/routers/test_d2_edit_rights.py`
  3, минус заменённый `test_mcp_update_published_reading_rejected`),
  arch-test.
- Новые тесты — на стене без моков: Grist-двойник + Telegram-двойник
  (`d2_stand`: `register_tg_mock`, сессия `skynet_bot` на двойник, журнал
  `D2Stand.tg_calls`), подписантства — индекс `grist_cache` по Users двойника
  (как `initialize_cache` в `start.py`). В сид добавлен подписант GORA без
  секретарства (telegram_id 24680).
- Затронутые legacy-тесты (моки) — точечные правки под новое поведение:
  `test_d2_publish.py` (перенос чужого — секретарь), `test_reading_autostatus.py`
  (лог-POST вместо «нет POST», «Added by»), `test_d2_workspace.py` (чужое —
  поля disabled, лог-POST), `test_mcp.py` (набор tools, чужой черновик — «не
  найдено», лог-POST, `_secretary_mocks(**tables)`).
- Смоук на стенде `:8000` и прод-проверка — после создания колонки/таблицы в
  Grist (владелец; созданы 2026-12-01, ждёт деплоя).

### Аги-ревью (`agy-review`, 3 круга)

Отчёты: `docs/drafts/agy_d2_mcp_publish_edit_round1_review.md`,
`…_round2_review.md`, `…_round3_review.md`, `…_latest.md` (копия круга 3).
Вердикты: круг 1 — «чинить и коммитить» (1×P1, 4×P2, 6×P3), круг 2 — «чинить
и коммитить» (P1 нет, 1×P2, 2×P3 — регрессии фиксов круга 1), круг 3 —
«коммитить», новых P1/P2 нет. Итог: `just check` — зелёный, **1116 passed,
8 skipped** (+33 к исходным 1083).

- FIXED (круг 1): **P1** — при переносе с публикацией поверх существующего
  черновика в Telegram уходила прошлая версия черновика (`publish_reading`
  получал словарь до правки) — строка и вопрос перечитываются перед
  публикацией, тест проверяет содержимое поста; P2 — `inputSchema`
  `d2_create_draft` требовал `org`/`title` при `parent_uuid` (теперь
  `required: ["body"]`, в схеме `status`); P2 — `d2_get_question` выдавал
  существование чужого вопроса разным текстом («не найдено»/«не найден») —
  тексты идентичны; P2 — `reading=0` с `parent_uuid` молча подменялся на
  `current + 1`; P2 — гонка лимитов (`used` → await → `record`) —
  `DailyCounter.take` занимает слот до сетевых вызовов, `undo` возвращает при
  сбое; P3 — `channel_missing` в `cmd_d2_show` давал 500 → флеш; P3 — правка
  только темы опубликованного звала Telegram («message is not modified» и
  ложный флеш «не прошла») — теперь `telegram_updated = True` без вызова;
  P3 — `_day(now)` не приводил время к UTC; P3 — `can_publish` в
  `d2_get_question` не учитывал «не старше опубликованного» — общий
  `_publish_blocker`; P3 — фикстура `d2_stand`: `tg_session = None` до `try`.
- FIXED (круг 2, регрессии фиксов): `d2_update_draft` списывал слот лимита
  при отказе валидации и пустом вызове — валидация и ранний возврат до `take`;
  `d2_publish` не возвращал слот при исключении вне `QuestionOpError`;
  `parent_uuid` с `reading=0` без опубликованных чтений давал «уже
  опубликовано чтение 0».
- REJECTED (паритет с прежним вебом): `_sync_question_reading` на этапе
  черновика — прежний веб писал `D2_QUESTIONS.READING` и при смене чтения
  «как черновик», и при сохранении того же чтения; колонка информационная.
- BACKLOG: `_is_org_secretary(org)` в `cmd_d2_show` вызывается и для анонима
  (круг 3, P3, безвредно — кеш); дублирование проверки диапазона чтения в
  `cmd_d2_add` (порядок флешей как в вебе); поиск строки в
  `tool_d2_preview` (код предыдущего плана); `_latest_published_reading` vs
  `latest_published_below`; дублирование валидаций между
  `create_next_reading_draft` и `open_next_reading`.
- Тесты по находкам ревью (+9): содержимое поста при переиспользовании
  черновика; окно, закрытое для агента, открывается сохранением через веб;
  кнопка «Опубликовать» на стенде (`tests/routers/test_d2_publish_button.py`:
  черновик следующего чтения закрывает прошлое, републикация секретарём правит
  пост на месте, отказ не-автору/не-секретарю); `d2_update_draft` на
  опубликованном — теги/тема, legacy-строка без `UPDATED_AT`, чужое — «не
  найдено», лимит не расходуется на отказы; `parent_uuid` с явными
  полями; `can_publish` для чтения младше опубликованного; аноним и подписант
  чужой орги — 404 на POST `/d2/<uuid>` и `/d2/preview`; `DailyCounter`
  take/undo/UTC-сутки.
