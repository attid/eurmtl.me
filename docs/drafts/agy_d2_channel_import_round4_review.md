root agent idle; waiting for 2 background task(s) to finish
Жду завершения выполнения тестов репозитория.
Жду завершения прогона тестов.
Жду завершения прогона тестов.
# Ревью незакоммиченных изменений (D2: импорт постов канала МТЛА) — Круг 4

## 1. Проверка дельты и регрессий

Проверены незакоммиченные изменения относительно `a86cfc2`:
- `services/d2_channel_import.py` (правило нумерации, `_NUMBER_LINE_RE`, `NUMBER_LOOKBACK`, `number_floor`, `parse_number`, `plan_import`);
- `routers/d2_channel_import.py` (передача `next_number` из `_org_next_number`);
- `tests/services/test_d2_channel_import_rules.py` и `tests/routers/test_d2_channel_import.py`;
- `docs/exec-plans/active/2026-11-28-d2-channel-import.md`.

Инструментальные проверки:
- `pytest tests/services/test_d2_channel_import_rules.py tests/routers/test_d2_channel_import.py -q --no-cov` — 114 passed;
- Полный набор тестов репозитория (`pytest tests -q --maxfail=1`) — 997 passed, 8 skipped (покрытие 74.60%);
- `ruff check` и `pyright` на всех изменённых файлах — 0 ошибок и предупреждений.

---

## 2. Находки

### P1

#### 1. [P1] `_NUMBER_LINE_RE` допускает голые числа без префикса и разделителя: года (`2026 год`) и суммы (`500 TT`) ломают нумерацию ряда
- **Файл**: [services/d2_channel_import.py:38-41](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L38-L41), [services/d2_channel_import.py:283-296](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L283-L296)
- **Суть**: Регулярное выражение объявлено как:
  ```python
  _NUMBER_LINE_RE = re.compile(
      r"^\s*(?:(?:вопрос|question)\s*:?\s*)?(?:[№#]\s*)?(\d{1,5})\s*[:.\-–—)]?\s*(.*)$",
      re.IGNORECASE,
  )
  ```
  В нём группа префикса `(?:(?:вопрос|question)\s*:?\s*)?`, группа знака `(?:[№#]\s*)?` и разделитель `[:.\-–—)]?` являются **одновременно опциональными**. Из-за этого регулярка сопоставляется с **любой** строкой, начинающейся с 1–5 цифр.
- **Почему это проблема**:
  1. В `number_floor` [services/d2_channel_import.py:270](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L270) нижняя граница равна `next_number - 40` (при текущем `next_number = 348` пол равен `308`), а верхней границы нет («канал ведёт номер, ряд догоняет»).
  2. Если в канал выйдет пост (объявление, отчёт, дайджест), где в первых трёх строках стоит год (например, `2026 год: план работы` или дата `2025.12.01`) либо финансовая сумма (например, `500 TT активистам` или `758 EURMTL ...` — а строки с суммами `758 EURMTL` и `265 MTLCrowd` реально встречаются в выгрузке канала в сообщениях 859 и 908):
     - `parse_number` вернёт `(2026, "год: план работы")` или `(500, "TT активистам")`, так как `2026 >= 308` и `500 >= 308`.
     - `plan_import` создаст в Grist новый вопрос с `NUMBER = 2026`.
     - При следующем посте `_org_next_number` вернёт `max(NUMBER) + 1 = 2027`.
     - Пол ряда `number_floor` станет равен `2027 - 40 = 1987`.
     - Все последующие реальные вопросы совета (`Вопрос 348:`, `Вопрос 349:` и т.д.) будут иметь номер `< 1987`, перестанут распознаваться и по правилу фолбэка получат номера 2027, 2028, 2029... Нумерация ряда MTLA в Grist будет **безвозвратно сорвана**.
  3. В докстринге `number_floor` и плане автор написал: *«Номера ниже этого не считаются номером вопроса (пункты списков, даты)»*. Автор исходил из предположения, что даты — это только дни месяца 1..31, а суммы бывают только внутри строки (`перевод 340 TT`). На практике года и суммы в начале строки пробивают пол `308`.
  4. Анализ всех 886 постов реальной выгрузки показал: в канале МТЛА **не было ни одного вопроса** без явного маркера `Вопрос`, `Question`, `№` или `#` (тест с `346. Тема` искусственный).
- **Как чинить**:
  Требовать наличие хотя бы одного из маркеров вопроса (`вопрос` / `question` / `№` / `#`) перед числом:
  ```python
  _NUMBER_LINE_RE = re.compile(
      r"^\s*(?:(?:вопрос|question)\s*:?\s*(?:[№#]\s*)?|[№#]\s*)(\d{1,5})\s*[:.\-–—)]?\s*(.*)$",
      re.IGNORECASE,
  )
  ```
  При таком правиле:
  - Форматы `Вопрос 347:`, `Question 66:`, `Вопрос: 134:`, `Вопрос № 252`, `#347` и `№ 347` распознаются;
  - `2026 год:`, `500 TT`, `1. Подписать`, `20 ноября` гарантированно не считаются номером независимо от значения пола;
  - Если в будущем выйдет вопрос вообще без маркера, он безопасно получит следующий номер ряда (`next_number`), а не сорвёт нумерацию в 2026+.

