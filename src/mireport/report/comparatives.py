"""Comparatives from the prior report: its own period's numbers and booleans, and what sits beside
them in a table, become this report's prior period.

The prior report is read as a whole report on its own (see mireport.comparatives), so nothing has
to guess which of a file's periods is the prior one: it is the duration that ends where this
report's own period starts, or else its own period if that ends on the same day of an earlier
year (a report need not be made every period, but the two must line up). Only the Report model is
used here, so where the prior report came from does not matter; the facts taken from one on
another version of this report's taxonomy are matched to it by name (alignToTaxonomy).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from mireport.conversionresults import ConversionResultsBuilder, MessageType, Severity
from mireport.data.disclosures import areVersionsOfOneTaxonomy
from mireport.entrypoints import describeEntryPointSet
from mireport.exceptions import InlineReportException
from mireport.report.duplicates import DuplicateClass, duplicateClass
from mireport.report.fact import Fact
from mireport.report.factbuilder import FactBuilder
from mireport.report.model import PeriodPart, ReportPeriod
from mireport.report.periods import DurationPeriodHolder, _Period
from mireport.report.report import Report
from mireport.taxonomy import Concept, PresentationGroup, QName, Taxonomy

PRIOR_PERIOD_NAME = "prior"


class SkipReason(StrEnum):
    """Why a fact in the prior report was not taken."""

    OTHER_PERIOD = "not in the prior period"
    NOT_COMPARABLE = "neither a number nor a boolean, nor in a table row with one"
    NIL = "nil"
    NOTHING_CURRENT = "nothing in this report's own period to compare it with"
    UNCHANGED = "a boolean outside a table, the same as this report's"
    ALREADY_REPORTED = "already in this report"
    CONFLICT = "different from this report"
    INVALID = "could not be added"
    NOT_IN_TAXONOMY = "a name not in this report's taxonomy"
    OTHER_TYPE = "another period type or data type in this report's taxonomy"


@dataclass(frozen=True, slots=True)
class PriorMerge:
    """What mergePriorReport did: how many facts it took, and how many it skipped, by reason."""

    taken: int
    skipped: Mapping[SkipReason, int]


# What a reader is told about each reason, if anything: a fact that is already reported, the same,
# in this report is no news.
_SKIP_MESSAGES: Mapping[SkipReason, tuple[Severity, str]] = {
    SkipReason.NOT_COMPARABLE: (
        Severity.INFO,
        (
            "{count} facts in {fileName} left out: neither numbers nor booleans, nor in a table "
            "row with one."
        ),
    ),
    SkipReason.NIL: (Severity.INFO, "{count} nil facts in {fileName} left out."),
    SkipReason.NOTHING_CURRENT: (
        Severity.INFO,
        (
            "{count} facts in {fileName} left out: this report has nothing in its own period to "
            "compare them with."
        ),
    ),
    SkipReason.UNCHANGED: (
        Severity.INFO,
        (
            "{count} booleans in {fileName} left out: not in a table, and the same as this "
            "report's."
        ),
    ),
    SkipReason.CONFLICT: (
        Severity.WARNING,
        "{count} facts in {fileName} differ from the same facts in this report; this report's are kept.",
    ),
    SkipReason.INVALID: (
        Severity.WARNING,
        "{count} facts in {fileName} could not be added to this report; see the developer messages.",
    ),
    SkipReason.NOT_IN_TAXONOMY: (
        Severity.WARNING,
        "{count} facts in {fileName} name a concept, dimension or member that this report's taxonomy does not have; they are left out.",
    ),
    SkipReason.OTHER_TYPE: (
        Severity.WARNING,
        "{count} facts in {fileName} are for concepts with another period type or data type in this report's taxonomy; they are left out.",
    ),
}


def mergePriorReport(
    report: Report, prior: Report, results: ConversionResultsBuilder, *, fileName: str
) -> PriorMerge:
    """Add ``prior``'s numbers and booleans for a period before ``report``'s as its prior period.

    ``report``'s own period is its default duration; it must not have comparatives already.
    From ``prior`` the one duration that ends where that starts is taken, at any length, or else
    ``prior``'s own period if it ends on that day of an earlier year (a gap is noted), with the
    instants at its start and end; facts in its other periods are left out. Only non-nil numbers
    and booleans are taken, and any other fact in a table row with one taken (the same
    presentation group and dimensions, so the row is drawn for the prior period anyway), without
    footnotes, and only where ``report`` has its own period's fact for the same concept and
    dimensions to compare them with; a boolean outside a table only where it differs from that
    one. A fact ``report`` already has is skipped: this report wins.
    From ``prior`` on another version of ``report``'s taxonomy, those facts are matched to it by
    name (alignToTaxonomy). Raises InlineReportException, before changing ``report``, when the two
    cannot be merged.
    """
    merge = _checkMergeable(report, prior)
    report.addPeriod(PRIOR_PERIOD_NAME, merge.lined)
    report.setPriorPeriodName(PRIOR_PERIOD_NAME)
    taken, skipped, dropped = _takeFacts(merge, prior, results, fileName)
    _tellReader(merge, prior, taken, skipped, dropped, results, fileName)
    _compareOtherYears(merge, prior, results, fileName)
    return PriorMerge(len(taken), dict(skipped))


@dataclass(frozen=True, slots=True)
class _ThisReport:
    """This report as the prior report's facts are compared with it, read before any is added."""

    # What it says for its own period (_subject): a comparative is shown beside one of these, or
    # not at all.
    subjects: frozenset[_Subject]
    # Its own booleans outside tables, with their values: a prior one with the same value is no news.
    unchanged: frozenset[tuple[Concept, object]]
    # All its facts, by duplicateKey.
    existing: Mapping[tuple, list[Fact]]

    @classmethod
    def of(cls, report: Report) -> _ThisReport:
        own = [
            f
            for f in report.facts
            if f.period.reportPeriod == report.defaultReportPeriod
        ]
        existing: defaultdict[tuple, list[Fact]] = defaultdict(list)
        for fact in report.facts:
            existing[fact.duplicateKey].append(fact)
        return cls(
            subjects=frozenset(_subject(f) for f in own),
            unchanged=frozenset(
                (f.concept, f.value)
                for f in own
                if f.concept.isBoolean and not _dimensions(f)
            ),
            existing=dict(existing),
        )


