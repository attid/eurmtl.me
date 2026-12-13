# Платежи в Lab

Согласовано 13 декабря 2026.

1. Подключить static/js/lab_payments.js из templates/tabler_laboratory.html. В static/js/main.js сохранить общую сборку, клонирование и импорт. Обновить Payment, Payment with Trust, Create Account и обе карточки Claimable Balance.
2. В routers/laboratory.py добавить опциональный формат /lab/claimable_balances/<account_id>?format=list. Список содержит id, amount и asset. Старый формат остаётся для других клиентов.
3. Показывать второй адрес по кнопке, разделить абсолютное время UTC и относительные секунды. При импорте преобразовывать Unix-время обратно в ISO UTC.
4. Проверки — tests/routers/test_laboratory.py, tests/live/test_lab_horizon_live.py с чтением Horizon, node --check, just check-changed, just arch-test, локальный Chromium с клонированием, сборкой и импортом XDR. Без отправки.

## Результат

Реализованы все пять карточек. При импорте Payment with Trust отображается в виде трёх операций из XDR. Формат list сохраняет полные ID и отдельные записи при одинаковых суммах. Для ручного ввода и импорта ID дополнительное чтение Horizon не выполняется.

- 113 тестов прошли с RUN_LIVE_TESTS=1. Проверены флаги до и после платежа, два получателя и ID с ведущими нулями.
- node --check для main.js и lab_payments.js, just check-changed и just arch-test прошли.
- Chromium на локальном Quart с чтением Horizon. Проверены выбор по Source на ширинах 1280, 375 и 320 px, клонирование, удаление второго получателя, абсолютная дата и относительное время, сборка, импорт и повторная сборка. Транзакции не отправлялись.
