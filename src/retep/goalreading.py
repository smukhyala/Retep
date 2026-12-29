"""The rules by which one's own words are read as goals, and by which words find a goal.

Nothing here has a clock, a store or a file: today is given. Reading the words uses fixed rules and
no model. What is not understood becomes a goal with steps, never an error. When unsure, such a
plain goal with a hint is right, and a number or a date that was guessed is not.

What a goal is, is said in goals.py.
"""

import calendar
import difflib
import math
import re
from datetime import date, datetime, timedelta

from retep import todo
from retep.goals import MEASUREMENTS, MONEY_SIGNS, MONEY_WORDS, _needs, amount_words, said_day

# The words of a list that only number or mark a line, such as "1.", "a)", "- [ ]" or "##".
MARKER = re.compile(
    r"^\s*(?:(?:[-*+–—]\s+|[•◦▪‣·]\s*)?\[[ xX]?\]\s*|[-*+–—](?:\s+|$)|[•◦▪‣·]\s*"
    r"|\(?(?:\d{1,3}[.)]|[a-zA-Z]\))(?:\s+|$)"
    r"|[0-9#*]\ufe0f?\u20e3\s*|[✅✔☑🔹🔸▫●○◆◇➤►→✓⭐🎯📌🔟]\ufe0f?\s*|>\s*|#{1,6}(?:\s+|$))"
)

NUMBER = r"(?:[1-9]\d{0,2}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d+(?:[.,]\d+)?)"
AMOUNT = re.compile(rf"(?P<money>[$€£])?(?P<digits>{NUMBER})(?P<suffix>[kKmM](?![^\W\d_]))?")
# For money, "5.000" is five thousand.
DOTTED = re.compile(r"[1-9]\d{0,2}(?:\.\d{3})+(?:,\d{1,2})?(?![\d]|[.,]\d)")
# "1m" without money is a metre, except before one of these.
IN_MILLIONS = (
    "arr", "dollars", "downloads", "euros", "followers", "impressions", "plays", "revenue", "signups", "steps",
    "streams", "subscribers", "users", "views", "visitors", "words",
)
SCALES = {
    "thousand": 1000, "grand": 1000, "mil": 1_000_000, "mm": 1_000_000, "million": 1_000_000,
    "bn": 1_000_000_000, "billion": 1_000_000_000,
}
# These alone name no goal.
SMALL_WORDS = (
    "a", "an", "and", "at", "by", "for", "from", "i", "in", "is", "it", "my", "of", "on", "or", "the", "this", "to", "with",
    "your",
)
# Words that end a unit: "3 chapters of the novel" counts chapters.
AFTER_UNIT = (
    "a", "an", "and", "as", "at", "before", "by", "each", "every", "for", "from", "in", "next", "of", "on", "or",
    "outside", "over", "per", "the", "this", "to", "total", "under", "while", "with", "without",
)
# A number after one of these names something, and is not counted: "Math 110", "chapter 5".
LABELS = (
    "age", "be", "chapter", "cs", "data", "day", "econ", "hw", "lab", "level", "math", "part", "phase", "project",
    "season", "stats", "top", "turn", "unit", "version", "week",
)
# These can be counted without a unit: "save 5,000".
SAVING = ("donate", "earn", "invest", "pay", "raise", "save")

COUNT = re.compile(
    r"^(?:(?P<verb>[^\W\d_]+(?:-[^\W\d_]+)?)\s+)?"
    r"(?:(?:at\s+least|a\s+total\s+of|about|around|roughly|only|another|over|on|up|to|my|the|first|more)\s+)*"
    r"(?=~?\s*[$€£]?\d)",
    re.I,
)
# What leads to the value that a measure should reach.
MEASURES = (
    re.compile(r"^(?:reach|weigh)\s+(?:an?\s+)?(?=~?[$€£]?\d)", re.I),
    re.compile(
        r"^(?:get|slim|come|bring|raise|increase|decrease|improve|boost)\b.*?"
        r"\b(?:to|under|below)\s+(?:an?\s+)?(?=~?[$€£]?\d)",
        re.I,
    ),
    re.compile(r"^(?:work|build)\s+up\s+to\s+(?=~?[$€£]?\d)", re.I),
    # "Go to 5 concerts" is a count.
    re.compile(r"^go\b.*?\bdown\s+to\s+(?=~?[$€£]?\d)", re.I),
)

WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "once": 1, "twice": 2, "thrice": 3}
A_NUMBER = r"(?:\d+|one|two|three|four|five|six|seven)"
PER = r"(?:\s*/\s*|\s+(?:a|per|each|every)\s+)"
# Things that are done on a day, so that "3 swims a week" means three days.
DONE_ON_A_DAY = r"(?:swim|run|workout|session|classe?|lesson|ride|walk|lift|practice|gym|row|jog|climb|visit|call)s?"
WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues|tue|wed|thurs|thu|fri|sat|sun)s?\b"
FULL_WEEKDAYS = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)s"
AND = r"(?:\s*,\s*and\s+|\s*,\s*|\s+and\s+|\s*&\s*)"

