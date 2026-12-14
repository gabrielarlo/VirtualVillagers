"""The village calendar, shared by the engine and the dashboard."""

MONTHS = ("January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December")
DAYS_PER_MONTH = 30
MONTHS_PER_YEAR = len(MONTHS)
START_MONTH = 1  # 1-based: day 1 is January, the first month of the year


def month_index(day: int | None) -> int:
    """0-based month index (0 = January) for a village day."""
    return ((max(1, int(day or 1)) - 1) // DAYS_PER_MONTH + START_MONTH - 1) % MONTHS_PER_YEAR


def month_of(day: int) -> int:
    """1-based calendar month for a village day."""
    return month_index(day) + 1


def day_of_month(day: int | None) -> int:
    """1-based day within the month for a village day."""
    return (max(1, int(day or 1)) - 1) % DAYS_PER_MONTH + 1


def calendar(day: int | None) -> tuple[str, int]:
    """Month name and 1-based year for a village day."""
    days = max(1, int(day or 1)) - 1
    return MONTHS[month_index(day)], days // (DAYS_PER_MONTH * MONTHS_PER_YEAR) + 1
