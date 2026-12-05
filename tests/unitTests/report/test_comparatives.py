"""mergePriorReport: the prior report supplies this one's comparatives; PriorReport reads it.

Both reports are read in memory from xBRL-JSON over a synthetic taxonomy, so each test says only
the facts it is about; the prior report's may be on an older version of it (alignToTaxonomy).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from tests.unitTests.synthetic_taxonomy import (
    DURATION,
    ENTITY,
    ENTITY_SCHEME,
    GROUP_ENTRY_POINT,
    GROUP_ROLE,
    NAMESPACE,
    PREFIX,
    concept,
    cube,
    document,
    fact,
    group_document,
    group_taxonomy_json,
    qname,
    taxonomy_json,
)

from mireport.arelle.report_info import ArelleReportProcessor
from mireport.arelle.support import ArelleProcessingResult
from mireport.comparatives import PriorReport
from mireport.conversionresults import ConversionResultsBuilder, Severity, Stage
from mireport.data import disclosures
from mireport.entrypoints import entryPointSetOf
from mireport.exceptions import EarlyAbortException, InlineReportException
from mireport.filesupport import FilelikeAndFileName
from mireport.report import InlineReport
from mireport.report.comparatives import SkipReason, mergePriorReport
from mireport.report.model import PeriodPart, PeriodRole
from mireport.report.report import Report
from mireport.taxonomy import Taxonomy
from mireport.xbrljson_reader import XbrlJsonProcessor
from mireport.xbrljson_writer import toXbrlJson

ENTRY_POINT = "test://synthetic/comparatives"
ROLE = f"{NAMESPACE}/role/Comparatives"
PRIOR = "2024-01-01T00:00:00/2025-01-01T00:00:00"
OLDER = "2023-01-01T00:00:00/2024-01-01T00:00:00"
BASELINE = "2020-01-01T00:00:00/2021-01-01T00:00:00"
TARGET = "2030-01-01T00:00:00/2031-01-01T00:00:00"
OPENING = "2024-01-01T00:00:00"
SHARED = "2025-01-01T00:00:00"
CLOSING = "2026-01-01T00:00:00"
FILE = "prior.json"
ADDRESS_ROLE = f"{NAMESPACE}/role/Addresses"
# Two versions of one taxonomy (one disclosure config names both), each in its own namespace.
OURS = "test://synthetic/2026-01-01/comparatives.xsd"
LAST_VERSION = "test://synthetic/2025-01-01/comparatives.xsd"
LAST_VERSION_NAMESPACE = f"{NAMESPACE}/2025-01-01"
NEXT_YEAR = "2026-01-01T00:00:00/2027-01-01T00:00:00"


def _monetary(label: str) -> dict[str, Any]:
    return {
        "labels": {"en": {"http://www.xbrl.org/2003/role/label": label}},
        "dataType": "xbrli:monetaryItemType",
        "baseDataType": "xbrli:monetaryItemType",
        "periodType": "duration",
        "numeric": True,
    }


def _taxonomy(entryPoint: str = ENTRY_POINT) -> dict[str, Any]:
    concepts = {
        qname("Group"): concept("Group", abstract=True),
        qname("Revenue"): _monetary("Revenue"),
        qname("Staff"): concept("Staff", numeric=True),
        qname("Waste"): {**concept("Waste", numeric=True), "nillable": True},
        qname("Cash"): concept("Cash", numeric=True, periodType="instant"),
        qname("Note"): concept("Note"),
        qname("Flag"): {
            **concept("Flag"),
            "dataType": "xbrli:booleanItemType",
            "baseDataType": "xbrli:booleanItemType",
        },
    }
    return taxonomy_json(
        entryPoint,
        concepts=concepts,
        presentation={
            ROLE: {
                "definition": "Comparatives",
                "rows": [[0, qname("Group")]] + [[1, c] for c in list(concepts)[1:]],
            }
        },
    )


@pytest.fixture(autouse=True)
def taxonomy(register_taxonomy: Callable[[dict[str, Any]], Taxonomy]) -> Taxonomy:
    return register_taxonomy(_taxonomy())


def _revenue(value: str, period: str = DURATION, currency: str = "EUR") -> dict:
    f = fact(qname("Revenue"), value, period=period)
    f["dimensions"]["unit"] = f"iso4217:{currency}"
    return f


def _report(
    *facts: dict[str, Any],
    entryPoint: str = ENTRY_POINT,
    strict: bool = True,
    namespace: str = NAMESPACE,
) -> InlineReport:
    doc = document(entryPoint, {f"f{n}": f for n, f in enumerate(facts)})
    doc["documentInfo"]["namespaces"] |= {
        PREFIX: namespace,
        "iso4217": "http://www.xbrl.org/2003/iso4217",
    }
    return XbrlJsonProcessor(
        doc, ConversionResultsBuilder(), strict=strict
    ).createReport()


def _merge(
    current: InlineReport, prior: InlineReport
) -> tuple[ConversionResultsBuilder, Any]:
    results = ConversionResultsBuilder()
    return results, mergePriorReport(current, prior, results, fileName=FILE)


def _messages(results: ConversionResultsBuilder, severity: Severity) -> list[str]:
    return [str(m.messageText) for m in results.messages if m.severity is severity]


def _priorFacts(report: InlineReport) -> dict[str, list[tuple[Any, PeriodPart]]]:
    found: dict[str, list[tuple[Any, PeriodPart]]] = {}
    for f in report.facts:
        if report.periodRole(f.period.reportPeriod) is PeriodRole.PRIOR:
            found.setdefault(f.concept.qname.localName, []).append(
                (f.value, f.period.part)
            )
    return found


def test_the_period_before_becomes_the_prior_period_and_renders() -> None:
    current = _report(_revenue("100"), fact(qname("Staff"), "10"))
    prior = _report(_revenue("90", PRIOR), fact(qname("Staff"), "9", period=PRIOR))
    prior.addFootnoteToFacts("Restated", prior.facts)
    results, merged = _merge(current, prior)

    assert merged.taken == 2 and not merged.skipped
    assert current.priorPeriod is not None and str(current.priorPeriod) == PRIOR
    assert _priorFacts(current) == {
        "Revenue": [(90, PeriodPart.Whole)],
        "Staff": [(9, PeriodPart.Whole)],
    }
    assert not any(f.footnotes for f in current.facts)
    assert _messages(results, Severity.INFO) == [
        f"Comparative figures for 2024-01-01 – 2024-12-31: 2 taken from {FILE}."
    ]
    current.requireAllFactsRendered = True
    assert current.getInlineReport().fileContent


def test_a_prior_duration_of_any_length_lines_up_by_its_end() -> None:
    eighteenMonths = "2023-07-01T00:00:00/2025-01-01T00:00:00"
    current = _report(_revenue("100"))
    _merge(current, _report(_revenue("150", eighteenMonths)))
    assert str(current.priorPeriod) == eighteenMonths


def test_a_prior_report_from_an_earlier_year_lines_up_across_the_gap() -> None:
    current = _report(_revenue("100"))
    results, merged = _merge(current, _report(_revenue("80", OLDER)))
    assert merged.taken == 1 and str(current.priorPeriod) == OLDER
    assert _messages(results, Severity.INFO) == [
        f"Comparative figures for 2023-01-01 – 2023-12-31: 1 taken from {FILE}.",
        (
            "The prior period, 2023-01-01 – 2023-12-31, ends before this report's "
            "2025-01-01 – 2025-12-31 starts: 2024-01-01 – 2024-12-31 lies between them."
        ),
    ]


def test_only_the_prior_reports_own_period_lines_up_across_a_gap() -> None:
    """Its baseline year ends on the day this report starts, but years before: not taken."""
    prior = _report(
        _revenue("90", "2024-04-01T00:00:00/2025-04-01T00:00:00"),
        _revenue("70", BASELINE),
    )
    with pytest.raises(InlineReportException, match="does not line up"):
        _merge(_report(_revenue("100")), prior)


@pytest.mark.parametrize(
    "period",
    [
        pytest.param("2023-01-01T00:00:00/2024-07-01T00:00:00", id="gap"),
        pytest.param("2024-07-01T00:00:00/2025-07-01T00:00:00", id="overlap"),
        pytest.param(
            "2023-04-01T00:00:00/2024-04-01T00:00:00", id="earlier year, another day"
        ),
    ],
)
def test_a_prior_report_that_does_not_line_up_raises_listing_periods(
    period: str,
) -> None:
    current = _report(_revenue("100"))
    prior = _report(_revenue("90", period))
    with pytest.raises(InlineReportException) as raised:
        _merge(current, prior)
    message = str(raised.value)
    assert "does not line up with this report's 2025-01-01 – 2025-12-31" in message
    assert "it must end on 31 December" in message
    assert prior.defaultPeriod.firstDay.isoformat() in message
    assert current.priorPeriod is None and len(current.reportingPeriods) == 1


@pytest.mark.parametrize(
    ("current", "prior", "says"),
    [
        pytest.param(PRIOR, DURATION, "after this report's", id="wrong way round"),
        pytest.param(DURATION, DURATION, "the same period", id="the same twice"),
    ],
)
def test_reports_given_the_wrong_way_round_or_twice_say_so(
    current: str, prior: str, says: str
) -> None:
    with pytest.raises(InlineReportException, match=says):
        _merge(_report(_revenue("100", current)), _report(_revenue("90", prior)))


# What this report already says about the year before.
#
# The prior report supplies the comparatives, so this report must not have any of its own. A
# comparative is a fact for a period before this report's (ending where it starts) or overlapping
# it, about the same subject (concept and dimensions) as a fact for this report's own period: the
# only kind of fact the merge ever adds. Anything else this report says about the year before is
# not a comparative, and the merge goes ahead around it: a baseline year's figures, under a member
# of their own, or a figure it gives only for that year.
#
# The facts below use a Year axis whose default is the reporting year, with a baseline-year member,
# as a GHG reduction target (VS C3) does. The merge does not know those names: only the subjects.

YEAR_ENTRY_POINT = "test://synthetic/baseline-year"
YEAR = qname("YearAxis")
MOVED = "2022-01-01T00:00:00/2023-01-01T00:00:00"
# Until baselines and targets are compared, nothing is said about them.
_SILENT_UNTIL_COMPARED = pytest.mark.xfail(
    raises=AssertionError, strict=True, reason="baselines and targets not compared"
)


@pytest.fixture
def yearAxis(register_taxonomy: Callable[[dict[str, Any]], Taxonomy]) -> None:
    register_taxonomy(
        taxonomy_json(
            YEAR_ENTRY_POINT,
            concepts={
                qname("Group"): concept("Group", abstract=True),
                qname("Emissions"): concept("Emissions", numeric=True),
                qname("Headcount"): concept("Headcount", numeric=True),
                YEAR: concept("Year [Axis]", dimension=True),
                qname("ReportingYear"): concept("Reporting year", abstract=True),
                qname("BaselineYear"): concept("Baseline year", abstract=True),
                qname("TargetYear"): concept("Target year", abstract=True),
                qname("YearCube"): concept("Year cube", hypercube=True),
            },
            presentation={
                ROLE: {
                    "definition": "Comparatives",
                    "rows": [
                        [0, qname("Group")],
                        [1, qname("Emissions")],
                        [1, qname("Headcount")],
                    ],
                }
            },
            dimensions={
                "_defaults": {YEAR: qname("ReportingYear")},
                ROLE: {
                    qname("YearCube"): cube(
                        [qname("Emissions"), qname("Headcount")],
                        {
                            YEAR: [
                                qname("ReportingYear"),
                                qname("BaselineYear"),
                                qname("TargetYear"),
                            ]
                        },
                    )
                },
            },
        )
    )


def _emissions(value: str, period: str = DURATION) -> dict[str, Any]:
    return fact(qname("Emissions"), value, period=period)


def _baseline(value: str, period: str) -> dict[str, Any]:
    """Emissions in a baseline year: the same concept, under a member of their own."""
    return fact(
        qname("Emissions"),
        value,
        period=period,
        dimensions={YEAR: qname("BaselineYear")},
    )


def _headcount(value: str, period: str) -> dict[str, Any]:
    return fact(qname("Headcount"), value, period=period)


def _thisYearsReport(*facts: dict[str, Any]) -> InlineReport:
    return _yearReport(facts, own=DURATION)


def _lastYearsReport(*facts: dict[str, Any]) -> InlineReport:
    return _yearReport(facts, own=PRIOR)


def _yearReport(facts: tuple[dict[str, Any], ...], *, own: str) -> InlineReport:
    """A report whose own period is ``own``, said rather than left to the reader, which takes the
    period with the most facts (a tie to the one ending last, such as a target year)."""
    report = _report(*facts, entryPoint=YEAR_ENTRY_POINT)
    (period,) = (p for p in report.reportingPeriods if str(p.duration) == own)
    report.setDefaultPeriodName(period.name)
    return report


def _everyFact(report: InlineReport) -> list[tuple[str, PeriodRole, str, Any]]:
    """Each fact as (period, role, concept and any members, value), in a stable order."""
    return sorted(
        (
            str(f.period.reportPeriod.duration),
            report.periodRole(f.period.reportPeriod),
            " ".join(
                [f.concept.qname.localName]
                + [m.qname.localName for m in f.explicit_dimensions.values()]
            ),
            f.value,
        )
        for f in report.facts
    )


@pytest.mark.parametrize(
    "period",
    [
        pytest.param(PRIOR, id="the year before"),
        pytest.param("2025-07-01T00:00:00/2026-07-01T00:00:00", id="overlapping"),
    ],
)
def test_a_current_report_that_already_has_comparatives_raises(period: str) -> None:
    """Revenue for the year before, or for a period overlapping this report's, beside this
    report's own Revenue: a comparative. The error names one."""
    current = _report(_revenue("100"), _revenue("100"), _revenue("90", period))
    with pytest.raises(InlineReportException, match="already has comparatives") as e:
        _merge(current, _report(_revenue("90", PRIOR)))
    assert f"One of them: {qname('Revenue')} for " in str(e.value)