@dataclass(frozen=True, slots=True)
class _Merge:
    """A merge every check has let through: this report, our concept for each of the prior
    report's, the prior period, and this report as it stood."""

    report: Report
    ours: Mapping[QName, Concept]
    lined: DurationPeriodHolder
    this: _ThisReport


def _checkMergeable(report: Report, prior: Report) -> _Merge:
    """Every check that can refuse the merge, before ``report`` changes: raises
    InlineReportException when the two cannot be merged."""
    _checkSameReporter(report, prior)
    ours = alignToTaxonomy(prior.taxonomy, report.taxonomy)
    this = _ThisReport.of(report)
    _checkNoComparatives(report, this)
    lined = _linedUpDuration(report, prior)
    if report.hasNamedPeriod(PRIOR_PERIOD_NAME):
        raise InlineReportException(
            f"The report already has a period named {PRIOR_PERIOD_NAME!r}."
        )
    return _Merge(report, ours, lined, this)


def _takeFacts(
    merge: _Merge, prior: Report, results: ConversionResultsBuilder, fileName: str
) -> tuple[list[Fact], Counter[SkipReason], Counter[ReportPeriod]]:
    """Add ``prior``'s facts that are taken to this report: the facts taken, how many were
    skipped by reason, and how many of those were in each of ``prior``'s other periods."""
    taken: list[Fact] = []
    skipped: Counter[SkipReason] = Counter()
    dropped: Counter[ReportPeriod] = Counter()
    # The table rows the prior period is drawn for: those of the numbers and booleans taken.
    rows: set[tuple[PresentationGroup, frozenset]] = set()

    def take(fact: Fact) -> bool:
        outcome = _take(merge, fact, rows, results, fileName)
        if isinstance(outcome, SkipReason):
            skipped[outcome] += 1
            if outcome is SkipReason.OTHER_PERIOD:
                dropped[fact.period.reportPeriod] += 1
            return False
        merge.report.addFact(outcome)
        taken.append(outcome)
        return True

    # Numbers and booleans first, so that the other facts in their rows can follow them.
    for fact in prior.facts:
        if _comparable(fact) and take(fact):
            rows.update(_rows(fact))
    for fact in prior.facts:
        if not _comparable(fact):
            take(fact)
    return taken, skipped, dropped


