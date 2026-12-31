"""Reads what is typed after `goals done`, `goals log` and `goals edit`: which goal, how much, and which day.

Nothing here has a clock or a store. Words are given as a list, as they were typed.
"""

import re
from datetime import date, timedelta

from retep import goalreading, goals, todo

# A number as it may be typed: 1, +2, 74kg, $50, 50€, 20%.
TYPED = re.compile(r"([+-]?[$€£]?\d[\d.,]*)([^\W\d_]+|[$€£%])")
STARTS_A_NUMBER = re.compile(r"[+-]?[$€£]?\d")
CURRENCIES = {
    "$": ("$", "dollar", "dollars", "buck", "bucks", "usd"), "€": ("€", "euro", "euros", "eur"),
    "£": ("£", "gbp", "quid"),
}
WEIGHTS = (("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"), ("lb", "lbs", "pound", "pounds"))
KILOMETRES = ("km", "kms", "kilometer", "kilometers", "kilometre", "kilometres")
METRES = ("m", "meter", "meters", "metre", "metres")
SAME = (
    *CURRENCIES.values(), *WEIGHTS, ("%", "percent"), KILOMETRES, ("mi", "mile", "miles"), METRES,
    ("h", "hr", "hrs", "hour", "hours"), ("min", "mins", "minute", "minutes"),
)
# Things of which nobody means one when they say that they did it.
PARTS = (
    "page", "word", "step", "minute", "min", "hour", "hr", "rep", "push-up", "pushup", "pull-up", "pullup", "sit-up",
    "situp", "squat", "burpee", "calorie", "point", "view", "follower", "subscriber", "download", "user", "chf",
)
# What may say how long a day of a habit was, beside SAME.
EFFORTS = (*PARTS, "lap", "length", "yard", "set", "round", "song", "chapter", "k")
# Of these, "5k" are five thousand. Of km it is five.
IN_THOUSANDS = (
    *goalreading.IN_MILLIONS, *goals.MONEY_WORDS, *goals.MONEY_SIGNS, "calorie", "calories", "point", "points",
    *METRES,
)
# "1/2" after a number is a half and no day. 2 12/28 is a number and a day.
FRACTION = re.compile(r"([1-9])/(2|3|4|5|8|10)")
DAYS = "A day can be yesterday, mon, 4th, 4 Jan, 1/4 (month first) or 2 days ago."
# How often or by when, without what: these words change a goal, and leave its name.
ONLY_WHEN = re.compile(
    r"(?:(?:\d+|once|twice|thrice|one|two|three|four|five|six|seven)\s*(?:x|×|times|time|days|day)?\s*(?:(?:a|per)\s+|/\s*)week"
    r"|daily|every\s+day|weekly|(?:by|before|until)\s+.+)$",
    re.I,
)


def split_day(words: list[str], today: date) -> tuple[list[str], date | None]:
    """Take the day off the end, such as yesterday, monday, 3 days ago, 12/27 or dec 27.

    A weekday, and a day such as 4th, is the last such day, today included. A date without a year is the nearest one.
    "31 dec 26" is read as a day with its year: see other_day.
    """
    for length in (5, 4, 3, 2, 1):
        if len(words) > length:
            day = _day(" ".join(words[-length:]).casefold(), today)
            if day is not None:
                rest = words[:-length]
                if len(rest) > 1 and rest[-1].casefold() in ("on", "for"):
                    rest = rest[:-1]
                return rest, day
    return words, None


def split_days(words: list[str], today: date) -> tuple[list[str], list[date]]:
    """Take one or more days off the end, as in "gym tue, thu and yesterday", or else one off the start.

    The days are in the order they were said, each once. At least one other word is left.
    """
    rest = []
    for word in words:
        # "tue," and "tue ," are one day and the next.
        if word.strip(","):
            rest.append(word.rstrip(","))
    days = []
    while True:
        left = rest
        if days and len(rest) > 1 and rest[-1].casefold() in ("and", "&"):
            left = rest[:-1]
        left, day = split_day(left, today)
        if day is None:
            break
        rest = left
        if day not in days:
            days.insert(0, day)
    if not days:
        for length in (4, 3, 2, 1):
            if not days and len(rest) > length:
                day = _day(" ".join(rest[:length]).casefold(), today)
                if day is not None:
                    days.append(day)
                    rest = rest[length:]
    return rest, days


def other_day(words: list[str], today: date) -> tuple[str, date] | None:
    """Return the second reading of an end such as "31 dec 26": the number 31, and the 26th. None if it has only one."""
    if len(words) < 4 or not re.fullmatch(r"\d{1,2}", words[-3]) or not re.fullmatch(r"\d{2}", words[-1]):
        return None
    day = _day(" ".join(words[-2:]).casefold(), today)
    return None if day is None else (words[-3], day)


def spelled(day: date) -> str:
    """Write a day so that no number before it can be taken for a part of it: "on dec 26"."""
    return f"on {day.strftime('%b').casefold()} {day.day}"


