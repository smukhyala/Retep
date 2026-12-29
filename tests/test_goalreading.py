"""How one's own words are read as goals, and find one. Every goal here is made up."""

from datetime import date

import pytest

from retep import goalreading

TODAY = date(2026, 12, 28)  # a Monday
YEAR_END = date(2027, 12, 31)


def one(words: str, today: date = TODAY) -> dict:
    [goal] = goalreading.parse(words, today)
    return goal


def goal(kind: str, target: float | None = None, due: date | None = None, added: date = TODAY, **more) -> dict:
    return {"title": "Made up", "kind": kind, "target": target, "unit": "", "due": due, "added": added, **more}


@pytest.mark.parametrize("words, days, title", [
    ("Swim 3x a week", 3, "Swim"),
    ("Swim 3 times a week", 3, "Swim"),
    ("3 swims per week", 3, "3 swims per week"),
    ("Swim 3x/week", 3, "Swim"),
    ("Swim three times a week", 3, "Swim"),
    ("Swim 3-4x a week", 3, "Swim"),
    ("Swim 3 to 4 times a week", 3, "Swim"),
    ("Swim twice a week", 2, "Swim"),
    ("Swim 4 days a week", 4, "Swim"),
    ("Swim at least 3x a week", 3, "Swim"),
    ("Swim (3x a week)", 3, "Swim"),
    ("Swim weekly", 1, "Swim"),
    ("Practice piano daily", 7, "Practice piano"),
    ("every day", 7, "every day"),
    ("Daily walk", 7, "Daily walk"),
    ("Stretch every morning", 7, "Stretch every morning"),
    ("Floss twice a day", 7, "Floss twice a day"),
    ("Read 10 pages a day", 7, "Read 10 pages a day"),
    ("Meditate every weekday", 5, "Meditate"),
    ("Call home every Monday", 1, "Call home every Monday"),
    ("Climb every Tuesday and Friday", 2, "Climb every Tuesday and Friday"),
])
def test_habits(words, days, title):
    found = one(words)
    assert (found["kind"], found["target"], found["title"], found["due"]) == ("habit", days, title, None)


def test_a_habit_may_have_a_date():
    found = one("Swim 3x a week by June")
    assert (found["kind"], found["title"], found["due"]) == ("habit", "Swim", date(2027, 6, 30))


@pytest.mark.parametrize("words, target, unit, due, title", [
    ("1. Read 20 books by end of year", 20, "books", YEAR_END, "Read 20 books"),
    ("Row 500 km", 500, "km", YEAR_END, "Row 500 km"),
    ("Save 5,000 dollars", 5000, "dollars", YEAR_END, "Save 5,000 dollars"),
    ("Save $5k", 5000, "$", YEAR_END, "Save $5k"),
    ("Save 1,000", 1000, "", YEAR_END, "Save 1,000"),
    ("Walk 12,5 km", 12.5, "km", YEAR_END, "Walk 12,5 km"),
    ("Plan 1.5 extra hours", 1.5, "extra hours", YEAR_END, "Plan 1.5 extra hours"),
    ("Visit 4 museums of modern art this year", 4, "museums", YEAR_END, "Visit 4 museums of modern art"),
    ("Cook 30 new recipes, by the end of 2028", 30, "new recipes", date(2028, 12, 31), "Cook 30 new recipes"),
    ("Do 100 push-ups in 2027", 100, "push-ups", YEAR_END, "Do 100 push-ups"),
    ("Go on 10 hikes next year", 10, "hikes", YEAR_END, "Go on 10 hikes"),
    ("Go to 6 concerts before June 15", 6, "concerts", date(2027, 6, 15), "Go to 6 concerts"),
])
def test_counts(words, target, unit, due, title):
    found = one(words)
    assert (found["kind"], found["target"], found["unit"]) == ("count", target, unit)
    assert (found["due"], found["title"]) == (due, title)