def _take(
    merge: _Merge,
    fact: Fact,
    rows: set[tuple[PresentationGroup, frozenset]],
    results: ConversionResultsBuilder,
    fileName: str,
) -> Fact | SkipReason:
    """``fact``, from the prior report, built on this one as a comparative, or why it is not
    taken. ``rows`` are the table rows taken so far."""
    if (part := _partOf(fact.period.oim, merge.lined)) is None:
        return SkipReason.OTHER_PERIOD
    if not _comparable(fact) and rows.isdisjoint(_rows(fact)):
        return SkipReason.NOT_COMPARABLE
    if fact.isNil:
        return SkipReason.NIL
    if any(c.qname not in merge.ours for c in _named(fact)):
        return SkipReason.NOT_IN_TAXONOMY
    if _typeOf(merge.ours[fact.concept.qname]) != _typeOf(fact.concept):
        return SkipReason.OTHER_TYPE
    try:
        built = (
            _onOurTaxonomy(merge.report, fact, merge.ours)
            .setNamedPeriod(
                PRIOR_PERIOD_NAME, at=None if part is PeriodPart.Whole else part
            )
            .buildFact()
        )
    except InlineReportException as e:
        _devInfo(results, f"Comparative {fact} from {fileName} not added: {e}")
        return SkipReason.INVALID
    this = merge.this
    if _subject(built) not in this.subjects:
        return SkipReason.NOTHING_CURRENT
    if not _dimensions(built) and (built.concept, built.value) in this.unchanged:
        return SkipReason.UNCHANGED
    if same := this.existing.get(built.duplicateKey):
        if any(duplicateClass(s, built) is DuplicateClass.INCONSISTENT for s in same):
            return SkipReason.CONFLICT
        return SkipReason.ALREADY_REPORTED
    return built


def _tellReader(
    merge: _Merge,
    prior: Report,
    taken: list[Fact],
    skipped: Counter[SkipReason],
    dropped: Counter[ReportPeriod],
    results: ConversionResultsBuilder,
    fileName: str,
) -> None:
    """What the merge did, for the reader."""
    report, lined = merge.report, merge.lined
    current = report.defaultPeriod
    theirs = prior.taxonomy
    if theirs.entryPointSet != report.taxonomy.entryPointSet:
        results.addMessage(
            f"{fileName} is on taxonomy {describeEntryPointSet(theirs.entryPointSet)}: its "
            f"figures are matched by name to this report's "
            f"{describeEntryPointSet(report.taxonomy.entryPointSet)}.",
            Severity.INFO,
            MessageType.Conversion,
        )
    results.addMessage(
        f"Comparative figures for {_days(lined)}: {len(taken)} taken from {fileName}.",
        Severity.INFO,
        MessageType.Conversion,
    )
    if lined.end != current.start:
        results.addMessage(
            f"The prior period, {_days(lined)}, ends before this report's {_days(current)} "
            f"starts: {_days(DurationPeriodHolder(lined.end, current.start))} lies between them.",
            Severity.INFO,
            MessageType.Conversion,
        )
    if dropped:
        periods = ", ".join(
            f"{_days(p.duration)} ({count} facts)" for p, count in dropped.items()
        )
        results.addMessage(
            f"Facts in {fileName} for periods other than the one before {_days(current)} "
            f"left out: {periods}.",
            Severity.INFO,
            MessageType.Conversion,
        )
    for reason, (severity, text) in _SKIP_MESSAGES.items():
        if count := skipped[reason]:
            results.addMessage(
                text.format(count=count, fileName=fileName),
                severity,
                MessageType.Conversion,
            )
    _warnOfOtherCurrencies(report, taken, results, fileName)