def fraction(words: list[str]) -> tuple[str, float, tuple[int, int]] | None:
    """Find a number with a fraction, as in "74 1/2", which may be 74.5, or 74 and a day.

    Returns the number as typed, its value with the fraction, and the month and day as (month, day).
    """
    for place in range(1, len(words)):
        part = FRACTION.fullmatch(words[place])
        value = goalreading.number(words[place - 1].removeprefix("+"))
        if part is not None and value is not None and int(part.group(1)) < int(part.group(2)):
            share = int(part.group(1)) / int(part.group(2))
            return words[place - 1], value - share if value < 0 else value + share, (int(part.group(1)), int(part.group(2)))
    return None


def _day(text: str, today: date) -> date | None:
    if text in ("today", "tonight", "this morning", "this afternoon", "this evening"):
        return today
    if text in ("yesterday", "last night", "yesterday morning", "yesterday afternoon", "yesterday evening"):
        return today - timedelta(days=1)
    if text == "tomorrow":
        return today + timedelta(days=1)
    ago = re.fullmatch(r"(\d{1,3}|an?|one|two|three) (day|week)s? ago", text)
    if ago is not None:
        count = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}.get(ago.group(1)) or int(ago.group(1))
        return today - timedelta(days=count * (7 if ago.group(2) == "week" else 1))
    weekday = re.fullmatch(r"(last )?([a-z]{3,9})", text)
    if weekday is not None:
        for number, name in enumerate(todo.WEEKDAYS):
            if name.startswith(weekday.group(2)):
                back = (today.weekday() - number) % 7
                return today - timedelta(days=7 if weekday.group(1) and back == 0 else back)
        return None
    exact = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if exact is not None:
        return _date(int(exact.group(1)), int(exact.group(2)), int(exact.group(3)))
    of_month = re.fullmatch(r"(?:the )?(\d{1,2})(?:st|nd|rd|th)", text)
    if of_month is not None:
        return _last_of_month(int(of_month.group(1)), today)
    slashed = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?", text)
    if slashed is not None:
        return _nearest(int(slashed.group(1)), int(slashed.group(2)), slashed.group(3), today)
    named = re.fullmatch(r"([a-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,?(?: (\d{4}|\d{2}))?", text)
    if named is not None:
        return _nearest(_month(named.group(1)), int(named.group(2)), named.group(3), today)
    named = re.fullmatch(r"(?:the )?(\d{1,2})(?:st|nd|rd|th)?(?: of)? ([a-z]{3,9})\.?,?(?: (\d{4}|\d{2}))?", text)
    if named is not None:
        return _nearest(_month(named.group(2)), int(named.group(1)), named.group(3), today)
    return None


def _month(word: str) -> int:
    for number, name in enumerate(todo.MONTHS, 1):
        if name.startswith(word):
            return number
    return 0


def _last_of_month(number: int, today: date) -> date | None:
    """Return the last day with this number in its month, today included."""
    if not 1 <= number <= 31:
        return None
    day = today
    while day.day != number:
        day -= timedelta(days=1)
    return day


def _nearest(month: int, day: int, year: str | None, today: date) -> date | None:
    if year is not None:
        return _date(int(year) + (2000 if len(year) == 2 else 0), month, day)
    best = None
    for each in (today.year - 1, today.year, today.year + 1):
        found = _date(each, month, day)
        if found is not None and (best is None or abs(found - today) < abs(best - today)):
            best = found
    return best


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def find(items: list[dict], words: list[str]) -> list[dict]:
    """Return the goals that the words mean. "weight" also means one that is followed in kg or lb."""
    found = goalreading.find(items, " ".join(words))
    if not found and " ".join(words).casefold() in ("weight", "my weight"):
        for item in items:
            if _is_among(item["unit"], WEIGHTS):
                found.append(item)
    return found


def _is_among(unit: str, groups: tuple) -> bool:
    for group in groups:
        if unit.casefold() in group:
            return True
    return False


def split_amount(items: list[dict], words: list[str], is_log: bool = False) -> tuple[list[dict], list[str]]:
    """Split "books 2" or "2 books" into the goals that fit and the words of the amount, which may be none.

    A number may also be part of the title: see _is_said. With is_log, one at the end never is.
    """
    if is_log and len(words) > 1 and STARTS_A_NUMBER.match(words[-1]):
        found = find(items, words[:-1])
        if found:
            return found, words[-1:]
    whole = find(items, words)
    for goal in whole:
        if todo.key_of(goal["title"]) == todo.key_of(" ".join(words)):
            return whole, []
    for place in range(len(words) - 1, 0, -1):
        if STARTS_A_NUMBER.match(words[place]):
            found = find(items, words[:place])
            if found:
                for goal in whole:
                    if _is_said(goal, words, place):
                        return whole, []
                return found, words[place:]
    if len(words) > 1 and STARTS_A_NUMBER.match(words[0]):
        # "2 pies" of a goal to bake 2 pies.
        for goal in whole:
            if goal["kind"] in ("count", "measure") and goalreading.number(words[0]) == goal["target"] and not _is_said(goal, words, 0):
                return [goal], words[:1]
    if whole:
        return whole, []
    if words and STARTS_A_NUMBER.match(words[0]):
        for place in range(1, len(words)):
            found = find(items, words[place:])
            if found:
                return found, words[:place]
    return [], []