def test_a_current_report_with_a_prior_period_raises() -> None:
    """A prior period is where comparatives go: one already named is refused, whatever it holds."""
    current = _report(_revenue("100"), _revenue("100"), _revenue("90", PRIOR))
    current.setPriorPeriodName(current.reportingPeriods[1].name)
    with pytest.raises(InlineReportException, match="already has comparatives"):
        _merge(current, _report(_revenue("90", PRIOR)))


def test_a_current_report_with_baseline_and_target_years_merges() -> None:
    """Years well before and after this report's are no business of the merge."""
    current = _report(
        _revenue("100"),
        _revenue("100"),
        fact(qname("Staff"), "20", period=BASELINE),
        fact(qname("Staff"), "5", period=TARGET),
    )
    _merge(current, _report(_revenue("90", PRIOR)))
    roles = {str(p.duration): current.periodRole(p) for p in current.reportingPeriods}
    assert roles == {
        DURATION: PeriodRole.CURRENT,
        PRIOR: PeriodRole.PRIOR,
        BASELINE: PeriodRole.OTHER,
        TARGET: PeriodRole.OTHER,
    }


@pytest.mark.usefixtures("yearAxis")
def test_a_baseline_in_the_year_before_is_not_a_comparative() -> None:
    """A target set in last year's report, with that year as its baseline (#435). This report's
    baseline emissions are for the year before, but under the baseline member: nothing it says
    for its own period is about them. The prior report's emissions come in beside them, in a
    prior period of their own on the same dates."""
    current = _thisYearsReport(_emissions("100"), _baseline("70", PRIOR))
    _, merged = _merge(current, _lastYearsReport(_emissions("90", PRIOR)))
    assert merged.taken == 1 and not merged.skipped
    assert _everyFact(current) == [
        (PRIOR, PeriodRole.OTHER, "Emissions BaselineYear", 70),
        (PRIOR, PeriodRole.PRIOR, "Emissions", 90),
        (DURATION, PeriodRole.CURRENT, "Emissions", 100),
    ]


