# Лаборатория: убрать выделение «быстрых» операций в каталоге

Согласовано 23 декабря 2026 (чат треда).

## Решение владельца

1. Повод: синие кнопки `Payment`, `Swap · Send exact`, `Change Trust` в каталоге
   операций читаются как ссылки или ошибка, на них жалуются; порядок кнопок
   после перестановки «быстрых» в начало непонятен — владелец добавлял
   операции в порядке групп, так и должно остаться.
2. Убираем атрибут `data-quick` и все его стили: синий цвет, подсветку рамки и
   `order: -1`. Кнопки встают в порядке групп из `templates/tabler_laboratory.html`.

## Файлы

1. `static/css/laboratory.css` — удалить правило
   `#operation-all .lab-choice[data-quick]`.
2. `static/css/dark-theme.css` — убрать селектор
   `#operation-all .lab-choice[data-quick]` из раздела 5.
3. `templates/tabler_laboratory.html` — убрать `data-quick` из кнопок каталога;
   версия `laboratory.css?20261223`.
4. `templates/tabler_base.html` — версия `dark-theme.css?20261223`.

## Не входит

- Состав и порядок групп каталога, `static/js/lab_editor.js` — не меняются.

## Проверки

- `just fmt`, `just lint`, `just types`, `just arch-test`; полный `just test`
  прогоняется один раз вместе с планом `2026-12-23-stellar-sdk-upgrade.md`
  (те же шаблоны и окружение).

## Верификация

Сделано 23 декабря 2026.

- `static/css/laboratory.css` — правило `[data-quick]` удалено;
  `static/css/dark-theme.css` — селектор убран из раздела 5;
  `templates/tabler_laboratory.html` — атрибут `data-quick` удалён, `laboratory.css?20261223`;
  `templates/tabler_base.html` — `dark-theme.css?20261223`.
- В браузере визуально не проверялось: по коду кнопки каталога встают в порядке групп
  (Payments → Trading → Account → Pools → Other), цветовых отличий между ними нет.
- `just fmt`, `just lint`, `just types`, `just arch-test` — чисто; полный `just test` —
  1235 passed, 29 skipped (общий прогон с планом `2026-12-23-stellar-sdk-upgrade.md`).
