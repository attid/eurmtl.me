# 2026-12-13 — пиксель Метрики на страницах с ключами: отдавать адрес страницы

Статус: **реализовано, проверки зелёные, закоммичено** (решение владельца в
чате 2026-12-13: «пока починим пиксель», «всегда делаем прямо в мастер»).
Push и обновление образа на проде — отдельные шаги с согласием владельца.

## Проблема

Страницы с полями секретных ключей (`/lab`, `/sealedbox`, `/addr`,
`/sign_tools/<hash>`) с 2026-08-13 не грузят JS-счётчик Метрики и оставляют
только пиксель `<img src="https://mc.yandex.ru/watch/95900394">` (решение
`2026-08-13-sensitive-page-analytics.md`, коммит `8879257`). Это правильно и
не меняется.

Пиксель — обычная картинка вне `<noscript>`, он срабатывает при каждой загрузке
страницы. Но без JS Метрика берёт адрес страницы из заголовка `Referer`, а сайт
не отдаёт `Referrer-Policy` (проверено curl 2026-12-13 на `/`, `/lab`,
`/sealedbox` — заголовка нет). При политике браузера по умолчанию
(`strict-origin-when-cross-origin`) чужому домену `mc.yandex.ru` передаётся
только origin `https://eurmtl.me/`, без пути. В выгрузке Метрики за октябрь–
декабрь 2026 нет ни одного просмотра этих четырёх страниц по их адресу.

Численно версию «все эти просмотры оседают на главной» подтвердить не удалось:
в access.log за 01–28.10 у `/lab` 936 загрузок всеми клиентами (User-Agent в
логе нет, ботов не отделить), а у главной в Метрике 544 просмотров.

## Изменения

- `templates/tabler_laboratory.html`, `templates/tabler_sealedbox.html`,
  `templates/tabler_addr.html`, `templates/tabler_sign_sign.html` — у `<img>`
  пикселя добавлен `referrerpolicy="no-referrer-when-downgrade"`: браузер
  передаёт Метрике полный адрес страницы (путь и query, без фрагмента).
  Сторонний JS на этих страницах не появляется.
- `tests/routers/test_laboratory.py`, `tests/routers/test_index.py`,
  `tests/routers/test_sign_tools.py` — константа `YANDEX_METRICA_PIXEL_TAG` и
  проверка пикселя с атрибутом в существующих тестах этих страниц.

## Не делаем

- Не добавляем JS-счётчик на страницы с ключами.
- Не задаём `Referrer-Policy` для всего документа: он раскрыл бы адрес страницы
  всем внешним ссылкам, атрибут на картинке — точечная правка.
- Не трогаем `<noscript>`-пиксель в `tabler_base.html` и `index.html`.
- Не выносим строку пикселя в общий include: сохраняем текущий шаблонный
  паттерн.

## Проверка (2026-12-13)

- Тест значимый: до правки шаблонов четыре теста упали ровно на новой проверке
  `YANDEX_METRICA_PIXEL_TAG in body` (4 failed), после правки — проходят.
- `uv run --extra dev pytest tests/routers/test_index.py
  tests/routers/test_laboratory.py tests/routers/test_sign_tools.py -q
  --no-cov` — **121 passed**.
- `ruff format --check` по трём файлам тестов — already formatted;
  `ruff check` — All checks passed; `git diff --check` — чисто.
- Не входило в согласованный объём и не запускалось: `just lint`, `just types`,
  `just test`, `just arch-test`, `just check-changed`.
- `tests/routers/test_sign_tools.py::test_sign_tools_show_transaction` —
  существующий тест с подменой `TransactionService`; добавлена одна строка
  проверки, новых подмен нет. Перевод на живую проверку не дешёвый: нужна
  реальная транзакция в хранилище.
- Прод-верификация после обновления образа: в HTML `/lab`, `/sealedbox`,
  `/addr`, `/sign_tools/<hash>` — атрибут у картинки; через несколько дней в
  Метрике появляются просмотры этих URL.