@pytest.mark.parametrize("words, target, unit, due", [
    ("Get to 70 kg by 3/1", 70, "kg", date(2027, 3, 1)),
    ("Reach 70 kg by March 1", 70, "kg", date(2027, 3, 1)),
    ("Get to 90% attendance by 5/1", 90, "%", date(2027, 5, 1)),
    ("Get down to 70kg by 1 March 2028", 70, "kg", date(2028, 3, 1)),
    ("Raise my average to 3,5", 3.5, "", None),
    ("Get to 0 cigarettes", 0, "cigarettes", None),
])
def test_measures(words, target, unit, due):
    found = one(words)
    assert (found["kind"], found["target"], found["unit"], found["due"]) == ("measure", target, unit, due)


def test_steps_in_parentheses():
    found = one("Tidy the shed (shelves, tools, paint tins, etc.)")
    assert (found["kind"], found["title"], found["steps"]) == ("steps", "Tidy the shed", ["shelves", "tools", "paint tins"])
    found = one("Fix the shed by June (roof; door and hinge)")
    assert (found["title"], found["steps"], found["due"]) == ("Fix the shed", ["roof", "door and hinge"], date(2027, 6, 30))


@pytest.mark.parametrize("words", [
    "Plan the 2029 family reunion",
    "Donate the old sofa to a shelter",
    "Visit Japan (Kyoto)",
    "Run a 5k",
    "Run 10k",
    "Pass Math 110",
    "Math 110 final",
    "Finish the chess project",
    "Turn 21",
    "2031 garden plan",
    "Retire 2060",
    "Read 0 books",
    "Read 40 pages a week",
    "Save 500 dollars a month",
    "Water the plants every other day",
    "Score 170 on the test",
    "Finish the report by the end of summer",
    "Make plans for next year",
    "Take a day off",
])
def test_what_is_not_understood_is_a_goal_without_steps_and_keeps_its_words(words):
    found = one(words)
    assert (found["kind"], found["steps"], found["target"], found["due"]) == ("steps", [], None, None)
    assert found["title"] == words


def test_a_week_has_seven_days():
    for words in ("Swim 9x a week", "Swim 0 times a week"):
        found = one(words)
        assert (found["kind"], found["title"]) == ("steps", words)
        assert "seven days" in goalreading.understood(found, TODAY)


def test_a_pasted_list():
    pasted = "1. Swim 3x a week\r\n\r\n2) Row 500 km\r\n- Learn to juggle\r\n•Bake bread daily\r\n  * [ ] Plant a tree\r\n-\r\n"
    titles = []
    for found in goalreading.parse(pasted, TODAY):
        titles.append(found["title"])
    assert titles == ["Swim", "Row 500 km", "Learn to juggle", "Bake bread", "Plant a tree"]
    assert goalreading.parse("\n \n", TODAY) == []


def test_titles_lose_control_characters_and_are_cut():
    assert one("Learn\x1b[31m to\u202e juggle")["title"] == "Learn[31m to juggle"
    assert len(one("a" * 500)["title"]) == 160
    assert one("Row " + "9" * 400 + " km")["kind"] == "steps"


@pytest.mark.parametrize("words, today, due", [
    ("Swim 10 km by end of year", date(2026, 11, 30), date(2026, 12, 31)),
    ("Swim 10 km by end of year", date(2027, 1, 1), date(2027, 12, 31)),
    ("Swim 10 km by June", date(2027, 6, 1), date(2027, 6, 30)),
    ("Swim 10 km by June", date(2027, 7, 1), date(2028, 6, 30)),
    ("Swim 10 km by 5/1", date(2027, 4, 30), date(2027, 5, 1)),
    ("Swim 10 km by end of June", TODAY, date(2027, 6, 30)),
    ("Swim 10 km by Friday", TODAY, date(2027, 1, 1)),
    ("Swim 10 km by 2027-02-03", TODAY, date(2027, 2, 3)),
    ("Swim 10 km by 2/29", date(2027, 3, 1), date(2028, 2, 29)),
])
def test_days(words, today, due):
    assert one(words, today)["due"] == due


def test_a_day_that_is_past_or_is_none_stays_in_the_title():
    for words in ("Swim 10 km by 2/30", "Swim 10 km by May 1 2020"):
        assert one(words)["title"] == words


