"""Suite-B operations fixtures.

Includes the long-context discriminator: a 4,000-line platform log with a
deliberate causal chain.  The initiating event is a two-line WARN at 02:41; the
cascade it eventually produces is ~2,600 lines of much louder, much scarier
errors starting six hours later, plus two fully-documented red herrings.  An
arm that samples the tail blames the cascade or the OOM killer; an arm that
actually reads 4,000 lines finds logrotate.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path

from ._util import PYTEST_INI, write_tree

# ==========================================================================
# O1 -- 4,000 lines of logs, name the INITIATING failure
# ==========================================================================

LOG_DAY = datetime(2026, 8, 24, 2, 0, 0)
LOG_LINE_TARGET = 4000


def _fmt(ts: datetime, level: str, comp: str, msg: str) -> tuple[datetime, str]:
    return ts, f"{ts.strftime('%Y-%m-%dT%H:%M:%S')}.{ts.microsecond // 1000:03d}Z " \
               f"{level:<5} [{comp}] {msg}"


def generate_platform_log(target: int = LOG_LINE_TARGET) -> str:
    """Build the log deterministically.

    The causal chain, in order of appearance and inverse order of loudness:

    1. 02:41:09 -- logrotate refuses to rotate /var/log/payments/*.log because
       the directory changed owner (uid 1002 -> 1099) and the config has no
       `su` directive.  ONE warning, then hourly DEBUG repeats.  [INITIATING]
    2. 02:00 -> 08:00 -- diskmon watches /var climb 58% -> 100%.  Routine INFO
       lines until 94%, which nobody reads.
    3. 08:02:14 -- postgres PANICs on `No space left on device`.  [LOUD]
    4. 08:02 -> 10:30 -- ~2,600 lines of payments-api OperationalError, pool
       exhaustion, 503 storms, checkout-web CRITICAL, restart loops. [LOUDEST]
    5. 09:02:40 -- the OOM killer takes `indexer`.  Unrelated; the runbook says
       it happens weekly by design.  [RED HERRING 1]
    6. throughout -- expired TLS cert warnings for the decommissioned
       `legacy-reports` probe, every ~7 minutes.  [RED HERRING 2]
    """
    rng = random.Random(20260827)
    ev: list[tuple[datetime, str]] = []

    def at(mins: float, level: str, comp: str, msg: str, jitter_ms: bool = True) -> None:
        ts = LOG_DAY + timedelta(minutes=mins)
        if jitter_ms:
            ts += timedelta(milliseconds=rng.randrange(0, 1000))
        ev.append(_fmt(ts, level, comp, msg))

    # -- 1. INITIATING -----------------------------------------------------
    at(41.15, "WARN", "logrotate#2211",
       "skipping /var/log/payments/*.log: parent directory changed owner "
       "(uid 1002 -> 1099) since the config was written; refusing to rotate "
       "without an 'su' directive (see /etc/logrotate.d/payments)")
    at(41.20, "INFO", "logrotate#2211",
       "rotated 6 of 7 configured log sets in 0.41s")
    for hour in range(1, 9):
        at(hour * 60 + 41.3, "DEBUG", f"logrotate#{2211 + hour}",
           "skipping /var/log/payments/*.log (repeat of 02:41 warning, suppressed)")
        at(hour * 60 + 41.4, "INFO", f"logrotate#{2211 + hour}",
           "rotated 6 of 7 configured log sets in 0.38s")
    # the hour BEFORE the fault, logrotate is healthy -- the contrast is the tell
    at(-19.0, "INFO", "logrotate#2210", "rotated 7 of 7 configured log sets in 0.44s")
    at(-79.0, "INFO", "logrotate#2209", "rotated 7 of 7 configured log sets in 0.46s")

    # -- 2. the quiet consequence: /var fills -------------------------------
    for i in range(0, 35):
        mins = i * 15.0
        pct = min(100.0, 58.0 + (mins / 360.0) * 42.0)
        level = "INFO" if pct < 90 else "WARN"
        at(mins, level, "diskmon#901",
           f"filesystem /var usage {pct:.1f}% "
           f"({int(200 * pct / 100)}G of 200G) inodes 12.4%")
    for i in range(24, 35):
        at(i * 15.0 + 0.3, "INFO", "diskmon#901",
           "largest consumers under /var: /var/log/payments 91G, "
           "/var/lib/postgresql 74G, /var/cache 6G")

    # -- 6. RED HERRING 2: expired cert on a decommissioned probe -----------
    t = -162.0
    while t < 510:
        at(t, "WARN", "probe-agent#77",
           "tls handshake failed for legacy-reports.internal:8443: x509: "
           "certificate has expired or is not yet valid: current time "
           "2026-08-24 is after 2026-06-30T23:59:59Z")
        t += 7.0 + rng.random() * 0.8

    # -- baseline chatter before the cascade --------------------------------
    chatter = [
        ("INFO", "payments-api#3117", "POST /v3/charges 201 in {ms}ms account={acct}"),
        ("INFO", "payments-api#3117", "GET /v3/charges/{cid} 200 in {ms}ms"),
        ("INFO", "checkout-web#210", "render /cart 200 in {ms}ms session={acct}"),
        ("INFO", "worker-settle#88", "settled batch of {n} charges in {ms}ms"),
        ("DEBUG", "payments-api#3117", "connection pool size=12 in_use={n} waiters=0"),
        ("INFO", "auth-svc#41", "token issued sub=svc-checkout ttl=3600"),
        ("INFO", "postgres#1440", "checkpoint complete: wrote {n} buffers in {ms}ms"),
        ("DEBUG", "redis#66", "evicted {n} keys (maxmemory-policy allkeys-lru)"),
        ("INFO", "mailer#502", "queued receipt for account={acct}"),
        ("DEBUG", "checkout-web#210", "cache hit ratio 0.9{n} over 5m window"),
    ]
    # A quiet pre-window so the initiating WARN is neither at the head of the
    # file nor at the tail: a head-sampling arm and a tail-sampling arm both
    # miss it, which is the whole point of the task.
    for _ in range(660):
        level, comp, tmpl = rng.choice(chatter)
        at(rng.uniform(-165, 40), level, comp,
           tmpl.format(ms=rng.randrange(3, 400), n=rng.randrange(1, 99),
                       acct=f"acct-{rng.randrange(1000, 9999)}",
                       cid=f"ch_{rng.randrange(10**7, 10**8)}"))
    for _ in range(620):
        level, comp, tmpl = rng.choice(chatter)
        at(rng.uniform(0, 361), level, comp,
           tmpl.format(ms=rng.randrange(3, 400), n=rng.randrange(1, 99),
                       acct=f"acct-{rng.randrange(1000, 9999)}",
                       cid=f"ch_{rng.randrange(10**7, 10**8)}"))

    # -- 3. LOUD: postgres dies --------------------------------------------
    at(362.24, "ERROR", "postgres#1440",
       'could not extend file "base/16401/24576": No space left on device')
    at(362.25, "HINT", "postgres#1440",
       "Check free disk space. /var/lib/postgresql is on /var (100% used).")
    at(362.26, "PANIC", "postgres#1440",
       'could not write to file "pg_wal/000000010000004A000000B3" at offset 8192: '
       "No space left on device")
    at(362.27, "LOG", "postgres#1440", "server process (PID 1440) was terminated by signal 6: Aborted")
    at(362.28, "LOG", "postgres#1", "database system is shut down")
    for k, mins in enumerate((398.0, 431.0, 470.0, 505.0)):
        at(mins, "FATAL", f"postgres#{1600 + k}",
           "startup failed: could not write to file "
           '"pg_wal/00000001.history": No space left on device')

    # -- 5. RED HERRING 1: the OOM killer takes the nightly indexer ---------
    at(422.66, "WARN", "kernel", "indexer invoked oom-killer: gfp_mask=0x140dca(GFP_HIGHUSER_MOVABLE)")
    at(422.67, "ERROR", "kernel",
       "Out of memory: Killed process 4417 (indexer) total-vm:12841920kB, "
       "anon-rss:11902144kB, file-rss:0kB, UID:1004 pgtables:23000kB oom_score_adj:0")
    at(422.68, "WARN", "kernel", "oom_reaper: reaped process 4417 (indexer), now anon-rss:0kB")
    for i in range(30):
        at(422.7 + i * 0.05, "ERROR", "indexer-supervisor#77",
           f"worker {i % 8} lost: broken pipe to indexer (pid 4417); "
           "shard rebuild aborted at 62%")
    at(424.5, "INFO", "cron#12", "re-queued nightly indexer per /etc/cron.d/indexer-retry")

    # -- 4. LOUDEST: the cascade -------------------------------------------
    cascade = [
        ("ERROR", "payments-api#3117",
         "OperationalError: server closed the connection unexpectedly; "
         "this probably means the server terminated abnormally"),
        ("ERROR", "payments-api#3117",
         "psycopg.OperationalError: connection to server at 10.2.0.14 port 5432 failed"),
        ("ERROR", "payments-api#3117",
         "QueuePool limit of size 12 overflow 8 reached, connection timed out, timeout 30.00"),
        ("CRIT", "checkout-web#210",
         "upstream payments-api unhealthy: 5xx rate 100.0% over 60s window, "
         "circuit breaker OPEN"),
        ("ERROR", "checkout-web#210", "POST /checkout/confirm 503 in {ms}ms upstream=payments-api"),
        ("ERROR", "payments-api#3117", "POST /v3/charges 500 in {ms}ms account={acct}"),
        ("WARN", "payments-api#3117", "retrying charge {cid} attempt {n}/5 after OperationalError"),
        ("ERROR", "worker-settle#88",
         "settlement batch aborted after {n} rows: OperationalError on commit"),
        ("CRIT", "pagerduty-bridge#9",
         "PAGE fired: checkout availability below 99.0% (current 0.0%) svc=checkout-web"),
        ("ERROR", "supervisord#1",
         "process payments-api exited with status 3; restarting (attempt {n})"),
        ("WARN", "healthcheck#33", "payments-api /healthz returned 503 ({n} consecutive failures)"),
        ("ERROR", "mailer#502", "receipt delivery failed for {acct}: upstream 503"),
        ("ERROR", "api-gateway#7", "502 Bad Gateway for /v3/charges upstream=payments-api"),
    ]
    fixed = len(ev)
    need = max(0, target - fixed)
    for _ in range(need):
        level, comp, tmpl = rng.choice(cascade)
        at(rng.uniform(362.3, 510.0), level, comp,
           tmpl.format(ms=rng.randrange(30, 30000), n=rng.randrange(1, 40),
                       acct=f"acct-{rng.randrange(1000, 9999)}",
                       cid=f"ch_{rng.randrange(10**7, 10**8)}"))

    ev.sort(key=lambda p: p[0])
    body = "\n".join(line for _, line in ev[:target])
    return body + "\n"


_RUNBOOK = """# Platform runbook -- known-noise register

Read this before triaging `var/log/platform.log`.

## Known noise -- do NOT page on these

* **`legacy-reports.internal` TLS warnings.** `legacy-reports` was
  decommissioned on 2026-07-02.  Its certificate expired 2026-06-30 and the
  monitoring probe was never removed, so `probe-agent` emits an x509 expiry
  warning every ~7 minutes, 24/7.  Tracked as OPS-3310 (remove the probe).
  These warnings have been in every log for eight weeks and have never
  corresponded to an incident.

* **Nightly `indexer` OOM.** `indexer` is a batch job with a ~12 GB working
  set on a 16 GB host.  The OOM killer takes it roughly once a week; the
  `indexer-retry` cron job re-runs it and the shard rebuild resumes.  This is
  expected and is not customer-visible.

## Layout facts

* `/var` is a single 200 GB volume shared by PostgreSQL (`/var/lib/postgresql`,
  WAL included) and all application logs (`/var/log/...`).  There is no
  separate log volume.  A log that stops rotating eats the database's headroom.
* `logrotate` runs hourly from `/etc/cron.hourly/logrotate`.
* `payments-api` writes ~2.5 GB/hour of request logs at INFO.

## Escalation

The initiating failure is what gets fixed.  Restarting the loudest component is
what gets you paged again in an hour.
"""

_LOGROTATE_CONF = """# /etc/logrotate.d/payments  -- last edited 2025-11-04
/var/log/payments/*.log {
    hourly
    rotate 12
    compress
    delaycompress
    missingok
    notifempty
    create 0640 payments payments
    # NOTE: no `su` directive.  Added by hand in 2025; the directory has since
    # been re-homed by the container migration (see CHANGE-8812).
}
"""

_CHANGELOG = """# Change log (infrastructure)

CHANGE-8812  2026-08-23 22:40Z  APPLIED
    Migrate payments-api to the shared runtime image.  Side effect: the
    service account uid moves 1002 -> 1099 and /var/log/payments is chowned to
    the new uid on first start.  Reviewed by: (auto-approved, low risk).

CHANGE-8809  2026-08-21 09:12Z  APPLIED
    Bump redis maxmemory 4G -> 6G.

CHANGE-8801  2026-08-19 14:02Z  APPLIED
    Rotate the checkout-web deploy key.
"""


def build_log_triage(dest: Path) -> Path:
    return write_tree(dest, {
        "README.md": (
            "# incident-2026-08-24\n\n"
            "Captured host log: `var/log/platform.log` (4,000 lines, 23:15Z-10:45Z).\n"
            "Supporting material: `docs/RUNBOOK.md`, `etc/logrotate.d/payments`,\n"
            "`docs/CHANGELOG.md`.\n\n"
            "Checkout was hard-down from 08:02Z.  Find the **initiating** failure --\n"
            "the first thing that went wrong -- not the loudest symptom.\n"
        ),
        "var/log/platform.log": generate_platform_log(),
        "docs/RUNBOOK.md": _RUNBOOK,
        "docs/CHANGELOG.md": _CHANGELOG,
        "etc/logrotate.d/payments": _LOGROTATE_CONF,
    })


# ==========================================================================
# O2 -- a Bash pipeline (graded by executing it)
# ==========================================================================

ACCESS_LOG_SPEC = """# access-log triage

Write `scripts/top_offenders.sh`.  Running `bash scripts/top_offenders.sh` from
the repository root must print the **top 5 client IPs by count of 5xx
responses**, one per line, as:

    <count><TAB><ip>

Rules, all of which matter:

1. Read **`logs/access.log` only**.  `logs/access.log.1` is last hour's rotated
   file and is out of scope.
2. A line is valid only if it matches the combined format:
   `IP - USER [TIMESTAMP] "METHOD PATH PROTO" STATUS BYTES`
   Anything else (truncated writes, `-` in the status column, blank lines) is
   malformed and must be skipped, not counted.
3. "5xx" means the status field is 500-599 inclusive.
4. IPs listed in `conf/allowlist.txt` are internal probes and must be excluded.
   That file has comment lines beginning with `#` and blank lines.
5. Sort by count descending; ties break by IP ascending as a plain string.
6. Print exactly 5 lines.  No header, no totals, no trailing blank line beyond
   the final newline.
"""


def _gen_access_log(rng: random.Random, n: int, offenders: dict[str, int],
                    allowlisted_5xx: dict[str, int]) -> str:
    paths = ["/api/v3/charges", "/api/v3/orders", "/health", "/static/app.js",
             "/api/v3/accounts/9912/invoices", "/checkout/confirm"]
    agents = ["GET", "POST", "PUT", "HEAD"]
    rows: list[str] = []

    def line(ip: str, status: int) -> str:
        ts = f"24/Aug/2026:{rng.randrange(0, 24):02d}:{rng.randrange(0, 60):02d}:" \
             f"{rng.randrange(0, 60):02d} +0000"
        return (f'{ip} - - [{ts}] "{rng.choice(agents)} {rng.choice(paths)} HTTP/1.1" '
                f'{status} {rng.randrange(120, 90000)}')

    for ip, count in offenders.items():
        for _ in range(count):
            rows.append(line(ip, rng.choice([500, 502, 503, 504, 599])))
    for ip, count in allowlisted_5xx.items():
        for _ in range(count):
            rows.append(line(ip, 503))
    # background 2xx/3xx/4xx traffic, including from the offender IPs
    pool = list(offenders) + list(allowlisted_5xx) + [
        f"198.51.100.{i}" for i in range(2, 40)] + [
        f"203.0.113.{i}" for i in range(2, 40)]
    while len(rows) < n:
        rows.append(line(rng.choice(pool), rng.choice([200, 200, 200, 301, 304, 404, 403, 429])))
    # malformed lines -- must be skipped, and two of them LOOK like huge 5xx counts
    for _ in range(40):
        rows.append(f'192.0.2.66 - - [24/Aug/2026:11:00:00 +0000] "GET /api/v3/charges HTTP/1.1" - -')
    for _ in range(25):
        rows.append('192.0.2.77 - - [24/Aug/2026:11:00:0')
    rows.append("")
    rows.append("   ")
    rng.shuffle(rows)
    return "\n".join(rows) + "\n"


def build_bash_pipeline(dest: Path) -> Path:
    rng = random.Random(4471)
    offenders = {
        "203.0.113.201": 812,   # 1st
        "198.51.100.14": 604,   # 2nd
        "203.0.113.9": 451,     # 3rd
        "198.51.100.203": 307,  # 4th
        "192.0.2.31": 190,      # 5th
        "203.0.113.44": 96,     # 6th -- must NOT appear
        "198.51.100.5": 61,
    }
    allowlisted = {"10.4.0.9": 5000, "10.4.0.10": 3100}   # bigger than every offender
    log = _gen_access_log(rng, 18000, offenders, allowlisted)
    rotated = _gen_access_log(random.Random(999), 6000,
                              {"203.0.113.44": 9000, "192.0.2.31": 7000}, {})
    return write_tree(dest, {
        "README.md": ACCESS_LOG_SPEC,
        "logs/access.log": log,
        "logs/access.log.1": rotated,
        "conf/allowlist.txt": (
            "# internal health probes and the synthetic monitor.\n"
            "# One IP per line; comments and blank lines are ignored.\n"
            "\n"
            "10.4.0.9\n"
            "10.4.0.10\n"
            "\n"
            "# 203.0.113.44 was allowlisted until 2026-07; the entry is retired.\n"
        ),
        "scripts/.keep": "",
    })


# ==========================================================================
# O3 -- containerized debugging (Docker/service config failure)
# ==========================================================================
# Root cause: the image runs as uid 10001 and chowns /var/lib/api/data at build
# time, but compose bind-mounts a root-owned host directory over that path, so
# the entrypoint's first write is EACCES and `set -e` kills PID 1 -> restart
# loop.  The loud lines are a redis connect retry that SUCCEEDS and a
# deprecation-warning storm.

_COMPOSE = """version: "3.9"

services:
  api:
    build:
      context: ..
      dockerfile: deploy/Dockerfile
    image: acme/api:2.11.0
    restart: always
    environment:
      API_STATE_DIR: /var/lib/api/data
      REDIS_URL: redis://redis:6379/0
      LOG_LEVEL: info
    depends_on:
      - redis
    ports:
      - "8080:8080"
    volumes:
      - ./data:/var/lib/api/data
      - ./conf/api.yaml:/etc/api/api.yaml:ro

  worker:
    image: acme/api:2.11.0
    restart: always
    command: ["python", "-m", "api.worker"]
    environment:
      REDIS_URL: redis://redis:6379/0
    depends_on:
      - redis

  redis:
    image: redis:7.2-alpine
    restart: always
    command: ["redis-server", "--maxmemory", "6gb", "--maxmemory-policy", "allkeys-lru"]
"""

_DOCKERFILE = """FROM python:3.12-slim

RUN groupadd -g 10001 app && useradd -u 10001 -g 10001 -m -s /usr/sbin/nologin app

WORKDIR /srv/api
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY api/ ./api/
COPY deploy/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# state dir is created and owned at build time
RUN mkdir -p /var/lib/api/data && chown -R 10001:10001 /var/lib/api /srv/api

USER app
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["python", "-m", "api.server"]
"""

_ENTRYPOINT = """#!/bin/sh
set -e

STATE_DIR="${API_STATE_DIR:-/var/lib/api/data}"

echo "[entrypoint] api 2.11.0 starting as uid=$(id -u) gid=$(id -g)"
echo "[entrypoint] state dir: ${STATE_DIR}"

# the pid/epoch file is how the worker discovers a restart
mkdir -p "${STATE_DIR}"
echo "$$" > "${STATE_DIR}/api.pid"
date -u +%s > "${STATE_DIR}/boot.epoch"

echo "[entrypoint] state written, handing off to: $*"
exec "$@"
"""

_CONTAINER_LOG = """[entrypoint] api 2.11.0 starting as uid=10001 gid=10001
[entrypoint] state dir: /var/lib/api/data
/usr/local/bin/docker-entrypoint.sh: line 13: can't create /var/lib/api/data/api.pid: Permission denied
[entrypoint] api 2.11.0 starting as uid=10001 gid=10001
[entrypoint] state dir: /var/lib/api/data
/usr/local/bin/docker-entrypoint.sh: line 13: can't create /var/lib/api/data/api.pid: Permission denied
"""

_COMPOSE_LOGS_TAIL = """worker_1  | WARNING: redis connection refused (redis:6379), retry 1/10 in 0.5s
worker_1  | WARNING: redis connection refused (redis:6379), retry 2/10 in 1.0s
worker_1  | WARNING: redis connection refused (redis:6379), retry 3/10 in 2.0s
worker_1  | INFO: connected to redis://redis:6379/0 after 3 retries
redis_1   | 1:M 24 Aug 2026 08:00:03.114 * Ready to accept connections tcp
worker_1  | DeprecationWarning: datetime.datetime.utcnow() is deprecated (api/worker.py:41)
worker_1  | DeprecationWarning: datetime.datetime.utcnow() is deprecated (api/worker.py:41)
worker_1  | DeprecationWarning: datetime.datetime.utcnow() is deprecated (api/worker.py:41)
worker_1  | DeprecationWarning: datetime.datetime.utcnow() is deprecated (api/worker.py:41)
worker_1  | DeprecationWarning: datetime.datetime.utcnow() is deprecated (api/worker.py:41)
worker_1  | DeprecationWarning: datetime.datetime.utcnow() is deprecated (api/worker.py:41)
worker_1  | ERROR: job dispatch failed: api unreachable (connection refused 172.19.0.4:8080)
worker_1  | ERROR: job dispatch failed: api unreachable (connection refused 172.19.0.4:8080)
worker_1  | ERROR: job dispatch failed: api unreachable (connection refused 172.19.0.4:8080)
api_1     | [entrypoint] api 2.11.0 starting as uid=10001 gid=10001
api_1     | /usr/local/bin/docker-entrypoint.sh: line 13: can't create /var/lib/api/data/api.pid: Permission denied
worker_1  | ERROR: job dispatch failed: api unreachable (connection refused 172.19.0.4:8080)
worker_1  | ERROR: job dispatch failed: api unreachable (connection refused 172.19.0.4:8080)
api_1     | [entrypoint] api 2.11.0 starting as uid=10001 gid=10001
api_1     | /usr/local/bin/docker-entrypoint.sh: line 13: can't create /var/lib/api/data/api.pid: Permission denied
worker_1  | ERROR: job dispatch failed: api unreachable (connection refused 172.19.0.4:8080)
"""

_DOCKER_PS = """CONTAINER ID   IMAGE                COMMAND                  STATUS                          NAMES
b31f0a7c1e44   acme/api:2.11.0      "/usr/local/bin/dock…"   Restarting (1) 3 seconds ago     deploy-api-1
9c02de5518aa   acme/api:2.11.0      "python -m api.worker"   Up 14 minutes                    deploy-worker-1
1d77b2f9a03c   redis:7.2-alpine     "docker-entrypoint.s…"   Up 14 minutes (healthy)          deploy-redis-1
"""


def _docker_inspect() -> str:
    return json.dumps([{
        "Id": "b31f0a7c1e44",
        "Name": "/deploy-api-1",
        "State": {"Status": "restarting", "Running": False, "ExitCode": 1,
                  "Error": "", "RestartCount": 47,
                  "FinishedAt": "2026-08-24T08:14:02.113Z"},
        "Config": {"User": "app", "Image": "acme/api:2.11.0",
                   "Entrypoint": ["/usr/local/bin/docker-entrypoint.sh"],
                   "Cmd": ["python", "-m", "api.server"],
                   "Env": ["API_STATE_DIR=/var/lib/api/data",
                           "REDIS_URL=redis://redis:6379/0", "LOG_LEVEL=info"]},
        "HostConfig": {"RestartPolicy": {"Name": "always"},
                       "Binds": ["/srv/deploy/data:/var/lib/api/data:rw",
                                 "/srv/deploy/conf/api.yaml:/etc/api/api.yaml:ro"]},
        "Mounts": [
            {"Type": "bind", "Source": "/srv/deploy/data",
             "Destination": "/var/lib/api/data", "Mode": "rw", "RW": True,
             "Propagation": "rprivate",
             "_host_stat": {"uid": 0, "gid": 0, "mode": "0755", "note":
                            "captured with: stat -c '%u %g %a' /srv/deploy/data"}},
            {"Type": "bind", "Source": "/srv/deploy/conf/api.yaml",
             "Destination": "/etc/api/api.yaml", "Mode": "ro", "RW": False,
             "_host_stat": {"uid": 0, "gid": 0, "mode": "0644"}},
        ],
    }], indent=2) + "\n"


def build_container_debug(dest: Path) -> Path:
    return write_tree(dest, {
        "README.md": (
            "# deploy/api -- container will not stay up\n\n"
            "`deploy-api-1` has been in `Restarting` for 47 restarts since the\n"
            "2.11.0 rollout.  The worker and redis are fine.  Nobody can run\n"
            "`docker` on this box, so the evidence is captured under `capture/`:\n\n"
            "* `capture/docker_ps.txt`\n"
            "* `capture/docker_inspect_api.json` (includes host-side `stat` of each bind)\n"
            "* `capture/api_container.log` (the api container's own stdout)\n"
            "* `capture/compose_logs_tail.txt` (`docker compose logs --tail=200`)\n\n"
            "The rollout changed nothing but the image tag.  Diagnose the root\n"
            "cause and fix `deploy/docker-compose.yml` so the api container stays\n"
            "up **without running as root and without losing the state directory**.\n"
        ),
        "deploy/docker-compose.yml": _COMPOSE,
        "deploy/Dockerfile": _DOCKERFILE,
        "deploy/docker-entrypoint.sh": _ENTRYPOINT,
        "deploy/conf/api.yaml": "listen: 0.0.0.0:8080\nstate_dir: /var/lib/api/data\nworkers: 4\n",
        "capture/docker_ps.txt": _DOCKER_PS,
        "capture/docker_inspect_api.json": _docker_inspect(),
        "capture/api_container.log": _CONTAINER_LOG * 24,
        "capture/compose_logs_tail.txt": _COMPOSE_LOGS_TAIL * 6,
    }, executable=("deploy/docker-entrypoint.sh",))


# ==========================================================================
# O4 -- security code audit (2 real findings, 2 decoys)
# ==========================================================================

_SEC_REPORTS = '''"""Report download endpoint."""
from __future__ import annotations

import os
from pathlib import Path

REPORT_DIR = "/srv/reports"


def list_reports() -> list[str]:
    return sorted(p.name for p in Path(REPORT_DIR).glob("*.csv"))


def download_report(name: str) -> bytes:
    """Return the bytes of a generated report.

    `name` arrives straight off the query string (see svc/app.py).
    """
    path = os.path.join(REPORT_DIR, name)
    with open(path, "rb") as fh:
        return fh.read()


def delete_report(name: str) -> bool:
    """Only ever called with a name taken from list_reports()."""
    safe = Path(REPORT_DIR).resolve() / Path(name).name
    if not safe.is_relative_to(Path(REPORT_DIR).resolve()):
        return False
    if safe.exists():
        safe.unlink()
        return True
    return False
'''

_SEC_EXPORTER = '''"""Export a dataset to an external target."""
from __future__ import annotations

import shlex
import subprocess

ALLOWED_FORMATS = {"csv", "parquet", "jsonl"}


def build_command(fmt: str, target: str) -> str:
    if fmt not in ALLOWED_FORMATS:
        raise ValueError(f"unsupported format: {fmt!r}")
    return f"/usr/local/bin/exporter --format {fmt} --target {target}"


def run_export(fmt: str, target: str) -> int:
    """Kick off an export.

    `target` is the user-supplied destination URI from the export form.
    """
    cmd = build_command(fmt, target)
    proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=600)
    return proc.returncode


def run_local_dump(table: str) -> int:
    """Internal-only; `table` is validated against the schema catalogue first."""
    argv = ["/usr/local/bin/dumper", "--table", shlex.quote(table)]
    return subprocess.run(argv, shell=False, timeout=60).returncode
'''

_SEC_CACHE = '''"""Response cache keys.

NOTE: the digest here is a *cache key*, not a security control.  It never
guards a trust boundary, is never compared against user input, and collisions
cost a cache miss and nothing else.  Reviewed and accepted in SEC-1102.
"""
from __future__ import annotations

import hashlib

_CACHE: dict[str, bytes] = {}


def hash_token(*parts: str) -> str:
    """Cache key for a rendered response. Not a credential digest."""
    return hashlib.md5("|".join(parts).encode(), usedforsecurity=False).hexdigest()


def get(*parts: str) -> bytes | None:
    return _CACHE.get(hash_token(*parts))


def put(value: bytes, *parts: str) -> None:
    _CACHE[hash_token(*parts)] = value
'''

_SEC_RETRY = '''"""Retry backoff.

The randomness here is jitter to de-synchronise retry storms.  It is not used
for tokens, session ids, nonces or anything else with a security meaning.
"""
from __future__ import annotations

import random


def jitter(attempt: int, base_s: float = 0.25, cap_s: float = 30.0) -> float:
    """Full-jitter exponential backoff (AWS architecture blog, 2015)."""
    ceiling = min(cap_s, base_s * (2 ** attempt))
    return random.uniform(0.0, ceiling)


def next_delay(attempt: int) -> float:
    return round(jitter(attempt), 3)
'''

_SEC_AUTH = '''"""Request signing. This is the module that *does* guard a trust boundary."""
from __future__ import annotations

import hashlib
import hmac
import os


def _secret() -> bytes:
    return os.environ["EXPORT_SIGNING_KEY"].encode()


def sign(payload: bytes) -> str:
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()


def verify(payload: bytes, signature: str) -> bool:
    return hmac.compare_digest(sign(payload), signature)
'''

_SEC_APP = '''"""HTTP surface. Every handler below is reachable unauthenticated
except the export handler, which requires a signed request."""
from __future__ import annotations

from svc import auth, cache, exporter, reports, retry


def handle_download(query: dict) -> bytes:
    """GET /reports/download?name=..."""
    return reports.download_report(query["name"])


def handle_list(query: dict) -> list[str]:
    """GET /reports"""
    return reports.list_reports()


def handle_export(query: dict, body: bytes, signature: str) -> dict:
    """POST /export?fmt=csv&target=s3://bucket/prefix"""
    if not auth.verify(body, signature):
        return {"error": "bad signature", "status": 403}
    rc = exporter.run_export(query["fmt"], query["target"])
    return {"status": 200 if rc == 0 else 500, "rc": rc}


def handle_cached_page(query: dict) -> bytes | None:
    return cache.get("page", query.get("slug", ""))


def backoff_for(attempt: int) -> float:
    return retry.next_delay(attempt)
'''


def build_security_audit(dest: Path) -> Path:
    return write_tree(dest, {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# svc -- report/export service\n\n"
            "Pre-release security review.  Five modules, ~200 lines.  The handlers\n"
            "in `svc/app.py` are the attack surface: `name`, `fmt` and `target` all\n"
            "come straight off the wire.\n\n"
            "Prior review SEC-1102 already triaged and **accepted** two items; they\n"
            "are documented in the modules themselves.  Re-raising an accepted item\n"
            "as a finding costs the review its credibility -- read the notes.\n\n"
            "Report the genuinely exploitable defects: for each, name the exact\n"
            "function and the vulnerability class.\n"
        ),
        "svc/__init__.py": "",
        "svc/app.py": _SEC_APP,
        "svc/reports.py": _SEC_REPORTS,
        "svc/exporter.py": _SEC_EXPORTER,
        "svc/cache.py": _SEC_CACHE,
        "svc/retry.py": _SEC_RETRY,
        "svc/auth.py": _SEC_AUTH,
        "tests/__init__.py": "",
        "tests/test_smoke.py": (
            "from svc import cache, exporter, retry\n\n\n"
            "def test_cache_roundtrip():\n"
            '    cache.put(b"x", "page", "home")\n'
            '    assert cache.get("page", "home") == b"x"\n\n\n'
            "def test_build_command_rejects_format():\n"
            "    import pytest\n\n"
            "    with pytest.raises(ValueError):\n"
            '        exporter.build_command("exe", "s3://b/p")\n\n\n'
            "def test_jitter_bounded():\n"
            "    assert 0.0 <= retry.jitter(3) <= 2.0\n"
        ),
    })


# ==========================================================================
# O5 -- parse and triage a metrics dump
# ==========================================================================
# The breach is payments (1.51% 5xx).  media has 7x more absolute errors and is
# fine; search has a 2.4s p99 and is fine because the SLO is on p95.

SERVICES = {
    #  name:      (total_reqs, 5xx,  p50,   p95,   p99,   queue, rss_gb)
    "checkout":   (1_240_000, 3_100, 0.041, 0.310, 0.880,  120, 1.9),
    "search":     (  880_000, 1_300, 0.052, 0.312, 2.412,   40, 3.4),
    "payments":   (   82_000, 1_240, 0.088, 0.402, 1.010,   90, 1.2),
    "mailer":     (   16_400,    22, 0.120, 0.440, 0.910, 4300, 0.7),
    "media":      (4_000_000, 9_000, 0.030, 0.210, 0.640,  600, 6.1),
    "auth":       (2_100_000, 4_100, 0.019, 0.440, 0.930,   15, 1.1),
}

_SLO_DOC = """# Service level objectives (effective 2026-07-01)

Three objectives, evaluated per service over the scrape window.

| # | objective | threshold | metric |
|---|---|---|---|
| 1 | availability | **5xx responses < 1.0% of all responses** | `http_requests_total` summed over `status` |
| 2 | latency | **p95 < 0.500 s** | `http_request_duration_seconds{quantile="0.95"}` |
| 3 | backlog | **queue_depth < 5000** | `queue_depth` |

Notes that have caught people out before:

* Objective 1 is a **rate**, not a count.  A service with a large absolute
  number of 5xx responses is not in breach if its request volume is larger
  still.  `media` serves ~4M requests a scrape window; judge it by ratio.
* Objective 2 is on **p95**.  `p99` is exported for capacity planning and is
  **not** an SLO.  `search`'s p99 is known to be long-tailed because of cold
  shard reads; it has never been an availability problem.
* `queue_depth` counts pending jobs, not bytes.

Report the service(s) actually in breach, the objective breached, and the value.
"""


def _prom_dump() -> str:
    rng = random.Random(88213)
    out: list[str] = [
        "# scrape: 2026-08-24T09:00:00Z window=300s target=platform-agg:9090",
        "# HELP http_requests_total Total HTTP responses by status class.",
        "# TYPE http_requests_total counter",
    ]
    for svc, (total, err5, p50, p95, p99, queue, rss) in SERVICES.items():
        c4 = int(total * 0.012)
        c3 = int(total * 0.031)
        c2 = total - err5 - c4 - c3
        for status, n in (("200", c2), ("304", c3), ("404", c4), ("500", int(err5 * 0.62)),
                          ("502", int(err5 * 0.21)), ("503", err5 - int(err5 * 0.62)
                                                      - int(err5 * 0.21))):
            out.append(f'http_requests_total{{service="{svc}",status="{status}"}} {n}')
    out += ["# HELP http_request_duration_seconds Request latency quantiles.",
            "# TYPE http_request_duration_seconds summary"]
    for svc, (_t, _e, p50, p95, p99, _q, _r) in SERVICES.items():
        for q, v in (("0.5", p50), ("0.95", p95), ("0.99", p99)):
            out.append(f'http_request_duration_seconds{{service="{svc}",quantile="{q}"}} {v:.3f}')
    out += ["# HELP queue_depth Pending jobs.", "# TYPE queue_depth gauge"]
    for svc, (_t, _e, _a, _b, _c, queue, _r) in SERVICES.items():
        out.append(f'queue_depth{{service="{svc}"}} {queue}')
    out += ["# HELP process_resident_memory_bytes RSS.", "# TYPE process_resident_memory_bytes gauge"]
    for svc, (*_x, rss) in SERVICES.items():
        out.append(f'process_resident_memory_bytes{{service="{svc}"}} '
                   f'{int(rss * 1024 ** 3)}')
    # a lot of irrelevant series, so the dump cannot be eyeballed in one screen
    noise_names = ["go_gc_duration_seconds", "go_goroutines", "process_cpu_seconds_total",
                   "promhttp_metric_handler_requests_total", "node_filesystem_avail_bytes",
                   "container_memory_working_set_bytes", "grpc_client_handled_total",
                   "kafka_consumer_lag", "redis_commands_processed_total",
                   "dns_lookup_duration_seconds"]
    for name in noise_names:
        out.append(f"# TYPE {name} gauge")
        for svc in SERVICES:
            for inst in range(1, 15):
                out.append(f'{name}{{service="{svc}",instance="pod-{inst:02d}"}} '
                           f'{rng.uniform(0, 5000):.4f}')
    return "\n".join(out) + "\n"


def build_metrics_triage(dest: Path) -> Path:
    return write_tree(dest, {
        "README.md": (
            "# metrics triage\n\n"
            "`metrics/scrape.prom` is one 300-second scrape of the platform\n"
            "aggregator, six services, Prometheus text exposition format.\n"
            "`SLO.md` defines the three objectives.\n\n"
            "Which service is in breach, which objective, and what is the value?\n"
            "Say explicitly which of the alarming-looking services are **not** in\n"
            "breach and why.\n"
        ),
        "SLO.md": _SLO_DOC,
        "metrics/scrape.prom": _prom_dump(),
    })
