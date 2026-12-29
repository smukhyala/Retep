import hashlib
import time

from conftest import make_job

from retep import resultfile
from retep.models import Report

SECRET = "sk-" + "a1B2" * 8


def test_result_tells_the_story_of_a_job():
    job = make_job(
        state="succeeded",
        created_at=1_766_400_000.0,
        finished_at=1_766_400_600.0,
        base_commit="0123456789abcdef",
        report=Report("done", "Fixed both.", None, None),
        changed_files=["a.py", "b.py"],
        note="Two changes were left out.",
    )
    text = resultfile.render(job)
    assert "# Job 7f3a01: done" in text
    assert "- Project: app" in text
    assert time.strftime("%Y-%m-%d %H:%M", time.localtime(job.created_at)) in text
    assert time.strftime("%Y-%m-%d %H:%M", time.localtime(job.finished_at)) in text
    assert "0123456789ab\n" in text
    assert "    Fix the tests" in text
    assert "    Fixed both." in text
    assert "## Changed files (2)\n\n    a.py\n    b.py" in text
    assert "    Two changes were left out." in text
    assert "retep jobs 7f3a01" in text


def test_result_names_the_start_and_what_was_left_out():
    job = make_job(base_ref="feature/x", base_commit="0123456789abcdef", uncommitted=4)
    text = resultfile.render(job)
    assert "- Started from: `feature/x` at 0123456789ab\n" in text
    assert "- 4 uncommitted changes in the main folder were not included" in text
    job = make_job(base_ref="refs/retep/pulls/4", base_commit="0123456789abcdef")
    assert "Started from: `pull request #4` at" in resultfile.render(job)
    job = make_job(base_ref="0123456789abcdef", base_commit="0123456789abcdef", uncommitted=1)
    text = resultfile.render(job)
    assert "- Started from commit: 0123456789ab\n" in text
    assert "- 1 uncommitted change in the main folder was not included" in text
    assert "uncommitted" not in resultfile.render(make_job())


def test_name_of_the_start_cannot_leave_its_place():
    job = make_job(base_ref=f"a`![x](y)\n{SECRET}", base_commit="0123456789abcdef")
    text = resultfile.render(job)
    assert "`a'![x](y) [redacted]`" in text


def test_the_answer_comes_before_the_task():
    report = Report("done", "Fixed both.", None, None)
    text = resultfile.render(make_job(state="succeeded", report=report))
    assert text.index("Fixed both.") < text.index("## Next") < text.index("## Task")


def test_result_does_not_depend_on_the_current_time(monkeypatch):
    job = make_job(state="running")
    before = resultfile.render(job)
    monkeypatch.setattr(time, "time", lambda: 5_000_000_000.0)
    assert resultfile.render(job) == before


def test_approval_names_the_command():
    report = Report("needs_approval", "Needs a package.", "edit+network", "npm install")
    text = resultfile.render(make_job(state="needs_approval", report=report))
    assert "Open Retep on the Mac or over SSH, then: `retep approve 7f3a01`" in text
    assert "edit+network" in text
    assert "npm install" in text


def test_approval_only_the_person_can_give_is_resumed():
    report = Report("needs_approval", "Ready.", None, "Push it")
    text = resultfile.render(make_job(state="needs_approval", report=report))
    assert "retep approve" not in text
    assert "retep resume 7f3a01" in text


def test_every_state_has_a_next_step():
    for state in ["queued", "running", "succeeded", "failed", "cancelled", "interrupted"]:
        text = resultfile.render(make_job(state=state))
        assert text.split("## Next")[1].strip()


def test_at_most_a_hundred_files_are_listed():
    names = []
    for number in range(130):
        names.append(f"file{number}.py")
    text = resultfile.render(make_job(state="succeeded", changed_files=names))
    assert "Changed files (130)" in text
    assert "file99.py" in text
    assert "file100.py" not in text
    assert "and 30 more" in text


def test_result_hides_secrets_everywhere():
    job = make_job(
        state="failed",
        prompt=f"Use {SECRET}",
        report=Report("blocked", f"Tried {SECRET}", None, f"Bad {SECRET}"),
        error=f"error {SECRET}",
        note=f"note {SECRET[:10]}\u200b{SECRET[10:]}",
        changed_files=[f"{SECRET}.txt"],
    )
    text = resultfile.render(job)
    assert SECRET not in text
    assert text.count("[redacted]") == 6
    assert SECRET not in resultfile.render_refusal("abcdefgh", SECRET)
    assert SECRET not in resultfile.render_unreadable(SECRET, SECRET)


def test_a_private_key_over_many_lines_is_hidden():
    key = "-----BEGIN PRIVATE KEY-----\nabc\ndef\n-----END PRIVATE KEY-----"
    text = resultfile.render(make_job(prompt=f"Use this:\n{key}\nplease"))
    assert "abc" not in text
    assert "    please" in text


def test_foreign_text_cannot_leave_its_block():
    prompt = "one\r![x](http://example.com/a)\u2028# Heading\x0b<img src=x>\n\n- item"
    text = resultfile.render(make_job(prompt=prompt))
    for sign in ["![x]", "# Heading", "<img", "- item"]:
        assert f"\n    {sign}" in text
        assert f"\n{sign}" not in text


def test_text_with_half_characters_can_be_written():
    report = Report("done", "odd \ud800 text", None, None)
    text = resultfile.render(make_job(state="succeeded", report=report, changed_files=["\udcff"]))
    assert hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_refusal_names_the_id_and_the_reason():
    text = resultfile.render_refusal("abcdefgh", "There is no project named x.")
    assert "abcdefgh" in text
    assert "    There is no project named x." in text


def test_unreadable_names_the_file_and_the_problem():
    text = resultfile.render_unreadable("a.json", "It is a link.")
    assert "    a.json" in text
    assert "    It is a link." in text


def test_an_earlier_report_is_called_that_while_the_job_works_again():
    report = Report("needs_approval", "Needs a package.", "edit+network", "npm install", result={"ending": "approval"})
    for is_team in (True, False):
        for state in ("queued", "running"):
            text = resultfile.render(make_job(state=state, report=report, is_team=is_team))
            for heading in ("Report: ", "Reason", "Asks for"):
                assert f"## From the run before · {heading}" in text and f"## {heading}" not in text
        text = resultfile.render(make_job(state="needs_approval", ending="approval", finished_at=1.0, report=report, is_team=is_team))
        assert "From the run before" not in text
