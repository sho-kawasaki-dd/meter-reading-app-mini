"""5.11 の祝日生成契約を検査する。"""

from datetime import date

from prototypes.sh_phase0.holiday_spike import (
    PERIOD_END,
    PERIOD_START,
    PUBLISHED_HOLIDAYS,
    _build_report,
)


class FakeJPHoliday:
    def between(
        self,
        start: date,
        end: date,
    ) -> list[tuple[date, str]]:
        holidays = [
            *PUBLISHED_HOLIDAYS[2026],
            *PUBLISHED_HOLIDAYS[2027],
            (date(2028, 1, 1), "元日"),
            (date(2028, 3, 20), "春分の日"),
        ]
        return [
            (holiday_date, self._source_name(name))
            for holiday_date, name in holidays
            if start <= holiday_date <= end
        ]

    @staticmethod
    def _source_name(name: str) -> str:
        return {
            "振替休日": "元の祝日 振替休日",
        }.get(name, name)


def test_published_year_holidays_match_official_dates_and_names() -> None:
    report = _build_report(
        FakeJPHoliday(),
        jpholiday_version="1.0.3",
        offline_guard_installed=False,
    )

    assert report["published_year_comparisons"] == (
        {
            "year": 2026,
            "published_count": 18,
            "generated_count": 18,
            "missing_dates": [],
            "unexpected_dates": [],
            "name_mismatches": [],
            "passed": True,
        },
        {
            "year": 2027,
            "published_count": 17,
            "generated_count": 17,
            "missing_dates": [],
            "unexpected_dates": [],
            "name_mismatches": [],
            "passed": True,
        },
    )
    assert report["official_source"] == {
        "url": "https://www8.cao.go.jp/chosei/shukujitsu/gaiyou.html",
        "checked_on": "2026-12-12",
        "published_years": [2026, 2027],
    }


def test_generated_period_marks_unpublished_years_as_provisional() -> None:
    report = _build_report(
        FakeJPHoliday(),
        jpholiday_version="1.0.3",
        offline_guard_installed=True,
    )

    assert date(2026, 4, 1) == PERIOD_START
    assert date(2029, 3, 31) == PERIOD_END
    assert report["period"] == {"start": "2026-04-01", "end": "2029-03-31"}
    assert report["holiday_count"] == 32
    provisional = [item for item in report["holidays"] if item["provisional"]]
    assert provisional == [
        {"date": "2028-01-01", "name": "元日", "officially_published": False, "provisional": True},
        {
            "date": "2028-03-20",
            "name": "春分の日",
            "officially_published": False,
            "provisional": True,
        },
    ]
    assert report["passed"] is False
    assert report["offline"] == {
        "network_guard_installed": True,
        "observed_network_attempts": 0,
    }


def test_fixed_jpholiday_version_generates_complete_period() -> None:
    from prototypes.sh_phase0.holiday_spike import generate_holiday_report

    report = generate_holiday_report()

    assert report["jpholiday_version"] == "1.0.3"
    assert report["holiday_count"] == 52
    assert report["counts_by_year"] == {"2026": 13, "2027": 17, "2028": 16, "2029": 6}
    assert report["passed"] is True