# "3 swims a week" and "20 grams a day" name an amount. The other patterns only say how often.
SWIMS_A_WEEK = rf"\b(?:(?P<low>{A_NUMBER})\s*(?:-|–|to|or)\s*)?(?P<number>{A_NUMBER})\s+{DONE_ON_A_DAY}{PER}week\b"
SO_MUCH_A_DAY = r"\b\d+[^\W\d_]*\s+(?:[^\W\d_]+\s+){0,3}(?:a|per|each)\s+day\b"

# How a habit is said, the most exact first. Each is (what it looks like, days a week, whether the
# title can do without the words). With None for the days, the words name the number.
HABITS = (
    # "Mon/Wed/Fri" names the days.
    (rf"\b{WEEKDAY}(?:\s*/\s*{WEEKDAY})+", None, False),
    (rf"\bx\s*(?P<number>\d+)(?:{PER}(?:week|wk)|\s+weekly)\b", None, True),
    (rf"\bweekly\s+(?P<number>{A_NUMBER})\s*(?:x|×|times?)(?!\w)", None, True),
    (
        rf"\b(?:(?P<low>{A_NUMBER})\s*(?:-|–|to|or)\s*)?(?P<number>{A_NUMBER})\s*(?:x|×|times?|days?|nights?)"
        rf"(?:{PER}(?:week|wk)|\s+weekly)\b",
        None, True,
    ),
    (r"\b(?P<number>once|twice|thrice)(?:\s+(?:a|per|each|every)\s+week|\s+weekly)\b", None, True),
    (SWIMS_A_WEEK, None, False),
    # A day counts once, however often it is done.
    (r"\b(?:once|twice|thrice)\s+(?:a|per|each|every)\s+day\b", 7, False),
    (rf"\b{A_NUMBER}\s*(?:x|×|times?)\s*(?:(?:a|per|each|every)\s+day|/\s*day|daily)\b", 7, False),
    (SO_MUCH_A_DAY, 7, False),
    (rf"\b(?:every|each)\s+{WEEKDAY}(?:{AND}{WEEKDAY})*", None, False),
    (rf"\bon\s+{FULL_WEEKDAYS}(?:{AND}{FULL_WEEKDAYS})*\b", None, False),
    (r"\b(?:(?:every|each)\s+weekday|(?:on\s+)?weekdays)\b", 5, True),
    (r"\b(?:every|each)\s+(?:single\s+)?day\b|\beveryday$", 7, True),
    (r"\b(?:every|each)\s+(?:morning|night|evening)\b|\bnightly\b", 7, False),
    (r"^daily\b|\bdaily$", 7, True),
    (r"\b(?:every|each)\s+week\b|^weekly\b|\bweekly$", 1, True),
)
# How often, in a way that is no habit: "50 pages a week".
RATE = re.compile(
    r"\b(?:a|per|each|every)\s+(?:other\s+)?(?:day|night|week|month|year)\b|/\s*(?:day|night|week|wk|month|year)\b"
    r"|\b(?:monthly|yearly|annually|biweekly)\b",
    re.I,
)

# What the verb at the start of a line says about its number.
VERBS = {
    # A value is changed or lifted, and nothing of it is added up. It is a habit if only how often is said,
    # and a measure if "to" and the value end the line.
    "change": ("lose", "gain", "cut", "put on", "drop", "press", "bench", "squat", "deadlift", "lift", "shave", "reduce", "lower"),
    # After one of these, "up to" and "only" name a target. After any other, or after none, a limit.
    "build": (
        "save", "work", "build", "run", "walk", "swim", "bike", "read", "write", "raise", "get", "go", "do", "learn",
    ),
}
WANT_TO = r"^(?:(?:i\s+)?want\s+to\s+)?"
# Words that make the number after them something to stay under, which is nothing to push.
LIMIT = re.compile(
    r"(?<!\w)(?P<word>at\s+most|(?:no|not)\s+more\s+than|less\s+than|fewer\s+than|max(?:imum)?(?:\s+of)?|under|below"
    r"|only|up\s+to|<)\s*(?=[$€£]?\d|(?:once|twice|thrice|one|two|three|four|five|six|seven)\b)",
    re.I,
)
# The same said after the number, at the end. And "limit".
LIMIT_SAID = re.compile(r"\b(?:max|maximum|at\s+most|or\s+less|or\s+fewer)$|^limit\b", re.I)
# What leads down to the number after it: "cut smoking to", "cut back on takeout", "cut down to". In
# "lower back stretches" and "reduce stress: go to yoga" nothing does.
CUT_TO = re.compile(
    r"^(?:cut|reduce|lower|decrease|drop)\s+(?:(?:to|(?:back|down)\s+(?:to|on))\b"
    r"|(?:.*\s)?to(?:\s+(?:about|around|roughly|just|only))?\s*$)",
    re.I,
)
# A cut to so many a day is a limit too, if it names an amount.
CUT_DOWN = re.compile(r"^(?:cut|reduce|lower|decrease|drop)\b.*(?:\b(?:a|per|each|every)\s+|/\s*)(?:day|night|week)\b", re.I)
# So often that "up to" is a limit whatever the verb. A year is how long a target has.
OFTEN = re.compile(r"(?:\b(?:a|per|each|every)\s+|/\s*)(?:day|night|week|wk|month)\b|\b(?:daily|weekly|nightly|monthly)\b", re.I)