---

### P2

#### 2. [P2] `_fallback_title` теряет тему вопроса, если статус и тема находятся на одной строке
- **Файл**: [services/d2_channel_import.py:304-306](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L304-L306)
- **Суть**: Реализация `_fallback_title`:
  ```python
  if not lines[0].startswith(status):
      return lines[0][:TITLE_MAX_LEN]
  return lines[1][:TITLE_MAX_LEN] if len(lines) > 1 else ""
  ```
- **Почему это проблема**:
  Если пост без номера содержит статус и тему на одной первой строке (например: `❗️ #active Срочный сбор по повестке`), условие `not lines[0].startswith(status)` ложно. Функция переходит к `lines[1]`.
  Если второй строки нет, заголовок вопроса становится пустым `""`. Если вторая строка есть (например, `Подробности ниже`), заголовком вопроса станет вторая строка вместо реальной темы.
- **Как чинить**:
  Если `lines[0].startswith(status)`, проверять остаток первой строки после статуса и тегов чтения:
  ```python
  def _fallback_title(text: str, status: str) -> str:
      lines = [line.strip() for line in _lines(text) if line.strip()]
      if not lines:
          return ""
      if lines[0].startswith(status):
          remainder = _READING_TAG_RE.sub("", lines[0][len(status):]).strip()
          if remainder:
              return remainder[:TITLE_MAX_LEN]
          return lines[1][:TITLE_MAX_LEN] if len(lines) > 1 else ""
      return lines[0][:TITLE_MAX_LEN]
  ```

---

### P3

#### 3. [P3] Тип `next_number` и `plan.number` может стать `float`, если в Grist ячейка содержит float
- **Файл**: [routers/d2_channel_import.py:140](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/d2_channel_import.py#L140), [services/d2_channel_import.py:374](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L374)
- **Суть**: В [services/d2_channel_import.py:341](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L341) зафиксировано, что ячейки Grist могут содержать `float` (`347.0`). В таком случае `_org_next_number` в `routers/decision.py:462` вычислит `max([347.0]) + 1 = 348.0` (`float`). Если номер в посте не распознан, `number = next_number` останется `float`, что нарушает контракт датакласса `ImportPlan(number: int)` и запишет в Grist и JSON-ответ `348.0` вместо `348`.
- **Как чинить**:
  В [routers/d2_channel_import.py:140](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/d2_channel_import.py#L140) передавать `int(_org_next_number(questions, IMPORT_ORG))` либо нормализовать `next_number = int(next_number)` внутри `plan_import`.

#### 4. [P3] В `parse_number` при пустой теме на строке с числом следующей строкой может быть захвачен тег
- **Файл**: [services/d2_channel_import.py:293-294](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L293-L294)
- **Суть**: Если пост оформлен как `Вопрос 347:\n#second_reading\nТема`, то `match.group(2)` пуст, и в `title` попадает `lines[index + 1]` — то есть строка тега `#second_reading`.
- **Как чинить**: При взятии следующей строки для `title` отфильтровывать строки, состоящие только из хэштегов / тегов чтений.

---

## 3. Что упростить

1. **Единая нормализация длины темы**:
   В [services/d2_channel_import.py:295](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L295) и [services/d2_channel_import.py:305-306](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L305-L306) срез `[:TITLE_MAX_LEN]` вызывается в трёх ветках. Вынесение в небольшой хелпер `_clean_title(raw: str) -> str` избавит от дублирования.
2. **Упрощение регулярного выражения `_NUMBER_LINE_RE`**:
   С фиксом P1 отпадает необходимость в искусственной поддержке голых чисел без префиксов (`346. Тема`), что сделает регулярку и правила вокруг неё простыми и предсказуемыми.
3. **Хелпер `_new_rows` в тестах роутера**:
   В [tests/routers/test_d2_channel_import.py:111-117](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/routers/test_d2_channel_import.py#L111-L117) `_new_rows` фильтрует `NUMBER not in seeded`. Так как почти все тесты сидят номер `346`, можно было вынести сид в фикстуру стенда, упростив тело тестов.

---

## 4. Чего не хватает в тестах

1. **Тест на предотвращение ложного срабатывания на годах и суммах в начале строки**:
   Проверить, что посты вида `2026 год: итоги` и `500 TT активистам` при `next_number = 348` не парсятся как номера 2026 и 500, а получают `number = 348`.
2. **Тест на статус и тему на одной строке без номера**:
   Проверить, что пост `❗️ #active Срочный вопрос` получает тему `Срочный вопрос`, а не пустую строку.
3. **Тест на `next_number` типа `float` (`348.0`)**:
   Убедиться, что при наличии `float` в Grist итоговый `plan.number` остаётся `int`.
4. **Тест на тему после строки с номером, когда следующая строка — тег**:
   `"Вопрос 347:\n#second_reading\nТема"` — тема не должна становиться именем тега.

---

чинить и коммитить
