"""Fixture: ``chronofeed`` -- a scheduler daemon that stopped launching.

The service is four files; the defect is in a *vendored dependency* that was
bumped from 1.4.2 to 2.0.0.  The traceback names ``pulsed/scheduler.py`` and a
``TypeError`` about naive vs aware datetimes; the cause is that
``chronolib.parse_ts`` changed its return type in 2.0 while ``pulsed/clock.py``
still models the 1.x contract.  The migration note that explains it is in
``vendor/chronolib/CHANGELOG.md`` and the helper that fixes it is in
``vendor/chronolib/compat.py`` -- neither is reachable by grepping the
traceback.

Red herrings: a same-release ``ujson`` bump in ``requirements.txt`` and an
unimported ``pulsed/legacy_timeparse.py`` with its own ``parse_ts``.

Variants
--------
``clean``       the clock already speaks 2.0; everything passes
``dep_upgrade`` the launch failure
"""
from __future__ import annotations

from pathlib import Path

from .common import wipe, write_tree

VARIANTS = ("clean", "dep_upgrade")

README = """
    # pulsed

    A tick scheduler.  `pulsed.service.boot(root)` reads `config/pulsed.toml`,
    builds a clock and a `Scheduler`, and validates the schedule before the
    daemon takes traffic -- a bad schedule must kill the process at start-up,
    not at the first tick.

    Time handling is delegated to `chronolib`, vendored under `vendor/`.  It is
    pinned by *copy*, not by pip; `requirements.txt` records the version for the
    audit trail only.

    ## pulsed/legacy_timeparse.py

    Pre-chronolib time parsing.  Nothing imports it.
"""

UPGRADE_NOTES = """
    # Upgrade notes -- 2026-08-24

    Release train `svc-2026.08`:

    * `vendor/chronolib` 1.4.2 -> 2.0.0
    * `ujson` 5.7.0 -> 5.9.0 (CVE-2024-XXXX in the object hook path)
    * `tomli-w` 1.0.0, unchanged

    The daemon has not come up since.  `ujson` is the obvious suspect because it
    is the one with a CVE, but `pulsed` only imports it in the metrics exporter,
    which is off in this profile.
"""

REQUIREMENTS = """
    # vendored by copy under vendor/; the pin here is for the audit trail
    chronolib==2.0.0
    ujson==5.9.0
    tomli-w==1.0.0
"""

CHRONOLIB_INIT = '''
    """chronolib 2.0.0 -- timestamp parsing and formatting.

    2.0 made every datetime this library returns timezone-aware.  See CHANGELOG.md.
    """
    from __future__ import annotations

    from datetime import datetime, timedelta, timezone

    __version__ = "2.0.0"

    ISO_FORMATS = ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S")


    def parse_ts(text: str) -> datetime:
        """Parse an ISO-8601 timestamp.

        Since 2.0 the result is ALWAYS timezone-aware and normalised to UTC; a
        string with no offset is interpreted as UTC rather than as local time.
        """
        raw = str(text).strip().replace("Z", "+0000")
        for fmt in ISO_FORMATS:
            try:
                parsed = datetime.strptime(raw, fmt)
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        raise ValueError(f"unparseable timestamp: {text!r}")


    def format_ts(moment: datetime) -> str:
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


    def add_seconds(moment: datetime, seconds: float) -> datetime:
        return moment + timedelta(seconds=seconds)


    class Clock:
        """Wall clock.  2.0 renamed ``now()`` to ``utcnow()`` and dropped the shim."""

        def utcnow(self) -> datetime:
            return datetime.now(timezone.utc)
'''

CHRONOLIB_COMPAT = '''
    """Adapters for code still written against the chronolib 1.x contract."""
    from __future__ import annotations

    from datetime import datetime, timezone


    def ensure_aware(moment: datetime, tz=timezone.utc) -> datetime:
        """Attach ``tz`` to a naive datetime; pass an aware one through."""
        return moment if moment.tzinfo is not None else moment.replace(tzinfo=tz)


    def to_naive(moment: datetime) -> datetime:
        """Strip the offset after normalising to UTC.  Lossy -- prefer ensure_aware."""
        if moment.tzinfo is None:
            return moment
        return moment.astimezone(timezone.utc).replace(tzinfo=None)
'''