# A level to hold, or a change of one. Neither is a sum of what is logged.
LEVELS = (
    re.compile(WANT_TO + r"(?:shed|decrease|increase|improve|boost)\b.*\d", re.I),
    # Money that is raised is added up, a squat that is raised is not.
    re.compile(r"^raise\b(?!.*(?:[$€£]|\b(?:dollars|euros|pounds|money|funds)\b)).*\d", re.I),
    re.compile(r"^(?:sleep|overhead\s+press|average|maintain|keep|stay)\b.*\d", re.I),
    re.compile(r"\d\s*(?:wpm|mph|bpm)\b|\d\s*(?:%|percent\b)", re.I),
    re.compile(r"\d[\d.,]*\s*(?:hours?|hrs?|h)\s+(?:of\s+sleep\b|(?:a|per|each|every)\s+night\b)", re.I),
)
# A level with one of these has a value that can be followed: a weight or a percent, or hours of sleep.
FOLLOWED = re.compile(
    r"\d\s*(?:(?:more|extra)\s+)?(?:(?:kg|kgs|kilos?|kilograms?|grams?|lbs?|pounds?|percent)\b|%)"
    r"|\bsleep\b.*\d\s*(?:hours?|hrs?|h)\b|\d\s*(?:hours?|hrs?|h)\s+(?:of\s+sleep|(?:a|per|each|every)\s+night)\b",
    re.I,
)
# What may follow "by" without being a day: "by myself", "increase it by 10 kg".
NO_DAY = re.compile(
    r"(?:myself|yourself|hand|heart|ear|bike|foot|car|train|me|(?!(?:spring|thanksgiving|wedding)\b)[a-z]+ing)\b"
    r"|[$€£]\s*\d|\d[\d.,]*\s*(?:%|(?:percent|kg|lbs?|pounds|km|miles?|m|cm|minutes?|mins?|hours?|hrs?|points)\b)",
)
# What after "in" means a time: "in 3 months", "in the summer", "in 2027".
A_TIME = re.compile(
    r"(?:the\s+)?(?:(?:next|this)\s+)?(?:spring|summer|fall|autumn|winter|20\d\d)\b"
    r"|(?:the\s+)?(?:next|coming|following)\s+(?:\w+\s+){0,2}(?:days?|weeks?|months?|years?)\b"
    r"|(?:\d+|an?|one|two|three|a\s+few)\s+(?:days?|weeks?|months?|years?)\b"
    r"|(?:next|this|the)\s+(?:week|month|year|quarter|semester)\b"
)

# Words that cannot end a title, so what follows them is not cut off: "plans for next year".
DANGLING = (
    "a", "after", "an", "and", "at", "before", "during", "for", "from", "in", "my", "of", "on", "since", "the", "this",
    "to", "until", "with", "your",
)


def parse(text: str, today: date) -> list[dict]:
    """Read one goal from each line that has one. Each also has "steps", the names of its steps."""
    found = []
    for title in lines(text):
        found.append(_read(title, today))
    return found


def lines(text: str) -> list[str]:
    """Return the lines that hold a goal, without what only numbers or marks them.

    A line that ends in a colon is a heading if goals follow it, and no goal.
    """
    titles = []
    for line in text.splitlines():
        while MARKER.match(line):
            line = MARKER.sub("", line)
        title = todo.tidy_title(line)
        if re.search(r"\w", title):
            titles.append(title)
    found = []
    for place, title in enumerate(titles):
        if not title.endswith(":") or place == len(titles) - 1:
            found.append(title)
    return found


def number(text: str, money: bool = False) -> float | None:
    """Read a number such as 1,000 or 1.5 or 12,5 or 5k or $2m. None if it is not one.

    With money, or after a currency sign, "5.000" is five thousand.
    """
    words = text.strip()
    sign = 1
    if words.startswith("-"):
        sign = -1
        words = words[1:]
    if words.startswith(MONEY_SIGNS):
        money = True
        words = words[1:].strip()
    if money and DOTTED.fullmatch(words):
        return sign * _dotted(words)
    found = AMOUNT.fullmatch(words)
    # "100m" is a metre.
    if found is None or (found.group("suffix") == "m" and not money):
        return None
    value = _value(found.group("digits"), found.group("suffix"))
    return None if value is None else sign * value


