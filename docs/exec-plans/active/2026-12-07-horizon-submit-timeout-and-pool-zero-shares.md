# 2026-12-07 — Horizon: таймаут отправки транзакции и деление на ноль в build_xdr

Статус: **реализовано, проверки зелёные, не закоммичено** (решения владельца
в чате 2026-12-07).

## Проблемы (GlitchTip, проект eurmtl_me, 07.12.2026)

### 1. EURMTL_ME-25 — транзакция ушла, пользователь получил ошибку

`routers/sign_tools.py` шлёт POST в Horizon через
`http_session_manager.get_web_request`; `other/web_tools.py` держит
`DEFAULT_TIMEOUT = 10`, а при `asyncio.TimeoutError` возвращает
`WebResponse(status=408, data="Request timed out")` без заголовков. Для
транзакции `442bf3d8…` Horizon не успел за 10 с (тяжёлая транзакция /
перегрузка), транзакция прошла, а сайт показал «Failed to send. Received
unexpected response format from Horizon».

### 2. EURMTL_ME-24 — ZeroDivisionError в /lab/build_xdr

`get_pool_data()` (`services/stellar_client.py`) при любом сбое (таймаут,
404, исключение) молча возвращает заглушку `total_shares=0, reserves 0/0,
LiquidityPoolAsset=None`. `stellar_build_xdr` делит на неё
(`share_ratio = amount / total_shares`) → необработанное исключение → 500.
Пул `49a4…42d9` существует (Horizon: total_shares 48045.35), заглушка —
следствие сбоя запроса. Та же заглушка в `liquidity_pool_deposit` при
min/max price = 0 молча подставляет price=1.0.

## Решения владельца (2026-12-07)

1. Таймауты: POST 30 с; при таймауте GET статуса 10 с; если 404 —
   повторный POST 30 с.
2. Локальный двойник Horizon в тестах отправки разрешён (настоящий
   aiohttp-сервер на localhost, приём как у `d2_stand`). Таймауты —
   параметры, тест идёт ~2 с, без «флажка» и без ожидания 30 с.
3. Медленный тест soroban (9 с реального `sleep`) — параметризовать
   интервал опроса в этом же плане, не маркером `slow`.

## Изменения

Ошибка 1:

- `other/web_tools.py` — `get_web_request(..., timeout=None)`: таймаут
  запроса, по умолчанию `DEFAULT_TIMEOUT` как раньше.
- `services/transaction_submit.py` (новый) — `submit_transaction(envelope,
  horizon_url=HORIZON_URL, timeouts=SubmitTimeouts(post=30, status=10))`:
  POST; при 408 → GET `/transactions/{hash}` (hash локально из envelope,
  `hash_hex()`); найдена → результат из леджера; 404 → повторный POST того
  же XDR; при `tx_bad_seq` — ещё раз GET по hash (уже в леджере или
  настоящий конфликт последовательности решает леджер). Итог по данным
  ответа (`successful`, `extras.result_codes`), не только по коду.
  Состояния: `sent` (принята; `successful` True/False), `failed` (не
  отправлена / отклонена / ошибка сети, `reason` с кодами,
  `submitted` — попала в леджер невыполненной), `unknown` (отправлена,
  подтверждения нет). Разбор ответа — чистая функция от `WebResponse`.
- `routers/sign_tools.py` — инлайн-блок отправки заменён на вызов
  `submit_transaction` + flash по состоянию: принятая — зелёным, «Sent, but
  the transaction failed», «Sent to Horizon, but no confirmation within
  the timeout … Check the status later» со ссылкой на hash, «Failed to send.
  <коды>»; «Details of failed operation» (декод невыполненной операции)
  сохранён.

Ошибка 2:

- `services/stellar_client.py` — `PoolDataUnavailableError`,
  `pool_data_usable()` и `get_pool_data_or_fail(pool_id)`: заглушка
  (`LiquidityPoolAsset is None` или `total_shares == 0`) → исключение с
  текстом про пул; применяется в трёх pool-ветках `stellar_build_xdr`.
  `get_pool_data` не меняется — декодер (`xdr_parser`) полагается на
  заглушку.
