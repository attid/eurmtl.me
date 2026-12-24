# 2026-12-24 — `POST /lab/build_xdr`: `fee_stroops` и `valid_until` для любых операций

## Контекст

Прислан внешний патч (`lab-create-account.patch`): в `POST /lab/build_xdr` добавлены
необязательные поля `fee_stroops` (комиссия) и `valid_until` (абсолютный срок жизни
транзакции), но только для запроса с одной операцией `create_account`.

Решение владельца (2026-12-24):

- опции доступны для любых операций и любого их числа;
- людям на форме они недоступны: граница «человек / агент» проходит по UI, а не по
  бэкенду — человек кликает только то, что ему показывают (`templates/`, `static/`),
  агент шлёт JSON напрямую;
- описание полей должно быть там, откуда его узнают агенты (`GET /llms.txt`);
- определение «человек / агент» фиксируется в `docs/glossary.md`.

## Изменения

1. [x] `services/stellar_client.py` — патч как есть: `stellar_build_xdr(data, *, fee_stroops=10101, valid_until=None)`,
   `ExpiredBuildXdrError`; при `valid_until` — `add_time_bounds(min_time=0, max_time=valid_until)`.
2. [x] `routers/laboratory.py` — патч + снято ограничение «ровно один `create_account`»:
   `_validate_build_xdr_options(options)` проверяет только тип, диапазон и «в будущем»;
   `stellar_build_xdr(data, **options)`; `ExpiredBuildXdrError` → 400.
3. [x] `tests/routers/test_laboratory.py` — реальный тест валидации опций (без подмен):
   невалидные `fee_stroops` / `valid_until` → 400 с текстом.
4. [x] Тесты на собранный XDR (комиссия, time bounds, `ExpiredBuildXdrError`, дефолты)
   — реальные, через локальный fixture: адрес Horizon вынесен в `config.horizon_url`
   (план `2026-12-24-horizon-url-config.md`), подмена не понадобилась.
5. [x] `templates/llm.txt` — описание полей в разделе `POST /lab/build_xdr` (поля, дефолты,
   тексты 400-ответов, «для любых операций, на форме не выводится»). `/openapi.json`
   не трогаем (решение владельца); MCP — отложено («потом подумаем»).
6. [x] `docs/glossary.md` — термины «Human (UI actor)», «Agent (API actor)», «UI boundary».

## Подмены

Решение владельца (2026-12-24): подмену не делаем. Вместо разрешения мока адрес
Horizon вынесен в `config.horizon_url`, `stellar_build_xdr` переведён на асинхронный
клиент, и тесты сборки XDR ходят на локальный эмулятор `horizon_test_server`
по-настоящему. Предложение ниже осталось для истории.

Почему напрямую было невозможно: `stellar_build_xdr` грузит аккаунт синхронным
`Server("https://horizon.stellar.org").load_account()` — адрес захардкожен, локальный
fixture `horizon_test_server` не подключить без параметра; даже с параметром
синхронный `requests` блокирует event loop, на котором работает fixture (aiohttp в том
же loop) — ответ не придёт. Убрать блокирующий вызов в поток — отдельное изменение
поведения, вне объёма задачи.

Предлагается унаследовать существующую в обоих файлах подмену
`patch("stellar_sdk.Server.load_account", return_value=Account(root_key, 1))`
(возвращается реальный объект SDK) ровно для четырёх тестов:

1. `tests/services/test_stellar_client.py::TestBuildXdr::test_stellar_build_xdr_applies_fee_and_valid_until`
   — payment + manage_data, `fee_stroops=300`, `valid_until=T` → `fee == 600`, time bounds `(0, T)`.
2. `tests/services/test_stellar_client.py::TestBuildXdr::test_stellar_build_xdr_defaults_keep_form_behaviour`
   — без опций → `fee == 10101 × N`, `max_time ≈ now + 7 дней`.
3. `tests/services/test_stellar_client.py::TestBuildXdr::test_stellar_build_xdr_rejects_past_valid_until`
   — `valid_until` в прошлом → `ExpiredBuildXdrError`.
4. `tests/routers/test_laboratory.py::test_lab_build_xdr_builds_payment_with_fee_and_valid_until`
   — `POST /lab/build_xdr` с payment и опциями → 200, в XDR комиссия и time bounds.

## Риски и замечания

- `fee_stroops` — базовая комиссия **за операцию**: в `stellar_sdk` 17.1.0
  `TransactionBuilder.build()` считает `fee = base_fee × len(operations)`; при N
  операциях итог кратен N. Отражено в описании и в тесте 1.
- Нижняя граница 100 stroops — минимум протокола (`MIN_BASE_FEE`).
- `routers/rely.py:513` вызывает `stellar_build_xdr(tx_data)` без опций — поведение
  не меняется (keyword-only аргументы с дефолтами).
- `/openapi.json` (`routers/index.py`) для всех эндпоинтов содержит только
  summary/responses без схемы тела — не трогаем. MCP (`routers/mcp.py`) — только
  D2-инструменты, `build_xdr` там нет.
- Во внешнем патче не было ни тестов, ни docs.

## Верификация

- RED: `HTTPS_PROXY=http://127.0.0.1:9 uv run --extra dev pytest tests/routers/test_laboratory.py -k rejects_invalid_fee_and_valid_until -q --no-cov`
  до наката патча — 11 failed: опции игнорировались, запрос доходил до вызова Horizon
  (сеть закрыта прокси-заглушкой, наружу ничего не ушло).
- GREEN: та же команда после патча — 11 passed, Horizon не вызывается.
- `uv run --extra dev pytest tests/routers/test_laboratory.py tests/services/test_stellar_client.py -q --no-cov`:
  142 passed.
- `just check-changed`: passed (format + lint по трём изменённым файлам).
- `just types`, `just arch-test`, полный `just test` — прогнаны в составе плана
  `2026-12-24-horizon-url-config.md`: 0 errors / passed / 1251 passed, 29 skipped.