@pytest.mark.usefixtures("yearAxis")
def test_the_prior_reports_own_baseline_is_not_taken_twice() -> None:
    """The prior report set that target, so its baseline is its own year: this report's year
    before. It is not a comparative (this report has no baseline for its own period), so it is
    left out, and this report's baseline stands alone."""
    current = _thisYearsReport(_emissions("100"), _baseline("70", PRIOR))
    prior = _lastYearsReport(_emissions("90", PRIOR), _baseline("70", PRIOR))
    _, merged = _merge(current, prior)
    assert merged.taken == 1
    assert merged.skipped == {SkipReason.NOTHING_CURRENT: 1}
    assert _everyFact(current) == [
        (PRIOR, PeriodRole.OTHER, "Emissions BaselineYear", 70),
        (PRIOR, PeriodRole.PRIOR, "Emissions", 90),
        (DURATION, PeriodRole.CURRENT, "Emissions", 100),
    ]


@pytest.mark.usefixtures("yearAxis")
@_SILENT_UNTIL_COMPARED
def test_a_figure_only_for_the_year_before_stays_and_the_prior_reports_is_left_out() -> (
    None
):
    """Headcount this report gives for the year before but not for its own: there is nothing to
    compare it with, so it is not a comparative. It stays as it is. The prior report's headcount
    is left out for the same reason, but that it differs is a warning, as for a baseline."""
    current = _thisYearsReport(_emissions("100"), _headcount("40", PRIOR))
    prior = _lastYearsReport(_emissions("90", PRIOR), _headcount("45", PRIOR))
    results, merged = _merge(current, prior)
    assert merged.taken == 1
    assert merged.skipped == {SkipReason.NOTHING_CURRENT: 1}
    assert _messages(results, Severity.WARNING) == [
        (
            f"Headcount for 2024-01-01 – 2024-12-31 differs from {FILE}: 40 in this report, 45 "
            "there."
        )
    ]
    assert _everyFact(current) == [
        (PRIOR, PeriodRole.OTHER, "Headcount", 40),
        (PRIOR, PeriodRole.PRIOR, "Emissions", 90),
        (DURATION, PeriodRole.CURRENT, "Emissions", 100),
    ]


