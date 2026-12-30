# Краудфандинг без капа: лестница майтстоунов, «Minimum» и «Funding open»

Согласовано 30 декабря 2026 (чат треда).

## Решение владельца

1. Повод: кампания без капа («На мороженку админу eurmtl.me», тестовая) собрала
   11 EURMTL при цели 10. Карточка показывает «11 EURMTL of 10 · 100.0%», полоса
   полная, третья стата — «Remaining: no cap». Взглядом считывается «сбор
   окончен», посетитель уходит, хотя инвестиции открыты до дедлайна.
2. Вариант B с постоянным шагом (30 декабря): масштаб полосы — следующий рубеж
   с шагом, равным цели контракта (10 → 20 → 30 → 40). Сейчас 11 → масштаб 20,
   полоса 55%, отметка минимума на 50%.
3. В набор входят: «Total raised», подпись «Minimum: 10 EURMTL» вместо «of 10»,
   «Next milestone: 20 EURMTL», статус «Funding open» вместо «Active», баннер
   «Minimum reached — сбор продолжается, лимита нет» с формой Invest сразу под
   ним, «Funding limit: Unlimited» вместо «Remaining: no cap».
4. Не делаем: полосу времени до дедлайна (вариант D — «пока не будем»), список
   вкладчиков с подсветкой Telegram (следующий шаг), объяснение вывода средств
   (отдельный запрос владельца).

## Причина

`_decorate_summary` (`services/contracts/handlers/crowdfunding_contract.py`)
считает `progress_percent = min(total / target, 1)`, а `is_full` при
`allow_oversubscription` всегда False — карточка не отличает «цель достигнута,
сбор продолжается» от «идёт сбор до цели». Подпись статуса «Active» не говорит,
открыт ли сейчас приём вкладов.

## Правила (handler)

- `_decorate_summary(summary, now_timestamp=None)`:
  - `funding_open = status == "active" and not is_full and now < deadline` →
    `status_label = "Funding open"`, иначе прежние `STATUS_LABELS`. Часы нужны
    потому, что после дедлайна статус контракта ещё `active`, но приём вкладов
    закрыт.
  - `ladder = status == "active" and allow_oversubscription and target > 0
    and total >= target and now < deadline`.
  - при `ladder`: `milestone = target * (total // target + 1)`,
    `milestone_display`, `milestone_percent = round(total / milestone * 100, 2)`,
    `minimum_percent = round(target / milestone * 100, 2)`; иначе `ladder`
    False и поля лестницы пустые. `progress_percent` не меняется — его
    используют список кампаний и статусы `paid`/`closed`.
- `load_campaign_detail` передаёт `now_timestamp` в `_decorate_summary`;
  `load_active_campaigns(now_timestamp=None)` и `_load_campaign_summary`
  пробрасывают его дальше — тесты детерминированы.

## Правила (шаблон кампании)

- Блок суммы: при `s.ladder` — «Total raised», процент `milestone_percent`,
  полоса с отметкой на `minimum_percent`, подписи «Minimum: N EURMTL» и
  «Next milestone: M EURMTL»; иначе — как сейчас.
- Третья стата в ветке `active`: для `allow_oversubscription` — «Funding limit:
  Unlimited», для кампаний с потолком — «Remaining» как сейчас.
- Баннер `.cf-banner` в конце карточки статистики при `s.ladder`; карточка Invest
  идёт сразу после неё, кнопку в баннер не дублируем.
- Версия `crowdfunding.css?20261230` в detail, list, create.

## Файлы

1. `services/contracts/handlers/crowdfunding_contract.py` — `_decorate_summary`,
   `load_active_campaigns`, `_load_campaign_summary`, `load_campaign_detail`.
2. `templates/crowdfunding_detail.html` — блок суммы и полосы, «Funding limit»,
   баннер, версия CSS.
3. `static/css/crowdfunding.css` — `.cf-ladder`, `.cf-mark`, `.cf-scale-min`,
   `.cf-scale-next`, `.cf-banner`.
