# 2026-12-07 — Horizon: таймаут отправки транзакции и деление на ноль в build_xdr

Статус: **реализовано, проверки зелёные; два коммита + уточнение причины
EURMTL_ME-24 третьим** (решения владельца в чате 2026-12-07).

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

`get_pool_data()` (`services/stellar_client.py`) при любом сбое молча
возвращает заглушку `total_shares=0, reserves 0/0, LiquidityPoolAsset=None`;
`stellar_build_xdr` делит на неё → 500.

**Причина (уточнено после разбора 5.1; изначально ошибочно списано на
медленный Horizon):** `get_pool_data` падал **детерминированно для каждого
пула, где XLM — первый актив**. Horizon отдаёт `"asset": "native"`, код делал
`Asset("native", None)` → `AssetIssuerInvalidError` → заглушка. Проверено на
50 свежих пулах Horizon: у 11 XLM первый — все 11 дают заглушку; пул из двух
кредитных активов разбирается верно. Второй дефект — опечатка (`asset_b`
строился по `asset_a_parts`) — латентен, проявился бы после первого фикса.

Следствия для XLM-пулов: withdraw с нулевыми минимумами → деление на ноль
(собственно EURMTL_ME-24); deposit с нулевыми ценами → молча `price=1.0`;
trustline не строился; в декодере (`xdr_parser.py`) пропускалось
моделирование балансов по операциям пула.

Почему тесты не видели: единственный тест самого `get_pool_data` — путь
ошибки (заглушка); единственный тест pool-операций билдера собирает
`LiquidityPoolAsset` руками и патчит `get_pool_data` — сломанный разбор не
выполнялся ни разу; живого теста на реальном пуле не было.

## Решения владельца (2026-12-07)

1. Таймауты: POST 30 с; при таймауте GET статуса 10 с; если 404 —
   повторный POST 30 с.
2. Локальный двойник Horizon в тестах отправки разрешён; таймауты —
   параметры, тест идёт ~2 с, без «флажка» и без ожидания 30 с.
3. Медленный тест soroban (9 с реального `sleep`) — параметризовать
   интервал опроса, не маркером `slow`.
4. Починить разбор активов в `get_pool_data` и закрыть живыми тестами на
   реальных пулах (4.1–4.3 из разбора 5.1).

## Изменения

Ошибка 1 (коммит `74478eb`):

- `other/web_tools.py` — `get_web_request(..., timeout=None)`.
- `services/transaction_submit.py` (новый) — `submit_transaction(envelope,
  horizon_url=HORIZON_URL, timeouts=SubmitTimeouts(post=30, status=10))`:
  POST; при 408 → GET `/transactions/{hash}` (hash локально из envelope);
  найдена → результат из леджера; 404 → повторный POST того же XDR; при
  `tx_bad_seq` — ещё раз GET по hash. Итог по данным ответа, не только по
  коду. Состояния: `sent` / `failed` (с кодами причины) / `unknown`.
- `routers/sign_tools.py` — блок отправки заменён на вызов + flash по
  состоянию со ссылкой на hash; детали невыполненной операции сохранены.
- `tests/fixtures/horizon.py` — двойник: `POST /transactions`,
  `GET /transactions/{hash}` со сценарием; фикстура `mock_horizon` объявлена
  `pytest_asyncio.fixture` (была `pytest.fixture`, не использовалась).
- `tests/services/test_transaction_submit.py` — разборщик на реальных
  `WebResponse`; цепочка POST→GET→POST на двойнике с таймаутами 0,2 с.
- `other/stellar_soroban.py` — `submit_signed_transaction`: `poll_attempts` /
  `poll_interval_seconds` параметрами; тесты больше не ждут 10 × 1 с.

Ошибка 2, шаг 1 (коммит `67d335a`):

- `services/stellar_client.py` — `PoolDataUnavailableError`,
  `pool_data_usable()`, `get_pool_data_or_fail()`: заглушка → ошибка с именем
  пула во всех трёх pool-ветках билдера.
- `routers/laboratory.py` — ловит → 400 `{"error": …}`.
- `templates/llm.txt` — новый 400 в описании эндпоинта.
- Тесты: предикат заглушки на реальных данных; живой тест «несуществующий
  пул → 400».

Ошибка 2, шаг 2 — причина (третий коммит):

- `services/stellar_client.py` — `_asset_from_horizon()`: `"native"` →
  `Asset.native()`, иначе `Asset(code, issuer)` из собственных частей;
  `get_pool_data` собирает `LiquidityPoolAsset` через него. Warning при сбое
  называет пул.
- `tests/live/test_lab_horizon_live.py` — живые тесты (только GET) на
  реальных пулах XLM/USDM `49a4…` и USDM/XRP `a71b…`:
  `pool_data_usable` True, первый актив верный,
  `LiquidityPoolAsset.liquidity_pool_id == pool_id` (id пула — хеш пары
  активов, совпадение доказывает правильную сборку). Плюс withdraw из
  XLM-пула с нулевыми минимумами через `/lab/build_xdr` — минимумы из
  реальных резервов. На исходном коде оба XLM-кейса падают, кредитный
  проходит — тест ловит именно этот дефект.

## Не делаем

- Router-уровень `?send` без подмен не тестируем (`get_transaction_details`
  идёт в Grist); тестируется сервис, роутер тонкий.
- `get_pool_data` не переводим на исключения (2 вызова в `xdr_parser`).
- Таймаут прокси перед сайтом неизвестен: худший случай страницы ~70 с.
- `HTTPSessionManager.get_session` не проверяет, жив ли loop сессии: в проде
  один loop, в тестах лечится фикстурой — только по решению владельца.

## Проверка (2026-12-07)

После коммитов `74478eb` + `67d335a`: `pytest tests` — **1134 passed,
9 skipped за 86,9 с** (до правок 1118 / 8 за 97,9 с; самый медленный тест
1,56 с вместо 9,06 с). `just check-changed`, `just lint`, `just fmt-check`,
`just types` (0 errors), `just arch-test` — passed.

После третьего коммита (разбор активов): см. раздел «Проверка третьего
коммита» ниже.

- Прод-верификация: отправка через `sign_tools/<hash>?send` при медленном
  Horizon — «Successfully sent» либо «Sent to Horizon, but no confirmation…»,
  не «unexpected response format»; `POST /lab/build_xdr` с неизвестным пулом
  — 400; withdraw из пула XLM/USDM с нулевыми минимумами — XDR с реальными
  минимумами, не 500. GlitchTip: EURMTL_ME-25 и EURMTL_ME-24 не повторяются.

## Проверка третьего коммита (2026-12-07)

- `pytest tests` — **1134 passed, 12 skipped за 86,7 с** (3 новых живых теста
  под гейтом).
- `RUN_LIVE_TESTS=1 pytest tests/live/test_lab_horizon_live.py` — **11 passed
  за 11 с**; на исходном `get_pool_data` (stash фикса) оба XLM-кейса падают,
  кредитный проходит — тест ловит именно этот дефект.
- `just check-changed`, `just lint`, `just fmt-check`, `just types` (0
  errors), `just arch-test` — passed.