def _compareOtherYears(
    merge: _Merge, prior: Report, results: ConversionResultsBuilder, fileName: str
) -> None:
    """What both reports say beyond this report's own subjects (a baseline, a target, a figure
    given only for another year) should agree from one year to the next, for each such subject:

    - a figure for the same period that differs has been restated: a warning;
    - figures only for other periods than the prior report's have moved: one warning for all
      that moved alike, as a new base year moves every figure in it;
    - one the prior report gives for a period other than the one lined up with this report's,
      and this report leaves out, has been dropped: news. The prior report's own figures that
      this report does not give again are last year's, not dropped.
    """
    here = _bySubject((_subject(f), f) for f in merge.report.facts if not f.isNil)
    there = _bySubject(
        (subject, f)
        for f in prior.facts
        if (subject := _ourSubject(f, merge.ours)) is not None
    )
    # The figures moved, by the periods they were for and now are: a new base year moves them all.
    moved: defaultdict[tuple[str, str], list[str]] = defaultdict(list)
    for subject, theirs in there.items():
        if subject in merge.this.subjects:
            continue
        what = _describe(subject)
        mine = here.get(subject, {})
        if mine and mine.keys().isdisjoint(theirs):
            moved[_whenAll(theirs), _whenAll(mine)].append(what)
            continue
        for period, their in theirs.items():
            if (my := mine.get(period)) is not None:
                if _differs(merge, my, their):
                    results.addMessage(
                        f"{what} for {_when(period)} differs from {fileName}: "
                        f"{my.value} in this report, {their.value} there.",
                        Severity.WARNING,
                        MessageType.Conversion,
                    )
            elif _partOf(period, merge.lined) is None:
                results.addMessage(
                    f"{what} for {_when(period)} is in {fileName} but not in this report.",
                    Severity.INFO,
                    MessageType.Conversion,
                )
    for (was, now), whats in moved.items():
        results.addMessage(
            f"Figures for {was} in {fileName} are for {now} in this report: "
            f"{', '.join(sorted(whats))}.",
            Severity.WARNING,
            MessageType.Conversion,
        )


def _bySubject(
    facts: Iterable[tuple[_Subject, Fact]],
) -> dict[_Subject, dict[_Period, Fact]]:
    """Facts by subject, then by period: the first of any duplicates."""
    found: defaultdict[_Subject, dict[_Period, Fact]] = defaultdict(dict)
    for subject, fact in facts:
        found[subject].setdefault(fact.period.oim, fact)
    return found


def _ourSubject(fact: Fact, ours: Mapping[QName, Concept]) -> _Subject | None:
    """``fact``'s subject on our taxonomy (``_subject``), or None if it is nil or cannot be
    matched to it (as ``_take`` judges)."""
    if (
        fact.isNil
        or any(c.qname not in ours for c in _named(fact))
        or _typeOf(ours[fact.concept.qname]) != _typeOf(fact.concept)
    ):
        return None
    explicit = {
        (ours[d.qname], ours[m.qname]) for d, m in fact.explicit_dimensions.items()
    }
    typed = {(ours[d.qname], v) for d, v in fact.typed_dimensions.items()}
    return ours[fact.concept.qname], frozenset(explicit | typed)


def _differs(merge: _Merge, mine: Fact, theirs: Fact) -> bool:
    """Whether ``theirs``, from the prior report, says something else than ``mine`` for the same
    subject and period: not the same value, nor within the decimals of both (duplicateClass).
    One that cannot be built on this report cannot be compared with it, so is not said to differ."""
    try:
        built = (
            _onOurTaxonomy(merge.report, theirs, merge.ours)
            .setPeriod(theirs.period.oim)
            .buildFact()
        )
    except InlineReportException:
        return False
    return duplicateClass(mine, built) not in (
        DuplicateClass.COMPLETE,
        DuplicateClass.CONSISTENT,
    )


def _describe(subject: _Subject) -> str:
    """A subject for people: its concept's label, and its members' (or typed values) in brackets."""
    concept, dimensions = subject
    members = [
        _label(value) if isinstance(value, Concept) else str(value)
        for _, value in sorted(dimensions, key=lambda d: str(d[0].qname))
    ]
    return f"{_label(concept)} [{', '.join(members)}]" if members else _label(concept)


def _label(concept: Concept) -> str:
    return concept.getStandardLabel(
        fallbackIfMissing=str(concept.qname), removeSuffix=True
    )


def _when(period: _Period) -> str:
    """A period for people: its days, or the day an instant ends."""
    match period:
        case DurationPeriodHolder():
            return _days(period)
        case _:
            return f"the end of {(period.instant - timedelta(days=1)).date()}"


def _whenAll(periods: Iterable[_Period]) -> str:
    return ", ".join(sorted(_when(p) for p in periods))