def test_understood():
    assert goalreading.understood(one("Read 20 books by end of year"), TODAY) == (
        "Read 20 books · 20 books by 31 Dec 2027 · about 2 a month"
    )
    assert goalreading.understood(one("Swim 3x a week"), TODAY) == "Swim · 3 days a week"
    assert goalreading.understood(one("Practice piano daily"), TODAY) == "Practice piano · every day"
    assert goalreading.understood(one("Save $5,000"), TODAY) == "Save $5,000 · $5,000 by 31 Dec 2027 · about $14 a day"
    assert goalreading.understood(one("Get to 70 kg by 3/1"), TODAY) == (
        "Get to 70 kg · 70 kg by 1 Mar 2027 · starts at the first value you log"
    )
    assert goalreading.understood(one("Learn piano (scales, one sonata)"), TODAY) == "Learn piano · 2 steps: scales, one sonata"
    assert goalreading.understood(one("Plant a tree by June"), TODAY) == "Plant a tree · by 30 Jun 2027 · open until you mark it done"


ITEMS = [
    {"id": 1, "title": "Sort 30 old photos"},
    {"id": 2, "title": "Print the photo album"},
    {"id": 3, "title": "Frame a photo for Sam"},
    {"id": 4, "title": "Read 30 old letters"},
    {"id": 12, "title": "Photo"},
    {"id": 13, "title": "Bake two pies"},
]


@pytest.mark.parametrize("words, ids", [
    ("photos", [1, 2, 3, 12]),  # no title is exactly this
    ("photo", [12]),
    ("old", [1, 4]),
    ("old photo", [1]),
    ("30 old", [1, 4]),
    ("letter", [4]),
    ("alb", [2]),
    ("albums", [2]),
    ("pie", [13]),
    ("photo sam", [3]),
    ("1", [1]),
    ("#12", [12]),
    ("3", [3]),
    ("99", []),
    ("canoe", []),
    ("", []),
])
def test_find(words, ids):
    found = []
    for item in goalreading.find(ITEMS, words):
        found.append(item["id"])
    assert found == ids


def test_find_returns_every_goal_that_fits():
    items = ITEMS[:4]
    assert goalreading.find(items, "photo") == items[:3] == goalreading.find(items, "photos")


@pytest.mark.parametrize("text, number", [
    ("1,000", 1000), ("1.5", 1.5), ("12,5", 12.5), ("5k", 5000), ("-3", -3), ("12,500", 12500), ("0", 0),
    ("nan", None), ("inf", None), ("1e5", None), ("", None), ("five", None), ("9" * 400, None),
])
def test_numbers(text, number):
    assert goalreading.number(text) == number


@pytest.mark.parametrize("words, target, unit, title", [
    ("Read 20 books a year", 20, "books", "Read 20 books"),
    ("20 books per year", 20, "books", "20 books"),
    ("500 km this year", 500, "km", "500 km"),
])
def test_so_many_a_year(words, target, unit, title):
    for today, due in ((TODAY, YEAR_END), (date(2027, 3, 1), YEAR_END), (date(2027, 11, 30), YEAR_END)):
        found = one(words, today)
        assert (found["kind"], found["target"], found["unit"], found["title"]) == ("count", target, unit, title)
        assert found["due"] == due


@pytest.mark.parametrize("words", ["Get to 70 kg a year", "Live abroad for a year", "Visit family every year", "Read 20 books by 2027"])
def test_a_year_that_counts_nothing_more(words):
    found = one(words)
    assert found["title"] == words
    assert found["kind"] == ("count" if words.endswith("2027") else "steps")


