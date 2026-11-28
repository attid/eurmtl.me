root agent idle; waiting for 1 background task(s) to finish
Я запустил полный набор тестов репозитория для проверки отсутствия регрессий и жду уведомления о завершении.
Жду завершения прогона тестов.
# Ревью незакоммиченных изменений (D2: импорт постов канала МТЛА) — Круг 5

## 1. Проверка дельты и фиксов круга 4

Проверены незакоммиченные изменения относительно `a86cfc2`:
- [services/d2_channel_import.py](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py)
- [routers/d2_channel_import.py](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/d2_channel_import.py)
- [tests/services/test_d2_channel_import_rules.py](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/services/test_d2_channel_import_rules.py)
- [tests/routers/test_d2_channel_import.py](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/routers/test_d2_channel_import.py)
- [docs/exec-plans/active/2026-11-28-d2-channel-import.md](file:///home/itolstov/Projects/mtl/eurmtl.me/docs/exec-plans/active/2026-11-28-d2-channel-import.md)

### Результаты проверки:
1. **Фиксы круга 4 проверены и работают корректно**:
   - `_NUMBER_LINE_RE` теперь строго требует маркер вопроса (`вопрос`, `question`, `№`, `#`) в начале строки. Случайные числа (`2026 год: итоги`, `500 TT активистам`) больше не срывают ряд.
   - Потолок `number_ceiling` (`next_number + NUMBER_AHEAD_LIMIT = 50`) и увеличенный пол `number_floor` (`NUMBER_LOOKBACK = 60`) защищают нумерацию: поздние решения находят свои вопросы (кейс Q288 при вершине 335), а далёкие числа отсекаются.
   - `next_number = int(next_number)` в начале [plan_import](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L379) гарантирует строгий целочисленный тип `int`.
2. **Проверка на реальной выгрузке канала** (`result.json`, 886 постов):
   - Прогон правил через выгрузку распознал все 812 постов с заголовками вопросов и точно довёл вершину ряда до `348` (ровно ожидаемый владельцем следующий номер).
   - Все реальные форматы (`Вопрос 347:`, `Вопрос № 252`, `Question 66:`, `Вопрос: 134:`, `#347`, `№ 347`) успешно распознаются.
   - Упоминания номеров внутри связного текста («7 апреля решением № 18...», «В рамках решения № 97...») корректно игнорируются, так как маркер требуется в начале строки.
3. **Регрессионное тестирование**:
   - `pytest tests/services/test_d2_channel_import_rules.py tests/routers/test_d2_channel_import.py -q --no-cov` — 124 passed.
   - Полный тестовый набор (`pytest tests -q --maxfail=1`) — 1007 passed, 8 skipped (покрытие 74.62%).
   - `ruff check` и `pyright` по всем файлам дельты — 0 ошибок и предупреждений.

---

## 2. Находки

### P1
**Критических дефектов (P1) нет.** Согласованный сценарий работает надёжно, данные не теряются, ряд защищён от срывов сверху и снизу.

---

### P2
Новых P2 нет.

---

### P3

#### 1. [P3] Тестовая функция проверки границ ряда не исполняется pytest из-за пропущенного префикса `test_`
- **Файл**: [tests/services/test_d2_channel_import_rules.py:278](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/services/test_d2_channel_import_rules.py#L278)
- **Суть**: Функция проверки пола и потолка ряда объявлена как:
  ```python
  def number_bounds_follow_the_row():
      assert number_floor(1) == 1  # не ниже единицы
      assert number_floor(NUMBER_LOOKBACK + 5) == 5
      assert number_floor(348) == 348 - NUMBER_LOOKBACK
      assert number_ceiling(348) == 348 + NUMBER_AHEAD_LIMIT
  ```
- **Почему это проблема**:
  Из-за отсутствия префикса `test_` стандартный тест-раннер pytest не выполняет discovery этой функции. При запуске `pytest -k number_bounds` выбирается 0 тестов. Функция фактически является мёртвым кодом, хотя в плане и описании PR заявлена как тест, покрывающий фикс границ круга 4.
- **Как чинить**:
  Переименовать функцию в `test_number_bounds_follow_the_row()`.

---

## 3. Backlog (ранее зафиксировано, не блокирует коммит)

- **[P2] Пост без номера со статусом и темой на одной строке** ([services/d2_channel_import.py:315-317](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L315-L317)): `_fallback_title` при `❗️ #active Срочный сбор` берёт вторую строку (в канале статус всегда отдельной строкой).
- **[P3] Тег на строке сразу после строки с номером** ([services/d2_channel_import.py:304](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L304)): если пост оформлен как `Вопрос 347:\n#second_reading\nТема`, следующая строка `#second_reading` попадает в тему.
- **[P3] Тег чтения выше `org_readings`** для орг с числом чтений < 3 (в MTLA 3 чтения — недостижимо).
- **[P3] Валидация даты**: `date <= 0` проходит валидацию payload.
- **[P3] Тест на `caption_entities`**.

---

## 4. Что упростить

1. **Единая нормализация длины темы**:
   В [services/d2_channel_import.py:306](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L306) и [services/d2_channel_import.py:316-317](file:///home/itolstov/Projects/mtl/eurmtl.me/services/d2_channel_import.py#L316-L317) срез `[:TITLE_MAX_LEN]` повторяется трижды. Вынесение в короткий хелпер исключит дублирование константы.
2. **Фикстура стенда с предысторией ряда**:
   В [tests/routers/test_d2_channel_import.py:285](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/routers/test_d2_channel_import.py#L285) почти каждый тест вручную вызывает `seeded = await _seed_mtla(346)`. Сид 346 можно было положить прямо в фикстуру стенда для роутера.

---

## 5. Чего не хватает в тестах

1. **Запуск проверки границ ряда**:
   Исправить имя `def number_bounds_follow_the_row()` на `def test_number_bounds_follow_the_row()`, чтобы ассерты реально выполнялись в CI.
2. **Проверка нижней границы пола при старте нового ряда**:
   Тест вызова `parse_number` при `next_number = 1`, подтверждающий, что `number_floor(1) == 1` и вопрос №1 корректно принимается.

---

чинить и коммитить
