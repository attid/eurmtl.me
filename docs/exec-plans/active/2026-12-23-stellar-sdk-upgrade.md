# Обновление Stellar SDK: браузерный бандл 13.3.0 и Python 17.1.0

Согласовано 23 декабря 2026 (чат треда).

## Решение владельца

1. Повод: на странице `sign_tools` «не работают транзакции», пример —
   `sign_tools/bd1cea34…`. В транзакции одна операция `InvokeHostFunction` →
   `createContractV2` (тип host-функции 3, протокол 23). Python-SDK 12.3.0 её
   разбирает; браузерный `static/js/stellar-sdk.min.js` (файл от 18.08.2024)
   на ней падает: `XDR Read Error: unknown HostFunctionType member for value 3`.
2. Обновляем браузерный бандл до 13.3.0 (свежая на npm) и проставляем версию
   в подключениях.
3. Python `stellar-sdk` поднимаем с 12.3.0 до 17.1.0 (свежая на PyPI).

## Файлы

1. `static/js/stellar-sdk.min.js` — замена на `stellar-sdk@13.3.0`
   `dist/stellar-sdk.min.js`; `static/js/stellar-sdk.min.js.LICENSE.txt` —
   текст лицензии, на который ссылается баннер бандла (раньше рядом не лежал).
2. Семь шаблонов — версия `?20261223` в
   `<script src="/static/js/stellar-sdk.min.js">`: `templates/d2_tx_modal.html`,
   `templates/d2_tx_modal_buttonless.html`, `templates/tabler_addr.html`,
   `templates/tabler_laboratory.html`, `templates/tabler_sealedbox.html`,
   `templates/tabler_sign_add.html`, `templates/tabler_sign_sign.html`.
   `tests/routers/test_index.py:148` проверяет подстроку `/static/js/stellar-sdk.min.js` —
   версию переживёт.
3. `uv.lock` — `stellar-sdk` 17.1.0 (`uv lock --upgrade-package stellar-sdk`);
   `pyproject.toml` не меняется (зависимость без пина).
4. Код проекта — правки под 17.1.0 (по результату `just test`):
   - `services/xdr_parser.py` — помощник `_contract_id_bytes`: `SCAddress.contract_id`
     теперь `ContractID(Hash)` вместо `Hash` (4 места);
   - `tests/services/test_crowdfunding_contract.py` — та же форма `contract_id`, 2 места;
   - `tests/services/test_stellar_soroban.py` — `SorobanResources.read_bytes` →
     `disk_read_bytes`;
   - `tests/services/test_xdr_parser.py` — заглушки `SimpleNamespace` приведены к новой
     форме SDK, 8 мест.

## Не входит

- `templates/generate.html`, `templates/uri.html`, `templates/bsn.html` —
  подключают CDN `stellar-sdk/10.4.1`, не меняются.
- Версии «17» для JS-SDK не существует: на npm свежая 13.3.0.

## Проверки

- Бандл: разбор примера XDR локальным бандлом в Node до и после.
- `just fmt`, `just lint`, `just types`, `just arch-test`, полный `just test`.

## Верификация

Сделано 23 декабря 2026.

- Бандл: `static/js/stellar-sdk.min.js` — `stellar-sdk@13.3.0` (923 458 байт, совпадает
  с npm; строка версии 13.3.0 есть в бандле), рядом `stellar-sdk.min.js.LICENSE.txt`.
  Старый бандл на примере XDR падал `XDR Read Error: unknown HostFunctionType member
  for value 3`; новый разбирает (`invokeHostFunction`), подписывает и возвращает тот же
  XDR через `toEnvelope().toXDR().toString('base64')`. В Node проверены все вызовы SDK,
  которые делают шаблоны с локальным бандлом: `TransactionBuilder.fromXDR`, `Transaction`,
  `Horizon.Server` (`loadAccount`, `submitTransaction`), `Keypair`, `StrKey`, `Networks`,
  `Operation.manageData`.
- Python: `uv.lock` — stellar-sdk 17.1.0, `toml` ушёл из зависимостей. Пример XDR
  разбирается и собирается обратно без отличий.
- Первый прогон после обновления: 9 падений — `ContractID` без `.hash` (в проде на
  sign_tools вместо «Contract call:» рендерилось `<error parsing HostFunction>`),
  `read_bytes` → `disk_read_bytes`, заглушки в тестах. После правок — зелёные.
- `just fmt`, `just lint`, `just types`, `just arch-test` — чисто. Полный `just test` —
  1235 passed, 29 skipped (154 с). После форматирования затронутых тестовых файлов они
  прогнаны повторно (`test_xdr_parser`, `test_crowdfunding_contract`, `test_stellar_soroban`,
  `test_laboratory`, `test_index`, `test_sign_all`) — 227 passed.
- Не проверялось: страница в настоящем браузере после замены бандла.
