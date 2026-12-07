# 2026-12-07 — check_asset: нативный XLM не проверять через Horizon /assets

Статус: **реализовано, проверки зелёные, закоммичено** (решение владельца
в чате 2026-12-07: «давай полный с тестом»).

## Проблема

На странице `sign_tools/<hash>` кнопка «Decode to Text» (`GET /decode/<hash>`)
для транзакции `442bf3d8…b38c` перед операцией 2 (`PathPaymentStrictReceive`,
продажа XLM → USDC) показывает красное `Asset XLM not exist !`, хотя XLM —
нативный ассет и транзакция корректна.

Причина — `services/stellar_client.py`, `check_asset()`: URL собирается как
`https://horizon.stellar.org/assets?asset_code={asset.code}&asset_issuer={asset.issuer}`.
Для нативного ассета `asset.issuer is None`, в URL уходит литеральная строка
`None`, Horizon отвечает **400** `"None is not a valid asset issuer"`
(проверено curl-ом 2026-12-07), `response.status != 200` → функция возвращает
`<div style="color: red;">Asset XLM not exist ! </div>`.

Дополнительно: эндпоинт Horizon `/assets` листит только выпущенные
credit-ассеты, нативного XLM там нет по определению — ходить в него для
нативного ассета некорректно в принципе.

Вызовы `check_asset` — `services/xdr_parser.py:1034, 1097, 1193, 1195, 1263,
1265, 1308, 1310, 1320, 1322` (change_trust, manage_offer, path payment,
payment): любой из них с нативным ассетом даёт ту же ложную ошибку.

## Изменения

- `services/stellar_client.py` — в начале `check_asset()` добавить выход для
  нативного ассета: `if asset.is_native(): return ""` (до сборки URL и
  сетевого запроса).
- `tests/services/test_stellar_client_async.py` — новый тест
  `test_check_asset_native`: `assert await check_asset(Asset.native()) == ""`.
  Живая проверка реального кода, без моков и подмен: до фикса тест падает
  (реальный запрос в Horizon с `asset_issuer=None` → 400 → «not exist»),
  после — проходит без сети.
- `tests/services/test_stellar_client_async.py`, существующий
  `test_check_asset_and_fund_signers` — аргументы `check_asset` переведены с
  `MagicMock(code=…, issuer=…)` на реальные `Asset("USD", issuer)` /
  `Asset("EUR", issuer)`: у `MagicMock` `is_native()` truthy, и новый выход
  ломал тест. Подмена HTTP/Grist в нём — прежняя, не новая; перевод всего
  теста на живые проверки не дешёвый (Grist) и вне scope.

## Не делаем

- Не меняем построение URL для не-нативных ассетов и не добавляем иных
  защит/валидаций.
- Не трогаем `services/xdr_parser.py`: точечный фикс в `check_asset` закрывает
  все 10 точек вызова.
- Не чистим кэш: результат `check_asset` кэшируется на 900 с
  (`@async_cache_with_ttl`), поэтому на проде после деплоя ложная надпись на
  уже закэшированных декодах может держаться до 15 минут.

## Проверка (2026-12-07)

- Тест значимый: на исходном `check_asset` (stash фикса) `test_check_asset_native`
  падает ровно с прод-симптомом `'Asset XLM not exist ! </div>' == ''`; с фиксом — проходит.
- `uv run --extra dev pytest tests/services/test_stellar_client_async.py -q` — **18 passed**.
- `just check-changed` — passed (format + lint по 4 изменённым .py, включая 2 файла чужой задачи в рабочем дереве: `routers/mcp.py`, `tests/routers/test_mcp_publish.py`).
- `just lint` — All checks passed; `just fmt-check` — 133 files already formatted;
  `just types` (pyright) — 0 errors.
- Не входило в согласованный объём и не запускалось: `just test-fast`, `tests/services/test_xdr_parser.py`, `just arch-test`.
- Прод-верификация после деплоя: `GET https://eurmtl.me/decode/442bf3d828bb1270bc081ae73cc4887ab3a46e66db98fffc6ddedfa4c548b38c`
  — строка `Asset XLM not exist !` должна исчезнуть (с учётом кэша до 15 минут).
