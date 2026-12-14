# Статус моей подписи в sign_tools

Согласовано 13 декабря 2026. Плашка не кликабельная, человечек в таблице подписантов остаётся.

1. В services/transaction_service.py считать статус моей подписи в get_transaction_details по ключам пользователя среди подписантов (EURMTL_users по telegram_id или t_signers.tg_id): pending — мой ключ без подписи ещё нужен, signed — все мои ключи подписали, optional — не подписал, но вес уже набран, not_signer — моих ключей нет среди подписантов. Для нескольких ключей показывать, сколько подписано и какой ключ ещё ждём.
2. В templates/tabler_sign_sign.html показывать плашку в начале карточки Signature weight только для залогиненных и не для опубликованных транзакций. После моей подписи кнопка Sign transaction второстепенна, но остаётся доступной для другого ключа. В static/css/sign_tools.css — стили плашки, cache-busting.
3. Страница /sign_all: чекбокс «Awaiting my signature», бейдж статуса у названия транзакции (кроме not_signer и отправленных/отменённых). Файлы — templates/tabler_sign_all.html, static/css/sign_all.css, routers/sign_tools.py, services/transaction_service.py, tests/routers/test_sign_all.py.
4. infrastructure/repositories/transaction_repository.py (согласовано в чате после списка файлов): get_signers_by_tg_id — все ключи пользователя по tg_id; в search_transactions предфильтр awaiting_keys — транзакции, где мой ключ есть в снимке подписантов, state не Sent/Cancelled. Точный статус и разрезка страниц — в сервисе.
5. Проверки — новый tests/routers/test_sign_tools_status.py и tests/routers/test_sign_all.py без моков на реальных строках, профильные pytest с RUN_LIVE_TESTS=1, just check-changed, just types, just arch-test, локальный Chromium на 1280 и 375 px. Без отправки транзакций.

## Итог

- Страница подписания: плашка pending (warning), signed (success), optional (info), not_signer (secondary). Строка «Waiting for … · вес» выводится только при двух и более ключах — для одного ключа достаточно «Your weight». Кнопка Sign transaction первична, пока вес не набран и я не подписал; после моей подписи второстепенна. Ключи пользователя на этой странице определяются по уже загруженным подписантам (Grist или t_signers), без дополнительного запроса.
- Список /sign_all: бейдж у названия для pending, signed и optional; фильтр «Awaiting my signature» оставляет только pending, предфильтр в SQL по подстроке ключа в снимке подписантов. Для отправленных (state 2) и отменённых (state 3) бейдж не показывается.
- RUN_LIVE_TESTS=1, полный набор: 1169 passed, 1 skipped. Новые тесты: 4 в test_sign_tools_status.py (цепочка pending → optional → signed, второстепенность кнопки при 3/10, not_signer, два ключа) и 2 в test_sign_all.py (бейджи и фильтр через роутер; разрезка страниц и статусы через сервис). В существующий тест пагинации добавлен параметр awaiting=on.
- just check-changed, just types, just arch-test прошли.
- Локальный Quart на SQLite с пятью сидированными транзакциями, Chromium 1280 и 375 px: все пять состояний на странице подписания, бейджи и фильтр в списке (два pending из пяти), чекбоксы фильтра в столбик на мобильной ширине, горизонтального переполнения нет. Транзакции не отправлялись.
- Дополнение по решению владельца: на отправленной транзакции (Published / Transaction failed) кнопка Sign transaction возвращена — подпись можно добавить через бот, SEP-07, вставку XDR или приватный ключ; Send to Stellar там по-прежнему нет. Проверено локально на строке с реальным mainnet-хешем: Horizon вернул Published, кнопка открыла модал, на 375 px переполнения нет.
- Отправленная ветка недостижима в pytest без подмен: check_publish_state идёт через http_session_manager, который в тестах падает с «Event loop is closed» и отдаёт (0, Unknown).
