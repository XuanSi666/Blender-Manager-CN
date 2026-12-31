"""插件名称首字母与拼音顺序辅助。

不引入第三方拼音库：GB2312 一级汉字本身就是按拼音排序的，
用它的区位码可以低成本得到首字母和近似拼音顺序。
"""
from __future__ import annotations

# GB2312 一级汉字区（按拼音排序）的起始区位码
_BOUNDARIES: tuple[tuple[int, str], ...] = (
    (0xB0A1, "A"), (0xB0C5, "B"), (0xB2C1, "C"), (0xB4EE, "D"),
    (0xB6EA, "E"), (0xB7A2, "F"), (0xB8C1, "G"), (0xB9FE, "H"),
    (0xBBF7, "J"), (0xBFA6, "K"), (0xC0AC, "L"), (0xC2E8, "M"),
    (0xC4C3, "N"), (0xC5B6, "O"), (0xC5BE, "P"), (0xC6DA, "Q"),
    (0xC8BB, "R"), (0xC8F6, "S"), (0xCBFA, "T"), (0xCDDA, "W"),
    (0xCEF4, "X"), (0xD1B9, "Y"), (0xD4D1, "Z"),
)

LETTERS = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + ("#",)


def _gb_code(char: str) -> int | None:
    try:
        raw = char.encode("gb2312")
    except (UnicodeEncodeError, LookupError):
        return None
    if len(raw) != 2:
        return None
    return (raw[0] << 8) | raw[1]


def initial_of(name: str) -> str:
    """返回名称首字母：中文按拼音，英文取首字母，数字/符号归到 #。"""
    for char in (name or "").strip():
        if char.isascii() and char.isalpha():
            return char.upper()
        if "\u4e00" <= char <= "\u9fff":
            code = _gb_code(char)
            if code is None:
                continue
            letter = "#"
            for boundary, mapped in _BOUNDARIES:
                if code >= boundary:
                    letter = mapped
                else:
                    break
            return letter
        if char.isdigit():
            return "#"
    return "#"


def sort_key(name: str) -> tuple:
    """先按首字母分组，再按近似拼音顺序排序，保证中文名也大致按拼音排列。"""
    text = (name or "").strip()
    letter = initial_of(text)
    order = LETTERS.index(letter) if letter in LETTERS else len(LETTERS)
    first = text[:1]
    code = 0
    if first and "\u4e00" <= first <= "\u9fff":
        code = _gb_code(first) or 0
    return (order, code, text.lower())