4. `templates/crowdfunding_list.html`, `templates/crowdfunding_create.html` —
   только версия CSS.
5. `tests/services/test_crowdfunding_contract.py` — ожидаемый словарь в
   `test_load_active_campaigns_reads_pages_and_attaches_addresses` (новые ключи,
   «Funding open», `now_timestamp=NOW`); новые тесты чистой функции
   `_decorate_summary` без сети и подмен: без капа 11/10 → milestone 20, 55%,
   minimum 50%; 21/10 → milestone 30, 70%; после дедлайна — лестница выключена и
   подпись «Active»; кампания с потолком — лестницы нет.
6. `tests/routers/test_contracts.py` — не трогаем: рендер-тест не пишем, владелец
   попросил один раз запустить и посмотреть глазами (30 декабря).

Список кампаний включён в план по решению владельца (30 декабря):
`templates/crowdfunding_list.html` — та же лестница в карточке списка и бейдж
`status_label` («Funding open») вместо жёсткого «Active».

## Проверки (30 декабря)

- `uv run --extra dev pytest tests/services/test_crowdfunding_contract.py
  tests/routers/test_contracts.py -q` — 89 passed.
- `ruff check .` — All checks passed; `ruff format --check .` — 152 files already
  formatted; `.linters/check_changed.py` — passed; `.linters/arch_test.py` — passed.
- `pyright` по двум изменённым Python-файлам — 0 errors.
- Визуально: страницы кампании (800 px и 390 px) и списка отрендерены через test
  client с кампанией «11 из 10 без капа» и сняты headless-браузером — полоса 55%,
  отметка минимума на 50%, подписи не пересекаются, бейдж «Funding open»,
  «Funding limit: Unlimited», баннер над формой Invest. После скриншотов увеличен
  нижний отступ лестницы (2.25rem, на телефоне 3.4rem), чтобы подписи не липли
  к строке статистики.
- Полный `just test` не запускался — перед коммитом.

Окружение воркдера: его `.venv` собран на Python 3.14.7, `pydantic-core` 2.23.4
под него не собирается (PyO3 0.22 поддерживает до 3.13) — `just test` в этом
воркдере не стартует. Проверки гонялись через `UV_PROJECT_ENVIRONMENT=.venv-py313
uv run -p 3.13 --extra dev …`; `.env` собран из `.env_sample` плюс отсутствующие
в образце `domain`, `domain_account_id`, `domain_key` (заглушки).

## Дополнение 30 декабря: текст карточки финализации

Владелец спросил, что будет после дедлайна. Выяснилось: у кампании без капа,
достигшей цели, карточка «Finalize campaign →» после дедлайна показывала бы
«The target was not reached, so finalization will enable refunds» — шаблон
выбирал текст по `s.is_full`, который для кампаний без капа всегда False.
Кнопка при этом выплатила бы всё бенефициару. Решение владельца — чинить.

- `_decorate_summary`: `target_reached = total >= target` — без привязки к потолку.
- `crowdfunding_detail.html`: карточка финализации выбирает текст по
  `s.target_reached`; для кампании без капа после дедлайна — «✓ Target reached»,
  «Finalization pays the whole balance — N EURMTL, including contributions above
  the target — to the beneficiary». Ветки `is_full` (кампания с потолком) и
  `force_payout` не меняются.
- Тесты: ожидаемый словарь получает `target_reached`; новый тест чистой функции
  `test_decorate_summary_target_reached_ignores_cap`; в
  `tests/routers/test_contracts.py` фикстура «full» дополняется `target_reached=True`
  (фикстура повторяет выход handler, assertions не меняются).

Проверки дополнения: целевые тесты — 90 passed; `ruff check` и
`ruff format --check` — чисто; `pyright` по трём Python-файлам — 0 errors.

## Не в этом плане

- Список вкладчиков с подсветкой Telegram — нужны `top_investors(n)` или
  `deposits_of(addresses)` в контракте.
- Полоса времени до дедлайна (вариант D).
