"""Тесты разбора конфигурации."""

from typing import Any, cast

import pytest

from npd_mailer.config import Settings


def test_smtp_bcc_is_parsed_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('SMTP_BCC', 'accountant@example.com; owner@example.com')

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.smtp_bcc == ['accountant@example.com', 'owner@example.com']


def test_smtp_bcc_is_parsed_from_separated_string() -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        smtp_bcc=cast('Any', 'accountant@example.com; owner@example.com,  '),
    )

    assert settings.smtp_bcc == ['accountant@example.com', 'owner@example.com']


def test_smtp_bcc_accepts_list_and_strips_values() -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        smtp_bcc=[' accountant@example.com ', 'owner@example.com'],
    )

    assert settings.smtp_bcc == ['accountant@example.com', 'owner@example.com']


def test_smtp_defaults_point_to_local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        'SMTP_HOST',
        'SMTP_PORT',
        'SMTP_USER',
        'SMTP_PASSWORD',
        'SMTP_FROM',
        'SMTP_FROM_NAME',
        'SMTP_USE_TLS',
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.smtp_host == 'localhost'
    assert settings.smtp_port == 25
    assert settings.smtp_user is None
    assert settings.smtp_password is None
    assert settings.smtp_from_address == 'noreply@localhost'
    assert settings.smtp_from_header == 'noreply@localhost'
    assert settings.smtp_use_tls is False
    assert settings.email_subject == 'Ваш чек по заказу на «{{ event_name }}»'


def test_smtp_from_header_includes_display_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('SMTP_FROM', 'noreply@example.com')
    monkeypatch.setenv('SMTP_FROM_NAME', 'Чеки НПД')

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.smtp_from_header.startswith('=?utf-8?')
    assert settings.smtp_from_header.endswith('<noreply@example.com>')


def test_empty_smtp_values_are_treated_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('SMTP_USER', '')
    monkeypatch.setenv('SMTP_PASSWORD', '')
    monkeypatch.setenv('SMTP_FROM', '')
    monkeypatch.setenv('SMTP_FROM_NAME', '  ')

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.smtp_user is None
    assert settings.smtp_password is None
    assert settings.smtp_from is None
    assert settings.smtp_from_name is None
    assert settings.smtp_from_address == 'noreply@localhost'


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('/api', '/api'),
        ('api', '/api'),
        ('/api/v1/', '/api/v1'),
        ('', ''),
        ('/', ''),
    ],
)
def test_api_prefix_is_normalized(value: str, expected: str) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        api_prefix=value,
    )

    assert settings.api_prefix == expected
