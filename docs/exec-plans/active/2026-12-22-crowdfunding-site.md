# Краудфандинг на сайте: создание кампании и страница кампании

Согласовано 22 декабря 2026 (чат треда): отдельная ветка от `master`
(`feat/crowdfunding-factory`), проект Tote заморожен. План для агента: владелец
читает вопросы в чате, помеченное «ожидает согласования» не реализуется без
ответа.

## Решение владельца

1. Три страницы: список активных кампаний; создание новой кампании; страница
   кампании по адресу — завершить сбор (`finalize`: выплатить получателю или
   перейти к возвраты — оба исхода завершают сбор) и вернуть вклады (`refund`,
   `refund_batch`). Официальные кампании сверху и пагинацию списка не делаем.
2. Работаем по образцу Tote (ветка `feat/tote-mainnet-batch`): тот же flow
   (SEP-7 URI, QR, callback, опрос статуса, MMWB), та же двойная проверка
   «наш ли контракт».
3. Сеть читается из конфига. Значения по умолчанию — mainnet-фабрика
   `CDIYTP27M6XV4K2DKLMT3GUR3BFMJV2U74OQIMJX2Q2JUKEEBIXPWGGY`, RPC и passphrase
   mainnet. Параметры ENV читаются, но на проде их нет и не будет: изменения ENV
   запрещены (решение владельца 23 декабря), любое изменение — только через код.
   Testnet включается переопределением в локальном запуске.
4. Тесты маршрутов, которым нужен RPC, — с `unittest.mock.patch`, как в
   существующем `tests/routers/test_contracts.py` (разрешение владельца в чате
   22 декабря, вопрос 15.2). Чистые функции тестируются без сети.
5. Создание кампании — через симуляцию (официальный путь; 22 декабря RPC testnet
   падал на симуляции «контракт создаёт контракт», к вечеру снова работал; testnet
   может ломаться). Ручной footprint остался запасным путем, маршрутами не
   используется.
6. Неудачная симуляция (нет токена, нет трастлайна, срок вне диапазона) — как у
   mountain и swap: 500 с текстом SDK. Читаемое сообщение не делаем.
7. `rescue` на странице кампании не делаем (запасная ручка).
8. «Вернуть пачкой» — `campaign.refund_chunk(n)`: контракт сам хранит список
   вкладчиков кусками по 32, события не нужны (решение 23 декабря, вопрос 39.1).
   Автосбор адресов из событий был попробован и убран (раздел «События»); общие
   RPC-хелперы событий остались в `other/stellar_soroban.py` запасом.
9. Коммит — до живой проверки создания через страницу («сначала так, тесты
   проверят»).
10. «Восстановить записи перед поздним возвратом» (позже недели после дедлайна)
    — не делаем, интерфейс не перегружаем (решение 23 декабря, вопрос 39.2).
11. Живая проверка на testnet — от имени тестовой идентичности `alice` проекта
    `crawd` (разрешение 23 декабря, вопрос 39.3).
12. UX — по макетам из треда «Улучшение UX страниц фабрики и сбора»
    (решение владельца 23 декабря, «давай делать как там по ГУИ»):
    - фабрика: список и создание на одной странице — «＋ Create campaign»
      раскрывает форму, отдельный URL `/create` остаётся для прямых ссылок;
      карточка сбора — номер, имя-ссылка, статус, сумма / цель, прогресс,
      вкладчики, относительное время до дедлайна, «Invest» (раскрывается в
      карточке) и «Open campaign →»; «Collapse all»; пустое состояние вместо
      alert; «Factory details» — адрес, плата, токен, сроки, пачка;
    - создание: пояснения по полям вместо блока «How it works», «My address»,
      «Same as creator», счётчики байт, быстрые сроки +1/+7/+30 дней в пределах
      `limits()`, динамическая расшифровка двух галочек, плата рядом с кнопкой,
      панель подписи появляется под формой;
    - сбор: один блок прогресса с суммой и статистикой, «Your contribution»,
      одно контекстное действие по состоянию (Invest / Target reached / Finalize /
      Claim refund / Paid out / Refunds complete) вместо выпадающего списка
      действий; «Batch refunds» — в сворачиваемом блоке; «Campaign details» и
      «Contract details» с копированием адресов и ссылками в explorer;
    - Tabler без новых библиотек; стили и скрипт — `static/css/crowdfunding.css`,
      `static/js/crowdfunding.js` (cache-busting `?20261223`).
    Backend — только данные для экрана: метка и explorer сети, `remaining`,
    `is_full`, расшифровка экранированных UTF-8 строк из контракта.

## Контракт (проект `crawd`, фабрика v8 + кампания v12 на testnet)

Фабрика сама создаёт кампанию — одной транзакцией.