@pytest.mark.usefixtures("yearAxis")
def test_a_baseline_does_not_hide_a_comparative_in_the_same_year() -> None:
    """Last year's emissions under the default member are about the same thing as this year's:
    a comparative, baseline or not beside it."""
    current = _thisYearsReport(
        _emissions("100"), _baseline("70", PRIOR), _emissions("95", PRIOR)
    )
    with pytest.raises(
        InlineReportException, match="One of them: .*Emissions for 2024"
    ):
        _merge(current, _lastYearsReport(_emissions("90", PRIOR)))


# What both reports say about other years: baselines and targets.
#
# Outside what this report says for its own period, the two reports should agree from one year to
# the next. A baseline or target that is restated, or moved to another year, is a warning: there can
# be good reason, but it should never pass unnoticed. One that last year's report gave for a year
# other than its own and this report leaves out is news.


def _target(value: str, period: str = TARGET) -> dict[str, Any]:
    """Emissions in a target year, under the target member."""
    return fact(
        qname("Emissions"), value, period=period, dimensions={YEAR: qname("TargetYear")}
    )


def _otherYearsMessages(results: ConversionResultsBuilder) -> list[str]:
    """Every message about baselines and targets: restated, moved or dropped."""
    return [
        str(m.messageText)
        for m in results.messages
        if any(
            words in str(m.messageText)
            for words in (
                " differs from ",
                " in this report: ",
                " but not in this report",
            )
        )
    ]


@pytest.mark.usefixtures("yearAxis")
def test_an_unchanged_baseline_and_target_say_nothing() -> None:
    current = _thisYearsReport(
        _emissions("100"), _baseline("70", BASELINE), _target("50")
    )
    prior = _lastYearsReport(
        _emissions("90", PRIOR), _baseline("70", BASELINE), _target("50")
    )
    results, _ = _merge(current, prior)
    assert not _otherYearsMessages(results)


@pytest.mark.usefixtures("yearAxis")
@_SILENT_UNTIL_COMPARED
def test_a_restated_baseline_is_a_warning() -> None:
    """The same baseline year, a different figure."""
    current = _thisYearsReport(_emissions("100"), _baseline("70", BASELINE))
    prior = _lastYearsReport(_emissions("90", PRIOR), _baseline("65", BASELINE))
    results, _ = _merge(current, prior)
    assert _messages(results, Severity.WARNING) == [
        (
            f"Emissions [Baseline year] for 2020-01-01 – 2020-12-31 differs from {FILE}: 70 in "
            "this report, 65 there."
        )
    ]


@pytest.mark.usefixtures("yearAxis")
@_SILENT_UNTIL_COMPARED
def test_a_restated_target_is_a_warning() -> None:
    current = _thisYearsReport(_emissions("100"), _target("55"))
    prior = _lastYearsReport(_emissions("90", PRIOR), _target("50"))
    results, _ = _merge(current, prior)
    assert _messages(results, Severity.WARNING) == [
        (
            f"Emissions [Target year] for 2030-01-01 – 2030-12-31 differs from {FILE}: 55 in "
            "this report, 50 there."
        )
    ]


@pytest.mark.usefixtures("yearAxis")
def test_a_baseline_within_its_rounding_is_unchanged() -> None:
    """70 to the nearest unit and 70.4 to one place agree (duplicateClass: consistent)."""
    current = _thisYearsReport(_emissions("100"), _baseline("70", BASELINE))
    precise = _baseline("70.4", BASELINE)
    precise["decimals"] = 1
    prior = _lastYearsReport(_emissions("90", PRIOR), precise)
    results, _ = _merge(current, prior)
    assert not _otherYearsMessages(results)


@pytest.mark.usefixtures("yearAxis")
@_SILENT_UNTIL_COMPARED
def test_a_moved_baseline_year_is_one_warning() -> None:
    """A new base year is said once, as a move of every figure in it: not as new figures and
    dropped ones."""

    def headcount(value: str, period: str) -> dict[str, Any]:
        return fact(
            qname("Headcount"),
            value,
            period=period,
            dimensions={YEAR: qname("BaselineYear")},
        )

    current = _thisYearsReport(
        _emissions("100"), _baseline("70", MOVED), headcount("30", MOVED)
    )
    prior = _lastYearsReport(
        _emissions("90", PRIOR), _baseline("70", BASELINE), headcount("30", BASELINE)
    )
    results, _ = _merge(current, prior)
    assert _otherYearsMessages(results) == [
        (
            f"Figures for 2020-01-01 – 2020-12-31 in {FILE} are for 2022-01-01 – 2022-12-31 "
            "in this report: Emissions [Baseline year], Headcount [Baseline year]."
        )
    ]
    assert _messages(results, Severity.WARNING) == _otherYearsMessages(results)


