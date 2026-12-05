"""Spring에서 호출하는 내부 API의 공통 키 검사."""

import hmac

from app.common.errors import BusinessException, ErrorCode
from app.core.config import get_settings


def authenticate_internal_key(internal_key: str | None) -> None:
    configured = get_settings().internal_key
    if configured is None:
        raise BusinessException(ErrorCode.UNAUTHORIZED)
    expected = configured.get_secret_value()
    if (
        not internal_key
        or not expected
        or not hmac.compare_digest(internal_key.encode(), expected.encode())
    ):
        raise BusinessException(ErrorCode.UNAUTHORIZED)
