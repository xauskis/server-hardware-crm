"""Сумма прописью — обязательный реквизит счетов и УПД."""

from __future__ import annotations

from decimal import Decimal

ONES_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
ONES_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
TEENS = [
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
    "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
]
TENS = [
    "", "", "двадцать", "тридцать", "сорок", "пятьдесят",
    "шестьдесят", "семьдесят", "восемьдесят", "девяносто",
]
HUNDREDS = [
    "", "сто", "двести", "триста", "четыреста", "пятьсот",
    "шестьсот", "семьсот", "восемьсот", "девятьсот",
]

SCALES = [
    (("", "", ""), True),
    (("тысяча", "тысячи", "тысяч"), False),
    (("миллион", "миллиона", "миллионов"), True),
    (("миллиард", "миллиарда", "миллиардов"), True),
]

RUBLE = ("рубль", "рубля", "рублей")
KOPECK = ("копейка", "копейки", "копеек")


def plural(number: int, forms: tuple[str, str, str]) -> str:
    """Русское согласование: 1 рубль, 2 рубля, 5 рублей."""
    n = abs(number) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    if n == 1:
        return forms[0]
    if 2 <= n <= 4:
        return forms[1]
    return forms[2]


def _triple_to_words(number: int, masculine: bool) -> list[str]:
    ones = ONES_M if masculine else ONES_F
    words: list[str] = []
    hundreds, rest = divmod(number, 100)
    if hundreds:
        words.append(HUNDREDS[hundreds])
    if 10 <= rest <= 19:
        words.append(TEENS[rest - 10])
    else:
        tens, units = divmod(rest, 10)
        if tens:
            words.append(TENS[tens])
        if units:
            words.append(ones[units])
    return words


def int_to_words(number: int) -> str:
    if number == 0:
        return "ноль"

    triples: list[int] = []
    remaining = number
    while remaining:
        remaining, triple = divmod(remaining, 1000)
        triples.append(triple)

    words: list[str] = []
    for index in range(len(triples) - 1, -1, -1):
        triple = triples[index]
        if not triple:
            continue
        scale_forms, masculine = SCALES[index]
        words.extend(_triple_to_words(triple, masculine))
        if scale_forms[0]:
            words.append(plural(triple, scale_forms))
    return " ".join(words)


def rubles_in_words(amount: Decimal | float | int) -> str:
    """1234.50 → «Одна тысяча двести тридцать четыре рубля 50 копеек»."""
    if not isinstance(amount, Decimal):
        amount = Decimal(str(amount))
    amount = amount.quantize(Decimal("0.01"))
    negative = amount < 0
    amount = abs(amount)

    rubles = int(amount)
    kopecks = int((amount - rubles) * 100)

    text = f"{int_to_words(rubles)} {plural(rubles, RUBLE)} "
    text += f"{kopecks:02d} {plural(kopecks, KOPECK)}"
    text = text.strip()
    text = text[0].upper() + text[1:]
    return f"минус {text}" if negative else text
