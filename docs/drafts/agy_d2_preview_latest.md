# Ревью незакоммиченных изменений (D2: предпросмотр поста в Telegram) — круг 1

Проведено независимое ревью незакоммиченных изменений задачи согласно плану [docs/exec-plans/active/2026-11-28-d2-preview.md](file:///home/itolstov/Projects/mtl/eurmtl.me/docs/exec-plans/active/2026-11-28-d2-preview.md) и правилам репозитория.

Полный прогон `just check` (`fmt-check`, `lint`, `pyright`, `pytest`, `arch-test`) завершился успешно: 1025 passed, 8 skipped (все skip существовали ранее), покрытие 74.84%, линтеры и архитектурные тесты чистые. Запрет моков соблюден: в новых тестах нет `mock`, `patch` и суррогатов, используется реальный двойник стенда.

Дефектов уровня **P1** не обнаружено. Выявлены дефекты **P2** и **P3**, а также зоны для упрощения и расширения тестов.

---

## Находки

### P2

1. **[routers/decision.py:1249](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/decision.py#L1249-L1250)** (и **[routers/decision.py:1305](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/decision.py#L1305)**)  
   **Суть:** Предпросмотр существующего вопроса-черновика (`is_draft`) на странице вопроса не показывает плашку «Черновик: в Telegram этот пост не уйдёт.».  
   **Почему это проблема:** На странице существующего вопроса ([templates/d2_question.html:252-258](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_question.html#L252-L258)) чекбокс `name="as_draft"` скрыт стилем `style="display:none"` и предназначен исключительно для смены чтения (`#d2-as-draft-row`), а основная кнопка сабмита уже выведена как «Сохранить черновик» ([templates/d2_question.html:274](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_question.html#L274)). При нажатии кнопки «Предпросмотр» в форме черновика поле `as_draft` отсутствует в `FormData`. В роуте значение вычисляется только из формы: `as_draft = form_data.get("as_draft") == "on"`. В результате для текущего чтения (`same_reading == True`) черновик передается в шаблон [templates/d2_preview_fragment.html:4](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_preview_fragment.html#L4) со значением `is_draft=False`, нарушая согласованное решение №5: пользователь видит предпросмотр без пометки о том, что пост не уйдёт в Telegram.  
   **Как чинить:** При редактировании того же чтения статус черновика определять по факту публикации строки в базе Grist:
   ```python
   if same_reading:
       preview_uuid = question_uuid
       username = data_row.get("CREATED_BY") or ""
       as_draft = not _row_is_published(data_row)
   ```

2. **[routers/decision.py:1286](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/decision.py#L1286)** (в связке с широким блоком на строках **1258–1288**)  
   **Суть:** Хрупкое извлечение `username` при создании вопроса и широкий блок `try ... except (TypeError, ValueError)` маскируют ошибки авторизации/типов под ошибку валидации чтения.  
   **Почему это проблема:**  
   - На строке 1286 написано: `username = "@" + session["userdata"]["username"]`. Если у пользователя в Telegram отсутствует username (`userdata.get("username") is None`, что допустимо в Telegram и встречается в тестах `test_api_tokens.py`), конкатенация `"@" + None` бросает `TypeError`.  
   - Если в `userdata` ключ `"username"` отсутствует, возникает необработанный `KeyError` (HTTP 500).  
   - При этом строки 1258–1286 (включая обращение к Grist, проверку видимости и прав) целиком обёрнуты в `try: ... except (TypeError, ValueError):`. Из-за этого `TypeError` от `None` перехватывается строкой 1287 и возвращает клиенту: `400 "Чтение должно быть целым числом."`, что дезинформирует пользователя и скрывает истинную причину.  
   - Кроме того, на строке 1279 для существующего вопроса используется хелпер `username = "@" + _session_username()`. Если `_session_username()` возвращает пустую строку, формируется значение `"@"`, приводящее к выводу `<p>Added by @</p>`.  
   **Как чинить:**  
   - Ограничить `try ... except (TypeError, ValueError)` исключительно преобразованием `int(...)` поля чтения.  
   - Использовать единый безопасный способ получения имени пользователя:
   ```python
   u = _session_username()
   username = f"@{u}" if u else ""
   ```

3. **[templates/d2_preview_include.html:24](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_preview_include.html#L24)**  
   **Суть:** Синтаксическая ошибка в CSS (`padding-left .6rem;` без двоеточия).  
   **Почему это проблема:** В селекторе `.d2-tg-post blockquote` свойство записано как `padding-left .6rem;`. Браузеры считают декларацию невалидной и полностью игнорируют левый внутренний отступ цитат в предпросмотре.  
   **Как чинить:** Добавить двоеточие: `padding-left: .6rem;`.

---

### P3

1. **[templates/d2_preview_include.html:28-30](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_preview_include.html#L28-L30)**  
   **Суть:** В темной теме оформления сайта текст блоков `<pre>` и заголовков `<h1>..<h3>` внутри баббла может становиться нечитаемым (белый текст на светлом фоне).  
   **Почему это проблема:** Баббл `.d2-tg-post` имеет фиксированный светлый фон `#f1f5fb` и `color: #000`. Однако базовые стили [static/css/tabler.css:24368](file:///home/itolstov/Projects/mtl/eurmtl.me/static/css/tabler.css#L24368) и [static/css/tabler.css:281](file:///home/itolstov/Projects/mtl/eurmtl.me/static/css/tabler.css#L281) задают `pre { color: var(--tblr-light); }` и `h1..h6 { color: var(--tblr-heading-color); }`. В темной теме эти переменные белые/светлые. Поскольку `.d2-tg-post pre` и `.d2-tg-post h1..h3` явно не сбрасывают `color`, текст внутри них в темной теме становится белым на светло-сером фоне.  
   **Как чинить:** Добавить `color: inherit;` в правила `.d2-tg-post pre, .d2-tg-post code` и `.d2-tg-post h1, .d2-tg-post h2, .d2-tg-post h3`.

2. **[templates/d2_preview_include.html:66](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_preview_include.html#L66)**  
   **Суть:** Неточность формулировки в предупреждении о незавершенной загрузке картинки.  
   **Почему это проблема:** Текст гласит: `«Картинка ещё загружается — предпросмотр покажет пост без неё. Подождите и нажмите ещё раз.»`. Однако сразу после вызова `show` следует `return;` (строка 67) — предпросмотр не выполняется и пост не показывается вовсе.  
   **Как чинить:** Сформулировать точнее: `«Картинка ещё загружается. Дождитесь окончания загрузки и нажмите «Предпросмотр» ещё раз.»`.

3. **[templates/d2_preview_include.html:81-86](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_preview_include.html#L81-L86)**  
   **Суть:** JS выбрасывает `Error('HTTP ' + response.status)`, теряя человекочитаемый текст ошибки от сервера.  
   **Почему это проблема:** Бэкенд возвращает полезные объяснения (например, «Чтение должно быть от 1 до 3.» или «Нет права на предпросмотр в этом воркспейсе.»). JS отбрасывает тело ответа и пишет пользователю `Не удалось собрать предпросмотр (HTTP 400).`.  
   **Как чинить:** Читать `response.text()` перед `throw new Error(...)` и выводить полученный текст.

4. **[templates/d2_question.html:320](file:///home/itolstov/Projects/mtl/eurmtl.me/templates/d2_question.html#L320)**  
   **Суть:** Отсутствует завершающий перевод строки (`\ No newline at end of file`).  
   **Как чинить:** Добавить перенос строки в конец файла.

---

## Что упростить

1. **Сузить и изолировать парсинг чисел в [routers/decision.py:1258-1288](file:///home/itolstov/Projects/mtl/eurmtl.me/routers/decision.py#L1258-L1288)**:  
   Вместо оборачивания всей функции (с загрузкой таблиц и проверками прав) в общий `try/except (TypeError, ValueError)` парсить `reading` локально:
   ```python
   raw_reading = form_data.get("reading")
   try:
       reading = int(raw_reading) if raw_reading else row_reading
   except (TypeError, ValueError):
       return "Чтение должно быть целым числом.", 400
   ```
2. **Унифицировать получение имени пользователя**:  
   Избавиться от дублирования логики получения `username` в ветках `if question_uuid` и `else`, используя безопасную конструкцию через `_session_username()`.

---

## Чего не хватает в тестах

1. **Тест на предпросмотр существующего вопроса-черновика** в [tests/routers/test_d2_preview.py](file:///home/itolstov/Projects/mtl/eurmtl.me/tests/routers/test_d2_preview.py):  
   Проверить, что при открытии существующего вопроса, у которого `TELEGRAM_LINK` пустой (черновик), предпросмотр без передачи `as_draft="on"` в форме содержит плашку `"Черновик: в Telegram этот пост не уйдёт."`.
2. **Тест сессии без username / `username: None`**:  
   Проверить вызов `/d2/preview` при `session["userdata"] = {"id": SECRETARY_ID, "username": None}` — роут не должен падать с 500 или возвращать 400.
3. **Граничные значения чтения для нового вопроса**:  
   Проверить `reading="0"` и отрицательные значения (`reading="-1"`), а также валидацию для организаций с `readings=0` (например, USDMM).
4. **Тест на вопрос без `ORG`**:  
   Убедиться, что строка с отсутствующим/пустым полем `ORG` корректно подставляет `DEFAULT_ORG_NAME` (`PFM`).

---

чинить и коммитить
