"""vCard and iCalendar output shared by the providers."""

import datetime
import zoneinfo

import data_scraper.providers.base

try:
    import icalendar
    import icalendar.timezone.windows_to_olson
except ImportError:
    icalendar = None

UTC = datetime.timezone.utc


def _escape(value) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _fold(line: str) -> str:
    """Fold at 75 bytes without splitting a character, as RFC 2425 requires."""
    parts, current = [], ""
    for character in line:
        if len((current + character).encode()) > 74:
            parts.append(current)
            current = ""
        current += character
    return "\r\n ".join(parts + [current])


def vcard(name: str, family: str = "", given: str = "", middle: str = "", *,
          emails=(), phones=(), addresses=(), organization="", title="", birthday="", note="", urls=()) -> str:
    """Return one vCard 3.0. Phones are (type, number); addresses are (type, seven parts)."""
    display = name or " ".join(filter(None, (given, family))) or organization or next(iter(emails), "Unnamed")
    lines = [
        "BEGIN:VCARD", "VERSION:3.0", f"FN:{_escape(display)}",
        "N:" + ";".join(map(_escape, (family, given, middle, "", ""))),
    ]
    lines += [f"EMAIL;TYPE=INTERNET:{_escape(value)}" for value in emails if value]
    lines += [f"TEL;TYPE={kind}:{_escape(value)}" for kind, value in phones if value]
    lines += [
        f"ADR;TYPE={kind}:" + ";".join(map(_escape, parts)) for kind, parts in addresses if any(parts)
    ]
    lines += [f"URL:{_escape(value)}" for value in urls if value]
    for field, value in (("ORG", organization), ("TITLE", title), ("NOTE", note)):
        if value:
            lines.append(f"{field}:{_escape(value)}")
    if birthday:
        lines.append(f"BDAY:{birthday}")
    lines.append("END:VCARD")
    return "".join(_fold(line) + "\r\n" for line in lines)


def timezone(name: str | None):
    """Resolve an IANA or Windows time zone name, or None if it is unknown."""
    if not name or name.upper() == "UTC":
        return UTC
    windows = icalendar.timezone.windows_to_olson.WINDOWS_TO_OLSON
    try:
        return zoneinfo.ZoneInfo(windows.get(name, name))
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return None


def calendar(name: str):
    if icalendar is None:
        raise data_scraper.providers.base.ExportError("The calendar library is missing. Reinstall Cloud Scraper.")
    result = icalendar.Calendar()
    result.add("prodid", "-//OpenFactory//Cloud Scraper//EN")
    result.add("version", "2.0")
    result.add("x-wr-calname", name)
    return result


def event(uid: str, start, end, *, summary="", description="", location="", created=None, updated=None,
          organizer="", attendees=()):
    result = icalendar.Event()
    result.add("uid", uid)
    result.add("dtstamp", updated or datetime.datetime.now(UTC))
    result.add("dtstart", start)
    if end:
        result.add("dtend", end)
    for field, value in (("summary", summary), ("description", description), ("location", location),
                         ("created", created), ("last-modified", updated)):
        if value:
            result.add(field, value)
    if organizer:
        result.add("organizer", f"mailto:{organizer}")
    for address in filter(None, attendees):
        result.add("attendee", f"mailto:{address}")
    return result


def add_line(component, line: str) -> None:
    """Add a raw recurrence line such as RRULE:FREQ=WEEKLY."""
    parsed = icalendar.Event.from_ical(f"BEGIN:VEVENT\r\n{line}\r\nEND:VEVENT\r\n")
    if parsed.errors:
        raise ValueError("unreadable recurrence rule")
    for key, value in parsed.property_items(recursive=False):
        if key not in ("BEGIN", "END"):
            component.add(key, value, encode=False)


def calendar_bytes(result) -> bytes:
    result.add_missing_timezones()
    return result.to_ical()


def merge_calendars(name: str, documents: list[str]) -> bytes:
    """Join one-event calendars into one, keeping every component as received."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//OpenFactory//Cloud Scraper//EN",
             _fold(f"X-WR-CALNAME:{_escape(name)}")]
    zones = set()
    for document in documents:
        block, depth = [], 0
        for line in document.replace("\r\n", "\n").split("\n"):
            if line.startswith("BEGIN:") and line != "BEGIN:VCALENDAR":
                depth += 1
            if depth:
                block.append(line)
            if line.startswith("END:") and line != "END:VCALENDAR":
                depth -= 1
                if not depth:
                    text = "\r\n".join(block)
                    if block[0] != "BEGIN:VTIMEZONE" or text not in zones:
                        lines.append(text)
                        zones.add(text)
                    block = []
    return ("\r\n".join(lines) + "\r\nEND:VCALENDAR\r\n").encode()
