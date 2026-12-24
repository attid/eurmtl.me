import os

from environs import Env
from pydantic import SecretStr, ConfigDict
from pydantic_settings import BaseSettings
from quart import session

env = Env()
env.read_env()

start_path = os.path.dirname(os.path.dirname(__file__))
dotenv_path = os.path.join(start_path, ".env")
SECRETS_DIR = "/run/secrets"


def get_secrets_dir() -> str | None:
    if os.path.isdir(SECRETS_DIR):
        return SECRETS_DIR
    return None


class Settings(BaseSettings):
    model_config = ConfigDict(
        env_file=dotenv_path,
        env_file_encoding="utf-8",
        extra="allow",
        secrets_dir=get_secrets_dir(),
    )

    db_dsn: str
    secret_key: SecretStr
    eurmtl_key: SecretStr
    mmwb_token: SecretStr
    domain: str
    domain_account_id: str
    domain_key: SecretStr
    skynet_token: SecretStr
    cloudflare_secret_key: SecretStr
    yandex_secret_key: SecretStr
    sentry_dsn: str
    test_user_id: int = 0
    port: int = 8000
    test_mode: bool = False
    grist_token: SecretStr
    rely_grist_token: SecretStr = SecretStr("")
    grist_income: str
    # Накопление событий перед фоновой актуализацией пометок в тексте чтения D2.
    d2_marks_debounce: float = 30.0
    telegram_api_url: str | None = None
    telegram_login_client_id: str = ""
    telegram_login_client_secret: SecretStr = SecretStr("")
    telegram_login_redirect_uri: str | None = None
    # Краудфандинг: фабрика кампаний. Значения по умолчанию — mainnet; на проде
    # этих параметров в ENV нет и не будет, любое изменение — только через код.
    # Testnet включается переопределением в локальном запуске.
    crowdfunding_factory_id: str = (
        "CDIYTP27M6XV4K2DKLMT3GUR3BFMJV2U74OQIMJX2Q2JUKEEBIXPWGGY"
    )
    crowdfunding_rpc_url: str = "https://soroban-rpc.mainnet.stellar.gateway.fm"
    crowdfunding_network_passphrase: str = (
        "Public Global Stellar Network ; September 2015"
    )
    # Адрес Horizon. Значение по умолчанию — публичный mainnet; на проде этого
    # параметра в ENV нет и не будет, любое изменение — только через код.
    # Тесты переключают его на локальный эмулятор (tests/fixtures/horizon.py).
    horizon_url: str = "https://horizon.stellar.org"


config = Settings()

if env.str("ENVIRONMENT", "test") == "production":
    config.test_mode = False
else:
    config.test_mode = True


def update_test_user():
    if config.test_mode:
        data = {
            "id": config.test_user_id,
            "username": "itolstov",
            "photo_url": "https://yastatic.net/s3/home/div/new_app/bender/weather/weather_new_2023/bkn_n.svg",
        }
        session["userdata"] = data
        session["user_id"] = data["id"]