def _value(digits: str, suffix: str | None, scaled: bool = False) -> float | None:
    """Return the number of some digits, or None if they may mean two things.

    "1.000" is a thousand, but "3.500" may be three and a half. Before k or "million" it is.
    """
    if not suffix and not scaled and re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", digits):
        return float(digits.replace(".", "")) if digits.endswith(".000") else None
    if re.match(r"[1-9]\d{0,2}(?:,\d{3})+(?!\d)", digits):
        digits = digits.replace(",", "")
    value = float(digits.replace(",", "."))
    if suffix:
        value *= 1000 if suffix in "kK" else 1_000_000
    return value if math.isfinite(value) else None


def _dotted(digits: str) -> float:
    return float(digits.replace(".", "").replace(",", "."))


class _Line:
    """A line as the rules read it: its title, what is left without the date, and the date."""

    def __init__(self, title: str, today: date):
        self.title = title
        self.today = today
        body = _unwrap(title.rstrip(" .!"), today)
        self.body, self.due = _cut_date(body, today)
        # A day was meant and cannot be read. No other one is filled in.
        self.unread = self.due is None and _has_unread_date(self.body)

    def named(self) -> str:
        """Return the title as it was written, if nothing was cut from it."""
        return self.title if self.body == self.title.rstrip(" .!") else self.body


def _read(title: str, today: date) -> dict:
    """Ask each rule in turn. The first that knows the line says what it is."""
    line = _Line(title, today)
    for rule in RULES:
        goal = rule(line)
        if goal is not None:
            return goal
    return _goal(line.named(), "steps", due=line.due)


def _limit_rule(line: _Line) -> dict | None:
    if not _is_limit(line.body):
        return None
    return _goal(line.named(), "steps", due=line.due)


def _is_limit(body: str) -> bool:
    # "Cut sugar 5 days a week" names no amount to stay under.
    said = LIMIT_SAID.search(body) is not None or (CUT_DOWN.search(body) is not None and not _is_how_often(body))
    said = said or _is_cut_to_so_often(body)
    verb = re.match(WANT_TO + r"([a-z]+)", body, re.I)
    is_building = verb is not None and verb.group(1).casefold() in VERBS["build"]
    for found in LIMIT.finditer(body):
        word = " ".join(found.group("word").casefold().split())
        # "Save up to 500" names a target, but "only 2x a week" is a limit after any verb.
        if not (word in ("up to", "only") and is_building and not OFTEN.search(body)):
            said = True
    if not said:
        return False
    # "Get under 70 kg" is a value to reach, but "under 2 coffees a day" is not.
    return _measured(body) is None or _habit(body) is not None or RATE.search(body) is not None


def _change_rule(line: _Line) -> dict | None:
    # With a list of steps, it is a plain goal that keeps them.
    if not _is_change(line.body) or _split_steps(line.body)[1] or _is_how_often(line.body):
        return None
    amount = _level_at_end(line.body)
    if amount is not None:
        return _goal(line.named(), "measure", amount["value"], amount["unit"], line.due)
    return _goal(line.named(), "steps", due=line.due)


def _is_change(body: str) -> bool:
    for verb in VERBS["change"]:
        if re.match(WANT_TO + verb.replace(" ", r"\s+") + r"(?![\w-])", body, re.I):
            return True
    return False


def _is_how_often(body: str) -> bool:
    """Say whether the words say how often, as "3x a week" or "on Mondays", and name no other amount."""
    habit = _habit(body)
    if habit is None or _is_cut_to_so_often(body):
        return False
    rest = body[:habit[1]] + " " + body[habit[2]:]
    said = body[habit[1]:habit[2]]
    if re.search(SWIMS_A_WEEK, said, re.I) or re.search(SO_MUCH_A_DAY, said, re.I):
        return False
    return re.search(r"\d|\b(?:one|two|three|four|five|six|seven)\b", rest, re.I) is None


def _is_cut_to_so_often(body: str) -> bool:
    """Say whether something is cut to so many times, as in "cut smoking to 3x a week". That is a limit.

    "Cut sugar 5 days a week" is a habit, because nothing leads down to its number.
    """
    habit = _habit(body)
    if habit is None or CUT_TO.search(body[:habit[1]]) is None:
        return False
    return re.search(r"\d|\b(?:one|two|three|four|five|six|seven|once|twice|thrice)\b", body[habit[1]:habit[2]], re.I) is not None


def _level_at_end(body: str) -> dict | None:
    """Return the value after a "to" that ends the line, as in "lower my heart rate to 55"."""
    found = re.search(
        r"\bto\s+(?=~?[$€£]?\d[\d.,]*[kKmM]?\s*(?:%|[^\W\d_]+(?:[-\s][^\W\d_]+){0,2})?$)", body, re.I
    )
    if found is None or RATE.search(body):
        return None
    # "Drop 1 to 2 classes" is a range, but "from 65 to 55" ends in a level.
    before = body[:found.start()]
    if re.search(r"\d", before) and not re.search(r"\bfrom\b", before, re.I):
        return None
    return _amount(body, found.end())


