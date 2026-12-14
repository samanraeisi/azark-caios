"""
Deterministic Timeframe Calculator for AZARK Economic Intelligence (AEI).
Enforces: END_DATE = START_DATE + 6 calendar days.
Completely decoupled from system clock, runtime hours, and timezones.
"""

from datetime import date, datetime, timedelta
from typing import Union


def calculate_deterministic_7day_window(start_input: Union[str, date, datetime]) -> dict[str, date]:
    """
    Calculate a deterministic 7-calendar-day analysis window.
    
    Accepts ISO-format date strings (YYYY-MM-DD), date objects, or datetime objects.
    Discards any time component to guarantee calendar-day determinism.
    
    Rule: END_DATE = START_DATE + 6 calendar days (inclusive 7-day range).
    """
    if isinstance(start_input, str):
        # Extract purely the date part if a datetime string was supplied
        clean_date_str = start_input.strip().split("T")[0].split(" ")[0]
        start_dt = datetime.strptime(clean_date_str, "%Y-%m-%d").date()
    elif isinstance(start_input, datetime):
        start_dt = start_input.date()
    elif isinstance(start_input, date):
        start_dt = start_input
    else:
        raise TypeError(f"Unsupported start date type: {type(start_input)}. Expected str, date, or datetime.")

    end_dt = start_dt + timedelta(days=6)
    delta_days = (end_dt - start_dt).days + 1

    return {
        "start_date": start_dt,
        "end_date": end_dt,
        "total_calendar_days": delta_days
    }