def _is_said(goal: dict, words: list[str], place: int) -> bool:
    """Say whether the number at a place only repeats the title, as in "read 24 books" of a goal of 24 books.

    That is so if the words before it follow the title up to its number. In "books 24" they do not.
    """
    if goal["kind"] != "count" or goalreading.number(words[place]) != goal["target"]:
        return False
    before = []
    for piece in goal["title"].split():
        if goalreading.number(piece) == goal["target"]:
            return (not before) if place == 0 else bool(before) and _is_in_order(words[:place], " ".join(before))
        before.append(piece)
    return False


def read_amount(words: list[str], unit: str, is_saved: bool = False) -> float | None:
    """Read an amount in a goal's unit. None if it is no number. is_saved says that it is money without a unit.

    Raises ValueError for another unit, or for words that are none: no word is ever ignored.
    """
    if not words:
        return None
    currency = _currency(unit)
    typed = words[0].removeprefix("+")
    said = words[1:]
    value = goalreading.number(typed, currency is not None)
    if value is None:
        parts = TYPED.fullmatch(typed)
        if parts is None:
            return None
        value = goalreading.number(parts.group(1), currency is not None)
        said = [parts.group(2), *said]
    if value is None:
        return None
    sign = re.search(r"[$€£]", typed)
    if sign is not None and sign.group() not in said:
        said = [sign.group(), *said]
    if typed[-1] in "kK" and not said:
        name = unit.casefold()
        if name in KILOMETRES:
            value /= 1000  # A run of 5k.
        elif not is_saved and (not name or name.split()[-1] not in IN_THOUSANDS):
            counted = f"This goal is counted in {unit}. " if unit else ""
            raise ValueError(f"{typed} can be {value / 1000:g} km or {value:.0f}. {counted}Write the number in full.")
    for word in said:
        if unit and not _is_unit(word, unit):
            raise ValueError(f"This goal is counted in {unit}, not in {' '.join(said)}. {DAYS}")
        if not unit and not _is_effort(word):
            raise ValueError(f'"{" ".join(said)}" is neither a unit nor a day. {DAYS}')
    return value


def says_how_much(words: list[str]) -> bool:
    """Say whether words are a plain amount with a unit, as "1500 m" or "30min", and so no day."""
    parts = re.fullmatch(r"(\d[\d.,]*)\s?([^\W\d_]+(?:-[^\W\d_]+)?)", " ".join(words))
    if parts is None or not goalreading.number(parts.group(1)):
        return False
    return _is_effort(parts.group(2))


def _is_effort(word: str) -> bool:
    name = word.casefold()
    return _is_among(name, SAME) or name in EFFORTS or name.removesuffix("s") in EFFORTS


def _currency(unit: str) -> str | None:
    for sign, names in CURRENCIES.items():
        if unit.casefold() in names:
            return sign
    return None


def _is_unit(word: str, unit: str) -> bool:
    for group in SAME:
        if word.casefold() in group and unit.casefold() in group:
            return True
    return bool(goalreading.find([{"id": 0, "title": unit}], word)) and not word.isdecimal()


def is_whole(goal: dict) -> bool:
    """Say whether "done" can mean one more of what a goal counts, as with books but not with km."""
    unit = goal["unit"].casefold()
    if goal["kind"] != "count" or not unit or goal["target"] != int(goal["target"]) or goal["target"] > 366:
        return False
    if _is_among(unit, SAME) or unit in goals.MEASUREMENTS or unit in goals.MONEY_WORDS:
        return False
    for part in PARTS:
        if goalreading.find([{"id": 0, "title": unit.split()[-1].replace("-", "")}], part.replace("-", "")):
            return False
    return True


def split_name(items: list[dict], words: list[str]) -> tuple[list[dict], list[str]]:
    """Split "learn piano one sonata" into the goals that its first words name, and the other words.

    As many words belong to the name as a title has in this order, so that a goal can be said anew:
    "read Read 30 books". At least one word is left.
    """
    for length in range(len(words) - 1, 0, -1):
        found = []
        for item in items:
            if _is_in_order(words[:length], item["title"]):
                found.append(item)
        # "the" alone names none, also if a title begins with it.
        if find(found, words[:length]):
            return found, words[length:]
    if len(words) > 1:
        return find(items, words[:1]), words[1:]
    return [], []


def _is_in_order(words: list[str], title: str) -> bool:
    if words[0].lstrip("#").isdecimal():
        return False  # That is a goal's number.
    pieces = []
    for piece in todo.key_of(title).split():
        pieces.append({"id": 0, "title": piece})
    place = 0
    for word in words:
        while place < len(pieces) and not goalreading.find([pieces[place]], word):
            place += 1
        if place == len(pieces):
            return False
        place += 1
    return True


def anew(goal: dict, words: str) -> str:
    """Return a goal's new words. "5x a week" or "by June" alone keeps its name."""
    if ONLY_WHEN.fullmatch(words):
        return f"{goal['title']} {words}"
    return words