def alignToTaxonomy(theirs: Taxonomy, ours: Taxonomy) -> Mapping[QName, Concept]:
    """Our concept for each of ``theirs``' that it has. ``theirs`` is ``ours``, or another version of
    it (one the same disclosure config names, areVersionsOfOneTaxonomy) whose concepts are matched
    by local name; a match's period type and data type may still differ (``_typeOf``). Raises
    InlineReportException if ``theirs`` is neither.
    """
    if theirs.entryPointSet == ours.entryPointSet:
        return {c.qname: c for c in ours.concepts}
    if not areVersionsOfOneTaxonomy(theirs.entryPointSet, ours.entryPointSet):
        raise InlineReportException(
            f"The prior report is on taxonomy {sorted(theirs.entryPointSet)}, not this "
            f"report's {sorted(ours.entryPointSet)} or another version of it."
        )
    names = Counter(c.qname.localName for c in ours.concepts)
    # A name in more than one of its namespaces matches neither.
    byName = {
        c.qname.localName: c for c in ours.concepts if names[c.qname.localName] == 1
    }
    return {
        c.qname: byName[c.qname.localName]
        for c in theirs.concepts
        if c.qname.localName in byName
    }


def _named(fact: Fact) -> Iterator[Concept]:
    """Every concept ``fact`` names: its own, its dimensions and members, and the members it holds
    (an enumeration)."""
    yield fact.concept
    for d in fact.explicit_values:
        yield d.dimension
        yield d.member
    for t in fact.typed_values:
        yield t.dimension
    yield from fact.enumeration or ()


def _onOurTaxonomy(
    report: Report, fact: Fact, ours: Mapping[QName, Concept]
) -> FactBuilder:
    """A builder for ``fact``, a non-nil fact all of whose concepts ``ours`` has, on ``report``'s
    taxonomy. Building re-runs every check."""
    builder = (
        FactBuilder(report).setConcept(ours[fact.concept.qname]).setValue(fact.value)
    )
    for d in fact.explicit_values:
        builder.setExplicitDimension(ours[d.dimension.qname], ours[d.member.qname])
    for t in fact.typed_values:
        builder.setTypedDimension(ours[t.dimension.qname], t.value)
    if fact.unit is not None:
        builder.setUnit(fact.unit)
    if fact.decimals is not None:
        builder.setDecimals(fact.decimals)
    if fact.scale is not None:
        builder.setScale(fact.scale)
    if fact.rounding is not None:
        builder.setRounding(fact.rounding)
    if fact.enumeration is not None:
        builder.setEnumerationSet(ours[m.qname] for m in fact.enumeration)
    return builder


def _typeOf(concept: Concept) -> tuple[object, ...]:
    """What a fact's value is: its concept's period type and data type (by namespace and local
    name, since prefixes may differ from one version to the next)."""
    return (concept.periodType, concept.dataType.namespace, concept.dataType.localName)


def _checkSameReporter(report: Report, prior: Report) -> None:
    ours = (report.entityScheme, report.entityIdentifier)
    theirs = (prior.entityScheme, prior.entityIdentifier)
    if ours != theirs:
        raise InlineReportException(
            f"The prior report is for entity {theirs[1]} ({theirs[0]}), "
            f"not this report's {ours[1]} ({ours[0]})."
        )


def _checkNoComparatives(report: Report, this: _ThisReport) -> None:
    """Comparatives come from the prior report, so this one must not have any already: a prior
    period, or a fact in a duration that overlaps its own or ends where it starts about something
    it says for its own period (the same concept and dimensions), which is all a comparative can
    be. Any other fact there, such as a baseline year's, is left alone, whatever its year."""
    current = report.defaultPeriod
    comparatives = [
        f
        for f in report.facts
        if (d := f.period.reportPeriod.duration) != current
        and _overlapsOrPrecedes(d, current)
        and _subject(f) in this.subjects
    ]
    if report.priorReportPeriod is not None or comparatives:
        example = (
            f" One of them: {c.concept.qname} for {_days(c.period.reportPeriod.duration)}."
            if (c := next(iter(comparatives), None))
            else ""
        )
        raise InlineReportException(
            f"This report already has comparatives for {_days(current)}, so the prior report "
            f"cannot add them. Its periods: {_listPeriods(report.reportingPeriods)}.{example}"
        )


def _overlapsOrPrecedes(
    duration: DurationPeriodHolder, current: DurationPeriodHolder
) -> bool:
    return duration.end == current.start or (
        duration.start < current.end and current.start < duration.end
    )


