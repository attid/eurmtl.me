# Подготовка БД для Sign Tools

До запуска новой версии создать таблицу снимков в целевой БД. Существующая
таблица t_transactions должна быть доступна. Из корня проекта в окружении
приложения с настроенным DSN выполнить однократно.

```sh
uv run python - <<'PY'
from sqlalchemy import create_engine
from db.sql_models import TransactionAnalysis
from other.config_reader import config

engine = create_engine(config.db_dsn, pool_pre_ping=True)
TransactionAnalysis.__table__.create(engine, checkfirst=True)
engine.dispose()
PY
```

Команда использует синхронный DSN, как точка входа db/sql_models.py. Создаётся
только t_transaction_analysis с ключом hash и текстовым полем snapshot.
Для чистой установки таблица входит в Base.metadata.create_all.

После выкладки запрос GET /sign_tools/<hash>/analysis для существующей транзакции
возвращает 200 и JSON null до первой проверки или объект снимка после неё.
Проверка не требует отправки транзакции. При откате приложения таблицу можно
оставить, предыдущая версия её не использует.
