"""Конфигурация сервиса, загружаемая из переменных окружения / .env."""

import re
from email.utils import formataddr
from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки приложения.

    Все значения читаются из переменных окружения (регистр не важен) или из `.env`.
    Секреты хранятся в `SecretStr`, чтобы не попадать в логи и repr.
    """

    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        case_sensitive=False,
        extra='ignore',
    )

    # --- «Мой налог» ---
    tax_inn: str = Field(..., min_length=10, max_length=12, pattern=r'^\d{10,12}$')
    tax_password: SecretStr
    my_tax_redis_prefix: str = 'my_tax'
    my_tax_session_ttl: int = Field(default=3600, ge=60)

    # --- Redis ---
    redis_url: str = 'redis://localhost:6379/0'
    idempotency_ttl: int = Field(default=2_592_000, ge=1)

    # --- Qtickets ---
    qtickets_webhook_secret: SecretStr = SecretStr('')
    # Идентификатор получателя платежей (ЛК Qtickets → Финансы → Баланс).
    # Заказы с другим payment_id — покупки через агента, чек не создаётся.
    qtickets_payment_id: int = Field(..., gt=0)

    # --- SMTP ---
    smtp_host: str = 'localhost'
    smtp_port: int = Field(default=25, ge=1, le=65_535)
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_from_name: str | None = None
    smtp_bcc: Annotated[list[str], NoDecode] = Field(default_factory=list)
    smtp_timeout: float = Field(default=30.0, gt=0)
    smtp_use_tls: bool = False

    # --- Письмо ---
    email_subject: str = Field(default='Ваш чек по заказу на «{{ event_name }}»', min_length=1)

    # --- API ---
    api_prefix: str = '/api'

    # --- Прочее ---
    event_timezone: str = 'Europe/Moscow'
    receipt_url_template: str = 'https://lknpd.nalog.ru/api/v1/receipt/{inn}/{uuid}/print'
    log_level: str = 'INFO'

    @property
    def webhook_secret(self) -> str:
        """Секрет вебхука в виде обычной строки (пустая строка — проверка отключена)."""
        return self.qtickets_webhook_secret.get_secret_value()

    @property
    def smtp_from_address(self) -> str:
        """Адрес отправителя: `SMTP_FROM`, иначе `SMTP_USER`, иначе `noreply@localhost`."""
        return self.smtp_from or self.smtp_user or 'noreply@localhost'

    @property
    def smtp_from_header(self) -> str:
        """Значение заголовка `From` с отображаемым именем, если оно задано.

        Кириллица в имени кодируется по RFC 2047 (`=?utf-8?b?...?=`).
        """
        if not self.smtp_from_name:
            return self.smtp_from_address
        return formataddr((self.smtp_from_name, self.smtp_from_address))

    @field_validator('smtp_user', 'smtp_password', 'smtp_from', 'smtp_from_name', mode='before')
    @classmethod
    def _empty_smtp_value_to_none(cls, value: object) -> object:
        """Пустые строки из env (`SMTP_USER=` и т.п.) считать отсутствующим значением."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator('smtp_bcc', mode='before')
    @classmethod
    def _split_smtp_bcc(cls, value: str | list[str]) -> list[str]:
        """Разобрать `SMTP_BCC` в список адресов.

        В env адреса задаются через запятую или точку с запятой;
        список из кода также принимается и нормализуется.
        """
        parts = re.split(r'[,;]', value) if isinstance(value, str) else value
        return [part.strip() for part in parts if part.strip()]

    @field_validator('api_prefix')
    @classmethod
    def _normalize_api_prefix(cls, value: str) -> str:
        """Привести префикс к виду `/api`; пустая строка отключает префикс."""
        prefix = value.strip()
        if not prefix or prefix == '/':
            return ''
        return '/' + prefix.strip('/')


@lru_cache
def get_settings() -> Settings:
    """Кэшированный экземпляр настроек."""
    # Аргументы берутся из переменных окружения; pyright не знает об этом
    # поведении pydantic-settings.
    return Settings()  # pyright: ignore[reportCallIssue]