@pytest.mark.usefixtures("yearAxis")
@_SILENT_UNTIL_COMPARED
def test_a_dropped_target_is_news() -> None:
    """Met, retired or quietly abandoned: the reader is told, not warned."""
    current = _thisYearsReport(_emissions("100"))
    prior = _lastYearsReport(_emissions("90", PRIOR), _target("50"))
    results, _ = _merge(current, prior)
    assert not _messages(results, Severity.WARNING)
    assert _otherYearsMessages(results) == [
        (
            f"Emissions [Target year] for 2030-01-01 – 2030-12-31 is in {FILE} but not in this "
            "report."
        )
    ]


@pytest.mark.usefixtures("yearAxis")
@_SILENT_UNTIL_COMPARED
def test_a_baseline_in_the_year_before_is_compared_with_the_prior_reports_own() -> None:
    """The prior report set the target with its own year as the baseline (#435): this report's
    baseline for that year should be the same figure."""
    current = _thisYearsReport(_emissions("100"), _baseline("70", PRIOR))
    prior = _lastYearsReport(_emissions("90", PRIOR), _baseline("65", PRIOR))
    results, _ = _merge(current, prior)
    assert _messages(results, Severity.WARNING) == [
        (
            f"Emissions [Baseline year] for 2024-01-01 – 2024-12-31 differs from {FILE}: 70 in "
            "this report, 65 there."
        )
    ]


def test_comparatives_are_not_compared() -> None:
    """This report's own figures change from last year's: that is what comparatives show."""
    results, _ = _merge(_report(_revenue("100")), _report(_revenue("90", PRIOR)))
    assert not _otherYearsMessages(results)


@pytest.mark.usefixtures("yearAxis")
def test_a_prior_report_with_nothing_for_other_years_says_nothing() -> None:
    """Last year's own figures that this report does not give again are not "dropped": they are
    last year's, not a baseline or target this report should repeat."""
    current = _thisYearsReport(_emissions("100"))
    prior = _lastYearsReport(_emissions("90", PRIOR), _headcount("45", PRIOR))
    results, _ = _merge(current, prior)
    assert not _otherYearsMessages(results)


def test_only_the_lined_up_duration_is_taken_and_the_rest_named() -> None:
    """The prior report's own comparatives, baseline and target years are all left out."""
    current = _report(_revenue("100"))
    prior = _report(
        _revenue("90", PRIOR),
        _revenue("90", PRIOR),
        _revenue("80", OLDER),
        fact(qname("Staff"), "20", period=BASELINE),
        fact(qname("Staff"), "21", period=BASELINE),
        fact(qname("Staff"), "5", period=TARGET),
    )
    results, merged = _merge(current, prior)
    assert _priorFacts(current) == {
        "Revenue": [(90, PeriodPart.Whole), (90, PeriodPart.Whole)]
    }
    assert merged.skipped == {SkipReason.OTHER_PERIOD: 4}
    assert (
        f"Facts in {FILE} for periods other than the one before 2025-01-01 – 2025-12-31 "
        "left out: 2023-01-01 – 2023-12-31 (1 facts), 2020-01-01 – 2020-12-31 (2 facts), "
        "2030-01-01 – 2030-12-31 (1 facts)."
    ) in _messages(results, Severity.INFO)


def test_another_entity_raises() -> None:
    other = _revenue("90", PRIOR)
    other["dimensions"]["entity"] = "lei:5299000000000000OTHER"
    with pytest.raises(InlineReportException, match="5299000000000000OTHER"):
        _merge(_report(_revenue("100")), _report(other))


def test_another_taxonomy_raises(
    register_taxonomy: Callable[[dict[str, Any]], Taxonomy],
) -> None:
    register_taxonomy(_taxonomy("test://synthetic/comparatives-other"))
    prior = _report(
        _revenue("90", PRIOR), entryPoint="test://synthetic/comparatives-other"
    )
    with pytest.raises(InlineReportException, match="taxonomy"):
        _merge(_report(_revenue("100")), prior)


def test_only_numbers_and_booleans_are_taken_and_nil_is_not() -> None:
    nil = fact(qname("Waste"), "", period=PRIOR, decimals=None)
    nil["value"] = None
    current = _report(
        _revenue("100"),
        fact(qname("Flag"), "false", decimals=None),
        fact(qname("Note"), "Current", decimals=None),
        fact(qname("Waste"), "3"),
    )
    prior = _report(
        _revenue("90", PRIOR),
        fact(qname("Flag"), "true", period=PRIOR, decimals=None),
        fact(qname("Note"), "Prior", period=PRIOR, decimals=None),
        nil,
    )
    results, merged = _merge(current, prior)
    assert merged.taken == 2
    assert merged.skipped == {SkipReason.NOT_COMPARABLE: 1, SkipReason.NIL: 1}
    assert _priorFacts(current) == {
        "Revenue": [(90, PeriodPart.Whole)],
        "Flag": [(True, PeriodPart.Whole)],
    }
    assert not _messages(results, Severity.WARNING)


def test_a_boolean_outside_a_table_is_taken_only_when_it_changed() -> None:
    current = _report(_revenue("100"), fact(qname("Flag"), "true", decimals=None))
    prior = _report(
        _revenue("90", PRIOR), fact(qname("Flag"), "true", period=PRIOR, decimals=None)
    )
    results, merged = _merge(current, prior)
    assert merged.taken == 1 and merged.skipped == {SkipReason.UNCHANGED: 1}
    assert _priorFacts(current) == {"Revenue": [(90, PeriodPart.Whole)]}
    assert (
        f"1 booleans in {FILE} left out: not in a table, and the same as this report's."
    ) in _messages(results, Severity.INFO)


