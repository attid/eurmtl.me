# Разбор Soroban-операций: тесты на реальных объектах SDK и починка вывода

Согласовано 23 декабря 2026 (чат треда): «давай переведем», затем «чини» —
чинить всё найденное при переводе.

## Решение владельца

1. Повод: тесты `tests/services/test_xdr_parser.py` строили объекты SDK через
   `SimpleNamespace`, повторяя внутреннюю форму SDK, и падали при любом её
   изменении. Владелец решил перевести их на реальные объекты `stellar_sdk.xdr`.
2. На реальных объектах вскрылись дефекты `services/xdr_parser.py`, которые
   заглушки скрывали:
   - булевы аргументы вызова контракта печатались как `Void` (и `True`, и
     `False`), настоящий `Void` — как неизвестный тип: код считал Void типом
     `0`, а в SDK `0` — Bool, `1` — Void;
   - `create_contract_v2` и загрузка WASM не выводили ничего: код искал ветку
     `install_contract_code`, которой в SDK нет (ветка `wasm`), ветки
     `create_contract_v2` в коде не было;
   - `create_contract` выводил `Contract ID Preimage: Void` и
     `Executable Type: 0`.
3. Чинится всё найденное; вывод для `create_contract` — развёрнуто (тип
   преимиджа: адрес и salt либо актив; тип и хеш исполняемого файла), выбор
   формы за агентом, владельцу показан в отчёте.
4. Следующим решением в чате: добавить разбор `i32`, `u64`, `i64`, `timepoint`,
   `duration`, `u256`, `i256` и `map` в `decode_scval` — «давай»; salt остаётся
   hex-строкой — «нет».

## Файлы

1. `services/xdr_parser.py`:
   - `decode_scval`: проверка Void по типу `1`; разбор `i32`, `u64`, `i64`,
     `timepoint` и `duration` (секунды), `u256`/`i256` из четырёх 64-битных
     частей, `map` как `{ключ: значение, …}`, пустой — `{}`;
   - `decode_invoke_host_function`: ветки `invoke_contract`,
     `create_contract_v2` (с аргументами конструктора), `create_contract`,
     `wasm` (SHA-256 от байт кода);
   - помощники `_sc_address_to_string`, `_sc_address_to_link`,
     `_render_contract_id_preimage`, `_render_contract_executable`,
     `_render_create_contract`; `_render_call_argument` использует
     `_sc_address_to_link`.
2. `tests/services/test_xdr_parser.py` — шесть тестов переведены с
   `SimpleNamespace` на реальные `SCVal`, `SCAddress`, `InvokeContractArgs`,
   `HostFunction`, `SorobanAuthorizedInvocation`, `SorobanAuthorizationEntry`
   (помощники `_contract_address`, `_invoke_contract`, `_authorized_invocation`,
   `_transfer_args`, `_invoke_host_function_op`); добавлен тест на реальной
   транзакции mainnet.
3. `tests/fixtures/xdr/create_contract_v2_craft_factory.xdr` — транзакция из
   примера владельца (`sign_tools/bd1cea34…`), одна операция
   `createContractV2`.

## Не входит

- Фейки репозитория и `patch`/`AsyncMock` для Horizon и RPC в том же файле —
  не объекты SDK, остались как были (в трёх переведённых тестах — прежние
  подмены `read_token_contract_display_name`, новых подмен нет).
- Salt преимиджа выводится hex-строкой — так решено владельцем.

## Проверки

- `just fmt`, `just lint`, `just types`, `just arch-test`, полный `just test`.

## Верификация

Сделано 23 декабря 2026.

- `services/xdr_parser.py`: Void по типу 1; ветки `invoke_contract` /
  `create_contract_v2` / `create_contract` / `wasm`; вывод `create_contract`
  развёрнуто: `Contract ID Preimage: from address <ссылка> (salt: <hex>)` или
  `from asset CODE:ISSUER`, `Executable: WASM <hash>` / `Stellar Asset`.
  Транзакция из примера владельца (фикстура `create_contract_v2_craft_factory.xdr`)
  разбирается в четыре строки — заголовок, преимидж, исполняемый файл, аргументы
  конструктора; до правки не выводилось ничего.
- Тесты: шесть переведены на реальные объекты SDK, добавлен тест на транзакции
  из примера; в файле 51 тест (было 50). `SimpleNamespace` остался только в
  фейках репозитория.
- `just fmt`, `just lint`, `just types`, `just arch-test` — чисто; полный
  `just test` — 1236 passed, 29 skipped (111 с).
- Добавлено по решению 4: `decode_scval` разбирает `i32`, `u64`, `i64`,
  `timepoint`, `duration`, `u256`, `i256`, `map`; тесты расширены (в файле
  52 теста). После этого `just fmt`, `just lint`, `just types`, `just arch-test`
  — чисто, полный `just test` — 1237 passed, 29 skipped (113 с).
- Не проверялось: страница sign_tools в браузере с новым выводом.