- `create_campaign(creator, salt, beneficiary, target, deadline,
  allow_oversubscription, force_payout, name, description) -> Address` — может
  любой, подпись `creator`. Создатель платит **1 токен фабрики** (EURMTL) на
  баланс фабрики, невозвратно, в той же транзакции. Проверки: цель > 0; дедлайн от
  10 минут до 90 дней; получатель существует и авторизован для токена; имя 1–128
  байт, описание до 4096 байт. Адрес кампании детерминирован парой (фабрика,
  salt); salt — случайные 32 байта (повтор salt = «contract already exists»).
- `limits()` у фабрики и кампании — все ограничения разом; `creation_fee()` —
  плата в минимальных единицах токена.
- Реестр фабрики: `is_campaign(addr)`, `campaign_info(addr)` →
  creator / created_at / index, `finished_status(addr)`, `campaign_count()`,
  `campaign_at(i)`, `active_count()`, `active_campaigns(offset, limit)`,
  `get_campaign_summary(addr)`.
- Чтение кампании: `summary()` (статус, имя, фабрика, создатель, получатель,
  токен, цель, собрано, дедлайн, число вкладчиков, галочки), `description()` —
  отдельной ручкой, `status()` — `Active` / `Paid` / `Refunding` / `Closed`,
  `factory()`, `deposit_of(investor)`, `max_refund_batch()`.
- Действия кампании: `invest(investor, amount)`, `finalize()` (после дедлайна —
  кто угодно; досрочно — если кампания заполнена), `refund(investor)`,
  `refund_batch(investors: Vec<Address>)` — до 32 адресов, список вне цепочки.
- Список вкладчиков — в контракте, кусками по 32 адреса: `investor_chunk_count()`,
  `investors(chunk)`, `refund_chunk(chunk)` — весь кусок одной транзакцией, может
  кто угодно, уже возвращённые пропускаются; `refund_batch(investors)` тоже остался.
- Срок жизни записей: записи кампании живут до дедлайна + 7 суток; общие записи
  (код фабрики и кампаний, реестр) продлевает только админ (`extend_ttl`,
  `extend_registry_ttl`); `campaign.upgrade` — замена кода админом.
- Кампания сама сообщает фабрике `notify_finished`; фабрика принимает только от
  самой кампании.

### Запасной путь — ручной footprint (не используется маршрутами)

- `other/stellar_soroban.py`: `prepare_contract_transaction_uri_with_footprint`
  и `read_contract_instance_wasm_hash`.
- `crowdfunding_contract.py`: `build_create_campaign_footprint` и константы
  ресурсов. Для фабрики v5 footprint устарел (добавились записи платежа и
  `Description`) — если вернуться к ручному пути, дополнить по рецепту из
  `scripts/manual-tx/README.md` проекта `crawd`.

## События: почему автосбор убрали

23 декабря попробовали собирать адреса вкладчиков из событий `invested` через
`getEvents` публичного RPC (сейчас кода в обработчике нет, остались общие
хелперы `read_network_health`, `read_contract_events`):

- testnet, кампания со 100 вкладчиками: все 100 адресов находятся; время от 2 до
  38 с в зависимости от нагрузки узла, бюджет в 60 запросов часто не хватает;
- mainnet: 1000 событий ≈ 2 леджера — сутки жизни кампании тысячи запросов;
- Horizon операции по адресу контракта не отдаёт.

Контракт вернул список вкладчиков — сайт читает его у самого контракта.

## Страницы

1. `GET /contracts/crowdfunding` — карточки активных кампаний: имя, собрано /
   цель, число вкладчиков, дедлайн; ссылка на создание.
2. `GET /contracts/crowdfunding/create` — форма: адрес создателя (подписывает),
   имя, описание, получатель выплаты, цель (EURMTL), дедлайн (UTC), галочки
   «принимать сверх цели» и «выплатить в любом случае». Показывает плату и
   ограничения из `limits()`; проверяет имя, описание и срок до симуляции. Имя
   обязательно, описание нет. `POST /contracts/crowdfunding/create/prepare` →
   flow, URI, QR, адрес кампании; после подписи — ссылка на страницу кампании.
3. `GET /contracts/crowdfunding/<address>` — 404, если `is_campaign` = false
   или `campaign.factory()` ≠ фабрика. Карточка: статус, имя, описание,
   создатель, получатель, цель, собрано, дедлайн, число вкладчиков, галочки;
   `?investor=<addr>` — вклад этого адреса. Действия — каждое через
   `POST /contracts/crowdfunding/<address>/actions/<action>/prepare`:
   - `invest` — пока `Active`, до дедлайна и не заполнена: адрес + сумма;
   - `finalize` — после дедлайна или когда заполнена, может любой;
   - `refund` — в `Refunding`: вкладчик забирает свой вклад;
   - `refund_chunk` — в `Refunding`: номер куска из `investor_chunk_count()`, адреса
     куска сайт читает из `investors(n)` и показывает до подписи.