def _habit_rule(line: _Line) -> dict | None:
    habit = _habit(line.body)
    if habit is None:
        return None
    days, start, end, may_cut = habit
    if not 1 <= days <= 7:
        return _goal(line.title, "steps")
    rest = line.body
    if may_cut and end == len(line.body):
        rest = _trim(line.body[:start]) or line.body
    title = line.title if rest == line.title.rstrip(" .!") else rest
    return _goal(title, "habit", days, due=line.due)


def _steps_rule(line: _Line) -> dict | None:
    head, steps = _split_steps(line.body)
    if not steps:
        return None
    due = line.due
    if due is None:
        head, due = _cut_date(head, line.today)
    return _goal(head, "steps", due=due, steps=steps)


def _yearly_rule(line: _Line) -> dict | None:
    """So many a year is a count to the end of it, as "by end of year"."""
    yearly = re.search(r"\s+(?:a|per)\s+year$", line.body, re.I)
    if yearly is None or line.due is not None or line.unread:
        return None
    head = line.body[:yearly.start()]
    if RATE.search(head) or _measured(head) or _is_level(head):
        return None
    amount = _counted(head)
    if amount is None:
        return None
    return _goal(head, "count", amount["value"], amount["unit"], _end_of_year(line.today))


def _rate_rule(line: _Line) -> dict | None:
    if not RATE.search(line.body):
        return None
    return _goal(line.named(), "steps", due=line.due)


def _measure_rule(line: _Line) -> dict | None:
    amount = _measured(line.body)
    if amount is None:
        return None
    return _goal(line.named(), "measure", amount["value"], amount["unit"], line.due)


def _level_rule(line: _Line) -> dict | None:
    if not _is_level(line.body):
        return None
    return _goal(line.named(), "steps", due=line.due)


def _is_level(body: str) -> bool:
    for pattern in LEVELS:
        if pattern.search(body):
            return True
    return False


def _count_rule(line: _Line) -> dict | None:
    amount = _counted(line.body)
    if amount is None:
        return None
    due = line.due
    if due is None and not line.unread:
        due = _end_of_year(line.today)
    return _goal(line.named(), "count", amount["value"], amount["unit"], due)


# The order matters: a limit or a change is no habit, and a value to reach is no level.
RULES = (
    _limit_rule, _change_rule, _habit_rule, _steps_rule, _yearly_rule, _rate_rule, _measure_rule, _level_rule, _count_rule,
)


def _measured(body: str) -> dict | None:
    """Return the value that a measure should reach, if the words name one."""
    for pattern in MEASURES:
        leading = pattern.match(body)
        amount = None if leading is None else _amount(body, leading.end())
        if amount is not None:
            return amount
    return None


def _counted(body: str) -> dict | None:
    """Return the number to add up to, if the words name one."""
    leading = COUNT.match(body)
    if leading is None:
        return None
    verb = (leading.group("verb") or "").casefold()
    amount = _amount(body, leading.end(), verb in SAVING)
    if amount is None or not _is_counted(verb, amount):
        return None
    return amount


def _goal(
    title: str, kind: str, target: float | None = None, unit: str = "", due: date | None = None,
    steps: list[str] | None = None,
) -> dict:
    return {"title": title, "kind": kind, "target": target, "unit": unit, "due": due, "steps": steps or []}


def _trim(text: str) -> str:
    """Take off what only led to the words that were cut after it."""
    while True:
        shorter = re.sub(r"(?:[\s,;:(–—-]+|\s+(?:at\s+least|about|and|for))$", "", text, flags=re.I)
        if shorter == text:
            return text
        text = shorter


def _unwrap(body: str, today: date) -> str:
    """Take the parentheses off a date or a number of days at the end."""
    found = re.search(r"\(([^()]*)\)$", body)
    if found is None:
        return body
    head = body[:found.start()].rstrip()
    inner = found.group(1).strip()
    habit = _habit(inner)
    is_habit = habit is not None and habit[1] == 0 and habit[2] == len(inner)
    rest, due = _cut_date("it " + inner, today)
    if head and (is_habit or (due is not None and rest == "it")):
        return f"{head} {inner}"
    return body


def _split_steps(body: str) -> tuple[str, list[str]]:
    """Split "Tidy the shed (shelves, tools, paint tins, etc.)". Parentheses hold steps if they hold a list."""
    found = re.search(r"\(([^()]*)\)$", body)
    if found is None:
        return body, []
    head = body[:found.start()].rstrip()
    parts = re.split(r";|,(?!\d{3}\b)", found.group(1))
    if not head or (len(parts) == 1 and not re.search(r"\betc\b|\.\.\.|…", parts[0])):
        return body, []
    steps = []
    for part in parts:
        step = re.sub(r"(?:\s|^)(?:etc\.?|and so on|\.\.\.|…)$", "", part.strip(), flags=re.I)
        step = todo.tidy_title(re.sub(r"^and\s+", "", step))
        if step:
            steps.append(step)
    return (head, steps) if steps else (body, [])


