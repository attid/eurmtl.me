# 2026-12-24 — Центральная настройка адреса Horizon (`config.horizon_url`)

## Контекст

Адрес Horizon был прописан литералом в 31 месте шести файлов и двумя локальными
константами (`services/transaction_submit.py`, `other/grist_tools.py`).
`stellar_build_xdr` грузил аккаунт синхронным `Server`, блокируя event loop; из-за
захардкоженного адреса и синхронного вызова локальный эмулятор Horizon к нему не
подключить — тесты сборки XDR подменяли `stellar_sdk.Server.load_account`.

Решение владельца (2026-12-24): центральная настройка в `other/config_reader.py`,
заменить все литералы, в `stellar_build_xdr` уйти от синхронного клиента. Повод —
тесты `fee_stroops` / `valid_until`
(план `2026-12-24-lab-build-xdr-fee-and-valid-until.md`).

## Изменения

1. [x] `other/config_reader.py` — `horizon_url: str = "https://horizon.stellar.org"`:
   дефолт в коде, ENV не заполняется, прод на дефолте (как `crowdfunding_rpc_url`).
2. [x] `services/stellar_client.py` — 13 мест → `config.horizon_url`;
   `stellar_build_xdr` — `ServerAsync` + `AiohttpClient` вместо синхронного `Server`.
3. [x] `routers/laboratory.py` — 9 мест.
4. [x] `routers/cup.py` — 5 мест.
5. [x] `routers/rely.py` — 1 место.
6. [x] `services/transaction_submit.py` — убрать `HORIZON_URL`; дефолт параметра
   читается из настройки в момент вызова.
7. [x] `other/grist_tools.py` — убрать `HORIZON_URL`, 2 места.
8. [x] `tests/fixtures/horizon.py` — `horizon_test_server` на время теста переключает
   `config.horizon_url` на локальный сервер и возвращает назад.
9. [x] `tests/services/test_stellar_client.py`, `tests/routers/test_laboratory.py` —
   8 существующих тестов сборки XDR освобождены от подмены
   `stellar_sdk.Server.load_account` (реальный запрос на локальный эмулятор);
   3 новых теста на `fee_stroops` / `valid_until` / дефолты.

Настройка читается в момент вызова, а не при импорте — иначе fixture не сможет
переключить адрес.

Не трогаем: браузерный JS в `templates/tabler_laboratory.html`, `templates/uri.html`,
`templates/tabler_sign_sign.html` (Horizon вызывает браузер пользователя),
`templates/stellar.toml` (закомментированная строка), живой смок
`tests/routers/test_sign_tools_published.py`, `tests/test_extract_sources.py`
(адрес как тестовые данные).

## Подмены

Новых подмен нет. `config.horizon_url` в fixture меняет только адрес запроса:
клиент, SDK и разбор ответа настоящие. Существующие моки `get_pool_data` /
`pay_divs` / `stellar_copy_multi_sign` в тестах сборки XDR остаются — им нужен
отдельный эмулятор пулов и дивидендов, вне объёма.

## Риски и замечания

- Синхронные `Server` в `routers/cup.py` (5), `routers/laboratory.py` (7),
  `services/stellar_client.py` (`create_sep7_auth_transaction`) остаются
  синхронными — меняется только источник адреса.
- `submit_transaction(horizon_url=None)`: дефолт `None` разрешается в настройку;
  явные вызовы с адресом не меняются.
- `stellar_build_xdr` больше не блокирует event loop на время загрузки аккаунта.

## Верификация

- Остаток литерала в исходниках после замены — единственное место, дефолт настройки:
  `rg "horizon\.stellar\.org|HORIZON_URL" --glob '*.py' --glob '!tests/**'` →
  `other/config_reader.py:66`.
- RED: `HTTPS_PROXY=http://127.0.0.1:9 uv run --extra dev pytest tests/services/test_stellar_client.py tests/routers/test_laboratory.py -k "TestBuildXdr or builds_real" -q --no-cov`
  до правки исходников — 11 errors (`'Settings' object has no attribute 'horizon_url'`
  в fixture; сеть закрыта прокси-заглушкой).
- GREEN: та же команда после правки — 11 passed.
- Тесты затронутых модулей (`test_cup`, `test_rely`, `test_grist`, `test_index`,
  `test_laboratory`, `test_stellar_client`, `test_stellar_client_async`,
  `test_transaction_submit`, `test_extract_sources`): 216 passed.
- `just check-changed`: passed (format + lint, 10 файлов).
- `just arch-test`: passed.
- `just types`: 0 errors.
- `just test-fast` (весь набор): 1251 passed, 29 skipped (live по умолчанию), 119 с.