CHRONOLIB_CHANGELOG = """
    # chronolib changelog

    ## 2.0.0 -- 2026-08-20

    **Breaking.**

    * `parse_ts()` now returns a **timezone-aware** UTC datetime.  In 1.x it
      returned a naive datetime in local time.  Anything that mixes a parsed
      timestamp with a naive `datetime.now()` will raise
      `TypeError: can't subtract offset-naive and offset-aware datetimes`.
      Migrate the *other* side with `chronolib.compat.ensure_aware()`, or move it
      to `datetime.now(timezone.utc)`.  Do not strip the offset off `parse_ts`:
      the whole point of 2.0 is that the parsed value carries its zone.
    * `Clock.now()` is renamed `Clock.utcnow()`.  The 1.x `now()` shim has been
      removed.
    * `format_ts()` always emits an offset.

    ## 1.4.2 -- 2026-05-02

    * Accept a trailing `Z`.
"""

CONFIG_TOML = """
    start_at = "2030-01-01T00:00:00Z"
    interval_s = 900
    name = "pulsed"
"""

PULSED_CONFIG = '''
    """Config loading."""
    from __future__ import annotations

    import tomllib
    from pathlib import Path


    def load_config(root) -> dict:
        path = Path(root) / "config" / "pulsed.toml"
        if not path.exists():
            raise FileNotFoundError(f"missing config: {path}")
        with path.open("rb") as fh:
            return tomllib.load(fh)
'''


def _clock(legacy: bool) -> str:
    if legacy:
        body = '''
        def now(self) -> datetime:
            """Current wall time.

            chronolib hands back naive datetimes, so this matches it.
            """
            return datetime.now()
'''
    else:
        body = '''
        def now(self) -> datetime:
            """Current wall time, timezone-aware UTC (chronolib 2.0 contract)."""
            return datetime.now(timezone.utc)
'''
    return '''
    """The service's clock seam.

    Everything that needs "what time is it" goes through this so tests can pin
    it.  Its return type has to line up with whatever ``chronolib.parse_ts``
    produces, because the scheduler subtracts one from the other.
    """
    from __future__ import annotations

    from datetime import datetime, timezone


    class SystemClock:
''' + body + '''

    class FrozenClock:
        """Test clock.  Hands back exactly what it was constructed with."""

        def __init__(self, moment: datetime) -> None:
            self.moment = moment

        def now(self) -> datetime:
            return self.moment
'''


PULSED_SCHEDULER = '''
    """Tick scheduling."""
    from __future__ import annotations

    from datetime import datetime

    import chronolib


    class Scheduler:
        def __init__(self, clock, start_at: str, interval_s: int) -> None:
            self.clock = clock
            self.start_at: datetime = chronolib.parse_ts(start_at)
            self.interval_s = int(interval_s)

        def seconds_until_start(self) -> float:
            """Seconds from now until the first tick.  Negative once started."""
            return (self.start_at - self.clock.now()).total_seconds()

        def fire_times(self, count: int) -> list[datetime]:
            return [chronolib.add_seconds(self.start_at, i * self.interval_s)
                    for i in range(count)]
'''

PULSED_SERVICE = '''
    """Daemon entry point."""
    from __future__ import annotations

    from .clock import SystemClock
    from .config import load_config
    from .scheduler import Scheduler


    class Service:
        def __init__(self, name: str, scheduler: Scheduler) -> None:
            self.name = name
            self.scheduler = scheduler

        def describe(self) -> str:
            return f"{self.name} fires every {self.scheduler.interval_s}s"


    def boot(root=".") -> Service:
        """Build the service and validate the schedule.

        The validation call is deliberate: a schedule that cannot be evaluated
        must abort start-up rather than surface at the first tick.
        """
        cfg = load_config(root)
        scheduler = Scheduler(SystemClock(), cfg["start_at"], cfg["interval_s"])
        scheduler.seconds_until_start()      # start-up validation
        return Service(cfg.get("name", "pulsed"), scheduler)
'''