- `routers/laboratory.py` — `cmd_build_xdr` ловит `PoolDataUnavailableError`
  → 400 `{"error": …}`; прочие ошибки билдера остаются 500.
- `templates/llm.txt` — строка про новый 400 в «Validation and error
  responses» (публичный контракт эндпоинта меняется — docs синхронно).

Тесты:

- `tests/fixtures/horizon.py` — двойник Horizon получает
  `POST /transactions`, `GET /transactions/{hash}` и сценарий
  (`submit_script`: задержка/статус/тело на каждый POST по порядку;
  `transactions`: hash → ресурс с `visible_after_submits`; `submit_calls`:
  принятые XDR). Фикстура `mock_horizon` была объявлена `@pytest.fixture`
  вместо `@pytest_asyncio.fixture` и нигде не использовалась (strict mode
  отдавал async_generator) — исправлено.
- `tests/services/test_transaction_submit.py` (новый) — разборщик на
  реальных `WebResponse` (без сети); цепочка POST→GET→POST на двойнике с
  таймаутами 0,2 с и реальным `TransactionEnvelope` (подпись случайным
  keypair): найдена в леджере → `sent`; 404 → повторный POST 200 → `sent`;
  404 → повторный POST `tx_bad_seq` → GET нашёл → `sent`; 400 с кодами →
  `failed` с индексом операции; оба POST висят → `unknown`; недоступный
  Horizon → `failed`. Autouse-фикстура `fresh_http_session` закрывает сессию
  `http_session_manager` до и после теста: у каждого теста свой loop, сессия
  из чужого loop даёт «Event loop is closed».
- `tests/services/test_stellar_client.py` — `pool_data_usable` на реальных
  данных (заглушка и данные пула `49a4…`), без сети.
- `tests/live/test_lab_horizon_live.py` — живой тест (только GET): withdraw с
  несуществующим pool id → 400 с текстом про пул.
- `other/stellar_soroban.py`, `tests/services/test_stellar_soroban.py` —
  параметры `poll_attempts` / `poll_interval_seconds` у
  `submit_signed_transaction`; в тестах с опросом интервал 0.

## Не делаем

- Router-уровень `?send` без подмен не тестируем: `get_transaction_details`
  идёт в Grist за пользователями; тестируется сервис, роутер тонкий.
- `get_pool_data` не переводим на исключения (2 вызова в `xdr_parser`).
- Опечатку в `get_pool_data` (`asset_b` строится по `asset_a_parts`) не
  трогаем — вне scope, отмечено владельцу.
- Таймаут прокси перед сайтом неизвестен: худший случай страницы ~70 с.
- `HTTPSessionManager.get_session` не проверяет, жив ли loop сессии: в проде
  один loop, в тестах лечится фикстурой; проверка в коде — только по решению
  владельца.

## Проверка (2026-12-07)

- `pytest tests` целиком: **1134 passed, 9 skipped за 86,9 с** (до правок:
  1118 / 8 за 97,9 с — +16 тестов и −11 с за счёт убранных sleep в
  soroban-тестах). Самый медленный тест набора теперь 1,56 с (было 9,06 с).
- `tests/services/test_transaction_submit.py` — 15 passed за 2,3 с.
- `RUN_LIVE_TESTS=1 pytest tests/live/test_lab_horizon_live.py -k unknown_pool`
  — passed против живого Horizon (несуществующий пул → 400 с именем пула).
- `tests/services/test_stellar_soroban.py` — 13 passed за 0,04 с (было ~13 с).
- `just check-changed` — passed; `just lint` — passed; `just fmt-check` — 135
  files already formatted; `just types` (pyright) — 0 errors; `just arch-test`
  — passed.
- Прод-верификация после деплоя: отправка через `sign_tools/<hash>?send` при
  медленном Horizon должна давать «Successfully sent» (по hash из леджера)
  либо «Sent to Horizon, but no confirmation…» со ссылкой — не «unexpected
  response format»; `POST /lab/build_xdr` с неизвестным пулом — 400, не 500.
  GlitchTip: EURMTL_ME-25 и EURMTL_ME-24 не должны повторяться.