def test_a_boolean_in_a_table_is_taken_even_when_unchanged(
    register_taxonomy: Callable[[dict[str, Any]], Taxonomy],
) -> None:
    target = qname("TargetAxis")
    taxonomy = group_taxonomy_json()
    taxonomy["concepts"][qname("Met")] = {
        **concept("Met"),
        "dataType": "xbrli:booleanItemType",
        "baseDataType": "xbrli:booleanItemType",
    }
    taxonomy["presentation"][GROUP_ROLE]["rows"].append([1, qname("Met")])
    taxonomy["dimensions"][GROUP_ROLE][qname("TargetCube")] = cube(
        [qname("Intensity"), qname("Note"), qname("Met")], {}, [target]
    )
    register_taxonomy(taxonomy)

    def met(value: str, **period: str) -> dict[str, Any]:
        return fact(
            qname("Met"), value, decimals=None, dimensions={target: "T1"}, **period
        )

    current = _report(met("true"), entryPoint=GROUP_ENTRY_POINT)
    _, merged = _merge(
        current, _report(met("true", period=PRIOR), entryPoint=GROUP_ENTRY_POINT)
    )
    assert merged.taken == 1 and not merged.skipped
    assert _priorFacts(current) == {"Met": [(True, PeriodPart.Whole)]}


def test_other_facts_come_only_into_a_table_row_a_comparative_is_drawn_in(
    register_taxonomy: Callable[[dict[str, Any]], Taxonomy],
) -> None:
    """The prior report's note for target T1 is in the row its intensity is drawn in, so it comes too; a
    note for a target with no number, text for T1 in another group's table (a list of sites beside
    their areas), and text with no dimensions, stay out."""
    target = qname("TargetAxis")
    taxonomy = group_taxonomy_json()
    taxonomy["concepts"][qname("Address")] = concept("Address")
    taxonomy["concepts"][qname("AddressCube")] = concept("Address cube", hypercube=True)
    taxonomy["presentation"][ADDRESS_ROLE] = {
        "definition": "Addresses",
        "rows": [[0, qname("Address")]],
    }
    taxonomy["dimensions"][ADDRESS_ROLE] = {
        qname("AddressCube"): cube([qname("Address")], {}, [target])
    }
    register_taxonomy(taxonomy)

    def text(name: str, value: str, **dimensions: str) -> dict[str, Any]:
        return fact(
            qname(name), value, period=PRIOR, decimals=None, dimensions=dimensions
        )

    current = _report(
        fact(qname("Intensity"), "6", dimensions={target: "T1"}),
        fact(qname("Note"), "current", decimals=None, dimensions={target: "T1"}),
        entryPoint=GROUP_ENTRY_POINT,
    )
    prior = _report(
        text("Note", "beside", **{target: "T1"}),
        fact(qname("Intensity"), "5", period=PRIOR, dimensions={target: "T1"}),
        text("Note", "alone", **{target: "T2"}),
        text("Address", "elsewhere", **{target: "T1"}),
        text("Orphan", "plain"),
        entryPoint=GROUP_ENTRY_POINT,
    )
    _, merged = _merge(current, prior)
    assert _priorFacts(current) == {
        "Intensity": [(5, PeriodPart.Whole)],
        "Note": [("beside", PeriodPart.Whole)],
    }
    assert merged.skipped == {SkipReason.NOT_COMPARABLE: 3}


def test_a_comparative_with_nothing_in_this_period_to_compare_with_is_left_out() -> (
    None
):
    """Staff this report has only for its baseline year, not its own: the prior report's is not shown."""
    current = _report(_revenue("100"), fact(qname("Staff"), "5", period=BASELINE))
    prior = _report(_revenue("90", PRIOR), fact(qname("Staff"), "9", period=PRIOR))
    results, merged = _merge(current, prior)
    assert _priorFacts(current) == {"Revenue": [(90, PeriodPart.Whole)]}
    assert merged.skipped == {SkipReason.NOTHING_CURRENT: 1}
    assert (
        f"1 facts in {FILE} left out: this report has nothing in its own period to compare "
        "them with."
    ) in _messages(results, Severity.INFO)


def test_instants_at_both_ends_of_the_prior_period_are_taken() -> None:
    current = _report(_revenue("100"), fact(qname("Cash"), "9", period=CLOSING))
    prior = _report(
        _revenue("90", PRIOR),
        fact(qname("Cash"), "7", period=OPENING),
        fact(qname("Cash"), "8", period=SHARED),
    )
    _merge(current, prior)
    assert sorted(_priorFacts(current)["Cash"], key=lambda vp: vp[0]) == [
        (7, PeriodPart.Start),
        (8, PeriodPart.End),
    ]


def test_the_shared_instant_keeps_this_reports_value_quietly_when_consistent() -> None:
    """The prior closing balance is this report's opening balance: one OIM fact."""
    current = _report(_revenue("100"), fact(qname("Cash"), "8", period=SHARED))
    prior = _report(_revenue("90", PRIOR), fact(qname("Cash"), "8", period=SHARED))
    results, merged = _merge(current, prior)
    assert merged.skipped == {SkipReason.ALREADY_REPORTED: 1}
    assert "Cash" not in _priorFacts(current)
    assert not _messages(results, Severity.WARNING)


def test_the_shared_instant_keeps_this_reports_value_with_a_warning_if_not() -> None:
    current = _report(_revenue("100"), fact(qname("Cash"), "8", period=SHARED))
    prior = _report(_revenue("90", PRIOR), fact(qname("Cash"), "6", period=SHARED))
    results, merged = _merge(current, prior)
    assert merged.skipped == {SkipReason.CONFLICT: 1}
    assert [f.value for f in current.facts if f.concept.qname.localName == "Cash"] == [
        8
    ]
    assert _messages(results, Severity.WARNING) == [
        f"1 facts in {FILE} differ from the same facts in this report; this report's are kept."
    ]


def test_another_currency_is_kept_with_one_warning() -> None:
    current = _report(_revenue("100"))
    prior = _report(_revenue("90", PRIOR, "USD"))
    results, merged = _merge(current, prior)
    assert merged.taken == 1
    (revenue,) = [f for f in current.facts if f.period.reportPeriod.name == "prior"]
    assert revenue.unit is not None and revenue.unit.measure.localName == "USD"
    assert _messages(results, Severity.WARNING) == [
        f"Comparative figures from {FILE} are in iso4217:USD, not this report's iso4217:EUR."
    ]


