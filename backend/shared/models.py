"""Small, validated objects passed between code, agents and Lambdas.

Agents hand each other these objects, never whole conversations.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Mode = Literal["trade", "rebalance"]
Trigger = Literal["schedule", "run_now", "local"]
RunStatus = Literal[
    "queued",
    "running",
    "succeeded",
    "failed",
    "research_failed",
    "skipped_market_closed",
    "skipped_locked",
    "skipped_limit",
    "skipped_not_ready",
]
StyleId = Literal["patience", "bold", "systematic", "crypto"]


class Position(BaseModel):
    symbol: str
    quantity: int
    cost: Decimal  # total cost of the shares currently held

    @property
    def avg_cost(self) -> Decimal:
        return self.cost / self.quantity if self.quantity else Decimal(0)


class Trade(BaseModel):
    trade_id: str
    symbol: str
    side: Literal["buy", "sell"]
    quantity: int
    price: Decimal  # execution price per share, spread included
    total: Decimal
    realized_pnl: Decimal = Decimal(0)  # sells only
    rationale: str
    timestamp: str
    run_id: str


class TradeResult(BaseModel):
    """Structured result for buy_shares and sell_shares (the reference returned text)."""

    ok: bool
    status: Literal["executed", "duplicate", "rejected"]
    message: str
    symbol: str | None = None
    side: Literal["buy", "sell"] | None = None
    quantity: int | None = None
    price: str | None = None
    total: str | None = None
    cash_balance: str | None = None
    holding_after: int | None = None


class StrategyChangeResult(BaseModel):
    ok: bool
    message: str
    version: int | None = None


# ---- Agent contracts ----


class ResearchFocus(BaseModel):
    """What the Planner's LLM decides: the single thing to research this run."""

    focus: str = Field(description="One or two sentences: what the researcher should look into now.")
    symbols: list[str] = Field(default_factory=list, description="Up to 8 tickers to look at, if any.")
    reason: str = Field(description="One sentence on why this focus fits the strategy and mode.")

    @field_validator("symbols")
    @classmethod
    def _cap_symbols(cls, v: list[str]) -> list[str]:
        return [s.strip().upper()[:12] for s in v][:8]


class Source(BaseModel):
    title: str
    url: str
    date: str = Field(description="Publication date if known (YYYY-MM-DD), otherwise 'unknown'.")


class Finding(BaseModel):
    claim: str
    symbols: list[str] = Field(default_factory=list)
    source_index: int | None = Field(default=None, description="Index into sources, if any.")


class ResearchBrief(BaseModel):
    summary: str = Field(description="Three to six sentences.")
    findings: list[Finding] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    as_of: str = Field(description="UTC date and time the research was done.")

    @field_validator("findings")
    @classmethod
    def _cap_findings(cls, v: list[Finding]) -> list[Finding]:
        return v[:12]

    @field_validator("sources")
    @classmethod
    def _cap_sources(cls, v: list[Source]) -> list[Source]:
        return v[:15]


class ResearchRequest(BaseModel):
    user_id: str
    run_id: str
    request: str
    model: str
    purpose: Literal["initial", "followup"] = "initial"
    parent_span_id: str | None = None  # tracing: the caller's step (see observability.span)


class ResearchResponse(BaseModel):
    ok: bool
    brief: ResearchBrief | None = None
    error: str | None = None
    error_type: str | None = None  # timeout, max_turns, model_error, tool_error, unexpected
    duration_s: float = 0
    tokens: int = 0


class TraderRequest(BaseModel):
    user_id: str
    run_id: str
    mode: Mode
    model: str
    researcher_model: str  # used for the trader's follow-up research questions
    brief: ResearchBrief
    deadline_epoch: float
    parent_span_id: str | None = None


class TraderResponse(BaseModel):
    ok: bool
    appraisal: str = ""
    trades: int = 0
    followups: int = 0
    error: str | None = None
    error_type: str | None = None
    duration_s: float = 0
    tokens: int = 0


class PositionFacts(BaseModel):
    symbol: str
    quantity: int
    avg_cost: str
    price: str | None
    market_value: str | None
    unrealized_pnl: str | None
    realized_pnl: str


class PerformanceFacts(BaseModel):
    cash: str
    starting_balance: str = "10000"
    portfolio_value: str
    total_return_pct: str
    return_since_strategy_change_pct: str | None
    win_rate_pct: str | None
    closed_trades: int
    realized_pnl_total: str
    unrealized_pnl_total: str
    positions: list[PositionFacts]
    realized_by_symbol: dict[str, str]
    recent_rationales: list[str]
    prices_unavailable: list[str] = Field(default_factory=list)


class PlannerEvent(BaseModel):
    user_id: str
    trigger: Trigger = "schedule"
    run_id: str | None = None
    mode: Mode | None = None  # set by Run now when the user picks a mode; scheduled runs leave it out
    parent_span_id: str | None = None
