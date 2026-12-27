import secrets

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
