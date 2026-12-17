# Architecture

## Scope

This document describes:

1. Current runtime architecture in this repository.
2. Target architecture model for AI-first evolution.
3. Allowed dependency directions.

If this file conflicts with `AGENTS.md`, this file wins.

## Current Layout (As-Is)

- `routers/`: HTTP entrypoints (Quart blueprints).
- `services/`: use-case orchestration and application logic.
- `other/`: integrations and utility adapters (Stellar, Grist, Telegram, cache).
- `db/`: persistence concerns.
- `templates/`, `static/`: UI layer.
- `start.py`: composition root.

Current dependencies are partially enforced by `.linters/arch_test.py`.

## Target Model (To-Be)

Dependency direction (inward only):

```text
domain <- application <- infrastructure
                     <- interface
```

Target mapping for this repository:

- `domain` (new target package): pure business rules, no framework/db/network imports.
- `application` (target shape of `services/`): use-cases + ports interfaces.
- `infrastructure` (target shape of `other/` + `db/`): implementations of ports.
- `interface` (target shape of `routers/` + templates binding): transport layer.

## Layer Rules

Mandatory rules for new code and migrations:

1. `domain` must not import `application`, `infrastructure`, or `interface`.
2. `application` may import `domain`, but not concrete infrastructure adapters.
3. `interface` may call `application` use-cases only.
4. `infrastructure` may depend on `application` ports and external SDKs.
5. Composition/wiring happens in boundary modules (entrypoints/factories).
6. Outbound HTTP requests to a URL taken from a request are allowed only
   through `other/url_safety.py` (`post_callback`, `validate_callback_url`,
   `create_safe_connector`): private/loopback/link-local/metadata addresses
   and DNS rebinding are blocked (RFC1918, `169.254.0.0/16`, `fe80::/10`).
   Redirects must be handled manually (`allow_redirects=False`) and every
   `Location` validated before the next request; IP literals are re-checked
   in the connector because aiohttp bypasses the resolver for them.
   Blocked URL -> HTTP 400 `callback URL is not allowed`.
7. JSON payloads of API routes are validated at the boundary before the
   use-case call, for every field the use-case reads directly. A wrong
   type/format -> HTTP 400 `{"error": "<field>: <expectation> (got <type>)"}`,
   never an unhandled 500. Asset values are strings only (`XLM` or
   `CODE-ISSUER`); the object/dict form (e.g. `{"code": "XLM"}`) is not
   supported and is not converted. Reference implementation:
   `_BUILD_XDR_FIELDS` + `validate_build_xdr_payload()` in
   `routers/laboratory.py` (`POST /lab/build_xdr`).

## Migration Strategy

Use iterative migration per feature:

1. Isolate business logic in `services/` into explicit use-case functions.
2. Extract external calls behind port-like interfaces.
3. Move pure logic into `domain` modules.
4. Extend `.linters/arch_test.py` as directory structure matures.

Migration is incremental by touch: when a file changes for business reasons, it must move one step closer to the target model.
Use `just check-changed` for fast non-degradation checks on changed Python files.

Large moves follow expand -> migrate -> contract.

## Sign Tools — просмотр и проверка состояния сети

Общий компонент `templates/sign_analysis.html` и `static/js/sign_tools.js`
показывает операции через локальный Stellar SDK. Страница подписания отдельно
проверяет публикацию прежним способом. Переход на страницу и просмотр операций
не запускают симуляцию. Подписи, веса и отправка не зависят от сохранённой проверки.

| HTTP | Действие |
| --- | --- |
| GET /sign_tools/<hash>/analysis | Читает последний снимок или JSON null |
| POST /sign_tools/<hash>/analysis | Проверяет сохранённую транзакцию по хешу или UUID |
| POST /sign_tools/analysis | Принимает JSON `{"xdr":"..."}` для предварительной проверки |

Результат содержит `version`, `analyzed_at` (ISO 8601 UTC), `accounts` с
`available_xlm` по адресу, `issues` и `text`. Поля сообщения — `level`, `code`,
`message` и `operation` (с нуля или null для всей транзакции). Текстовый вид
содержит сохранённый вывод декодера. Структурированные сообщения формируются
при симуляции. Свободный XLM относится к моменту проверки и учитывает текущие
резервы и обязательства. Изменения будущих резервов не прогнозируются.

Первую проверку может запросить гость. Если результат уже есть, повторный POST
без авторизации возвращает 401 с `error` и `snapshot`. Для обновления нужен
положительный идентификатор в `session.userdata.id`. Неверный XDR — 400,
неизвестная транзакция — 404, недоступные данные аккаунта или актива — 502.
Снимок остаётся доступным после добавления подписей. Внутри процесса запросы
одного хеша сериализуются. Черновики хранятся в памяти до часа (128 записей).
При создании ссылки в том же процессе снимок переносится по хешу в БД.
Перезапуск, вытеснение или другой процесс могут потребовать повторной проверки
черновика. Сохранённые снимки доступны всем процессам.

Публичные `/decode/<hash>` и `/remote/decode` остаются самостоятельными
совместимыми интерфейсами. Они не обновляют снимок.
См. [подготовку таблицы](runbooks/sign-tools-analysis.md).

## Итоги 2026 — личная страница /2026

`GET /2026` — личные итоги года для авторизованного пользователя: подписи
(сколько, по месяцам, доля от всех подписей года, место среди подписантов,
замыкающие подписи, исходы, самый частый аккаунт, скорость, время суток, серия
дней), свои транзакции и их исходы, суммы по активам из XDR отправленных
транзакций, ключи, транзакции MyMTLWalletBot, отслеживания и строки D2 из Grist.
Гость получает страницу с текстом «Вы не авторизованы» — без чисел и редиректа.

Подсчёты — `services/year_stats.py`: только база и уже загруженные таблицы
Grist (видимость организаций и загрузка — `routers/decision.py`, там, где есть
сессия), без Horizon и кеша. Нужный вес аккаунта — порог, но не меньше 1, то же
правило, что в списках Sign Tools. Внизу — сравнение с другими: доля
пользователей года с худшим показателем (подписи, скорость, свои транзакции,
дни, серия, число счетов, решающая подпись, бот, строки D2, ночные подписи),
группа у каждого показателя своя и названа в строке. Адрес фиксирован:
параметра года и других годов нет (решение владельца 17.12.2026). Страница личная: ссылок в меню и
sitemap нет, вход прямым адресом; после входа возврат на неё (`return_to`).
План: [exec-plans/active/2026-12-17-year-stats.md](exec-plans/active/2026-12-17-year-stats.md).
