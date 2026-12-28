# Статус опубликованной транзакции

Для publish_state[0] == 1 показать баннер с временем UTC и Explorer, скрыть анализ, подписывание и Alert me, вывести нейтральный Max time. Сохранить веса и список подписантов. Остальные состояния оставить без изменений.

Файлы — templates/{tabler_sign_sign,sign_analysis,tabler_sign_add}.html, static/js/sign_tools.js, tests/routers/test_sign_tools_published.py.

Проверки — локальные тесты модуля без live, node --check и git diff --check.

Реализовано. Три локальных сценария прошли, live исключён. Для отдельного модуля использован --no-cov (при первом запуске покрытие проекта 18,97% при пороге 30%). node --check и git diff --check прошли.
