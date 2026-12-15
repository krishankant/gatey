"""Errors. A ProviderError carries what the gateway needs to decide what to do next."""

from __future__ import annotations


class ProviderError(Exception):
    def __init__(self, status: int, message: str, retryable: bool, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


class ProviderTimeout(ProviderError):
    def __init__(self, message: str = "the provider did not answer in time"):
        super().__init__(504, message, retryable=True)


class ProviderUnavailable(ProviderError):
    def __init__(self, message: str, retryable: bool = True):
        super().__init__(503, message, retryable=retryable)


class ConfigError(Exception):
    pass


class GatewayHTTPError(Exception):
    """An error the gateway returns to its client, in the OpenAI error shape."""

    def __init__(self, status: int, message: str, type: str, code: str | None = None, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.headers = headers
        self.status = status
        self.message = message
        self.type = type
        self.code = code

    def body(self) -> dict:
        return {"error": {"message": self.message, "type": self.type, "code": self.code}}