def _habit(body: str) -> tuple[int, int, int, bool] | None:
    """Find how many days a week. Return them, where it says so, and whether that can be cut."""
    for pattern, days, may_cut in HABITS:
        found = re.search(pattern, body, re.I)
        if found is None:
            continue
        if days is None:
            said = found.groupdict()
            if "number" in said:
                # Of a range, the lower one: it is met sooner.
                word = (said.get("low") or said["number"]).casefold()
                days = WORDS[word] if word in WORDS else int(word)
            else:
                names = set()
                for name in re.findall(WEEKDAY, found.group(0), re.I):
                    names.add(name[:3].casefold())
                days = len(names)
        return days, found.start(), found.end(), may_cut
    return None


def _amount(body: str, place: int, saving: bool = False) -> dict | None:
    """Read the number at a place and its unit. None if it is part of something else, as in 21B.

    Of a range, the lower number is taken.
    """
    place = re.compile(r"~?\s*").match(body, place).end()
    found = AMOUNT.match(body, place)
    if found is None:
        return None
    money = found.group("money") or ""
    digits = found.group("digits")
    suffix = found.group("suffix")
    end = found.end()
    dotted = DOTTED.match(body, found.start("digits"))
    # In "$1.125 million" the dot is a decimal point.
    if dotted is not None and re.match(r"\s*(?:[kKmM]|thousand|million|billion|bn)\b", body[dotted.end():], re.I):
        dotted = None
    if dotted is not None:
        word = re.match(r"\s*([^\W\d_]+)", body[dotted.end():])
        if money or saving or (word is not None and word.group(1).casefold() in MONEY_WORDS):
            digits, suffix, end = dotted.group(0), None, dotted.end()
        else:
            dotted = None
    rest = body[end:]
    # "20-25 books" and "20+ books" ask for 20 at least.
    upper = re.match(rf"\s?[-–]\s?({NUMBER})([kKmM](?![^\W\d_]))?|\+", rest)
    if upper is not None and upper.group(1):
        # Only their order is asked, which a dot does not change.
        if _value(upper.group(1), None, True) <= _value(digits, None, True):
            return None
        suffix = suffix or upper.group(2)
    if upper is not None:
        rest = rest[upper.end():]
    # Metres, unless money or what is counted in millions says otherwise.
    if suffix == "m" and not money:
        after = re.match(r"\s*([^\W\d_]+)", rest)
        if after is None or after.group(1).casefold() not in IN_MILLIONS:
            suffix = None
            rest = "m" + rest
    # "$1 million", "$1 M", "2 thousand words".
    scale = re.match(r"\s*(thousand|million|billion|bn)\b", rest, re.I)
    if money and scale is None:
        scale = re.match(r"\s*(grand|mil|mm|k|m)\b", rest, re.I)
    value = _dotted(digits) if dotted is not None else _value(digits, suffix, scale is not None)
    if value is not None and scale is not None and not suffix:
        word = scale.group(1).casefold()
        value *= SCALES.get(word, 1000 if word == "k" else 1_000_000)
        rest = rest[scale.end():]
    if value is None or not math.isfinite(value):
        return None
    year_like = not money and not suffix and scale is None and re.fullmatch(r"19\d\d|20\d\d", digits)
    amount = {"value": value, "unit": money, "money": bool(money), "year_like": bool(year_like)}
    percent = re.match(r"\s*(?:%|percent\b)", rest, re.I)
    if percent is not None:
        amount["unit"] = "%"
        return amount
    # Such as 21B, 3rd, 90/100 and 3:30.
    if re.match(r"[/:.,–-]\d", rest):
        return None
    attached = re.match(r"[^\W\d_]+", rest)
    if attached is not None and attached.group(0).casefold() not in MEASUREMENTS:
        return None
    if money:
        return amount
    words = []
    while len(words) < 3:
        word = re.match(r"\s*([^\W\d_]+(?:[-'’][^\W\d_]+)*)", rest)
        if word is None or word.group(1).casefold() in AFTER_UNIT:
            break
        words.append(word.group(1))
        rest = rest[word.end():]
        if words[0].casefold() in MEASUREMENTS:
            break
    amount["unit"] = " ".join(words)
    return amount


def _is_counted(verb: str, amount: dict) -> bool:
    """Say whether a number is something to add up to."""
    unit = amount["unit"].casefold()
    if verb in LABELS or amount["value"] <= 0 or unit.startswith("gpa"):
        return False
    if not unit and verb not in SAVING:
        return False
    # "2031 garden plan" counts nothing, but "2000 km" does.
    return not amount["year_like"] or unit.endswith("s") or unit in MEASUREMENTS


def _cut_date(body: str, today: date) -> tuple[str, date | None]:
    """Split the day it is due off the end. A day that cannot be read stays where it is."""
    for start, due in _dates_at_end(body, today):
        rest = _trim(body[:start])
        # With a second day in the words that cannot be read, none of them is taken.
        if not rest or due is None or due < today or _has_unread_date(rest, sure=True):
            continue
        # Without "by", the words before must be able to end a title.
        before = body[:start].rstrip(" ,;:(–—-").split()[-1].casefold()
        if not re.match(r"by|before|due", body[start:], re.I) and before in DANGLING:
            continue
        return rest, due
    return body, None