def test_the_entity_scheme_is_compared_too() -> None:
    current = _report(_revenue("100"))
    current.setEntity("http://example.com/other-scheme", "529900T8BM49AURSDO55")
    with pytest.raises(InlineReportException, match=ENTITY_SCHEME):
        _merge(current, _report(_revenue("90", PRIOR)))


def _lastYearsFile(taxonomy: Taxonomy, *extraFacts: dict[str, Any]) -> bytes:
    """The prior report, built with FactBuilder and written as xBRL-JSON."""
    report = Report(taxonomy)
    report.setEntity(ENTITY_SCHEME, ENTITY.partition(":")[2])
    report.addDurationPeriod("fy", date(2024, 1, 1), date(2024, 12, 31))
    report.setDefaultPeriodName("fy")
    report.addFact(
        report.getFactBuilder()
        .setConcept(taxonomy.getConcept(qname("Revenue")))
        .setValue(90)
        .setDecimals(0)
        .setCurrency("EUR")
        .buildFact()
    )
    document = toXbrlJson(report).toDict()
    document["facts"].update({f"x{n}": f for n, f in enumerate(extraFacts)})
    return json.dumps(document).encode("utf-8")


def test_the_prior_report_is_read_from_xbrl_json(taxonomy: Taxonomy) -> None:
    unknown = fact(qname("Missing"), "1", period=PRIOR)
    results = ConversionResultsBuilder()
    prior = PriorReport.fromXbrlJson(
        FilelikeAndFileName(_lastYearsFile(taxonomy, unknown), FILE), results
    )
    current = _report(_revenue("100"))
    prior.mergeInto(current, results)
    assert _priorFacts(current) == {"Revenue": [(90, PeriodPart.Whole)]}
    (warning,) = _messages(results, Severity.WARNING)
    assert warning.startswith("Fact x0 not added")
    # Read, then merged: each in the prior report's section.
    assert [(s.stage, s.source) for s in results.sections] == [(Stage.PRIOR, FILE)] * 2
    current.requireAllFactsRendered = True
    assert current.getInlineReport().fileContent


@pytest.mark.parametrize(
    ("content", "filename", "match"),
    [
        pytest.param(b"{}", "prior.csv", "can't be read", id="extension"),
        pytest.param(b"{}", "prior.xlsx", "not an Excel workbook", id="workbook"),
        pytest.param(b"not json", FILE, "not JSON", id="not JSON"),
    ],
)
def test_a_prior_report_that_cannot_be_read_stops_the_conversion(
    content: bytes, filename: str, match: str
) -> None:
    results = ConversionResultsBuilder()
    with pytest.raises(EarlyAbortException, match=match) as raised:
        PriorReport.fromFile(
            FilelikeAndFileName(content, filename),
            results,
            arelle=ArelleReportProcessor(),
        )
    assert _messages(results, Severity.ERROR) == [str(raised.value)]
    [section] = results.sections
    assert (section.stage, section.source) == (Stage.PRIOR, filename)


@pytest.mark.parametrize(
    ("workOffline", "match"),
    [
        pytest.param(
            True, " Working offline, it needs the prior report's", id="offline"
        ),
        pytest.param(False, "$", id="online"),
    ],
)
def test_inline_xbrl_whose_taxonomy_arelle_cannot_load_stops_the_conversion(
    taxonomy: Taxonomy, monkeypatch: pytest.MonkeyPatch, workOffline: bool, match: str
) -> None:
    """Arelle drops a taxonomy it can't load from the xBRL-JSON it writes."""
    document = json.loads(_lastYearsFile(taxonomy))
    document["documentInfo"]["taxonomy"] = []
    written = ArelleProcessingResult()
    written._xbrlJson = FilelikeAndFileName(json.dumps(document).encode(), FILE)
    arelle = ArelleReportProcessor(workOffline=workOffline)
    monkeypatch.setattr(arelle, "generateXbrlJson", lambda source: written)
    with pytest.raises(
        EarlyAbortException,
        match=rf"^Arelle could not load the taxonomy of prior\.zip\.{match}",
    ):
        PriorReport.fromInlineXbrl(
            FilelikeAndFileName(b"", "prior.zip"),
            ConversionResultsBuilder(),
            arelle=arelle,
        )


def _oneDisclosureSystem(monkeypatch: pytest.MonkeyPatch, *entryPoints: str) -> None:
    """Versions of one taxonomy, as a disclosure config names its supported and old entry points."""
    config: dict[str, Any] = {}
    for entryPoint in entryPoints:
        monkeypatch.setitem(
            disclosures._CONFIG_BY_ENTRY_POINT, entryPointSetOf(entryPoint), config
        )