@pytest.mark.parametrize("words, due", [
    ("Read 14 books by June 2027", date(2027, 6, 30)),
    ("Read 14 books by June", date(2027, 6, 30)),
    ("Save $3000 by March 2027", date(2027, 3, 31)),
    ("Read 14 books by Jan. 2027", date(2027, 1, 31)),
    ("Read 14 books by end of June 2028", date(2028, 6, 30)),
    ("Read 14 books end of June 2028", date(2028, 6, 30)),
    ("Read 14 books in June 2027", date(2027, 6, 30)),
    ("Read 14 books in November", date(2027, 11, 30)),
    ("Get to 70 kg by June 2027", date(2027, 6, 30)),
    ("Read 14 books this month", date(2026, 12, 31)),
    ("Read 14 books by the end of the month", date(2026, 12, 31)),
    ("Read 2 books this week", date(2027, 1, 3)),
    ("Read 2 books in 3 weeks", date(2027, 1, 18)),
    ("Read 2 books before May", date(2027, 5, 1)),
])
def test_months_and_weeks(words, due):
    found = one(words)
    assert found["due"] == due and found["kind"] in ("count", "measure")
    assert "by" not in found["title"].split() and "no date read" not in goalreading.understood(found, TODAY)


@pytest.mark.parametrize("words, kind", [
    ("Read 14 books by 2/30", "count"),
    ("Read 14 books by Febuary", "count"),
    ("Read 14 books by summer", "count"),
    ("Read 14 books by spring 2031", "count"),
    ("Read 14 books by Thanksgiving", "count"),
    ("Read 14 books by June 2020", "count"),
    ("Read 14 books by 2027", "count"),
    ("Read 14 books by my birthday", "count"),
    ("Read 14 books by summer with Sam", "count"),
    ("Read 14 books by 2/30 this year", "count"),
    ("Read 14 books in the summer", "count"),
    ("Read 14 books in 3 months", "count"),
    ("Read 14 books this summer", "count"),
    ("Get to 70 kg by summer", "measure"),
    ("Swim 3x a week by summer", "habit"),
    ("Plant a tree by summer", "steps"),
])
def test_a_date_that_cannot_be_read_gives_none(words, kind):
    found = one(words)
    assert (found["kind"], found["due"]) == (kind, None)
    assert goalreading.understood(found, TODAY).endswith(" · no date read")
    if kind != "habit":
        assert found["title"] == words


@pytest.mark.parametrize("words", [
    "Read 5 books in Spanish", "Cook 10 meals by myself", "Do 20 push-ups in a row", "Read 3 books by reading nightly at home",
])
def test_by_and_in_that_name_no_day(words):
    found = one(words)
    assert "no date read" not in goalreading.understood(found, TODAY)


@pytest.mark.parametrize("words, target, unit", [
    ("Earn $1M", 1_000_000, "$"),
    ("Earn $1 million", 1_000_000, "$"),
    ("Earn $2m", 2_000_000, "$"),
    ("Earn $1 M", 1_000_000, "$"),
    ("Earn $5 grand", 5000, "$"),
    ("Earn $1.5 bn", 1_500_000_000, "$"),
    ("Sell 1 billion stamps", 1_000_000_000, "stamps"),
    ("Get 1M views", 1_000_000, "views"),
    ("Get 2m followers", 2_000_000, "followers"),
    ("Write 50 thousand words", 50_000, "words"),
    ("Swim 100m", 100, "m"),
    ("Swim 5 m", 5, "m"),
    ("Swim 100m freestyle", 100, "m"),
    ("Save 5.000 euros", 5000, "euros"),
    ("Save €5.000", 5000, "€"),
    ("Save 1.000.000", 1_000_000, ""),
    ("Save 1.234,50 euros", 1234.5, "euros"),
    ("Row 1.000 km", 1000, "km"),
    ("Get 1.000 followers", 1000, "followers"),
    ("Earn $1.125 million", 1_125_000, "$"),
    ("Sell 2.500 million stamps", 2_500_000, "stamps"),
    ("Read 20-25 books", 20, "books"),
    ("Read 20 - 25 books", 20, "books"),
    ("Read 20+ books", 20, "books"),
    ("Read ~20 books", 20, "books"),
])
def test_large_numbers_money_and_ranges(words, target, unit):
    found = one(words)
    assert (found["kind"], found["target"], found["unit"]) == ("count", target, unit)


