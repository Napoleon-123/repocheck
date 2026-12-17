"""Overall verdict rules for Schema 2.0."""
from __future__ import annotations

from typing import Iterable

from ..contracts import ComparisonItem, Status, Summary, overall_label as label_for


def summarize(items: Iterable[ComparisonItem], *, complete: bool,
              network_failed: bool, include_build: bool,
              unread: int = 0) -> Summary:
    """Reduce comparison items to a single verdict.

    Priority: FAIL > UNKNOWN (including incomplete collection) > WARN > PASS.
    An empty comparison set is UNKNOWN, never PASS.

    A source-built project (Rust, Go) declares only build-scope requirements, so
    dropping them leaves an empty denominator and the report answers "无法判断" to
    a question it actually has the data for. When no run-scope row exists, the
    build rows become the basis of the verdict instead of being discarded.
    """
    items = list(items)
    run_rows = [item for item in items if item.requirement.scope != 'build']
    if include_build or not run_rows:
        visible = items
    else:
        visible = run_rows
    counts = {status: 0 for status in Status}
    for item in visible:
        counts[item.status] += 1
    hard_gaps = sum(1 for item in visible if item.hard_gap)

    if counts[Status.FAIL]:
        overall = Status.FAIL
    elif not visible or not complete or network_failed or counts[Status.UNKNOWN]:
        overall = Status.UNKNOWN
    elif counts[Status.WARN]:
        overall = Status.WARN
    elif unread:
        # Every row was satisfied, but a source that may carry requirements was
        # never read: '已满足' would overstate what this run actually knows.
        overall = Status.WARN
    else:
        overall = Status.PASS

    failures = [item for item in visible if item.status is Status.FAIL]
    return Summary(
        pass_count=counts[Status.PASS],
        warn_count=counts[Status.WARN],
        fail_count=counts[Status.FAIL],
        unknown_count=counts[Status.UNKNOWN],
        not_applicable_count=counts[Status.NOT_APPLICABLE],
        overall_status=overall,
        total_declared=len(visible),
        hard_gaps=hard_gaps,
        confidence='partial' if unread else 'full',
        fail_missing=sum(1 for item in failures if item.actual == '未安装'),
        fail_outdated=sum(1 for item in failures if item.actual != '未安装'),
    )


__all__ = ['summarize', 'label_for']
