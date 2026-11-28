"""Settings: adapter.yaml (devices, API) + signals.csv (meaning of each point)."""
import csv
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Device:
    name: str                     # our name for the device, used in topics and JSON
    host: str
    port: int = 2404
    common_addresses: list[int] = field(default_factory=lambda: [1])
    timezone: str = "UTC"         # clock of the device: "UTC", "local" (this PC) or e.g. "Africa/Cairo"


@dataclass
class Point:
    """One row of signals.csv."""
    device: str
    ca: int
    ioa: int
    type: str = ""                # needed for command points (C_...)
    name: str = ""
    unit: str = ""
    scale: float = 1.0            # engineering value = raw value * scale
    writable: bool = False        # commands are only allowed on writable points

    @property
    def is_command(self) -> bool:
        return self.type.startswith("C_")


@dataclass
class Settings:
    devices: list[Device]
    points: dict[tuple[str, int, int], Point]   # (device, ca, ioa) -> Point
    api: dict
    command_timeout_s: float = 10
    log_level: str = "INFO"
    log_traffic: bool = True      # print every IEC 104 frame / JSON / command to the console


def load_settings(path: str | Path) -> Settings:
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    signals = path.parent / data.get("signals_file", "signals.csv")
    return Settings(
        devices=[Device(**d) for d in data.get("devices", [])],
        points=_load_points(signals),
        api=data.get("api") or {},
        command_timeout_s=float(data.get("command_timeout_s", 10)),
        log_level=str(data.get("log_level", "INFO")).upper(),
        log_traffic=bool(data.get("log_traffic", True)),
    )


def _load_points(path: Path) -> dict[tuple[str, int, int], Point]:
    points = {}
    if not path.exists():
        return points
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            p = Point(
                device=row["device"].strip(),
                ca=int(row["ca"]),
                ioa=int(row["ioa"]),
                type=(row.get("type") or "").strip().upper(),
                name=(row.get("name") or "").strip(),
                unit=(row.get("unit") or "").strip(),
                scale=float(row.get("scale") or 1),
                writable=(row.get("writable") or "").strip().lower() in ("true", "yes", "1"),
            )
            points[(p.device, p.ca, p.ioa)] = p
    return points
