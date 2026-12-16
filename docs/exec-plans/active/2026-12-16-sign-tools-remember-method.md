# Sign Tools — запомненный способ подписания, подписание в один клик

Согласовано 16 декабря 2026 (чат треда). План для агента: владелец читает
вопросы в чате, помеченное «ожидает согласования» не реализуется без ответа.

## Решение владельца

1. Проблема: на странице транзакции подписание всегда в два клика — «Sign
   transaction» → выбор способа; раньше был один клик. Нужно: кто подписывает
   одним и тем же способом — попадает дальше с одного клика.
2. Где запоминать: в браузере, `localStorage` (ключ `signMethod`), по
   устройству — на телефоне чаще MMWB, за компьютером иногда ключом.
   Память на сервере для всех устройств не делается (нет таблицы настроек
   пользователя; если понадобится — отдельный план).
3. Оформление: главная кнопка = запомненный способ, под ней тихая
   «Other ways…» открывает сегодняшнее окно способов.
4. Для «Paste signed XDR» и «Sign with private key» форма показывается сразу
   на странице (текстареа + «Paste» + «Save signatures»; для ключа ещё поле
   и «Sign locally»), без окна.
5. Сброса запомненного нет: выбор другого способа в окне перезаписывает память.
6. Первый визит (ничего не запомнено) — как сейчас: «Sign transaction» открывает
   окно; способ запоминается в момент клика (внешние) или отправки формы.

## Как сейчас (анализ)

- `templates/tabler_sign_sign.html`, блок `.sign-actions` в двух ветках
  (опубликовано / собирается): кнопка «Sign transaction» открывает `#signModal`
  с пятью способами: MyMTLWalletBot ↗ (ссылка t.me), Wallet / SEP-07
  (`generateSEP07()` — окно с QR/ссылкой), Stellar Laboratory ↗ (ссылка),
  «Paste signed XDR» и «Sign with private key» (`openSigningForm(local)`
  показывает форму `#txForm`: `#private_key`, «Sign locally» (`sign_tx()`),
  `#tx_body`, «Paste» (`paste_tx()`), «Save signatures» → POST на ту же
  страницу).
- Тесты страницы — только live (`tests/routers/test_sign_tools_status.py`:
  страница ходит в Horizon через общий HTTP-сеанс, которого в pytest нет).
  `test_sign_button_is_secondary_once_i_signed` проверяет точную разметку
  кнопки `data-bs-target="#signModal">Sign transaction</button>` и
  `btn-primary" data-bs-toggle="modal"`.

## Файлы

1. `templates/tabler_sign_sign.html`
   - макрос `sign_actions(primary)` — элементы блока подписания в одну
     колонку: кнопка по умолчанию «Sign transaction» (разметка прежняя),
     три быстрые кнопки для внешних способов (`data-sign-method="mmwb|sep07|lab"`,
     скрыты), форма на странице `#quickForm` (`#q_private_key`, «Sign locally»,
     `#q_tx_body`, «Paste», «Save signatures», скрыта), кнопка «Other ways…»
     (`data-sign-other`, скрыта); признак «главная» — тот же, что у кнопки по
     умолчанию (`not progress.ready and not signed_by_me`);
   - в окне способов — на внешних ссылках/кнопках `onclick` запоминает способ,
     `#txForm` — `onsubmit` запоминает `paste`/`key` (ставит `openSigningForm`);
   - `paste_tx(id)` и `sign_tx(keyId, bodyId)` — необязательные идентификаторы
     (окно — прежние значения, форма на странице — `q_*`);
   - инлайн-скрипт сразу после блока: `rememberSignMethod(m)` пишет в
     localStorage и перерисовывает блок, `applySignMethod()` применяет
     запомненное (внешний способ — показать его кнопку; `paste`/`key` — показать
     форму, `key` раскрывает поле ключа; в любом запомненном состоянии скрыть
     кнопку по умолчанию и показать «Other ways…»). Обработчики инлайновые.
2. `tests/routers/test_sign_tools_status.py` — live-тест разметки (как
   остальные в файлле): кнопка по умолчанию на месте, есть быстрые элементы
   трёх внешних способов, `#quickForm` с полями и «Other ways…»; в окне
   способов пять кнопок прежние.

## Не входит

- Серверная память способа, таблица настроек пользователя.
- Сброс запомненного.
- Логика SEP-07 (`generateSEP07`), боты, маршруты.

## Проверки

- `just fmt`, `just lint`; live-тест разметки — вручную (`RUN_LIVE_TESTS=1`,
  один тест, чтение Horizon); перед коммитом полный `just test`.
- Стенд + Chromium на странице транзакции: первый визит; запомнено `mmwb`,
  `sep07`, `lab`, `paste`, `key`; клик по способу в окне меняет блок сразу;
  после подписания кнопки становятся неглавными, как раньше.

## Итог

Сделано 16 декабря 2026.

- `templates/tabler_sign_sign.html`: макрос `sign_actions(primary)` — кнопка по
  умолчанию «Sign transaction» (разметка прежней, атрибут `data-sign-default`
  перед `class`, чтобы строка `btn-primary" data-bs-toggle="modal"` и тест на
  неё не менялись), скрытые быстрые кнопки `mmwb` / `sep07` / `lab`, форма на
  месте `#quickForm` (`paste` / `key`), «Other ways…». В окне способов внешние
  кнопки запоминают способ кликом, `#txForm` — отправкой (`modalFormMethod` из
  `openSigningForm`). `paste_tx(id)` / `sign_tx(keyId, bodyId)` — с
  необязательными идентификаторами, константа `txBodyTextarea` убрана.
  Инлайн-скрипт сразу после блока: `rememberSignMethod` / `applySignMethod`
  (localStorage `signMethod`), перерисовка блока сразу при выборе в окне.
- `tests/routers/test_sign_tools_status.py`: live-тест разметки быстрых
  элементов (остальные тесты файла не менялись и проходят).
- Проверки: `just fmt`, `just lint` — чисто; полный `just test` — 1160 passed,
  29 skipped (новый live-тест по умолчанию пропускается); вручную
  `RUN_LIVE_TESTS=1 pytest tests/routers/test_sign_tools_status.py` — 5 passed
  (Horizon, чтение). Стенд + Chromium: первый визит, `mmwb`, `sep07`, `lab`,
  `paste`, `key` — в светлой и тёмной теме; видимость элементов проверена
  скриптом для всех шести состояний.