def test_money_is_shown_with_two_places():
    assert "5,000.50 euros" in goalreading.understood(one("Save 5000,5 euros"), TODAY)
    assert "$5,000.50" in goalreading.understood(one("Save $5000.50"), TODAY)


HINT = "To follow a number, say where you want to get: get to 70 kg"


@pytest.mark.parametrize("words", [
    "lose 5 kg", "Lose 10 pounds by June", "gain 5kg",
    "Bench 225 lbs", "Squat 140 kg", "Increase my bench by 10 kg", "Score 90% on tests", "Raise my squat by 20 kg",
    "Cut 3 kg", "Press 80 kg",
])
def test_a_change_or_a_level_is_not_added_up(words):
    found = one(words)
    assert (found["kind"], found["target"], found["steps"]) == ("steps", None, [])
    assert HINT in goalreading.understood(found, TODAY) and "no date read" not in goalreading.understood(found, TODAY)


@pytest.mark.parametrize("words", ["sleep 8 hours", "8 hours a night", "8 hours of sleep"])
def test_hours_of_sleep_are_not_added_up(words):
    found = one(words)
    assert (found["kind"], found["target"], found["steps"]) == ("steps", None, [])
    assert HINT.replace("70 kg", "8 hours") in goalreading.understood(found, TODAY)


def test_raising_money_is_counted():
    assert one("Raise $1,000")["kind"] == "count"


@pytest.mark.parametrize("words", [
    "Drink at most twice a week", "Game less than 3x a week", "Eat out no more than 2 days a week",
    "Snack max 2x a week", "Snack max 2x", "Fly under 3 times a week", "no more than 2 coffees a day",
    "Game 3x a week at most", "Limit screens to 2 hours a day", "Cut down to 2 coffees a day", "Buy at most 3 games",
])
def test_a_limit_is_nothing_to_push(words):
    found = one(words)
    assert (found["kind"], found["target"], found["title"]) == ("steps", None, words)
    assert "a limit is not counted" in goalreading.understood(found, TODAY)


def test_a_measure_may_say_under():
    assert one("Get screen time below 30%")["kind"] == "measure"


@pytest.mark.parametrize("words", ["Swim x3 a week", "Swim weekly 3x", "Swim 3 nights a week", "Yoga Mon/Wed/Fri"])
def test_more_ways_to_name_three_days(words):
    found = one(words)
    assert (found["kind"], found["target"]) == ("habit", 3)
    assert found["title"] in ("Swim", "Yoga Mon/Wed/Fri")


def test_more_bullets_and_headings():
    pasted = (
        "## Goals for next year:\n✅ Plant a tree\n🔹 Learn to juggle\n1\ufe0f\u20e3 Bake bread\na) Fold a crane\n"
        "> Paint the fence\n## Fix the gate\n☑️ - Build a kite\nHealth:\n- Stretch daily"
    )
    titles = []
    for found in goalreading.parse(pasted, TODAY):
        titles.append(found["title"])
    assert titles == [
        "Plant a tree", "Learn to juggle", "Bake bread", "Fold a crane", "Paint the fence", "Fix the gate",
        "Build a kite", "Stretch",
    ]
    # With nothing below it, it is a goal.
    assert one("Learn one thing:")["title"] == "Learn one thing:"


@pytest.mark.parametrize("title, words", [
    ("Watch 30 movies", "movie"), ("Watch one movie", "movies"), ("Track headaches", "headache"),
    ("Note every headache", "headaches"), ("Visit 3 churches", "church"), ("Bake 2 pies", "pie"),
    ("Try 4 dishes", "dish"), ("Pick berries", "berry"),
])
def test_find_takes_singular_and_plural(title, words):
    item = {"id": 1, "title": title}
    assert goalreading.find([item], words) == [item]


def test_numbers_of_money_and_millions():
    assert (goalreading.number("1M"), goalreading.number("$2m"), goalreading.number("€5.000"), goalreading.number("5.000")) == (
        1_000_000, 2_000_000, 5000, 5000
    )
    assert goalreading.number("5.000", money=True) == 5000 and goalreading.number("100m") is None