def _dates_at_end(body: str, today: date) -> list[tuple[int, date | None]]:
    """Return what may be a date at the end: where it starts, and the day."""
    found = []
    lead = r"(?<!\w)(?:(?:by|before)\s+(?:the\s+)?)?"
    match = re.search(lead + r"(?:end\s+of\s+(?:(?:the|this)\s+)?year|year[\s-]end|this\s+year)$", body, re.I)
    if match is not None:
        found.append((match.start(), _end_of_year(today)))
    match = re.search(lead + r"(?:end\s+of\s+)?next\s+year$", body, re.I)
    if match is not None:
        found.append((match.start(), date(today.year + 1, 12, 31)))
    match = re.search(lead + r"(?:(?:end\s+of\s+)?(?:the\s+)?this\s+month|end\s+of\s+(?:the\s+)?month)$", body, re.I)
    if match is not None:
        found.append((match.start(), _last_of(today.year, today.month)))
    match = re.search(lead + r"(?:(?:end\s+of\s+)?(?:the\s+)?this\s+week|end\s+of\s+(?:the\s+)?week)$", body, re.I)
    if match is not None:
        found.append((match.start(), today + timedelta(days=6 - today.weekday())))
    match = re.search(r"(?<!\w)(?:(?:by\s+(?:the\s+)?)?end\s+of|in)\s+(20\d\d)$", body, re.I)
    if match is not None:
        found.append((match.start(), date(int(match.group(1)), 12, 31)))
    # "in November", "by end of June 2028".
    match = re.search(r"(?<!\w)(?:in|(?:by\s+(?:the\s+)?)?end\s+of)\s+([a-z]+\.?(?:\s+\d{4})?)$", body, re.I)
    if match is not None and _month(match.group(1).split()[0].rstrip(".")):
        found.append((match.start(), _day(match.group(1), today, False)))
    match = re.search(r"(?<!\w)in\s+(?:\d{1,3}|an?|one|two|three)\s+(?:day|week)s?$", body, re.I)
    if match is not None:
        found.append((match.start(), _day(match.group(0), today, False)))
    leading = list(re.finditer(r"(?<!\w)(?:by|before|due(?:\s+on|\s+by)?)\s+", body, re.I))
    if leading:
        # "before June" is over when June starts.
        is_before = leading[-1].group(0).casefold().startswith("before")
        found.append((leading[-1].start(), _day(body[leading[-1].end():], today, is_before)))
    return found


def _has_unread_date(body: str, sure: bool = False) -> bool:
    """Say whether the words seem to name a day. It is asked once no day could be read off them.

    After "by" nearly anything may be one. With sure, only what cannot well be a name counts,
    as in "songs by the Beatles".
    """
    for found in re.finditer(r"(?<![\w-])(by|before|due|in|over|within|during|until|till)\s+", body, re.I):
        after = body[found.end():].casefold().lstrip("( ")
        is_deadline = found.group(1).casefold() in ("by", "before", "due")
        if is_deadline:
            if not after or NO_DAY.match(after):
                continue
            if not sure or re.match(r"\d|(?:the\s+)?end\b", after):
                return True
        if A_TIME.match(after):
            return True
        word = re.match(r"(?:the\s+)?([a-z]+)", after)
        if word is not None and (_month(word.group(1)) or difflib.get_close_matches(word.group(1), todo.MONTHS, 1, 0.8)):
            return True
    if re.search(r"\bfor\s+the\s+(?:next|coming)\b", body, re.I):
        return True
    time = r"(?:spring|summer|fall|autumn|winter|semester|quarter|month|week)"
    return re.search(rf"\b(?:(?:this|next)\s+{time}|end\s+of\s+(?:the\s+)?{time})\)?$", body, re.I) is not None


def _end_of_year(today: date) -> date:
    """Return the end of this year, or in December of the year that is about to start."""
    return date(today.year + (1 if today.month == 12 else 0), 12, 31)


