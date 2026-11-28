"""Translate values between IEC 104 (c104 objects) and JSON."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import c104

# ---------------------------------------------------------------- IEC 104 -> JSON

REASONS = {  # cause of transmission -> readable name
    c104.Cot.PERIODIC: "periodic",
    c104.Cot.BACKGROUND_SCAN: "background",
    c104.Cot.SPONTANEOUS: "spontaneous",
    c104.Cot.REQUEST: "requested",
    c104.Cot.RETURN_INFO_REMOTE: "command_result_remote",
    c104.Cot.RETURN_INFO_LOCAL: "command_result_local",
    c104.Cot.INTERROGATED_BY_STATION: "interrogation",
    c104.Cot.REQUESTED_BY_GENERAL_COUNTER: "counter_interrogation",
}

QUALITY_FLAGS = {  # c104 flag name -> JSON name (most important first)
    "Invalid": "invalid",
    "NonTopical": "stale",
    "Overflow": "overflow",
    "Blocked": "blocked",
    "Substituted": "substituted",
    "ElapsedTimeInvalid": "elapsed_time_invalid",
    "Carry": "carry",
    "Adjusted": "adjusted",
}
NOT_BAD = {"substituted", "carry", "adjusted"}   # informative flags, value is still usable


def reason(cot: c104.Cot) -> str:
    return REASONS.get(cot, cot.name.lower())


def quality(q) -> tuple[str, list[str]]:
    """Returns ("good" or the most important problem, all flags)."""
    if q is None:
        return "good", []
    flags = [name for attr, name in QUALITY_FLAGS.items()
             if hasattr(type(q), attr) and getattr(type(q), attr) in q]
    bad = [f for f in flags if f not in NOT_BAD]
    return (bad[0] if bad else "good"), flags


def value(v, scale: float = 1.0):
    """c104 value -> bool / number / text."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (c104.Double, c104.Step)):
        return v.name                                   # "ON", "OFF", "INTERMEDIATE", ...
    if isinstance(v, c104.NormalizedFloat):
        number = float(v)
    elif isinstance(v, (c104.Int16, c104.Int7, c104.UInt5, c104.UInt7, c104.UInt16)):
        number = int(v)
    elif isinstance(v, (int, float)):
        number = v
    else:
        return str(v)                                   # rare types (bitstrings, protection events)
    if scale != 1:
        number *= scale
    # IEC 104 floats are 32-bit: keep 7 digits (avoid 129.69000244)
    return float(f"{number:.7g}") if isinstance(number, float) else number


def device_time(dt: datetime | None, tz_name: str) -> str | None:
    """
    Device time stamp -> ISO-8601 UTC.
    The time on the wire has no time zone. c104 reads it AS UTC and returns it as naive
    local time, so we undo that and apply the device's real time zone.
    """
    if dt is None:
        return None
    wire = dt.astimezone(timezone.utc).replace(tzinfo=None)
    if tz_name.upper() == "UTC":
        aware = wire.replace(tzinfo=timezone.utc)
    elif tz_name.lower() == "local":
        aware = wire.astimezone()
    else:
        aware = wire.replace(tzinfo=ZoneInfo(tz_name))
    return iso(aware)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now() -> str:
    return iso(datetime.now(timezone.utc))


# ---------------------------------------------------------------- JSON -> IEC 104

ON_OFF = {"ON": True, "TRUE": True, "CLOSE": True, "CLOSED": True,
          "OFF": False, "FALSE": False, "OPEN": False}


def command_value(type_name: str, v):
    """JSON command value -> value for a c104 command point. Raises ValueError."""
    t = type_name[:4]                                   # C_SC, C_DC, C_RC, C_SE
    if t in ("C_SC", "C_DC"):
        on = v if isinstance(v, bool) else ON_OFF.get(str(v).upper())
        if on is None:
            raise ValueError("value must be ON/OFF (or true/false, CLOSE/OPEN)")
        if t == "C_SC":
            return on
        return c104.Double.ON if on else c104.Double.OFF
    if t == "C_RC":
        steps = {"HIGHER": c104.Step.HIGHER, "LOWER": c104.Step.LOWER}
        if str(v).upper() not in steps:
            raise ValueError("value must be HIGHER or LOWER")
        return steps[str(v).upper()]
    if type_name.startswith(("C_SE_NA", "C_SE_TA")):
        return c104.NormalizedFloat(float(v))
    if type_name.startswith(("C_SE_NB", "C_SE_TB")):
        return c104.Int16(int(v))
    if type_name.startswith(("C_SE_NC", "C_SE_TC")):
        return float(v)
    raise ValueError(f"command type {type_name} is not supported")
