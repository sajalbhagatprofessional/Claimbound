import pytest

from claimbound.evidence.numbers import missing_values, number_gate
from claimbound.types import EvidenceJudgment


@pytest.mark.parametrize(
    ("claim", "context"),
    [
        ("It cost 1,200 dollars.", "It cost 1200 dollars."),
        ("It cost 1200 dollars.", "It cost 1,200 dollars."),
        ("The share was 12%.", "The share was 12 percent."),
        ("The share was twelve percent.", "The share was 12%."),
        ("There were twelve items.", "There were 12 items."),
        ("There were 12 items.", "There were twelve items."),
        ("The price was $1,200.50.", "The price was 1200.5 dollars."),
        ("The count was \u0661\u0662.", "The count was 12."),
    ],
)
def test_equal_numbers_pass_the_gate(claim, context):
    assert missing_values(claim, context) == ()
    assert number_gate(claim, context) is None


@pytest.mark.parametrize(
    ("claim", "context"),
    [
        ("The share was 12%.", "The share was 21%."),
        ("It cost 1,200 dollars.", "It cost 1,300 dollars."),
        ("There were twelve items.", "There were 11 items."),
        ("The rate was 12%.", "The rate was 12 points."),
        ("The rate was 12.", "The rate was 12%."),
    ],
)
def test_missing_or_different_numbers_give_not_sure(claim, context):
    assert missing_values(claim, context)
    assert number_gate(claim, context) == EvidenceJudgment.NOT_SURE


def test_extra_numbers_in_context_do_not_matter():
    context = "Costs rose 12% while revenue rose 35% and users fell 4%."
    assert number_gate("Costs rose 12%.", context) is None


def test_claims_without_numbers_pass_the_gate():
    assert number_gate("Compaction keeps tables fast.", "Anything at all.") is None


def test_word_parts_and_hyphenated_numbers_are_not_numbers():
    assert missing_values("Someone should check this.", "") == ()
    assert missing_values("This is a twenty-one item list.", "") == ()
    assert missing_values("It is a one-time fee.", "") == ()


@pytest.mark.parametrize(
    ("claim", "context"),
    [
        ("Released on January 5, 2026.", "Released on 2026-01-05."),
        ("Released on January 5, 2026.", "Released on 5 January 2026."),
        ("Released on 5th January, 2026.", "Released on 2026/01/05."),
        ("Released on 2026-01-05.", "Released on Jan. 5, 2026."),
        ("Released on 25/01/2026.", "Released on 2026-01-25."),
        ("Released on 01/25/2026.", "Released on 2026-01-25."),
        ("Released on 01/05/2026.", "Released on 01/05/2026."),
        ("In January 2026 it shipped.", "On 15 January 2026 it shipped."),
        ("It shipped in 2026-01.", "It shipped on 2026-01-15."),
    ],
)
def test_dates_in_different_formats_pass_when_plainly_the_same(claim, context):
    assert missing_values(claim, context) == ()
    assert number_gate(claim, context) is None


@pytest.mark.parametrize(
    ("claim", "context"),
    [
        ("Released on January 5, 2026.", "Released on May 5, 2026."),
        ("Released on January 5, 2026.", "Released on January 6, 2026."),
        ("Released on January 5, 2026.", "Released on 2026-05-01."),
        ("Released on 2026-01-05.", "Released on 2027-01-05."),
        ("Released on January 5, 2026.", "Released on January 5."),
        ("Released on 01/05/2026.", "Released on 2026-01-05."),
        ("Released on 01/05/2026.", "Released on 05/01/2026."),
        ("Released on January 2026.", "Released on December 2025."),
    ],
)
def test_dates_that_are_not_plainly_the_same_give_not_sure(claim, context):
    assert missing_values(claim, context)
    assert number_gate(claim, context) == EvidenceJudgment.NOT_SURE


def test_a_date_and_a_separate_number_are_both_checked():
    claim = "On 2026-01-05 the share rose to 12%."
    assert number_gate(claim, "On 5 January 2026 the share rose to 12%.") is None
    assert (
        number_gate(claim, "On 5 January 2026 the share rose to 20%.") == EvidenceJudgment.NOT_SURE
    )


def test_a_date_does_not_need_its_own_month_number_as_a_plain_number():
    # The month "01" in the ISO date must not be demanded separately from a named month.
    assert missing_values("2026-01-05", "January 5, 2026") == ()