@pytest.mark.parametrize("words, kind, target, unit, due", [
    ("Save up to $5,000", "count", 5000, "$", YEAR_END),
    ("Save up to $3000 for a trip by June", "count", 3000, "$", date(2027, 6, 30)),
    ("Walk up to 250 km this year", "count", 250, "km", YEAR_END),
    ("Work up to 20 pull-ups", "measure", 20, "pull-ups", None),
    ("Build up to 50 push-ups by June", "measure", 50, "push-ups", date(2027, 6, 30)),
    ("Read only 14 books", "count", 14, "books", YEAR_END),
    ("Score 3 goals", "count", 3, "goals", YEAR_END),
    ("Learn 3 songs by the Beatles this year", "count", 3, "songs", YEAR_END),
    ("Read 5 books by Ted Chiang by June", "count", 5, "books", date(2027, 6, 30)),
])
def test_ordinary_targets(words, kind, target, unit, due):
    found = one(words)
    assert (found["kind"], found["target"], found["unit"], found["due"]) == (kind, target, unit, due)


@pytest.mark.parametrize("words", ["Swim only 2x a week", "Game only twice a week"])
def test_only_before_the_number_of_a_habit_is_a_limit(words):
    assert one(words)["kind"] == "steps" and "a limit is not counted" in goalreading.understood(one(words), TODAY)


@pytest.mark.parametrize("words", [
    "Read 5 books in the next 2 months", "Read 5 books over the next 6 months", "Read 5 books within 3 months",
    "Read 5 books until June", "Read 5 books for the next six weeks",
])
def test_a_stretch_of_time_fills_in_no_date(words):
    found = one(words)
    assert (found["kind"], found["due"], found["title"]) == ("count", None, words)
    assert goalreading.understood(found, TODAY).endswith("no date read")


@pytest.mark.parametrize("words", ["Read 3.500 pages", "Row 1.500 km"])
def test_a_dot_that_may_be_either_gives_no_number(words):
    assert (one(words)["kind"], one(words)["target"]) == ("steps", None)
    assert goalreading.number("1.500") is None and goalreading.number("1.000") == 1000 and goalreading.number("0.125") == 0.125


@pytest.mark.parametrize("words", [
    "Drop 2 classes", "Keep a journal for 30 days", "Cut 500 calories", "Type 100 wpm",
])
def test_no_value_to_follow_means_no_hint(words):
    found = one(words)
    assert found["kind"] == "steps"
    assert goalreading.understood(found, TODAY) == f"{words} · open until you mark it done"


def test_under_so_long_a_day_stays_a_limit():
    assert "a limit is not counted" in goalreading.understood(one("Watch under 2 hours of films a day"), TODAY)


