"""Helpers shared by agents that select resource items by their metadata.

`meta.date` and `meta.lecture_number` are classifier-produced and
user-editable, so they can be missing or malformed; these helpers treat
anything unusable as absent instead of guessing. The leading underscore keeps
the registry from treating this module as an agent.
"""

from datetime import date

from app.core.manifest import ResourceItemView


def as_date(value) -> date | None:
    """An ISO date (or datetime) string as a date; anything else is None."""
    if not isinstance(value, str) or len(value.strip()) < 10:
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def lecture_number(meta: dict) -> int | None:
    """`meta.lecture_number` as an int (an int or a digit string), else None."""
    value = meta.get("lecture_number")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def item_days(items: list[ResourceItemView]) -> dict[int, date]:
    """The day each item belongs to, by item id; undated items are absent.

    An item's day is its own `meta.date`; failing that, the earliest date of
    another item with the same lecture number (notes often carry only a
    number).
    """
    lecture_day: dict[int, date] = {}
    for item in items:
        number, own = lecture_number(item.meta), as_date(item.meta.get("date"))
        if number is not None and own is not None:
            lecture_day[number] = min(own, lecture_day.get(number, own))
    days: dict[int, date] = {}
    for item in items:
        day = as_date(item.meta.get("date")) or lecture_day.get(
            lecture_number(item.meta)
        )
        if day is not None:
            days[item.id] = day
    return days