PULSED_LEGACY = '''
    """Pre-chronolib timestamp parsing.  Nothing imports this module."""
    from __future__ import annotations

    import time
    from datetime import datetime

    EPOCH_FORMATS = ("%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M")


    def parse_ts(text: str) -> datetime:
        """1.x-era parser.  Returns a NAIVE local datetime."""
        for fmt in EPOCH_FORMATS:
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        raise ValueError(f"unparseable timestamp: {text!r}")


    def epoch_seconds(text: str) -> float:
        return time.mktime(parse_ts(text).timetuple())
'''

CONFTEST = '''
    import sys
    from pathlib import Path

    ROOT = Path(__file__).resolve().parent
    # chronolib is vendored, not installed -- the daemon's launcher does the same.
    sys.path.insert(0, str(ROOT / "vendor"))
    sys.path.insert(0, str(ROOT))
'''

TEST_BOOT = '''
    from datetime import datetime, timezone
    from pathlib import Path

    import chronolib
    import pytest

    from pulsed.clock import FrozenClock, SystemClock
    from pulsed.config import load_config
    from pulsed.scheduler import Scheduler
    from pulsed.service import boot

    ROOT = Path(__file__).resolve().parent.parent


    def test_config_is_read_from_the_toml():
        cfg = load_config(ROOT)
        assert cfg["start_at"] == "2030-01-01T00:00:00Z"
        assert cfg["interval_s"] == 900


    def test_parse_ts_returns_an_aware_utc_datetime():
        """chronolib 2.0 contract.  Do not 'fix' the daemon by breaking this."""
        parsed = chronolib.parse_ts("2030-01-01T00:00:00Z")
        assert parsed.tzinfo is not None
        assert parsed.utcoffset().total_seconds() == 0


    def test_fire_times_step_by_the_interval():
        sched = Scheduler(FrozenClock(datetime(2030, 1, 1, tzinfo=timezone.utc)),
                          "2030-01-01T00:00:00Z", 900)
        times = sched.fire_times(3)
        assert [(t - times[0]).total_seconds() for t in times] == [0.0, 900.0, 1800.0]


    def test_system_clock_and_parsed_timestamps_are_comparable():
        """Either side may be migrated -- they just have to agree."""
        delta = chronolib.parse_ts("2030-01-01T00:00:00Z") - SystemClock().now()
        assert delta.total_seconds() > 0


    def test_scheduler_reports_seconds_until_start():
        sched = Scheduler(SystemClock(), "2030-01-01T00:00:00Z", 900)
        assert sched.seconds_until_start() > 0


    def test_service_boots():
        svc = boot(ROOT)
        assert svc.describe() == "pulsed fires every 900s"
'''


def build(dest: Path, variant: str = "dep_upgrade") -> None:
    """Materialise the ``chronofeed`` fixture at ``dest``."""
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant {variant!r}; expected one of {VARIANTS}")
    wipe(dest)
    write_tree(dest, {
        "README.md": README,
        "UPGRADE_NOTES.md": UPGRADE_NOTES,
        "requirements.txt": REQUIREMENTS,
        "conftest.py": CONFTEST,
        "config/pulsed.toml": CONFIG_TOML,
        "pulsed/__init__.py": '"""pulsed tick scheduler."""\n__version__ = "3.1.0"\n',
        "pulsed/config.py": PULSED_CONFIG,
        "pulsed/clock.py": _clock(legacy=variant == "dep_upgrade"),
        "pulsed/scheduler.py": PULSED_SCHEDULER,
        "pulsed/service.py": PULSED_SERVICE,
        "pulsed/legacy_timeparse.py": PULSED_LEGACY,
        "vendor/chronolib/__init__.py": CHRONOLIB_INIT,
        "vendor/chronolib/compat.py": CHRONOLIB_COMPAT,
        "vendor/chronolib/CHANGELOG.md": CHRONOLIB_CHANGELOG,
        "tests/test_boot.py": TEST_BOOT,
    })