Callback (`/contracts/callback/<id>`) сабмитит в сеть, записанную во flow
(`rpc_url`, `network_passphrase`).

## Файлы

- `other/config_reader.py` — `crowdfunding_factory_id`, `crowdfunding_rpc_url`,
  `crowdfunding_network_passphrase`.
- `other/stellar_soroban.py` — `network_passphrase` в подготовке и сабмите;
  `_rpc_result` (ошибка JSON-RPC в теле ответа 200); новые
  `read_network_health`, `read_contract_events`,
  `read_contract_instance_wasm_hash`,
  `prepare_contract_transaction_uri_with_footprint`.
- `services/contracts/flow_service.py` — `rpc_url` и `network_passphrase` во flow.
- `services/contracts/handlers/crowdfunding_contract.py` — новый: константы,
  разбор ответов, валидация форм по `limits()`, адрес кампании из salt, чтение
  списка и карточки, подготовка действий.
- `services/contracts/registry.py` — запись раздела «Crowdfunding».
- `routers/contracts.py` — маршруты трёх страниц и prepare-действий; callback
  по сети flow.
- `templates/crowdfunding_list.html`, `templates/crowdfunding_create.html`,
  `templates/crowdfunding_detail.html` — новые;
  `_crowdfunding_create_form.html`, `_crowdfunding_sign_panel.html` — частичные
  шаблоны (форма создания встраивается в список и в отдельную страницу, панель
  подписи общая для всех действий).
- `static/css/crowdfunding.css`, `static/js/crowdfunding.js` — стили раздела и
  общая логика форм: подготовка транзакции, панель подписи, опрос статуса, MMWB,
  относительное время, быстрые сроки, счётчики байт, копирование адресов.
- `tests/fixtures/xdr/crowdfunding_factory_instance_entry.xdr` — настоящая
  запись инстанса testnet-фабрики.
- `tests/services/test_crowdfunding_contract.py` — новый;
  `tests/services/test_stellar_soroban.py`, `tests/routers/test_contracts.py` —
  дополнения.
- `docs/exec-plans/active/2026-12-22-crowdfunding-site.md` — этот план.

## Верификация (23 декабря 2026)

- `just check-changed`, `just types` (0 errors), `just arch-test` — passed.
- `just test` — 1235 passed, 29 skipped; покрытие 77.70 %.
- UX-версия страниц снята headless-chromium на testnet-данных: список с
  карточками, форма создания, страница сбора в состояниях Paid и Finalize.
- Симуляция нового `create_campaign` на testnet работает (типизированные ошибки
  контракта вместо падения VM).
- Живой прогон через локальный сервер (приложение как в тестах, SQLite) на
  testnet-фабрике v8, подпись тестовой идентичностью `alice`:
  - кампания A `CA4QMUI3GEJMDHIVEUIORILT53JYWTTNIRN4PI4UECDLG5JSEQJEJKEA`:
    создание (плата 1 EURMTL) → карточка с именем и описанием → вклад 2 →
    «ваш вклад 2 EURMTL» → кампания заполнена, «Завершить» доступен до дедлайна →
    `Paid`, из активного списка исчезла;
  - кампания B `CD4MWVA3CNAICM6KGG4CCXNI76KZTO6WA3DRMGYXJGXW6366N24FM5PD`: цель
    100, дедлайн через 11 минут → вклад 1 → после дедлайна `finalize` →
    `Refunding`, предложены «Забрать свой вклад» и «Вернуть кусок» →
    `refund_chunk(0)` → вклад вернулся, `Closed`, из списка исчезла;
  - всего с `alice` ушло 2 EURMTL (две платы за создание) и газ в XLM;
  - старая кампания (wasm v4, без новых ручек): список её показывает, прямая
    ссылка открывается без имени и описания.

Наблюдения:

- URI создания не влезает в QR — страница прячет QR, оставляет ссылку на
  кошелёк и кнопку MMWB.
- `invest` для аккаунта без трастлайна на токен падает на симуляции
  (`Error(Contract, #13)`) — сайт отвечает 500 с текстом SDK.
- Фабрика `get_campaign_summary` падает на кампаниях из старого wasm (сводка без
  имени), поэтому сайт читает `summary()` у самой кампании и пропускает
  недоступные; ручки, которых у старой версии может не быть (`description`,
  `investor_chunk_count`, `max_refund_batch`), читаются с значением по умолчанию.

## Открыто

- Mainnet: фабрика задеплоена 23 декабря, её адрес — значение по умолчанию в
  коде; через RPC сайта читается (версия 8, токен EURMTL, плата 1 EURMTL), симуляция
  `create_campaign` на mainnet-RPC работает. Живой прогон создания на mainnet —
  за владельцем (стоит 1 EURMTL и требует аккаунта с EURMTL).
- «Восстановить записи» для поздних возвратов — отложено.
- Админские ручки (продление, `upgrade`, `withdraw`, `rescue`) — на сайте нет.
