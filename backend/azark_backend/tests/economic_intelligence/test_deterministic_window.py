"""
Unit test suite for AZARK Economic Intelligence (AEI) deterministic window
and safety invariants.
"""
from datetime import date, datetime
import pytest
from core.economic_intelligence.timeframe import calculate_deterministic_7day_window
from core.economic_intelligence.schemas import MacroResearchFinding


def test_deterministic_7day_window_from_string():
    res = calculate_deterministic_7day_window("2026-10-16")
    assert res["start_date"] == date(2026, 10, 16)
    assert res["end_date"] == date(2026, 10, 22)
    assert res["total_calendar_days"] == 7


def test_deterministic_7day_window_historical_date():
    res = calculate_deterministic_7day_window("2020-02-27")  # Leap year boundary check
    assert res["start_date"] == date(2020, 2, 27)
    assert res["end_date"] == date(2020, 3, 4)
    assert res["total_calendar_days"] == 7


def test_time_component_is_strictly_discarded():
    start = datetime(2026, 6, 15, 23, 59, 59)
    res = calculate_deterministic_7day_window(start)
    assert res["start_date"] == date(2026, 6, 15)
    assert res["end_date"] == date(2026, 6, 21)
    assert res["total_calendar_days"] == 7


def test_missing_or_invalid_date_raises_validation_error():
    with pytest.raises((ValueError, TypeError)):
        calculate_deterministic_7day_window("")
    with pytest.raises((ValueError, TypeError)):
        calculate_deterministic_7day_window(None)
    with pytest.raises(ValueError):
        calculate_deterministic_7day_window("16-10-2026")


def test_automated_trading_safety_invariant():
    finding = MacroResearchFinding(
        indicator_name="US CPI YoY",
        observation_summary="Headline inflation moderated to target range.",
        allow_automated_trading=False
    )
    assert finding.allow_automated_trading is False