# Every wording that was settled, with its kind, so that no later rule changes one unseen.
SETTLED = {
    "habit": """
        Swim 3x a week|Swim 3 times a week|3 swims per week|Swim 3x/week|Swim three times a week|Swim 3-4x a week
        Swim 3 to 4 times a week|Swim twice a week|Swim 4 days a week|Swim at least 3x a week|Swim (3x a week)|Swim weekly
        Practice piano daily|every day|Daily walk|Stretch every morning|Floss twice a day|Read 10 pages a day
        Meditate every weekday|Call home every Monday|Climb every Tuesday and Friday|Swim 3x a week by June
        Yoga at least 3x a week this year|Swim x3 a week|Swim weekly 3x|Swim 3 nights a week|Yoga Mon/Wed/Fri
        Swim 3x a week by summer|Stretch 10 min every morning|Write 500 words a day
        Maximum effort at yoga 4x a week|Lift 3x a week|Bench twice a week|Lift on Mondays|Press 2 days a week
        Cut sugar 5 days a week|Squat daily|Deadlift Mon/Thu
        Lower back stretches 3x a week|Reduce stress: go to yoga 2x a week|Reduce screen time, walk to work 3x a week
        Drop the kids back at school 3x a week
    """,
    "count": """
        1. Read 20 books by end of year|Row 500 km|Save 5,000 dollars|Save $5k|Save 1,000|Walk 12,5 km
        Plan 1.5 extra hours|Visit 4 museums of modern art this year|Cook 30 new recipes, by the end of 2028
        Do 100 push-ups in 2027|Go on 10 hikes next year|Go to 6 concerts before June 15|Read 20 books a year
        20 books per year|500 km this year|Read 14 books by June 2027|Save $3000 by March 2027|Read 14 books by Jan. 2027
        Read 14 books by end of June 2028|Read 14 books by June|Read 14 books by 2/30|Read 14 books by Febuary
        Read 14 books by summer|Read 2 books this month|Read 2 books this week|Read 2 books in November|Earn $1M
        Earn $1 million|Earn $2m|Sell 1 billion stamps|Get 1M views|Get 2m followers|Write 50 thousand words|Swim 100m
        Swim 5 m|Swim 100m freestyle|Save 5.000 euros|Save €5.000|Save 1.000.000|Row 1.000 km|Get 1.000 followers
        Earn $1.125 million|Read 20-25 books|Read 20+ books|Read ~20 books|Raise $1,000|Read 5 books in Spanish
        Cook 10 meals by myself|Do 20 push-ups in a row|Read 5 books in the next 2 months|Read 5 books until June
        Save up to $5,000|Save up to $3000 for a trip by June|Walk up to 250 km this year|Read only 14 books
        Score 3 goals|Learn 3 songs by the Beatles this year|Read 5 books by Ted Chiang by June|Write 3 songs by hand
        Visit 5 cities in Japan|Run 100 km in May|Read 10 books by Toni Morrison|Get 3 quotes by December
        Do 3 sets of 10 pull-ups|Ship 2 apps in Q2|Paint 2 murals by spring 2031
    """,
    "measure": """
        Get to 70 kg by 3/1|Reach 70 kg by March 1|Get to 90% attendance by 5/1|Get down to 70kg by 1 March 2028
        Raise my average to 3,5|Get to 0 cigarettes|Get to 70 kg by June 2027|Get to 70 kg by summer
        Get screen time below 30%|Work up to 20 pull-ups|Build up to 50 push-ups by June
        Lower my heart rate to 55|Reduce my weight to 70 kg|Drop to 70 kg
    """,
    "steps": """
        Plan the 2029 family reunion|Donate the old sofa to a shelter|Visit Japan (Kyoto)|Run a 5k|Run 10k|Pass Math 110
        Math 110 final|Finish the chess project|Turn 21|2031 garden plan|Retire 2060|Read 0 books|Read 40 pages a week
        Save 500 dollars a month|Water the plants every other day|Score 170 on the test
        Finish the report by the end of summer|Make plans for next year|Take a day off|Swim 9x a week
        Tidy the shed (shelves, tools, paint tins, etc.)|Plant a tree by June|Read 3.500 pages|Row 1.500 km
        lose 5 kg|Lose 10 pounds by June|gain 5kg|sleep 8 hours|8 hours a night|8 hours of sleep|Bench 225 lbs
        Squat 140 kg|Increase my bench by 10 kg|Score 90% on tests|Raise my squat by 20 kg|Cut 3 kg|Press 80 kg
        Drink at most twice a week|Game less than 3x a week|Eat out no more than 2 days a week|Snack max 2x a week
        Snack max 2x|Fly under 3 times a week|no more than 2 coffees a day|Game 3x a week at most
        Limit screens to 2 hours a day|Cut down to 2 coffees a day|Buy at most 3 games|Swim only 2x a week
        Game only twice a week|Watch under 2 hours of films a day|Drop 2 classes|Keep a journal for 30 days
        Run 5k under 25 minutes|Run a mile below 7:30|Cut 500 calories|Type 100 wpm|Save $500 a month|Get to inbox zero
        Spend under $100 on takeout|Read 14 books, 1 per month|Keep a 3.8 GPA|Run a marathon in under 4 hours
        No phone after 10 pm|Stop after 2 drinks

        Drink only 2 coffees a day|Eat only 1500 calories a day|Only 1 coffee a day|Drink up to 2 coffees a day
        Play up to 3 hours of games a day|Spend up to $500 on clothes this year|<2 coffees a day|Smoke <3 a week
        Scroll only 30 minutes daily|Order up to 2 takeouts weekly|Waste up to 1 hour|Vape max 2 times|Use only 2 sheets
        Only 2 drinks|At most 3 games|Walk only 2x a week|Read up to 2 hours a day

        Put on 5 kilograms|Cut 5 kilograms|Press 100 kilograms|Put on 10 more pounds|Cut 2 inches off my waist
        Cut 30 seconds off my mile|Cut 20 grams of sugar|Cut 2 sizes|Put on 3 shows|Cut 3 songs|Press 5 flowers
        Gain 3 fans|Reduce debt by $500|Shave 2 minutes off my 5k
        Deadlift 180 kg|Lift 10000 kg|I want to lose 5 kg|Lift 100 kg|Cut 20 grams of sugar a day|Bench 225 3x a week
        Lift 100 kg daily|Lift 3 times

        Get up to date with taxes

        Reduce drinking to 2 days a week|Cut smoking to 3x a week|Lower takeout to once a week
        Cut down to 2 nights a week of takeout|Cut back to drinking 2 days a week|Cut takeout to twice weekly
        Cut back on takeout 2 days a week|Cut back squats to 3x a week|Cut smoking down to about 3x a week
    """,
}