def _linedUpDuration(report: Report, prior: Report) -> DurationPeriodHolder:
    """The one duration of ``prior`` that ends exactly where ``report``'s own period starts, or
    else ``prior``'s own period if it ends on that day of an earlier year: a report need not be
    made every period, but the two must still line up. When there is neither, and ``prior``'s own
    period is ``report``'s or comes after it, the two reports were most likely given the wrong way
    round, or one twice, and the error says so."""
    current = report.defaultPeriod
    candidates = {
        p.duration for p in prior.reportingPeriods if p.duration.end == current.start
    }
    if len(candidates) == 1:
        return next(iter(candidates))
    theirs = prior.defaultPeriod
    if not candidates and _sameDayEarlier(theirs.end, current.start):
        return theirs
    if not candidates and theirs == current:
        raise InlineReportException(
            f"The prior report is for {_days(theirs)}, the same period as this report: is it "
            f"this report given twice?"
        )
    if not candidates and theirs.start >= current.end:
        raise InlineReportException(
            f"The prior report is for {_days(theirs)}, after this report's {_days(current)}: "
            f"are the two the wrong way round?"
        )
    if candidates:
        raise InlineReportException(
            f"The prior report has more than one period ending where this report's "
            f"{_days(current)} starts. Its periods: {_listPeriods(prior.reportingPeriods)}; "
            f"this report's: {_listPeriods(report.reportingPeriods)}."
        )
    dayBefore = current.firstDay - timedelta(days=1)
    raise InlineReportException(
        f"The prior report is for {_days(theirs)}, which does not line up with this report's "
        f"{_days(current)}: it must end on {dayBefore.day} {dayBefore:%B}, the day before this report "
        f"starts, in that year or an earlier one. Its periods: "
        f"{_listPeriods(prior.reportingPeriods)}; this report's: "
        f"{_listPeriods(report.reportingPeriods)}."
    )


def _sameDayEarlier(end: datetime, start: datetime) -> bool:
    """Whether ``end`` is ``start``'s day and time of the year, in an earlier year."""
    return end.year < start.year and (end.month, end.day, end.time()) == (
        start.month,
        start.day,
        start.time(),
    )


def _comparable(fact: Fact) -> bool:
    """Whether ``fact`` is taken as a comparative wherever it is: a number or a boolean."""
    return fact.concept.isNumeric or fact.concept.isBoolean


def _dimensions(fact: Fact) -> frozenset:
    """``fact``'s dimensions and their values."""
    return frozenset(fact.explicit_dimensions.items()) | frozenset(
        fact.typed_dimensions.items()
    )


# What a fact is about, whatever its period: its concept and its dimensions with their values.
_Subject = tuple[Concept, frozenset]


def _subject(fact: Fact) -> _Subject:
    """What ``fact`` is about, whatever its period: its concept and its dimensions."""
    return fact.concept, _dimensions(fact)


def _rows(fact: Fact) -> set[tuple[PresentationGroup, frozenset]]:
    """The table rows ``fact`` is in: each presentation group it is in (which draws its dimensional
    facts as tables, whether or not it presents their hypercube), with its dimensions and their
    values. None for a fact with no dimensions, which is a line of a list, not of a table."""
    if not (dimensions := _dimensions(fact)):
        return set()
    return {(group, dimensions) for group in fact.concept.presentationGroups}


def _partOf(period: _Period, duration: DurationPeriodHolder) -> PeriodPart | None:
    """Which part of ``duration`` an OIM period is, if any."""
    parts: dict[_Period, PeriodPart] = {
        duration: PeriodPart.Whole,
        duration.startInstant: PeriodPart.Start,
        duration.endInstant: PeriodPart.End,
    }
    return parts.get(period)


def _warnOfOtherCurrencies(
    report: Report,
    taken: Iterable[Fact],
    results: ConversionResultsBuilder,
    fileName: str,
) -> None:
    """A comparative keeps its own currency, but one that differs from the report's is worth
    saying once."""
    if (currency := report.defaultCurrency) is None:
        return
    others = {
        str(unit.measure)
        for fact in taken
        if fact.concept.isMonetary
        and (unit := fact.unit) is not None
        and unit.is_currency
        and unit.measure != currency
    }
    if others:
        results.addMessage(
            f"Comparative figures from {fileName} are in {', '.join(sorted(others))}, "
            f"not this report's {currency}.",
            Severity.WARNING,
            MessageType.Conversion,
        )


def _days(duration: DurationPeriodHolder) -> str:
    return f"{duration.firstDay} – {duration.lastDay}"


def _listPeriods(periods: Iterable[ReportPeriod]) -> str:
    return ", ".join(_days(p.duration) for p in periods) or "none"


def _devInfo(results: ConversionResultsBuilder, message: str) -> None:
    results.addMessage(message, Severity.INFO, MessageType.DevInfo)
