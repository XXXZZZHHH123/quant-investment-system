"""Normalize SEC as-filed Company Facts into QIS PIT fundamentals."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree.ElementTree import fromstring

from qis.calendar import USMarketCalendar
from qis.data.collector.research_sources import ResearchSecurity
from qis.data.contracts import FundamentalPitRecord
from qis.factors.s01_ep import METRIC_NET_INCOME, METRIC_SHARES_OUTSTANDING
from qis.strategies.s01_value.filters import OPERATING_CASH_FLOW_TTM

_FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A"}
_ONE_DAY = timedelta(days=1)


def extract_sec_cover_class_shares(
    instance: bytes, *, cik: str, observed_on: date, class_members: Sequence[str]
) -> dict[str, int]:
    """Read explicitly identified DEI share counts from an as-filed SEC XBRL instance."""
    root = fromstring(instance)
    requested = set(class_members)
    contexts: dict[str, str] = {}
    for context in root.findall("{*}context"):
        if context.findtext(".//{*}identifier") != cik:
            continue
        if context.findtext("./{*}period/{*}instant") != observed_on.isoformat():
            continue
        members = context.findall(".//{*}explicitMember")
        if len(members) != 1 or context.find(".//{*}typedMember") is not None:
            continue
        member = members[0].text
        if (
            member is not None
            and members[0].get("dimension") == "us-gaap:StatementClassOfStockAxis"
            and member in requested
        ):
            contexts[context.attrib["id"]] = member

    share_units = {
        unit.attrib["id"]
        for unit in root.findall("{*}unit")
        if len(unit) == 1
        and unit.findtext("{*}measure", default="").rsplit(":", 1)[-1] == "shares"
    }
    observations: dict[str, set[int]] = defaultdict(set)
    for fact in root.findall("{*}EntityCommonStockSharesOutstanding"):
        if not fact.tag.startswith("{http://xbrl.sec.gov/dei/"):
            continue
        member = contexts.get(fact.get("contextRef", ""))
        if member is None:
            continue
        try:
            value = Decimal(fact.text or "")
        except InvalidOperation as exc:
            raise ValueError(f"Invalid SEC share count for {member}") from exc
        if (
            fact.get("unitRef") not in share_units
            or not value.is_finite()
            or value <= 0
            or value != value.to_integral_value()
        ):
            raise ValueError(f"Invalid SEC share count for {member}")
        observations[member].add(int(value))

    result: dict[str, int] = {}
    for member in sorted(requested):
        values = observations[member]
        if len(values) != 1:
            raise ValueError(f"Missing or conflicting SEC share counts for {member}")
        result[member] = next(iter(values))
    return result


@dataclass(frozen=True)
class _Filing:
    accession: str
    form: str
    filing_date: date
    report_date: date
    accepted: datetime
    available: datetime


@dataclass(frozen=True)
class _PeriodValue:
    start: date
    end: date
    value: Decimal


def _filings(payload: dict[str, Any], calendar: USMarketCalendar) -> list[_Filing]:
    recent = payload["filings"]["recent"]
    filings: list[_Filing] = []
    for accession, form, filed, report, accepted in zip(
        recent["accessionNumber"],
        recent["form"],
        recent["filingDate"],
        recent["reportDate"],
        recent["acceptanceDateTime"],
        strict=True,
    ):
        if form not in _FORMS or not report or not accepted:
            continue
        accepted_at = datetime.fromisoformat(accepted)
        if accepted_at.utcoffset() is None:
            raise ValueError("SEC acceptanceDateTime must identify a timezone.")
        filing_date = date.fromisoformat(filed)
        # §4.1 historical assumption. Actual receipt is recorded independently.
        next_open = calendar.market_open_et(calendar.next_trading_day(filing_date))
        filings.append(
            _Filing(
                accession=accession,
                form=form,
                filing_date=filing_date,
                report_date=date.fromisoformat(report),
                accepted=accepted_at,
                available=max(accepted_at, next_open),
            )
        )
    return sorted(filings, key=lambda item: (item.available, item.accepted, item.accession))


def _fact_values(
    payload: dict[str, Any], namespace: str, tag: str, unit: str
) -> dict[str, set[_PeriodValue]]:
    facts = payload["facts"].get(namespace, {}).get(tag, {}).get("units", {}).get(unit, [])
    by_accession: dict[str, set[_PeriodValue]] = defaultdict(set)
    for item in facts:
        if item.get("form") not in _FORMS or item.get("val") is None:
            continue
        end = date.fromisoformat(item["end"])
        start = date.fromisoformat(item["start"]) if item.get("start") else end
        if start <= end:
            by_accession[item["accn"]].add(_PeriodValue(start, end, Decimal(str(item["val"]))))
    return by_accession


def _only(values: list[_PeriodValue]) -> _PeriodValue | None:
    # Conflicting facts fail closed instead of silently selecting a context.
    return values[0] if len(values) == 1 else None


def _ttm(
    filing: _Filing, facts: set[_PeriodValue], annual_by_end: dict[date, _PeriodValue]
) -> _PeriodValue | None:
    current = [item for item in facts if item.end == filing.report_date]
    if filing.form.startswith("10-K"):
        annual = _only([item for item in current if 350 <= (item.end - item.start).days <= 380])
        if annual is not None:
            annual_by_end[annual.end] = annual
        return annual

    # The latest previously available full year plus this filing's comparable
    # YTD difference. Match actual fiscal boundaries (including 52/53-week years).
    prior = max(
        (
            item
            for end, item in annual_by_end.items()
            if 60 <= (filing.report_date - end).days <= 300
        ),
        key=lambda item: item.end,
        default=None,
    )
    if prior is None:
        return None
    current_ytd = _only([item for item in current if item.start == prior.end + _ONE_DAY])
    if current_ytd is None:
        return None
    elapsed = (current_ytd.end - current_ytd.start).days
    prior_ytd = _only(
        [
            item
            for item in facts
            if item.start == prior.start
            and item.end < prior.end
            and abs((item.end - item.start).days - elapsed) <= 8
        ]
    )
    if prior_ytd is None:
        return None
    return _PeriodValue(
        prior_ytd.end + _ONE_DAY,
        current_ytd.end,
        prior.value + current_ytd.value - prior_ytd.value,
    )


def normalize_sec_fundamentals(
    facts: dict[str, Any],
    submissions: dict[str, Any],
    security: ResearchSecurity,
    calendar: USMarketCalendar,
    *,
    ingested_at: datetime,
    end_date: date,
) -> tuple[FundamentalPitRecord, ...]:
    """Preserve original releases and amendments as distinct PIT versions."""
    if (
        str(facts["cik"]).zfill(10) != security.cik
        or str(submissions["cik"]).zfill(10) != security.cik
    ):
        raise ValueError(f"SEC CIK mismatch for {security.symbol}.")
    cash_flow = _fact_values(facts, "us-gaap", "NetCashProvidedByUsedInOperatingActivities", "USD")
    net_income = _fact_values(facts, "us-gaap", security.net_income_tag, "USD")
    shares = _fact_values(facts, "dei", "EntityCommonStockSharesOutstanding", "shares")
    annuals: dict[str, dict[date, _PeriodValue]] = {
        METRIC_NET_INCOME: {},
        OPERATING_CASH_FLOW_TTM: {},
    }
    records: list[FundamentalPitRecord] = []
    for filing in _filings(submissions, calendar):
        if filing.available.date() > end_date:
            continue
        measured: dict[str, _PeriodValue | None] = {}
        for name, source in ((METRIC_NET_INCOME, net_income), (OPERATING_CASH_FLOW_TTM, cash_flow)):
            measured[name] = _ttm(filing, source.get(filing.accession, set()), annuals[name])
        share_facts = [
            item
            for item in shares.get(filing.accession, set())
            if item.start == item.end and filing.report_date <= item.end <= filing.filing_date
        ]
        latest_share_date = max((item.end for item in share_facts), default=None)
        measured[METRIC_SHARES_OUTSTANDING] = _only(
            [item for item in share_facts if item.end == latest_share_date]
        )

        for name, value in measured.items():
            if value is None:
                continue
            is_share_fact = name == METRIC_SHARES_OUTSTANDING
            records.append(
                FundamentalPitRecord(
                    issuer_id=security.issuer_id,
                    security_id=security.security_id if is_share_fact else None,
                    metric_name=name,
                    period_start=value.start,
                    period_end=value.end,
                    accession_no=filing.accession,
                    value_numeric=value.value,
                    unit="shares" if is_share_fact else "USD",
                    currency=None if is_share_fact else "USD",
                    filing_type=filing.form,
                    filing_date=filing.filing_date,
                    accepted_at=filing.accepted,
                    available_at=filing.available,
                    ingested_at=ingested_at,
                )
            )
    return tuple(records)
