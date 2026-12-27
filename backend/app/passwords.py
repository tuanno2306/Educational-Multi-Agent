import re
import secrets

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz"
DIGITS = "23456789"
ALPHABET = LETTERS + DIGITS


def generate_password(length: int = 10) -> str:
    if length < 2:
        raise ValueError("Độ dài mật khẩu phải từ 2 ký tự trở lên.")
    while True:
        chars = [secrets.choice(ALPHABET) for _ in range(length)]
        if any(ch in LETTERS for ch in chars) and any(ch in DIGITS for ch in chars):
            return "".join(chars)
