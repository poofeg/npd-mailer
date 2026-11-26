"""Доменные исключения приложения."""


class IgnoredWebhookError(Exception):
    """Событие не подлежит обработке: ответ 200 без создания чека."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
