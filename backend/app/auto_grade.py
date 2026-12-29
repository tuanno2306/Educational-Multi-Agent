"""Chấm bằng code những câu so được chắc chắn.

Nguyên tắc: chỉ kết luận khi chắc. Viết khác đáp án chưa chắc là sai, nên trả None để AI xem.
"""

from fractions import Fraction
import re
import unicodedata
from typing import Literal

LocalGrade = Literal["correct", "incorrect"]

_CHOICES = frozenset("ABCD")
_COMPARABLE_TYPES = frozenset({"fill_blank", "short_answer"})

# NFKC biến `5²` thành `52`, nên phải đổi chỉ số trên/dưới trước khi chuẩn hóa.
_SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾ⁿ", "0123456789+-()n")
_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₍₎", "0123456789+-()")
_SUPERSCRIPT_RUN = re.compile("[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾ⁿ]+")
_SUBSCRIPT_RUN = re.compile("[₀₁₂₃₄₅₆₇₈₉₊₋₍₎]+")
_VULGAR_FRACTION = re.compile("[¼½¾⅐-⅞↉]")
_DASHES = re.compile("[‐‑‒–—―−﹣－]")
_INVISIBLE = re.compile("[\u200b-\u200d\u2060\ufeff\u00ad]")

_FRACTION = re.compile(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
_SHORT_FRACTION = re.compile(r"\\[dt]?frac\s*(\d)\s*(\d)")
_SQRT = re.compile(r"\\sqrt\s*\{([^{}]*)\}")
_TEXT = re.compile(r"\\(?:text|mathrm|mathbf|mathit|operatorname)\s*\{([^{}]*)\}")
_POWER = re.compile(r"([\^_])\s*\{([^{}]*)\}")
_ATOM = re.compile(r"-?\d+(?:[.,]\d+)?|[^\W\d_]")
_LATEX_SPACES = re.compile(r"\\[,;:!> ]|\\q?quad(?![a-z])|~")
_LATEX_SYMBOLS = (
    (re.compile(r"\\(?:left|right)(?![a-z])"), ""),
    (re.compile(r"\\(?:times|cdot)(?![a-z])|[×·⋅∙*]"), "*"),
    (re.compile(r"\\pi(?![a-z])"), "π"),
    (re.compile(r"\^?\\circ(?![a-z])"), "°"),
    (re.compile(r"\\%"), "%"),
)
_AREA_VOLUME_UNIT = re.compile(r"(?<![^\W\d_])(km|hm|dam|dm|cm|mm|m)\^?([23])(?!\d)")
_NUMBER = re.compile(r"(?<![\d.,])(\d+)([.,])(\d+)(?!\d|[.,]\d)")
_SPACE_AROUND_OPERATOR = re.compile(r"\s*([+\-*/=<>^_;()])\s*")
_SPACE_AFTER_NUMBER = re.compile(r"(?<=\d) (?=[^\W\d_]|[%°])")


def _group(value: str) -> str:
    value = value.strip()
    return value if _ATOM.fullmatch(value) else f"({value})"


def _fraction(match: re.Match) -> str:
    source, start = match.string, match.start()
    text = f"{_group(match[1])}/{_group(match[2])}"
    if start and source[start - 1] in "^_":
        text = f"({text})"  # x^\frac{1}{2} khác (x^1)/2
    elif start and source[start - 1].isdigit():
        text = f" {text}"  # hỗn số 2\frac{1}{2} khác 21/2
    if source[match.end():match.end() + 1].isdigit():
        text += " "
    return text


def _power(match: re.Match) -> str:
    text = match[1] + _group(match[2])
    return text + " " if match.string[match.end():match.end() + 1].isdigit() else text


def _script(mark: str, table):
    def replace(match: re.Match) -> str:
        text = mark + _group(match[0].translate(table))
        return text + " " if match.string[match.end():match.end() + 1].isdigit() else text
    return replace


def _vulgar_fraction(match: re.Match) -> str:
    text = unicodedata.normalize("NFKC", match[0])
    before = match.string[match.start() - 1:match.start()]
    return f" {text}" if before.isdigit() else text


def _number(match: re.Match) -> str:
    whole, separator, decimals = match.groups()
    if len(decimals) == 3 and len(whole) <= 3 and whole != "0":
        return match[0]  # 1.000 có thể là một nghìn hoặc một: giữ nguyên để không khớp nhầm
    decimals = decimals.rstrip("0")
    return f"{whole}.{decimals}" if decimals else whole


def normalize_answer(value: str) -> str:
    text = _INVISIBLE.sub("", value)
    text = _SUPERSCRIPT_RUN.sub(_script("^", _SUPERSCRIPTS), text)
    text = _SUBSCRIPT_RUN.sub(_script("_", _SUBSCRIPTS), text)
    text = _VULGAR_FRACTION.sub(_vulgar_fraction, text).replace("º", "°")
    text = _DASHES.sub("-", unicodedata.normalize("NFKC", text)).replace("⁄", "/").lower()
    text = text.replace("{,}", ",").replace("$", "")
    text = _LATEX_SPACES.sub(" ", text)
    text = _TEXT.sub(r"\1", text)
    for pattern, replacement in _LATEX_SYMBOLS:
        text = pattern.sub(replacement, text)
    text = _SHORT_FRACTION.sub(r"\\frac{\1}{\2}", text)
    # Từ trong ra ngoài: \frac{\sqrt{2}}{x^{2}} cần đổi phần bên trong trước.
    for _ in range(10):
        changed = _SQRT.sub(r"√(\1)", _FRACTION.sub(_fraction, _POWER.sub(_power, text)))
        if changed == text:
            break
        text = changed
    text = re.sub(r"√\s*(\d+)", r"√(\1)", text)
    text = _AREA_VOLUME_UNIT.sub(r"\1^\2", text)
    text = re.sub(r"\s+", " ", text).strip().rstrip(".;, ")
    text = _NUMBER.sub(_number, text)
    text = _SPACE_AROUND_OPERATOR.sub(r"\1", text)
    return _SPACE_AFTER_NUMBER.sub("", text)


# Giới hạn số chữ số: Python từ chối đổi số dài hàng nghìn chữ số, mà học sinh gõ được tới 5000 ký tự.
_VALUE = re.compile(r"(-?)(?:(\d{1,15}) (?=\d+/))?(\d{1,15}(?:\.\d{1,15})?)(?:/(\d{1,15}))?(?![\d.,])([^\d+\-*/=<>^_;(].*)?")
_THOUSANDS_OR_DECIMAL = re.compile(r"[1-9]\d{0,2}\.\d{3}")


def _value(text: str) -> tuple[Fraction, str] | None:
    """(giá trị, đơn vị) của một số, phân số hoặc hỗn số viết riêng; None khi không chắc."""
    match = _VALUE.fullmatch(normalize_answer(text))
    if match is None:
        return None
    sign, whole, number, denominator, unit = match.groups()
    if _THOUSANDS_OR_DECIMAL.fullmatch(number) or (denominator is not None and int(denominator) == 0):
        return None
    value = Fraction(whole or 0) + Fraction(number) / int(denominator or 1)
    return (-value if sign else value), (unit or "").strip()


def same_value(answer: str, student_answer: str) -> bool:
    """True khi chắc chắn hai bên cùng giá trị và đơn vị, dù viết khác dạng: 6/8 và 3/4, 0,5 và 1/2.

    Chưa đủ để kết luận đúng, vì đề có thể đòi phân số tối giản.
    """
    expected = _value(answer)
    return expected is not None and _value(student_answer) == expected


def grade_locally(question_type: str, answer: str, student_answer: str) -> LocalGrade | None:
    """None nghĩa là cần AI xem."""
    if not student_answer.strip():
        return "incorrect"
    if question_type == "multiple_choice":
        expected = answer.strip().upper()
        if expected not in _CHOICES:
            return None
        return "correct" if student_answer.strip().upper() == expected else "incorrect"
    if question_type in _COMPARABLE_TYPES:
        expected = normalize_answer(answer)
        if expected and normalize_answer(student_answer) == expected:
            return "correct"
    return None
