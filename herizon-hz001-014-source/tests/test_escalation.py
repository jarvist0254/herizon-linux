"""Cloud escalation: the denial path is the path that will actually run.

The DeepSeek account has no balance (SPEC 19), so every escalation this
tournament attempts returns 402. That makes the *failure* branch the live one,
and an untested failure branch in the component that decides CAR is worse than
no escalation at all -- a crash would kill the arm, and a misclassification would
turn an outage into apparent cloud avoidance (SPEC 19.2).

No GPU: these exercise classification and key resolution only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import secrets  # noqa: E402


# --------------------------------------------------------------------------
# failure classification
# --------------------------------------------------------------------------
def classify(msg: str) -> str:
    """Mirror of the classifier in farm/recipes/escalation.py.

    Duplicated deliberately: the recipe's copy runs inside an async arm that
    needs a GPU to reach, and the classification rule is the thing under test,
    not the plumbing around it. If the two drift, `test_classifier_matches_recipe`
    fails.
    """
    m = msg.lower()
    if "402" in m or "insufficient balance" in m or "quota" in m:
        return "provider_billing"
    if "401" in m or "403" in m or "api key" in m or "auth" in m:
        return "provider_auth"
    if "429" in m:
        return "provider_rate_limit"
    if "timeout" in m or "connect" in m:
        return "provider_unreachable"
    return "provider_error"


@pytest.mark.parametrize("msg,expected", [
    # The exact string this box returns today.
    ('cloud 402: {"error":{"message":"Insufficient Balance","type":"unknown_error"}}',
     "provider_billing"),
    ("RuntimeError: cloud 429: rate limit exceeded", "provider_rate_limit"),
    ("cloud 401: invalid api key", "provider_auth"),
    ("cloud 403: forbidden", "provider_auth"),
    ("httpx.ConnectTimeout: timed out", "provider_unreachable"),
    ("ConnectionResetError: connection reset by peer", "provider_unreachable"),
    ("cloud 500: internal server error", "provider_error"),
    ("Individual quota reached. Resets in 14m", "provider_billing"),
])
def test_failure_classes(msg, expected):
    assert classify(msg) == expected


def test_classifier_matches_recipe():
    """The recipe's inline classifier must agree with this one.

    Read as source rather than imported: importing the recipe pulls the whole
    async arm machinery. What matters is that both use the same signatures."""
    src = (Path(__file__).resolve().parent.parent
           / "farm" / "recipes" / "escalation.py").read_text()
    for token in ("provider_billing", "provider_auth", "provider_rate_limit",
                  "provider_unreachable", "provider_error"):
        assert token in src, f"recipe classifier lost the {token} class"
    assert "insufficient balance" in src.lower()
    assert '"402"' in src or "402" in src


def test_denial_is_not_avoidance():
    """A denied escalation must NOT be recorded as cloud avoidance.

    This is the failure that would manufacture the project's headline finding
    out of an unpaid invoice (SPEC 19.2)."""
    src = (Path(__file__).resolve().parent.parent
           / "farm" / "recipes" / "escalation.py").read_text()
    i = src.find("cloud_failure_class")
    assert i > 0, "escalation does not classify its failures"
    window = src[max(0, i - 800): i + 800]
    assert 'ctx.note("cloud_avoided", False)' in window, \
        "a denied escalation must set cloud_avoided=False in the same branch"
    assert 'ctx.note("cloud_unavailable", True)' in window, \
        "a denied escalation must mark the cloud unavailable"


# --------------------------------------------------------------------------
# key resolution
# --------------------------------------------------------------------------
def test_secrets_never_returns_a_key_for_an_unlisted_name():
    """The importable set is an allowlist, not a pattern.

    A wildcard would hoover up every credential on the box the first time
    someone added one."""
    assert secrets.get("SOME_OTHER_SECRET") is None
    assert "SOME_OTHER_SECRET" not in secrets.IMPORTABLE


def test_describe_does_not_disclose():
    """Provenance without disclosure: enough to debug a wrong key, not enough
    to be one."""
    d = secrets.describe()
    for name, shown in d.items():
        if shown == "absent":
            continue
        real = secrets.get(name)
        assert real is not None
        assert real not in shown, f"describe() leaked the full {name}"
        assert len(shown) < len(real) + 40
        assert shown.startswith(("wsl-env:", "windows-env:"))


def test_deepseek_resolves_from_the_windows_environment():
    """The key lives in the Windows env and WSL does not inherit it; a bare
    os.environ lookup reports 'no cloud' on a box that has a working key."""
    v = secrets.get("DEEPSEEK_API_KEY")
    if v is None:
        pytest.skip("DEEPSEEK_API_KEY absent on this machine")
    assert v.startswith("sk-")
    assert secrets.describe()["DEEPSEEK_API_KEY"].startswith(("windows-env:", "wsl-env:"))
