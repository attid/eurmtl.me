# Ревью незакоммиченных изменений (D2: импорт постов канала МТЛА)

Критичных дефектов уровня **P1** (ломающих согласованный сценарий, открывающих доступ, теряющих данные или роняющих приложение в согласованных флоу) **не обнаружено**:
- Авторизация Bearer (`_machine_authorized()`) на [routers/remote.py](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/remote.py#L102-L106) работает корректно и без регрессий для существующих machine-роутов.
- Фикстура [tests/fixtures/d2_stand.py](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/fixtures/d2_stand.py) аккуратно поднимает реальный Grist-двойник по HTTP, изолирует состояние, подменяет и восстанавливает `base_url`, закрывает клиентские сессии и останавливает Uvicorn.
- Архитектурное разделение роутер/сервис (`routers/d2_channel_import.py` ↔ `services/d2_channel_import.py`) выдержано строго, правила чистые и не зависят от I/O.

Тем не менее, найден ряд дефектов уровня **P2** (в логике разбора заголовка, лимитов чтений, повторной доставки и лишних запросов к Grist) и **P3** (в валидации и очистке фикстуры).

---

## Находки

### P1
Дефектов уровня P1 нет.

---

### P2

#### 1. Обрезка темы на 4-й строке при заголовке «Вопрос N:» на 3-й строке
- **Файл**: [services/d2_channel_import.py:234-245](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L234-L245)
- **Суть**: В `parse_heading()` список строк обрезается до `HEADLINE_SCAN_LINES` (3 строки) *до* поиска темы на следующей строке:
  ```python
  lines = [line for line in _lines(text) if line.strip()][:HEADLINE_SCAN_LINES]
  for index, line in enumerate(lines):
      ...
      if not title:
          title = next((item.strip() for item in lines[index + 1 :] if item.strip()), "")
  ```
- **Почему это проблема**: Если в посте на 1-й строке статус (`✅ #done`), на 2-й — пояснение/дата, а на 3-й строке — заголовок без темы (`Вопрос 347:`), то `index == 2`, и срез `lines[index + 1 :]` (`lines[3:]`) оказывается пустым (`[]`). Реальная тема, находящаяся на 4-й строке, не считывается, и функция возвращает `(347, "")`. В Grist создаётся вопрос с пустым полем `TITLE`, хотя по плану глубина 3 относится к поиску строки «Вопрос N», а не следующей за ней темы.
- **Как чинить**: Не обрезать список строк целиком до взятия темы. Искать заголовок среди первых `HEADLINE_SCAN_LINES` строк, а тему брать из общего списка непустых строк:
  ```python
  non_empty = [line.strip() for line in _lines(text) if line.strip()]
  for index, line in enumerate(non_empty[:HEADLINE_SCAN_LINES]):
      match = _HEADING_RE.match(line)
      if match is None:
          continue
      title = match.group(2).strip()
      if not title and index + 1 < len(non_empty):
          title = non_empty[index + 1]
      return int(match.group(1)), title
  return None, ""
  ```

#### 2. Регулярка `_HEADING_RE` не распознаёт номера с символами «№» и «#»
- **Файл**: [services/d2_channel_import.py:31](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L31)
- **Суть**: Регулярное выражение требует цифры сразу после слова «Вопрос»:
  ```python
  _HEADING_RE = re.compile(r"^\s*Вопрос\s*(\d+)\s*[:.\-–—)]\s*(.*)$", re.IGNORECASE)
  ```
- **Почему это проблема**: В русскоязычных каналах и советах авторы постов регулярно пишут `Вопрос № 347:`, `Вопрос №347:` или `Вопрос #347:`. Такие посты не распознаются `_HEADING_RE`, из-за чего `parse_heading()` возвращает `None`, и пост ошибочно классифицируется как `unnumbered_question` (создаётся без номера, требуя ручной правки в Grist).
- **Как чинить**: Допустить опциональный знак `№` или `#`:
  ```python
  _HEADING_RE = re.compile(r"^\s*Вопрос\s*(?:№|#)?\s*(\d+)\s*[:.\-–—)]\s*(.*)$", re.IGNORECASE)
  ```

#### 3. Тег чтения (`#..._reading`) обходит ограничение `total` (число чтений организации)
- **Файл**: [services/d2_channel_import.py:343, 360-367](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L343), [services/d2_channel_import.py:360-367](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L360-L367)
- **Суть**: В `plan_import()` значение `tagged` не проверяется на непревышение `total = org_readings or 1`:
  1. При создании нового вопроса ([строка 343](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L343)): `reading=tagged or 1`. Если в организацию с 1 чтением пришёл тег `#second_reading`, создаётся вопрос с `READING=2`.
  2. При добавлении чтения ([строки 360-367](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L360-L367)):
     ```python
     candidate for candidate in (tagged, *range(1, total + 1))
     if candidate is not None and candidate not in readings
     ```
     Если `total == 1`, а `tagged == 2`, то `tagged` проверяется первым, и поскольку 2 нет в `readings`, выбирается чтение 2 (вместо `no_free_reading`).
- **Почему это проблема**: Хотя для MTLA сейчас `org_readings == 3`, функция `plan_import` параметризована `org_readings`, тестируется для других орг (`test_plan_single_reading_org_has_one_slot`), и при любом изменении конфига или случайном теге опрос уйдёт за пределы допустимых чтений организации.
- **Как чинить**: Валидировать тег перед использованием:
  ```python
  valid_tagged = tagged if (tagged is not None and 1 <= tagged <= total) else None
  ```
  И использовать `valid_tagged` как при формировании `ACTION_NEW_QUESTION`, так и в кортеже кандидатов `(valid_tagged, *range(1, total + 1))`.

#### 4. Избыточный PATCH-запрос в Grist при добавлении чтения без повышения `READING`
- **Файл**: [services/d2_channel_import.py:377](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L377) и [routers/d2_channel_import.py:152-161](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/d2_channel_import.py#L152-L161)
- **Суть**: В `plan_import()` поле `question_reading` всегда вычисляется как `max(reading, existing.get("READING") or 0)`. Затем в `routers/d2_channel_import.py` выполняется:
  ```python
  elif plan.question_reading is not None:
      await grist_manager.patch_data(MTLGrist.QUESTIONS, ...)
  ```
- **Почему это проблема**: Если у вопроса в Grist уже стоит `READING=2` (или 3), а бот импортирует чтение 1 или 2, `plan.question_reading` равен прежнему значению (2), и код шлёт лишний HTTP PATCH в Grist, перезаписывая `READING` тем же числом. Это создаёт лишний шум в логе мутаций (`_log_mutation`), тратит HTTP-раундтрип и роняет весь импорт на 500, если Grist кратковременно сбоит на обновлении заголовка. По плану: «READING вопроса поднимается до нового чтения и не опускается» — если поднимать не требуется, PATCH делать не нужно.
- **Как чинить**: В `plan_import` выставлять `question_reading` только если чтение действительно повышается:
  ```python
  current_reading = _int_or_none(existing.get("READING")) or 0
  question_reading = reading if reading > current_reading else None
  ```

#### 5. Проверка дубликатов `duplicate_link` уязвима к ручным правкам ячеек в Grist (query/хвосты)
- **Файл**: [services/d2_channel_import.py:313-316](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L313-L316)
- **Суть**: Сравнение ссылок выполняется прямым `==` после `strip()`:
  ```python
  if any(str(row.get("TELEGRAM_LINK") or "").strip() == link for row in question_data):
      return ImportIgnored(IGNORED_DUPLICATE_LINK)
  ```
- **Почему это проблема**: В `routers/decision.py:577-584` для `TELEGRAM_LINK` используется нормализация `_row_telegram_link()` (`split("?")[0].split("#")[0].rstrip("/")`), так как пользователи вставляют ссылки из веб-версии или альбомов (с суффиксом `?single` или завершающим слешем). Если в Grist ссылка сохранена как `https://t.me/c/2042260878/700?single` или `https://t.me/c/2042260878/700/`, `plan_import()` не распознает дубликат и создаст повторную запись вопроса/чтения.
- **Как чинить**: Нормализовать ссылку из Grist перед сравнением аналогично `decision.py`:
  ```python
  def _clean_link(url: str) -> str:
      return url.strip().split("?")[0].split("#")[0].rstrip("/")

  if any(_clean_link(str(row.get("TELEGRAM_LINK") or "")) == link for row in question_data):
      return ImportIgnored(IGNORED_DUPLICATE_LINK)
  ```

---

### P3

#### 6. Валидация `date` пропускает отрицательные числа и переполнение timestamp
- **Файл**: [services/d2_channel_import.py:86](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L86)
- **Суть**: Для `date` вызывается `_check_int(data, "date", "date")` без `positive=True`.
- **Почему это проблема**: Если прилетит отрицательный `date` или значение вроде `10**14`, то `datetime.fromtimestamp(data["date"])` в [routers/d2_channel_import.py:178](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/d2_channel_import.py#L178) выбросит `OverflowError` / `ValueError` и приведёт к 500 вместо 400 на границе (нарушение правила 7 `docs/architecture.md`).
- **Как чинить**: Вызывать `_check_int(data, "date", "date", positive=True)`.

#### 7. Нестрогая валидация типов для `from_user` и `from`
- **Файл**: [services/d2_channel_import.py:100-109, 127-128](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L100-L109)
- **Суть**: В `sender_of()` не-словари отсекаются в `{}`:
  ```python
  sender = data.get("from_user") or data.get("from") or {}
  return sender if isinstance(sender, dict) else {}
  ```
- **Почему это проблема**: Если клиент передаст `{"from_user": "not_a_dict"}`, `sender_of` молча вернёт `{}`. Проверка `if sender:` в `validate_channel_post_payload` не сработает, и валидация границы пропустит невалидный JSON, вместо того чтобы вернуть понятную ошибку `from_user: must be a JSON object (got str)`.
- **Как чинить**: В `validate_channel_post_payload` явно проверять тип `from_user` / `from`, если ключ присутствует в payload:
  ```python
  for key in ("from_user", "from"):
      val = data.get(key)
      if val is not None and not isinstance(val, dict):
          return f"{key}: must be a JSON object (got {_type_name(val)})"
  ```

#### 8. Состояние `_TABLES` в фикстуре `d2_stand` не очищается в блоке `finally`
- **Файл**: [tests/fixtures/d2_stand.py:78-84](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/fixtures/d2_stand.py#L78-L84)
- **Суть**: `_TABLES.pop(stand.doc_id, None)` вызывается перед запуском теста, но отсутствует в блоке `finally:` фикстуры `d2_stand`.
- **Почему это проблема**: Мутированные таблицы остаются в памяти модуля `other.dev_stand` после завершения тестов d2. Если другие тесты в сьюте обратятся к `dev_stand`, они увидят остаточное состояние.
- **Как чинить**: Добавить `_TABLES.pop(stand.doc_id, None)` в `finally:` внутри `tests/fixtures/d2_stand.py`.

#### 9. Тема из заголовка в `parse_heading` не ограничена `TITLE_MAX_LEN`
- **Файл**: [services/d2_channel_import.py:244](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L244)
- **Суть**: Для `_fallback_title` предусмотрено ограничение `[:TITLE_MAX_LEN]`, а для `parse_heading` возвращается сырой `title` любой длины.
- **Почему это проблема**: Если после «Вопрос 347:» идёт длинный абзац, он целиком попадёт в ячейку `TITLE` таблицы `QUESTIONS`.
- **Как чинить**: Добавить срез `title[:TITLE_MAX_LEN]`.

---

## Что упростить

1. **Удалить неиспользуемый разбор `rich_message`** ([services/d2_channel_import.py:150-189](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L150-L189)):
   Функции `_rich_text`, `_block_text`, `rich_message_text` реализуют рекурсивный обход блоков Telegram Rich Message. Однако Telegram Bot API в вебхуках `channel_post` передаёт стандартный объект `Message` с полями `text` / `caption` и сущностями `entities`. Поле `rich_message` в Bot API отсутствует (это внутренняя структура сайта для отправки rich-сообщений через mtproto-бота). 40 строк рекурсивного парсинга блоков никогда не будут вызваны реальным Bot API.
2. **Упростить поиск ID созданного вопроса** ([routers/d2_channel_import.py:75-87](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/d2_channel_import.py#L75-L87)):
   Для вопросов с номером (`plan.number is not None`) перечитывать всю таблицу `QUESTIONS` и вычислять разность множеств `new_ids = refreshed - before` избыточно — вопрос можно найти по номеру `NUMBER == plan.number and ORG == IMPORT_ORG` (как это делает `decision.py:1285`). Разность множеств нужна только для вопросов без номера.

---

## Чего не хватает в тестах

1. **Тест на заголовок на 3-й строке и тему на 4-й**:
   Проверить сценарий `status\ntext\nВопрос 347:\nТема на 4 строке` — зафиксирует баг с `[:HEADLINE_SCAN_LINES]`.
2. **Тест на заголовки с `№` и `#`**:
   Проверить `Вопрос № 347: Тема` и `Вопрос #347: Тема` (сейчас проверяются только двоеточие, тире и точка).
3. **Тест на тег чтения, превышающий лимит чтений**:
   Проверить поведение `plan_import` при теге `#third_reading` для организации с 1 чтением (`org_readings=0` / `1`).
4. **Тест на дубликат ссылки с query-параметрами**:
   Проверить отсечение `duplicate_link`, когда в Grist сохранена ссылка `https://t.me/c/.../700?single` или со слешем на конце.
5. **Сквозной тест на ошибку Grist (HTTP 500)**:
   Проверить, что сбой Grist (`fetch_data` / `post_data` бросает исключение) приводит к HTTP 500 на эндпоинте `/remote/d2_channel_post` (чтобы бот повторил доставку), а не глушится в 200/400.
6. **Тест на пост без текста и без подписи**:
   Медиа-пост (фото/видео/документ) без подписи: проверить корректность создания вопроса с пустым телом и заголовком по умолчанию.
7. **Тест на валидацию невалидного типа `from_user`**:
   Передача `from_user: "not_dict"` или `from_user: 123` на границе роута.

---

чинить и коммитить
