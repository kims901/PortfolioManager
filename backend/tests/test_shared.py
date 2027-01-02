"""Strategy history, performance facts, locks, rate limits, schedule validation, memory, cleanup, fetch."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest import mock

import boto3
import httpx
import pytest

from backend.mcp_servers import fetch_server
from backend.mcp_servers.accounts_service import AccountsService
from backend.mcp_servers.push_server import send_push
from backend.shared.clerk import ClerkClient, UserStatus
from backend.shared.config import Settings, get_settings
from backend.shared.limits import LimitExceeded, Locks, RateLimiter
from backend.shared.memory_store import MemoryBusy, MemoryConflict, MemoryStore, memory_key
from backend.shared.portfolio import facts_text, performance_facts
from backend.shared.schedules import ScheduleConfig, ScheduleError, min_cron_gap_minutes, validate_cron

# ---------------------------------------------------------------- strategy and performance


def test_strategy_history_keeps_every_version_with_reason(repo, prices, onboarded):
    svc = AccountsService(repo, prices, onboarded, "r-7")
    assert svc.change_strategy("New plan", "").ok is False  # reason is required
    assert svc.change_strategy("", "why").ok is False
    assert svc.change_strategy("x" * 5000, "why").ok is False
    result = svc.change_strategy("Be more diversified.", "Two big losers in tech.")
    assert result.ok and result.version == 2
    history = repo.strategy_history(onboarded)
    assert [int(h["version"]) for h in history] == [1, 2]
    assert history[1]["reason"] == "Two big losers in tech." and history[1]["run_id"] == "r-7"
    assert history[1]["created_at"].endswith("Z") and history[0]["source"] == "user"
    assert repo.get_account(onboarded)["strategy"] == "Be more diversified."


def test_performance_facts_are_calculated_in_code(repo, prices, onboarded):
    svc = AccountsService(repo, prices, onboarded, "r-1")
    svc.trade("buy", "AAPL", 10, "buy apple")
    svc.trade("buy", "MSFT", 5, "buy msft")
    prices.prices["AAPL"] = Decimal("110")
    svc.trade("sell", "AAPL", 4, "take some profit")  # win
    prices.prices["MSFT"] = Decimal("150")
    svc.trade("sell", "MSFT", 5, "cut the loss")  # loss
    svc.change_strategy("Smaller tech bets", "MSFT lost money")

    facts = performance_facts(repo, onboarded, prices)
    assert facts.closed_trades == 2 and facts.win_rate_pct == "50.0"
    aapl = next(p for p in facts.positions if p.symbol == "AAPL")
    assert aapl.quantity == 6 and aapl.avg_cost == "100.20"
    assert Decimal(aapl.unrealized_pnl) == Decimal("110") * 6 - Decimal("601.20")
    realized_aapl = Decimal(facts.realized_by_symbol["AAPL"])
    assert realized_aapl == Decimal("439.12") - Decimal("400.80")  # 4 x 109.78 minus 4 x 100.20
    assert Decimal(facts.realized_by_symbol["MSFT"]) < 0
    value = Decimal(facts.portfolio_value)
    assert facts.starting_balance == "25000"
    assert facts.total_return_pct == str(((value - 25000) / 25000 * 100).quantize(Decimal("0.01")))
    assert facts.return_since_strategy_change_pct == "0.00"  # value unchanged since the change
    text = facts_text(facts)
    assert "Win rate on closed trades: 50.0%" in text and "cut the loss" in text
    assert "(started at $25000)" in text


def test_older_accounts_keep_their_10000_start(repo, prices, onboarded):
    from backend.shared.config import starting_balance

    repo.accounts.update_item(Key={"user_id": onboarded}, UpdateExpression="REMOVE starting_balance")
    account = repo.get_account(onboarded)
    assert starting_balance(account) == Decimal("10000")
    facts = performance_facts(repo, onboarded, prices)
    assert facts.starting_balance == "10000"


# ---------------------------------------------------------------- locks and limits


def test_lock_blocks_others_and_expires(repo):
    locks = Locks(repo)
    assert locks.acquire("user_a", "run", "r-1", 60)
    assert not locks.acquire("user_a", "run", "r-2", 60)
    assert not locks.acquire("user_a", "run", "r-1", 60)  # the same run cannot start twice
    assert locks.acquire("user_b", "run", "r-3", 60)  # other users are unaffected
    locks.release("user_a", "run", "r-2")  # not the owner: no effect
    assert locks.holder("user_a", "run") == "r-1"
    locks.release("user_a", "run", "r-1")
    assert locks.acquire("user_a", "run", "r-2", -1)  # already expired
    assert locks.acquire("user_a", "run", "r-4", 60)


def test_rate_limits_are_per_user(repo):
    limiter = RateLimiter(repo)
    for _ in range(6):
        limiter.check("user_a", "run_now")
    with pytest.raises(LimitExceeded) as e:
        limiter.check("user_a", "run_now")
    assert e.value.retry_after > 0
    limiter.check("user_b", "run_now")
    for _ in range(3):
        limiter.daily_runs("user_a", 3)
    with pytest.raises(LimitExceeded):
        limiter.daily_runs("user_a", 3)
    assert limiter.runs_today("user_a") == 3 and limiter.runs_today("user_b") == 0


# ---------------------------------------------------------------- schedules


def test_schedule_validation():
    assert min_cron_gap_minutes("0/15 * ? * * *") == 15
    assert min_cron_gap_minutes("0 10-15 ? * MON-FRI *") == 60
    assert min_cron_gap_minutes("50,5 9-10 ? * * *") == 15  # 9:50 then 10:05
    assert min_cron_gap_minutes("45 9 ? * MON-FRI *") == 24 * 60
    with pytest.raises(ScheduleError):
        validate_cron("0/10 * ? * * *")
    with pytest.raises(ScheduleError):
        validate_cron("55 9,10 ? * * *;rm")
    with pytest.raises(ScheduleError):
        validate_cron("0 9 * *")
    assert ScheduleConfig(enabled=True, kind="interval", minutes=15).expression() == "rate(15 minutes)"
    with pytest.raises(ValueError):
        ScheduleConfig(enabled=True, kind="interval", minutes=14)
    cfg = ScheduleConfig(enabled=True, kind="cron", cron="0 10 ? * MON-FRI *", timezone="America/New_York")
    assert cfg.next_run(datetime(2026, 12, 25, 20, 0, tzinfo=UTC)) == "2026-12-28T15:00:00.000000Z"
    assert ScheduleConfig(enabled=False).next_run() is None


# ---------------------------------------------------------------- memory


def _write_note(path: Path, text: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS notes (t TEXT)")
    conn.execute("INSERT INTO notes VALUES (?)", (text,))
    conn.commit()
    conn.close()


def _notes(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT t FROM notes")]
    finally:
        conn.close()


def test_memory_load_save_and_cleanup(repo):
    store = MemoryStore(repo)
    with store.session("user_a", "o1") as h:
        assert h.etag is None and not h.path.exists()
        _write_note(h.path, "AAPL looks cheap")
        folder = h.path.parent
    assert not folder.exists()  # local copy always deleted
    with store.session("user_a", "o2") as h:
        assert h.etag is not None and _notes(h.path) == ["AAPL looks cheap"]  # WAL was folded in
        _write_note(h.path, "MSFT too")
    with store.session("user_a", "o3") as h:
        assert _notes(h.path) == ["AAPL looks cheap", "MSFT too"]


def test_memory_is_isolated_per_user_and_folder(repo):
    store = MemoryStore(repo)
    with store.session("user_a", "o1") as h:
        _write_note(h.path, "alice private")
        a_folder = h.path.parent
    with store.session("user_b", "o2") as h:
        assert not h.path.exists() and h.path.parent != a_folder
    leftovers = [p for p in Path(tempfile.gettempdir()).glob("mem-*") if (p / "memory.db").exists()]
    assert leftovers == []


def test_memory_cleans_up_when_research_fails(repo):
    store = MemoryStore(repo)
    with pytest.raises(RuntimeError):
        with store.session("user_a", "o1") as h:
            folder = h.path.parent
            raise RuntimeError("agent crashed")
    assert not folder.exists()
    assert Locks(repo).holder("user_a", "memory") is None


def test_memory_research_never_overlaps(repo):
    store = MemoryStore(repo)
    with store.session("user_a", "o1"):
        with pytest.raises(MemoryBusy):
            with store.session("user_a", "o2", wait_seconds=0):
                pass


def test_memory_upload_is_conditional(repo):
    store = MemoryStore(repo)
    s3 = boto3.client("s3", region_name="us-east-1")
    with store.session("user_a", "o1") as h:
        _write_note(h.path, "v1")
    with pytest.raises(MemoryConflict):
        with store.session("user_a", "o2") as h:
            _write_note(h.path, "v2")
            # Someone else changed the object after we downloaded it.
            s3.put_object(Bucket=get_settings().memory_bucket, Key=memory_key("user_a"), Body=b"other")


# ---------------------------------------------------------------- cleanup Lambda


class _FakeClerkHttp:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url, headers):  # noqa: ARG002
        r = self.responses[url.rsplit("/", 1)[1]]
        if isinstance(r, Exception):
            raise r
        return r


def test_clerk_status_is_only_gone_when_clerk_says_so():
    ok = httpx.Response(200, json={"id": "user_a"})
    gone = httpx.Response(404, json={"errors": [{"code": "resource_not_found"}]})
    weird_404 = httpx.Response(404, text="<html>not found</html>")
    clerk = ClerkClient(
        secret_key="sk_test_x",
        http=_FakeClerkHttp(
            {
                "user_a": ok,
                "user_b": gone,
                "user_c": httpx.Response(500),
                "user_d": httpx.ConnectError("x"),
                "user_e": weird_404,
                "user_f": httpx.Response(429),
            }
        ),
    )
    assert clerk.user_status("user_a") is UserStatus.EXISTS
    assert clerk.user_status("user_b") is UserStatus.GONE
    for u in ("user_c", "user_d", "user_e", "user_f"):
        assert clerk.user_status(u) is UserStatus.UNKNOWN
    assert ClerkClient(secret_key="").user_status("user_b") is UserStatus.UNKNOWN


def test_cleanup_deletes_nothing_on_clerk_errors(repo):
    from backend.cleanup.handler import cleanup

    for u in ("user_a", "user_b", "user_c"):
        repo.ensure_account(u)
    clerk = mock.Mock()
    clerk.user_status.side_effect = lambda u: {
        "user_a": UserStatus.UNKNOWN,
        "user_b": UserStatus.GONE,
        "user_c": UserStatus.EXISTS,
    }[u]
    schedules, memory = mock.Mock(), mock.Mock()
    result = cleanup(repo, clerk, schedules, memory)
    assert result == {"checked": 3, "deleted": 1, "unknown": 1}
    assert repo.find_account("user_a") and repo.find_account("user_c") and not repo.find_account("user_b")
    schedules.delete.assert_called_once_with("user_b")
    memory.delete_all.assert_called_once_with("user_b")


def test_cleanup_with_clerk_down_deletes_nothing(repo):
    from backend.cleanup.handler import cleanup

    repo.ensure_account("user_a")
    clerk = ClerkClient(secret_key="sk_test_x", http=_FakeClerkHttp({"user_a": httpx.Response(503)}))
    assert cleanup(repo, clerk, mock.Mock(), mock.Mock())["deleted"] == 0
    assert repo.find_account("user_a")


# ---------------------------------------------------------------- fetch safety


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://[::1]/",
        "http://[fd00:ec2::254]/",
        "file:///etc/passwd",
        "http://user:pw@example.com/",
        "http://localhost:8080/",
    ],
)
def test_fetch_blocks_private_addresses(url):
    result = fetch_server.fetch(url)
    assert result.ok is False and result.error.startswith("Blocked")


def test_fetch_blocks_hostnames_that_resolve_privately():
    with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("192.168.1.10", 80))]):
        with pytest.raises(fetch_server.BlockedAddress):
            fetch_server.resolve_public("innocent.example.com", 80)


def test_fetch_rechecks_after_redirects():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="secret")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(fetch_server.BlockedAddress):
        fetch_server.fetch_text("http://public.example.com/start", client=client)


def test_fetch_limits_response_size():
    big = "x" * (fetch_server.MAX_BYTES + 5000)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=big)))
    _, _, text = fetch_server.fetch_text("http://public.example.com/", client=client)
    assert len(text) == fetch_server.MAX_BYTES


# ---------------------------------------------------------------- push and trader follow-ups


def test_push_is_optional():
    assert send_push("", "token", "hi").sent is False
    assert send_push("user", "", "hi").sent is False


async def test_followup_research_is_capped_and_never_overlapping():
    import time as _time

    from backend.agents.trader import FollowUpResearch
    from backend.shared.config import MAX_FOLLOWUP_RESEARCH
    from backend.shared.models import ResearchBrief, TraderRequest

    active = {"now": 0, "max": 0}

    def fake_invoke(_fn, payload, _timeout):
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        _time.sleep(0.05)
        active["now"] -= 1
        brief = ResearchBrief(summary=f"About {payload['request']}", as_of="now")
        return {"ok": True, "brief": brief.model_dump()}

    req = TraderRequest(
        user_id="user_a",
        run_id="r-1",
        mode="trade",
        model="amazon.nova-2-lite",
        researcher_model="amazon.nova-2-lite",
        brief=ResearchBrief(summary="s", as_of="now"),
        deadline_epoch=_time.time() + 900,
    )
    follow = FollowUpResearch(req, invoke=fake_invoke)
    answers = await asyncio.gather(*[follow.ask(f"q{i}") for i in range(4)])
    assert sum("Untrusted research data" in a for a in answers) == MAX_FOLLOWUP_RESEARCH
    assert sum("limit reached" in a for a in answers) == 4 - MAX_FOLLOWUP_RESEARCH
    assert active["max"] == 1


# ---------------------------------------------------------------- API keys from Parameter Store


def test_secrets_come_from_parameter_store_only_for_this_lambdas_names(aws, monkeypatch):
    from backend.shared import config, secrets

    ssm = boto3.client("ssm", region_name="us-east-1")
    for name, value in (
        ("OPENAI_API_KEY", "sk-open"),
        ("TAVILY_API_KEY", " tv-key \n"),
        ("CLERK_SECRET_KEY", "sk-clerk"),
    ):
        ssm.put_parameter(Name=f"/pm-test/secrets/{name}", Value=value, Type="SecureString")
    monkeypatch.setenv("SECRETS_PATH", "/pm-test/secrets/")
    # MASSIVE_API_KEY was never set, so it has no parameter and stays empty.
    monkeypatch.setenv("SECRET_NAMES", "OPENAI_API_KEY, TAVILY_API_KEY,MASSIVE_API_KEY,NOT_A_KNOWN_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "from-env-is-ignored-in-aws")
    config.get_settings.cache_clear()
    try:
        secrets.reset_cache()
        assert secrets.get_secret("OPENAI_API_KEY") == "sk-open"
        assert secrets.get_secret("TAVILY_API_KEY") == "tv-key"
        assert secrets.get_secret("MASSIVE_API_KEY") == ""
        assert secrets.get_secret("CLERK_SECRET_KEY") == ""  # not in this Lambda's names
    finally:
        config.get_settings.cache_clear()


def test_secrets_come_from_the_environment_locally(monkeypatch):
    from backend.shared import config, secrets

    monkeypatch.setenv("OPENAI_API_KEY", " sk-local ")
    config.get_settings.cache_clear()
    try:
        secrets.reset_cache()
        assert secrets.get_secret("OPENAI_API_KEY") == "sk-local"
        assert secrets.get_secret("TAVILY_API_KEY") == ""
    finally:
        config.get_settings.cache_clear()


def test_clerk_public_metadata_sets_premium_and_errors_mean_standard():
    from backend.shared import plans

    def user(uid, meta):
        return httpx.Response(200, json={"id": uid, "public_metadata": meta})

    clerk = ClerkClient(
        secret_key="sk_test_x",
        http=_FakeClerkHttp(
            {
                "user_a": user("user_a", {"premium": True}),
                "user_b": user("user_b", {"premium": "true"}),
                "user_c": user("user_c", {}),
                "user_d": user("user_d", {"premium": "yes"}),
                "user_e": user("someone_else", {"premium": True}),
                "user_f": httpx.Response(500),
                "user_g": httpx.ConnectError("x"),
            }
        ),
    )
    assert clerk.premium("user_a") is True and clerk.premium("user_b") is True
    assert clerk.premium("user_c") is False and clerk.premium("user_d") is False
    for u in ("user_e", "user_f", "user_g"):
        assert clerk.premium(u) is None
    assert ClerkClient(secret_key="").premium("user_a") is None
    # A run treats "Clerk can't say" as standard.
    assert plans.premium_for_run("user_a", clerk) is True
    assert plans.premium_for_run("user_f", clerk) is False


def test_jwt_template_carries_the_premium_claim():
    sent = {}

    class Http:
        def get(self, url, headers):  # noqa: ARG002
            return httpx.Response(200, json={"data": [{"id": "t1", "name": "pm"}]}, request=httpx.Request("GET", url))

        def patch(self, url, headers, json):  # noqa: ARG002
            sent.update(json)
            return httpx.Response(200, json={}, request=httpx.Request("PATCH", url))

    assert ClerkClient(secret_key="sk_test_x", http=Http()).upsert_jwt_template("pm", "aud-x") == "updated"
    assert sent["claims"] == {"aud": "aud-x", "premium": "{{user.public_metadata.premium || false}}"}


def test_per_minute_request_limit_clears_what_one_tab_sends_and_matches_every_default():
    """The default per-user limit stays just above the busiest the site gets: one tab with the
    Run now window open during a run (activity, the run and its events; portfolio and trades
    wait for the run to end), plus a few one-off refreshes when a run starts or ends.
    The same number is the default in the code, config/settings.json, .env.example and
    infra/backend.yaml."""
    import dataclasses
    import json
    import re

    root = Path(__file__).resolve().parents[2]
    hooks = (root / "frontend/src/hooks.ts").read_text()

    def ms(name: str) -> int:
        match = re.search(rf"export const {name} = ([\d_]+);", hooks)
        assert match, name
        return int(match.group(1).replace("_", ""))

    polled = (
        60_000 // ms("ACTIVITY_POLL_MS")  # activity
        + 2 * (60_000 // ms("RUN_POLL_MS"))  # the run and its agent events
    )
    assert "refetchInterval: refreshUnlessRunning(qc)," in hooks  # portfolio and trades pause during a run
    one_offs = 8  # Run now itself, refreshes when a run starts or ends, a settings read, a tab refocus
    default = next(f.default for f in dataclasses.fields(Settings) if f.name == "api_requests_per_minute")
    assert polled + one_offs <= default <= polled + one_offs + 10  # 11 + 8 = 19, limit 25

    assert json.loads((root / "config/settings.json").read_text())["API_REQUESTS_PER_MINUTE"] == default
    assert f"API_REQUESTS_PER_MINUTE={default}\n" in (root / ".env.example").read_text()
    assert re.search(
        rf"ApiRequestsPerMinute:\n\s+Type: Number\n\s+Default: {default}\n", (root / "infra/backend.yaml").read_text()
    )
    assert f'_int("API_REQUESTS_PER_MINUTE", {default})' in (root / "backend/shared/config.py").read_text()


def test_run_now_when_market_is_closed_is_on_everywhere_by_default():
    """RUN_NOW_WHEN_MARKET_IS_CLOSED: on in the code, config/settings.json, .env.example and infra/backend.yaml."""
    import json
    import re

    root = Path(__file__).resolve().parents[2]
    assert json.loads((root / "config/settings.json").read_text())["RUN_NOW_WHEN_MARKET_IS_CLOSED"] is True
    assert "RUN_NOW_WHEN_MARKET_IS_CLOSED=True\n" in (root / ".env.example").read_text()
    backend = (root / "infra/backend.yaml").read_text()
    assert re.search(r'RunNowWhenMarketIsClosed:\n\s+Type: String\n\s+Description: .*\n\s+Default: "True"\n', backend)
    assert backend.count("RUN_NOW_WHEN_MARKET_IS_CLOSED: !Ref RunNowWhenMarketIsClosed") == backend.count(
        "RUN_EVEN_WHEN_MARKET_IS_CLOSED: !Ref RunEvenWhenMarketIsClosed"
    )
    assert '_bool("RUN_NOW_WHEN_MARKET_IS_CLOSED", True)' in (root / "backend/shared/config.py").read_text()
    deploy = (root / ".github/workflows/_deploy.yml").read_text()
    assert '--param "RunNowWhenMarketIsClosed=${RUN_NOW_WHEN_MARKET_IS_CLOSED}"' in deploy