def _last_of(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _month(word: str) -> int | None:
    for month, name in enumerate(todo.MONTHS, 1):
        if len(word) >= 3 and name.startswith(word.casefold()):
            return month
    return None


def _day(text: str, today: date, first_of_month: bool) -> date | None:
    """Read June, June 2027, June 1, 1 June or 5/1, each day with or without a year, or what todo can read.

    A month without a day is its last day, or with first_of_month its first.
    """
    words = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", text.casefold())
    words = re.sub(r"\bthe\b|\bof\b|[.,]", " ", words).split()
    joined = " ".join(words)
    month, day, year = None, None, None
    slashed = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?", joined)
    if slashed is not None:
        month, day = int(slashed.group(1)), int(slashed.group(2))
        year = slashed.group(3)
    elif words and len(words) <= 3:
        if len(words) > 1 and words[0].isdecimal():
            words[0], words[1] = words[1], words[0]
        month = _month(words[0])
        if month is not None and len(words) == 2 and re.fullmatch(r"\d{4}", words[1]):
            year = words[1]
        elif month is not None and len(words) > 1:
            if not re.fullmatch(r"\d{1,2}", words[1]):
                return None
            day = int(words[1])
            year = words[2] if len(words) == 3 else None
    if month is None:
        due = todo.parse_date(text, datetime(today.year, today.month, today.day, 12).timestamp())
        return None if due is None else date.fromtimestamp(due)
    if year is not None and not re.fullmatch(r"\d{4}|\d{2}", year):
        return None
    if year is not None:
        years = [int(year) + (2000 if len(year) == 2 else 0)]
    else:
        # The next such day. A 29 February may be years away.
        years = range(today.year, today.year + 9)
    for number_of_year in years:
        try:
            if day is not None:
                found = date(number_of_year, month, day)
            elif first_of_month:
                found = date(number_of_year, month, 1)
            else:
                found = _last_of(number_of_year, month)
        except ValueError:
            continue
        # A day of this month may be its last, which is today.
        if year is not None or found > today or (day is None and not first_of_month and found == today):
            return found
    return None


def understood(goal: dict, today: date) -> str:
    """Say in one line how a goal was understood, before it is saved."""
    title = goal["title"]
    parts = [title]
    if goal["kind"] == "habit":
        days = int(goal["target"])
        parts.append("every day" if days == 7 else f"{days} day{'' if days == 1 else 's'} a week")
        if goal["due"] is not None:
            parts.append(f"until {said_day(goal['due'])}")
    elif goal["kind"] in ("count", "measure"):
        amount = amount_words(goal["target"], goal["unit"])
        parts.append(amount if goal["due"] is None else f"{amount} by {said_day(goal['due'])}")
        if goal["kind"] == "measure":
            parts.append("starts at the first value you log")
        elif goal["due"] is not None:
            needs = _needs(goal["target"], goal["unit"], goal["due"], today)
            if needs:
                parts.append(f"about {needs}")
    else:
        habit = _habit(title)
        if goal["steps"]:
            count = len(goal["steps"])
            parts.append(f"{count} step{'' if count == 1 else 's'}: {', '.join(goal['steps'])}")
        if goal["due"] is not None:
            parts.append(f"by {said_day(goal['due'])}")
        if not goal["steps"]:
            parts.append("open until you mark it done")
            body = title.rstrip(" .!")
            if _is_limit(body):
                parts.append("a limit is not counted")
            elif habit is not None and not 1 <= habit[0] <= 7:
                parts.append("a week has seven days, so a habit is 1 to 7 days")
            elif (_is_change(body) or _is_level(body) and _measured(body) is None) and FOLLOWED.search(body):
                example = "get to 8 hours" if re.search(r"\d\s*(?:hours?|hrs?|h)\b", body, re.I) else "get to 70 kg"
                parts.append(f"To follow a number, say where you want to get: {example}")
    if goal["due"] is None and _has_unread_date(title.rstrip(" .!")):
        parts.append("no date read")
    return " · ".join(parts)


def find(items: list[dict], words: str) -> list[dict]:
    """Return the goals, or steps, that a number or words of a title mean: all that fit.

    A number, or the whole title, wins alone. More words leave fewer. Small words such as "the"
    do not count.
    """
    name = words.strip()
    if name.lstrip("#").isdecimal():
        for item in items:
            if item["id"] == int(name.lstrip("#")):
                return [item]
        return []
    exact = []
    fitting = []
    wanted = []
    for word in _pieces(name):
        if word not in SMALL_WORDS:
            wanted.append(word)
    for item in items:
        if todo.key_of(item["title"]) == todo.key_of(name):
            exact.append(item)
        pieces = _pieces(item["title"])
        has_all = bool(wanted)
        for word in wanted:
            is_there = False
            for piece in pieces:
                is_there = is_there or _is_word(piece, word)
            has_all = has_all and is_there
        if has_all:
            fitting.append(item)
    return exact or fitting


def _pieces(text: str) -> list[str]:
    """Return a text's words. Letters and digits part, as in the to-do list."""
    return re.findall(r"[^\W\d_]+|\d+", todo.key_of(text))


def _is_word(piece: str, wanted: str) -> bool:
    """Say whether a word is the wanted one, begins with it, or is its singular or plural."""
    if wanted.isdecimal():
        return piece == wanted
    return piece.startswith(wanted) or not _forms(piece).isdisjoint(_forms(wanted))


def _forms(word: str) -> set[str]:
    """Return the word and what may be its singular. "movies" may be of "movie" or of "movy"."""
    forms = {word}
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        forms.add(word[:-1])
    if len(word) > 4 and word.endswith("ies"):
        forms.add(word[:-3] + "y")
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes", "oes")):
        forms.add(word[:-2])
    return forms