@pytest.fixture
def versions(
    register_taxonomy: Callable[[dict[str, Any]], Taxonomy],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Our version of the taxonomy and the prior report's, in which Staff was Employees, Waste a whole
    number and Cash a duration."""
    _oneDisclosureSystem(monkeypatch, OURS, LAST_VERSION)
    register_taxonomy(_taxonomy(OURS))
    older = _taxonomy(LAST_VERSION)
    older["namespaces"][PREFIX] = LAST_VERSION_NAMESPACE
    concepts = older["concepts"]
    concepts[qname("Employees")] = concepts.pop(qname("Staff"))
    concepts[qname("Waste")] |= {
        "dataType": "xbrli:integerItemType",
        "baseDataType": "xbrli:integerItemType",
    }
    concepts[qname("Cash")]["periodType"] = "duration"
    for row in older["presentation"][ROLE]["rows"]:
        if row[1] == qname("Staff"):
            row[1] = qname("Employees")
    register_taxonomy(older)


def _lastVersion(*facts: dict[str, Any]) -> InlineReport:
    return _report(*facts, entryPoint=LAST_VERSION, namespace=LAST_VERSION_NAMESPACE)


@pytest.mark.usefixtures("versions")
def test_the_prior_report_on_an_older_version_is_matched_by_name() -> None:
    current = _report(_revenue("100"), entryPoint=OURS)
    prior = _lastVersion(
        _revenue("90", PRIOR),
        fact(qname("Note"), "Prior", period=PRIOR, decimals=None),
        fact(
            qname("Employees"), "20", period=BASELINE
        ),  # renamed, but not taken anyway
    )
    results, merged = _merge(current, prior)
    assert merged.taken == 1
    assert merged.skipped == {SkipReason.NOT_COMPARABLE: 1, SkipReason.OTHER_PERIOD: 1}
    (revenue,) = [f for f in current.facts if f.period.reportPeriod.name == "prior"]
    assert revenue.concept is current.taxonomy.getConcept(qname("Revenue"))
    assert _messages(results, Severity.INFO)[0] == (
        f"{FILE} is on taxonomy {LAST_VERSION}: its figures are matched by name to this "
        f"report's {OURS}."
    )
    assert not _messages(results, Severity.WARNING)
    current.requireAllFactsRendered = True
    assert current.getInlineReport().fileContent


@pytest.mark.usefixtures("versions")
def test_a_renamed_concept_is_left_out_with_a_warning() -> None:
    current = _report(_revenue("100"), entryPoint=OURS)
    prior = _lastVersion(
        _revenue("90", PRIOR), fact(qname("Employees"), "9", period=PRIOR)
    )
    results, merged = _merge(current, prior)
    assert merged.taken == 1 and merged.skipped == {SkipReason.NOT_IN_TAXONOMY: 1}
    assert _messages(results, Severity.WARNING) == [
        f"1 facts in {FILE} name a concept, dimension or member that this report's taxonomy does not have; they are left out."
    ]


@pytest.mark.usefixtures("versions")
@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(fact(qname("Waste"), "3", period=PRIOR), id="data type"),
        pytest.param(fact(qname("Cash"), "7", period=PRIOR), id="period type"),
    ],
)
def test_a_concept_of_another_type_is_left_out_with_a_warning(
    changed: dict[str, Any],
) -> None:
    current = _report(_revenue("100"), entryPoint=OURS)
    results, merged = _merge(current, _lastVersion(_revenue("90", PRIOR), changed))
    assert merged.taken == 1 and merged.skipped == {SkipReason.OTHER_TYPE: 1}
    assert _messages(results, Severity.WARNING) == [
        f"1 facts in {FILE} are for concepts with another period type or data type in this report's taxonomy; they are left out."
    ]


@pytest.mark.usefixtures("versions")
def test_a_taxonomy_no_disclosure_config_names_with_ours_is_refused(
    register_taxonomy: Callable[[dict[str, Any]], Taxonomy],
) -> None:
    """Looking like a version of ours is not enough: an entry point the same apart from its date
    is another taxonomy until a disclosure config names the two together."""
    other = "test://synthetic/2025-06-01/comparatives.xsd"
    register_taxonomy(_taxonomy(other))
    current = _report(_revenue("100"), entryPoint=OURS)
    with pytest.raises(InlineReportException, match="or another version of it"):
        _merge(current, _report(_revenue("90", PRIOR), entryPoint=other))
    assert current.priorPeriod is None


def test_dimensions_and_members_are_matched_by_name_too(
    register_taxonomy: Callable[[dict[str, Any]], Taxonomy],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit and typed dimensions come across; a member our version lacks leaves its fact out."""
    _oneDisclosureSystem(
        monkeypatch,
        "test://synthetic/2026-01-01/group.xsd",
        "test://synthetic/2025-01-01/group.xsd",
    )
    ours = group_taxonomy_json("test://synthetic/2026-01-01/group.xsd")
    del ours["concepts"][qname("ScopeB")]
    scopeCube = ours["dimensions"][GROUP_ROLE][qname("ScopeCube")]
    scopeCube["explicitDimensions"][qname("ScopeAxis")].remove(qname("ScopeB"))
    register_taxonomy(ours)
    lastVersion = "test://synthetic/2025-01-01/group.xsd"
    older = group_taxonomy_json(lastVersion)
    older["namespaces"][PREFIX] = LAST_VERSION_NAMESPACE
    register_taxonomy(older)
    doc = group_document()
    doc["documentInfo"]["taxonomy"] = [lastVersion]
    doc["documentInfo"]["namespaces"][PREFIX] = LAST_VERSION_NAMESPACE
    prior = XbrlJsonProcessor(doc, ConversionResultsBuilder()).createReport()

    # This report has the same facts for its own year, but none for Scope B.
    thisYear = group_document()
    thisYear["documentInfo"]["taxonomy"] = ["test://synthetic/2026-01-01/group.xsd"]
    del thisYear["facts"]["f2"]
    for f in thisYear["facts"].values():
        f["dimensions"]["period"] = NEXT_YEAR
    current = XbrlJsonProcessor(thisYear, ConversionResultsBuilder()).createReport()

    results, merged = _merge(current, prior)
    # the note comes with its row's intensity
    assert merged.skipped == {SkipReason.NOT_IN_TAXONOMY: 1}
    comparatives = [f for f in current.facts if f.period.reportPeriod.name == "prior"]
    assert len(comparatives) == merged.taken == 5
    assert {
        c.qname.namespace
        for f in comparatives
        for c in (
            f.concept,
            *f.explicit_dimensions.keys(),
            *f.explicit_dimensions.values(),
            *f.typed_dimensions.keys(),
        )
    } == {NAMESPACE}
    assert {v for f in comparatives for v in f.typed_dimensions.values()} == {
        "T1",
        "T2",
    }
    (warning,) = _messages(results, Severity.WARNING)
    assert warning.startswith(f"1 facts in {FILE} name a concept, dimension or member")
