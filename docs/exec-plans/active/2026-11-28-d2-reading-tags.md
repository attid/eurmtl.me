# 2026-11-28 — D2: тег третьего чтения в МТЛА и RELY — `#decision`

Статус: **реализовано и закоммичено; `just check` зелёный.** ГО на план —
2026-11-28.

## Контекст

Для орг с `hash_position == "prefix"` (MTLA, RELY) сайт подставляет в первую
строку поста тег чтения: `_READING_TAG` в `routers/decision.py` —
`first_reading` / `second_reading` / `third_reading`. По реальной выгрузке
канала совета МТЛА (878 постов, 2023–2026) тега `#third_reading` нет ни разу:
третье чтение — `#done #decision` (201 пост), реже `#canceled #decision`,
`#overdue #decision`, `#done #declined #decision`. Сайт шлёт в канал тег,
которого в МТЛА нет.

Вторая сторона — импорт постов из канала (`services/d2_channel_import.py`,
`detect_reading`): знает только `first/second/third_reading`. Ручной пост
`✅ #done #decision` становится третьим чтением лишь через фолбэк «первое
свободное слотовое»: если решение приходит раньше, чем второе чтение попало в
Grist, или у вопроса свободен слот 2, оно приклеится вторым чтением.

## Решения владельца (2026-11-28)

1. Третье чтение МТЛА — `#decision`.
2. RELY — тоже `#decision` (вопрос 3.1).
3. ГО на дизайн ниже (вопрос 3.2).
4. Дополнительные теги постов (`#technical`, `#membership`,
   `#multisignature`, `#declined`) — отдельная хотелка, не здесь.

## Дизайн

- `other/orgs_config.py`: у `Org` поле `reading_tags` с дефолтом
  `("first_reading", "second_reading", "third_reading")`; MTLA и RELY —
  `("first_reading", "second_reading", "decision")`. Методы:
  `reading_tag(reading)` — тег чтения (нет в кортеже — `"<N>_reading"`, как
  раньше), `reading_of_tag(tag)` — номер чтения по тегу. `_validate`: для орг
  с `readings > 0` тегов не меньше, чем чтений; теги — `[a-z_]+`, без
  повторов. Один источник тегов для публикации и импорта.
- `routers/decision.py`: `_READING_TAG` убран; `_d2_post_html` берёт тег из
  `org_obj.reading_tag(reading)`. Публикация (`/d2/add`, `POST /d2/<uuid>`,
  `/d2/<uuid>/publish`) и предпросмотр меняются вместе — они собирают пост в
  одном месте.
- `services/d2_channel_import.py`: `detect_reading(text, org)` — теги первой
  непустой строки сверяются с `reading_tags` орги (для МТЛА `#decision` → 3);
  `#third_reading` тоже принимается как третье, чтобы пост со старым тегом не
  потерялся. Теги статуса (`#done`, `#next`) и посторонние (`#technical`)
  чтением не считаются. `plan_import` передаёт свою оргу.

## Не делаем

- Зависимости тега от статуса: в канале `#decision` бывает с `#done`,
  `#canceled`, `#overdue`, `#declined` — чтение определяется только тегом.
- Дополнительных тегов поста и поля для них в форме (решение 4).
- Правок уже опубликованных постов.

## Файлы

1. `other/orgs_config.py` — `reading_tags`, методы, валидация.
2. `routers/decision.py` — `_d2_post_html` берёт тег из конфига.
3. `services/d2_channel_import.py` — `detect_reading(text, org)`.
4. `tests/test_orgs_config.py` — теги МТЛА/RELY, валидация.
5. `tests/routers/test_d2_post_builders.py` — третье чтение MTLA и RELY —
   `#decision`.
6. `tests/services/test_d2_channel_import_rules.py` — `detect_reading` с
   `#decision`, решение при свободном втором слоте приклеивается третьим.
7. `tests/routers/test_d2_channel_import.py` — сквозной случай `#decision`.
8. `docs/exec-plans/active/2026-11-28-d2-channel-import.md` — правило чтения
   по тегу.
9. Этот план.

## Тесты — без моков

- Конфиг: MTLA и RELY → `decision` для чтения 3, `second_reading` для 2;
  дефолт для suffix-орг не изменился; `_validate` отвергает короткий кортеж
  тегов, тег с цифрой/пробелом, повтор тега.
- `_d2_post_html` / `_d2_rich_blocks`: MTLA и RELY, чтение 3 → `#decision`;
  PFM (suffix) — как раньше, тега чтения нет.
- `detect_reading`: `#decision` → 3; `#done #declined #decision` → 3;
  `#decision #technical` → 3; `#technical` → None; `#third_reading` → 3
  (легаси); во второй строке — None.
- `plan_import`: решение `✅ #done #decision` для вопроса с одним чтением →
  новое чтение 3, не 2.
- Маршрут импорта: пост `✅ #done #decision` → `action=new_reading`,
  `reading=3`.

## Верификация

- Точечные тесты (файлы 4–7 + `test_d2_preview.py`): 181 passed. Старые тесты,
  где `#decision` был «просто постом», переписаны под новое правило: пост-
  скриншот решения (id 919) создаёт вопрос 347 сразу с третьим чтением; в
  последовательности «решение → второе → без тега → четвёртый» чтения
  распределяются 3 / 2 / 1 / `no_free_reading`.
- Replay по реальной выгрузке (878 постов, окно с id 800 и с id 884):
  решения стабильно ложатся третьим чтением по тегу; агрегаты не изменились
  (11 новых вопросов, 19 чтений, 1 `no_free_reading` — позднее решение по
  вопросу 288, у которого третье чтение уже занято). В выгрузке есть и два
  поста с `#third_reading` (id 912, 914, ноябрь 2026) — легаси-тег реально
  нужен.
- `just check` — зелёный: 1044 passed, 8 skipped.

## Порядок

1–5 — сделано.