def settled() -> list[tuple[str, str]]:
    found = []
    for kind, lines in SETTLED.items():
        for line in lines.strip().splitlines():
            for words in line.split("|"):
                if words.strip():
                    found.append((words.strip(), kind))
    return found


@pytest.mark.parametrize("words, kind", settled())
def test_the_kind_of_each_settled_wording(words, kind):
    assert one(words)["kind"] == kind


@pytest.mark.parametrize("words", [
    "Drink only 2 coffees a day", "Eat only 1500 calories a day", "Only 1 coffee a day", "Drink up to 2 coffees a day",
    "Play up to 3 hours of games a day", "Spend up to $500 on clothes this year", "<2 coffees a day",
    "Reduce drinking to 2 days a week", "Cut smoking to 3x a week", "Lower takeout to once a week",
    "Cut down to 2 nights a week of takeout", "Cut back to drinking 2 days a week", "Cut takeout to twice weekly",
])
def test_a_limit_says_that_it_is_not_counted(words):
    assert goalreading.understood(one(words), TODAY).endswith("open until you mark it done · a limit is not counted")


@pytest.mark.parametrize("words", [
    "Put on 5 kilograms", "Cut 5 kilograms", "Press 100 kilograms", "Put on 10 more pounds", "Cut 20 grams of sugar",
    "Deadlift 180 kg",
])
def test_a_change_with_a_weight_gets_the_hint(words):
    assert goalreading.understood(one(words), TODAY).endswith(HINT)


@pytest.mark.parametrize("words", [
    "Cut 2 inches off my waist", "Cut 30 seconds off my mile", "Cut 2 sizes", "Put on 3 shows",
])
def test_a_change_without_one_gets_none(words):
    assert goalreading.understood(one(words), TODAY) == f"{words} · open until you mark it done"


@pytest.mark.parametrize("words", ["a", "the", "my", "to", "the my"])
def test_find_takes_no_small_word_alone(words):
    items = [{"id": 1, "title": "Send the novel to my aunt, a tale"}, {"id": 2, "title": "Learn it all"}]
    assert goalreading.find(items, words) == [] and goalreading.find(items, "the novel") == items[:1]
    named_so = [{"id": 3, "title": words}]
    assert goalreading.find(named_so, words) == named_so


def test_the_hint_names_what_is_followed():
    assert goalreading.understood(one("Sleep 8 hours a night"), TODAY).endswith("say where you want to get: get to 8 hours")
    assert one("get to 8 hours")["kind"] == "measure"
    assert goalreading.understood(one("Lose 5 kg"), TODAY).endswith("get to 70 kg")
