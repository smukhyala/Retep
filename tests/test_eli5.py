from retep import eli5


def test_the_simple_words_are_shown_when_asked_for():
    assert eli5.told({"eli5": "E", "summary": "S"}, True) == "E"
    assert eli5.told({"eli5": "E", "summary": "S"}, False) == "S"


def test_the_summary_stands_in_for_a_missing_explanation():
    assert eli5.told({"eli5": " ", "summary": "S"}, True) == "S"
    assert eli5.told({"eli5": "", "summary": "S"}, True) == "S"
    # A report stored before there were explanations.
    assert eli5.told({"summary": "S"}, True) == "S"
