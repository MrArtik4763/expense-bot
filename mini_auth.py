"""Проверка подлинности Telegram Mini App initData.

Алгоритм из документации Telegram (https://core.telegram.org/bots/webapps):
1. Разобрать initData как query string.
2. data_check_string = пары key=value, отсортированные по ключу, через '\\n'.
3. secret_key = HMAC_SHA256(key="WebAppData", message=bot_token).
4. Ожидаемый hash = hex(HMAC_SHA256(key=secret_key, message=data_check_string)).
5. Сравнение через hmac.compare_digest (постоянное время).

Доверять можно только результату этой проверки: ни initDataUnsafe, ни user_id
из тела запроса никогда не используются как источник идентичности.
"""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


class InitDataError(Exception):
    """initData отсутствует, повреждено, подделано или просрочено."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def validate_init_data(init_data, bot_token, max_age_seconds, now_ts=None):
    """Проверяет initData и возвращает распарсенные поля (user — dict)."""
    if not init_data or not isinstance(init_data, str):
        raise InitDataError("INVALID_INIT_DATA", "initData отсутствует")
    if not bot_token:
        raise InitDataError("BOT_TOKEN_MISSING", "BOT_TOKEN не задан на сервере")

    pairs = parse_qsl(init_data, keep_blank_values=True)
    data = dict(pairs)
    if len(data) != len(pairs) or any("\n" in k or "\n" in v for k,v in pairs):
        raise InitDataError("INVALID_INIT_DATA", "Повтор или перенос строки")
    received_hash = data.get("hash", "")
    if len(received_hash) != 64 or not received_hash.isascii():
        raise InitDataError("INVALID_INIT_DATA", "В initData нет подписи hash")

    # Подпись считается по всем парам, кроме самой подписи.
    check_pairs = sorted((k, v) for k, v in pairs if k != "hash")
    if not check_pairs:
        raise InitDataError("INVALID_INIT_DATA", "initData пуст")
    data_check_string = "\n".join(f"{k}={v}" for k, v in check_pairs)

    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise InitDataError("INVALID_INIT_DATA", "Подпись initData не совпадает")

    try:
        auth_date = int(data.get("auth_date", ""))
    except ValueError:
        raise InitDataError("INVALID_INIT_DATA", "auth_date отсутствует или не число")
    current = int(time.time()) if now_ts is None else now_ts
    if current - auth_date > max_age_seconds:
        raise InitDataError("INITDATA_EXPIRED", "initData устарело: повторите вход")
    if auth_date > current + 60:
        raise InitDataError("INVALID_INIT_DATA", "auth_date из будущего")

    try:
        user = json.loads(data["user"]) if data.get("user") else None
    except (ValueError, KeyError):
        raise InitDataError("INVALID_INIT_DATA", "Поле user повреждено")
    if not isinstance(user, dict) or type(user.get("id")) is not int or not 0 < user["id"] < 2**53:
        raise InitDataError("INVALID_INIT_DATA", "В initData нет пользователя")

    return {
        "user": user,
        "auth_date": auth_date,
        "query_id": data.get("query_id"),
        "start_param": data.get("start_param"),
    }
