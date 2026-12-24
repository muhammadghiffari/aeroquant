"""
agents/risk_manager.py — Deterministic Risk Gate.

PRD §8: The Risk Manager is the ultimate arbiter, not the agent's intelligence.
CLAUDE.md Rule #1: LLM agents never get trading tools.

ARCHITECTURE
-----------
  LLM Agents (propose) → TradeProposal
                           ↓
                     Risk Manager  ← ONLY authorized path to execution
                           ↓
                   OrderIntent / RiskDecision
                           ↓
                    Execution Layer (Alpaca)

No code path may allow an LLM agent to bypass the Risk Manager.

HARD RULES (enforced, not optional):
  - Max loss per trade ≤ max_loss_pct of buying power
  - Spread width computed exactly: width - net_credit
  - Bid-ask spread capped as % of mid
  - Max 6 concurrent positions
  - Max exposure ≤ max_exposure_pct of buying power
  - Income above zero at the worst price the order accepts
  - TP at 50% of max credit (auto-close when credit_collected >= 0.50 * max_credit)
  - SL at 125% of initial credit (exit when credit_collected <= -1.25 * max_credit)
  - DTE 1–5 days, counted from the legs and the clock; reject 0DTE
  - Halt new entries at -3% daily realized P&L
  - Halt after 5 consecutive Risk Manager rejections (kill switch)
  - Force-close all short legs before expiry (PRD §9 — enforced by execution layer)

The Risk Manager is stateless per evaluation. Accumulated state (consecutive rejections,
daily P&L) lives in a RiskState record managed by the orchestrator/checkpointer.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from data_engine.market_time import last_trading_moment, market_date

logger = logging.getLogger("aeroquant.risk_manager")

RISK_SCHEMA_VERSION = "2.6.0"
SCHEMA_VERSION = RISK_SCHEMA_VERSION  # Alias for compatibility


# ---------------------------------------------------------------------------
# Enums / simple types
# ---------------------------------------------------------------------------

class RiskStatus(str, Enum):
    """Risk gate verdict."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    HALTED_GLOBAL = "HALTED_GLOBAL"  # Kill switch triggered


class TradeSide(str, Enum):
    """Iron Condor side (directional bias of the spread)."""

    SHORT_PUT_SPREAD = "short_put_spread"   # Bull Put Spread
    SHORT_CALL_SPREAD = "short_call_spread"  # Bear Call Spread
    IRON_CONDOR = "iron_condor"             # Default non-directional


# ---------------------------------------------------------------------------
# Contracts — Pydantic models crossing plane boundaries
# ---------------------------------------------------------------------------

class LegSpec(BaseModel):
    """Single leg of a multi-leg spread."""

    model_config = {"str_strip_whitespace": True, "allow_inf_nan": False}

    symbol: str = Field(description="Contract symbol, e.g. XSP241205P00550000")
    action: Literal["BUY", "SELL"] = Field(description="BUY or SELL")
    quantity: int = Field(gt=0, description="Number of contracts (positive integer)")
    strike: float = Field(gt=0, description="Strike price in dollars")
    expiration: datetime = Field(description="Contract expiration datetime (UTC)")
    option_type: Literal["call", "put"] = Field(description="call or put")

    # Computed at proposal time from chain snapshot
    bid_price: float = Field(ge=0, description="Bid price at proposal time")
    ask_price: float = Field(ge=0, description="Ask price at proposal time")
    mid_price: float = Field(ge=0, description="Mid price = (bid + ask) / 2")

    @property
    def spread(self) -> float:
        return self.ask_price - self.bid_price

    @property
    def spread_pct(self) -> float:
        """Bid-ask spread as % of mid price. A supplied mid above the quotes does not count."""
        mid = min(self.mid_price, (self.bid_price + self.ask_price) / 2)
        share = self.spread / mid if mid > 0 else math.inf
        return share if math.isfinite(share) else math.inf  # nan would pass a comparison unnoticed

    @property
    def is_short(self) -> bool:
        """True if this leg collects premium (SELL)."""
        return self.action == "SELL"


class SpreadSpec(BaseModel):
    """
    Full spread definition — one atomic trade proposal.

    All legs must be submitted as a single MLEG order (atomic fill).
    No legging in — never split into separate orders.
    """

    model_config = {"str_strip_whitespace": True, "allow_inf_nan": False}

    legs: list[LegSpec] = Field(min_length=2, description="All legs of the spread")

    # DTE
    dte: int = Field(
        ge=0, le=730,
        description="Days to expiration, for the agents. The Risk Manager counts them from the legs."
    )

    # Net credit/debit from the spread
    net_credit: float = Field(
        description="Net credit received (positive) or debit paid (negative). "
                    "Calculated from mid prices at proposal time."
    )
    max_credit: float = Field(
        ge=0,
        description="Maximum potential credit = sum of short-leg credits at open. "
                    "Used for TP/SL thresholds."
    )
    max_loss: float = Field(
        ge=0,
        description="Maximum potential loss = spread_width - net_credit. "
                    "Computed from exact structure, never assumed."
    )

    # Structure type
    side: TradeSide = Field(default=TradeSide.IRON_CONDOR)

    @property
    def short_legs(self) -> list[LegSpec]:
        return [leg for leg in self.legs if leg.is_short]

    @property
    def long_legs(self) -> list[LegSpec]:
        return [leg for leg in self.legs if not leg.is_short]

    @property
    def all_short(self) -> bool:
        """All legs are short — would be naked selling (forbidden)."""
        return all(leg.is_short for leg in self.legs)

    def validate_structure(self) -> list[str]:
        """
        Structural validation (not risk rules).
        Returns list of error messages; empty = valid.
        """
        errors = []

        # Must have at least one long and one short leg (defined-risk check)
        if not self.short_legs:
            errors.append("Spread must have at least one SELL (short) leg")
        if not self.long_legs:
            errors.append("Spread must have at least one BUY (long) leg to cap risk")

        # No naked short options
        if self.all_short:
            errors.append("Naked short options are forbidden — must be a defined-risk spread")

        # DTE must be positive calendar days
        if self.dte < 0:
            errors.append(f"DTE must be non-negative; got {self.dte}")

        # Check for valid bid-ask (spread not inverted)
        for leg in self.legs:
            if leg.bid_price > leg.ask_price:
                errors.append(f"Leg {leg.symbol}: bid {leg.bid_price} > ask {leg.ask_price} (inverted)")
            if leg.ask_price <= 0:
                errors.append(f"Leg {leg.symbol}: ask price must be positive; got {leg.ask_price}")

        return errors


class TradeProposal(BaseModel):
    """
    Input to the Risk Manager — a proposed spread with full context.

    Created by the Chief Strategy Agent; validated and decided by the Risk Manager.
    """

    model_config = {"str_strip_whitespace": True, "allow_inf_nan": False}

    proposal_id: str = Field(description="Unique ID for this proposal (UUID or cycle-based)")
    spread: SpreadSpec = Field(description="The spread being proposed")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Proposal timestamp (UTC)"
    )

    # Account context (required for sizing)
    account_buying_power: float = Field(gt=0, description="Current buying power in dollars")
    account_equity: float = Field(gt=0, description="Current total equity in dollars")

    # Current position state (for exposure + DTE checks)
    open_positions: int = Field(
        ge=0,
        description="Number of currently open positions"
    )
    current_exposure_pct: float = Field(
        ge=0,
        le=1,
        description="Current buying power used as fraction (0.3 = 30% of buying power deployed)"
    )
    new_trade_exposure_pct: float = Field(
        ge=0,
        le=1,
        default=0.0,
        description="Exposure of this new trade as fraction of buying power. "
                    "The Risk Manager works out its own from the worst price; this one only "
                    "counts if it is higher."
    )

    # Realized P&L (for daily P&L kill switch)
    daily_realized_pnl_pct: float = Field(
        description="Today's realized P&L as % of account equity. "
                    "Negative values indicate losses. Positive = profits."
    )
    # Cumulative realized P&L this week (for emergency stop)
    week_realized_pnl_pct: float = Field(
        description="Cumulative realized P&L this week as % of account equity."
    )

    # IV regime (for entry filter — PRD §5.1)
    iv_high_regime: bool = Field(
        default=False,
        description="True if IV Rank >= 60 AND IV Percentile >= 60"
    )

    # Momentum (for directional override — PRD §5.1)
    momentum_zscore: float | None = Field(
        default=None,
        description="20-day momentum Z-score. Positive = upward momentum."
    )

    # Consecutive rejections this session (for kill switch)
    consecutive_rejections: int = Field(
        ge=0,
        description="Number of consecutive Risk Manager rejections in current session"
    )

    def validate_proposal(self) -> list[str]:
        """Pre-risk structural validation."""
        errors = self.spread.validate_structure()
        if self.open_positions < 0:
            errors.append(f"open_positions must be >= 0; got {self.open_positions}")
        if self.current_exposure_pct < 0 or self.current_exposure_pct > 1:
            errors.append(
                f"current_exposure_pct must be 0–1; got {self.current_exposure_pct}"
            )
        return errors


class RiskCheck(BaseModel):
    """One rule with the number it saw and the limit it was held against."""
    name: str
    rule: str = Field(description="Machine-readable rule identifier")
    value: str
    limit: str
    passed: bool
    reason: str = Field(default="", description="Why it failed; empty if it passed")


class RiskDecision(BaseModel):
    """
    Risk Manager output — the authoritative verdict on a TradeProposal.

    Only this object (and its sibling OrderIntent) may reach the execution layer.
    """

    model_config = {"str_strip_whitespace": True}

    schema_version: str = Field(default=RISK_SCHEMA_VERSION)
    proposal_id: str
    decision: RiskStatus
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Decision timestamp (UTC)"
    )

    # If rejected
    reasons: list[str] = Field(
        default_factory=list,
        description="Human-readable rejection reasons, one per rule violated"
    )
    rule_names: list[str] = Field(
        default_factory=list,
        description="Machine-readable rule identifiers violated"
    )

    checks: list[RiskCheck] = Field(
        default_factory=list,
        description="Every rule that ran, passed or failed"
    )

    # If approved — also produce the OrderIntent
    order_intent: "OrderIntent | None" = Field(
        default=None,
        description="OrderIntent ready for execution layer. None if rejected."
    )

    # Kill switch state
    global_halt: bool = Field(
        default=False,
        description="True if a kill switch has been triggered. All new proposals rejected."
    )
    halt_reason: str | None = Field(
        default=None,
        description="Reason for global halt, if applicable"
    )


class OrderIntent(BaseModel):
    """
    Execution-ready order — approved by the Risk Gate.

    This is the ONLY object that may flow from the reasoning layer to execution.
    Contains everything needed for a deterministic execution-layer service to submit
    a limit order to Alpaca without any further LLM involvement.

    Design: this model knows nothing about Alpaca API internals — the execution
    layer translates OrderIntent → Alpaca API call. This separation ensures the
    Risk Gate's approval is final and not mutable by the execution layer.
    """

    model_config = {"str_strip_whitespace": True}

    schema_version: str = Field(default=RISK_SCHEMA_VERSION)

    # Identity
    intent_id: str = Field(description="Unique intent ID (UUID, separate from proposal_id)")
    proposal_id: str = Field(description="Original proposal that produced this intent")
    account_id: str = Field(description="Alpaca account ID")

    # Execution parameters
    legs: list["LegIntent"] = Field(description="Individual leg intents")
    order_type: Literal["limit"] = Field(
        default="limit",
        description="Always limit — PRD §7"
    )

    # TP/SL parameters
    tp_credit_threshold: float = Field(
        description="Close when credit_collected >= this. TP at 50% of max credit."
    )
    sl_credit_threshold: float = Field(
        description="Exit when credit_collected <= this. SL at 125% of initial credit."
    )

    # MLEG note for execution layer
    mleg_atomic: bool = Field(
        default=True,
        description="Must be submitted as a single MLEG order — never legged in."
    )

    # Timestamps
    approved_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    expires_at: datetime = Field(
        description="Intent expires at this UTC time if not filled. "
                    "Execution layer must cancel if not filled by this time."
    )
    # Force-close deadline (PRD §9) — earliest expiry among all short legs
    force_close_deadline: datetime | None = Field(
        default=None,
        description="Hard deadline to close all short legs before expiry. "
                    "Execution layer enforces this regardless of TP/SL state."
    )

    # Idempotency key for execution layer
    idempotency_key: str = Field(
        description="Unique key for idempotent submission. Use intent_id."
    )

    @property
    def short_legs(self) -> list["LegIntent"]:
        return [leg for leg in self.legs if leg.action == "SELL"]


class LegIntent(BaseModel):
    """Single leg of an OrderIntent."""

    symbol: str
    action: Literal["BUY", "SELL"]
    quantity: int = Field(gt=0)
    order_class: Literal["bracket", "simple"] = Field(
        default="simple",
        description="'bracket' = has TP/SL legs; 'simple' = no bracket"
    )

    # Limit price (already padded ±5% toward adverse side per PRD §7)
    limit_price: float = Field(ge=0)

    # Expiration for this leg
    expiration: datetime

    # For bracket legs (if order_class == "bracket")
    take_profit_price: float | None = Field(default=None, ge=0)
    stop_loss_price: float | None = Field(default=None, ge=0)

    def validate(self) -> list[str]:
        errors = []
        if self.quantity <= 0:
            errors.append(f"Leg {self.symbol}: quantity must be > 0")
        if self.limit_price <= 0:
            errors.append(f"Leg {self.symbol}: limit_price must be > 0")
        if self.order_class == "bracket":
            if self.take_profit_price is None or self.stop_loss_price is None:
                errors.append(
                    f"Leg {self.symbol}: bracket order requires TP and SL prices"
                )
            if self.take_profit_price is not None and self.stop_loss_price is not None:
                if self.action == "SELL":
                    # TP should be higher than entry for short premium
                    if self.take_profit_price <= self.limit_price:
                        errors.append(
                            f"Leg {self.symbol}: SELL TP ({self.take_profit_price}) "
                            f"should be > limit ({self.limit_price})"
                        )
        return errors


# ---------------------------------------------------------------------------
# Risk Manager
# ---------------------------------------------------------------------------

def _check(name: str, rule: str, value: str, limit: str, passed: bool, reason: str) -> RiskCheck:
    return RiskCheck(
        name=name, rule=rule, value=value, limit=limit, passed=passed, reason="" if passed else reason
    )


def _limit_price(leg: LegSpec) -> float:
    """The worst price the order accepts: 5% below the bid, or 5% above the ask."""
    return leg.bid_price * 0.95 if leg.is_short else leg.ask_price * 1.05


@dataclass
class RiskParams:
    """
    All risk parameters in one place — easy to review, easy to override for tests.
    Defaults match PRD §8.
    """

    # Position sizing
    max_loss_pct: float = 0.02  # Max loss ≤ 2% of buying power per trade
    min_loss_pct: float = 0.003  # Not enforced

    # Exposure
    max_exposure_pct: float = 0.60  # Max 60% of buying power deployed at once
    max_concurrent_positions: int = 6  # Max 6 concurrent positions

    # Liquidity (bid-ask spread cap)
    max_spread_pct: float = 0.05  # Reject if any leg's spread > 5% of mid

    # Entry filter
    iv_rank_entry_threshold: float = 60.0  # Per PRD §5.1: >60 is "strong mandate"

    # DTE
    dte_min: int = 1
    dte_max: int = 5

    # TP / SL
    tp_frac: float = 0.50  # 50% of max credit
    sl_frac: float = 1.25  # 125% of initial credit (exit at loss)

    # Quotes older than this may not lead to an order
    max_quote_age: timedelta = timedelta(minutes=5)

    # Kill switches
    max_consecutive_rejections: int = 5  # Halt after 5 consecutive rejections
    daily_pnl_halt_threshold_pct: float = -0.03  # Halt new entries at -3% daily realized P&L
    weekly_pnl_halt_threshold_pct: float = -0.05  # Hard emergency stop at -5% weekly


class RiskManager:
    """
    Deterministic Risk Gate.

    Stateless per invocation. The orchestrator holds accumulated state
    (consecutive rejections, daily P&L) between calls.

    ENTRY POINT: evaluate(proposal, state) → RiskDecision

    NO EXCEPTIONS to any hard rule. No "warnings" that still approve.
    No LLM in this class. No trading API calls.
    """

    def __init__(
        self,
        params: RiskParams | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.params = params or RiskParams()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def evaluate(
        self,
        proposal: TradeProposal,
        *,
        global_halt: bool = False,
        halt_reason: str | None = None,
    ) -> RiskDecision:
        """
        Main entry point. Returns a RiskDecision.

        Args:
            proposal: The TradeProposal from the Chief Strategy Agent.
            global_halt: True if a kill switch is already active (e.g. from prior call).
            halt_reason: Reason for existing halt.

        Returns:
            RiskDecision — APPROVED (with OrderIntent) or REJECTED (with reasons).
        """
        # --- KILL SWITCH: global halt ---
        if global_halt:
            return RiskDecision(
                proposal_id=proposal.proposal_id,
                decision=RiskStatus.HALTED_GLOBAL,
                global_halt=True,
                halt_reason=halt_reason or "Global halt already active",
                reasons=["Global kill switch is active"],
                rule_names=["GLOBAL_HALT"],
            )

        # --- Pre-risk structural validation ---
        structural_errors = proposal.validate_proposal()
        if structural_errors:
            return RiskDecision(
                proposal_id=proposal.proposal_id,
                decision=RiskStatus.REJECTED,
                reasons=[f"Structural error: {e}" for e in structural_errors],
                rule_names=["STRUCTURAL_VALIDATION"],
            )

        now = self._clock()
        checks = [
            self._check_defined_risk(proposal),
            self._check_dte(proposal, now),
            self._check_max_loss(proposal),
            self._check_worst_credit(proposal),
            self._check_liquidity(proposal),
            self._check_exposure(proposal),
            self._check_position_count(proposal),
            self._check_daily_pnl(proposal),
            self._check_weekly_pnl(proposal),
            self._check_kill_switch(proposal),
            self._check_quote_age(proposal, now),
        ]
        failed = [check for check in checks if not check.passed]
        if not proposal.iv_high_regime:
            logger.info("iv_regime_advisory proposal=%s iv_high_regime=False", proposal.proposal_id)

        return RiskDecision(
            proposal_id=proposal.proposal_id,
            decision=RiskStatus.REJECTED if failed else RiskStatus.APPROVED,
            timestamp=now,
            reasons=[check.reason for check in failed],
            rule_names=[check.rule for check in failed],
            checks=checks,
            order_intent=None if failed else self._build_order_intent(proposal, now),
        )

    # -------------------------------------------------------------------------
    # Rule checks — each returns the number it saw, its limit and the verdict
    # -------------------------------------------------------------------------

    def _check_defined_risk(self, p: TradeProposal) -> RiskCheck:
        """Every short contract needs a long one of the same kind and expiry."""
        balance: dict[tuple[str, datetime], int] = {}
        for leg in p.spread.legs:
            key = (leg.option_type, leg.expiration)
            balance[key] = balance.get(key, 0) + (-leg.quantity if leg.is_short else leg.quantity)
        uncovered = -sum(quantity for quantity in balance.values() if quantity < 0)
        return _check(
            "Short contracts without cover", "DEFINED_RISK_SPREAD", str(uncovered), "0",
            uncovered == 0,
            f"{uncovered} short contract(s) have no long contract of the same kind and expiry",
        )

    def _check_dte(self, p: TradeProposal, now: datetime) -> RiskCheck:
        """The supplied spread.dte is ignored. All legs must end on one day, counted from the day in New York."""
        days = [(leg.expiration.date() - market_date(now)).days for leg in p.spread.legs]
        first, last = min(days), max(days)
        low, high = self.params.dte_min, self.params.dte_max
        value = str(first) if first == last else f"{first} to {last}"
        reason = f"{value} days to expiry is outside {low} to {high}"
        if low <= first and last <= high:  # then only two expiries can be wrong
            rule = "DEFINED_RISK_SPREAD"
            reason = f"The legs end on different days ({value} days away); the largest loss is only known for one day"
        else:
            rule = "DTE_ZERO_FORBIDDEN" if first == 0 else "DTE_TOO_SHORT" if first < low else "DTE_TOO_LONG"
        return _check(
            "Days to expiry", rule, value, f"{low} to {high}, one day for all legs",
            low <= first == last <= high, reason,
        )

    def _compute_max_loss_from_legs(
        self,
        spread: SpreadSpec,
        price: Callable[[LegSpec], float] = lambda leg: (leg.bid_price + leg.ask_price) / 2,
    ) -> float:
        """
        The most this spread can lose at expiry, in dollars, from its own legs.

        The value at expiry is a straight line between strikes, so its lowest point is at
        zero or at a strike. For an iron condor this gives
        (widest side - net credit) x 100 x contracts. Uncovered short calls have no limit.
        """
        def signed(leg: LegSpec) -> int:
            return -leg.quantity if leg.is_short else leg.quantity

        def value_at(spot: float) -> float:
            return sum(
                signed(leg) * max(0.0, leg.strike - spot if leg.option_type == "put" else spot - leg.strike)
                for leg in spread.legs
            )

        if sum(signed(leg) for leg in spread.legs if leg.option_type == "call") < 0:
            return math.inf
        worst_value = min(value_at(spot) for spot in [0.0, *(leg.strike for leg in spread.legs)])
        net_credit = -sum(signed(leg) * price(leg) for leg in spread.legs)
        return max(0.0, -(worst_value + net_credit) * 100.0)

    def _check_max_loss(self, p: TradeProposal) -> RiskCheck:
        """The supplied spread.max_loss is ignored; the worst price the order accepts is used."""
        if self._compute_max_loss_from_legs(p.spread) <= 0:
            return _check(
                "Maximum loss", "INVALID_PRICE", "none", "more than $0.00", False,
                "The prices are wrong: the credit is as large as the wing or larger, so nothing could be lost",
            )
        loss = self._compute_max_loss_from_legs(p.spread, price=_limit_price)
        limit = p.account_buying_power * self.params.max_loss_pct
        return _check(
            "Maximum loss", "MAX_LOSS_EXCEEDED", f"${loss:,.2f}", f"at most ${limit:,.2f}", loss <= limit,
            f"Maximum loss ${loss:,.2f} is over ${limit:,.2f} "
            f"({self.params.max_loss_pct:.1%} of buying power)",
        )

    def _check_worst_credit(self, p: TradeProposal) -> RiskCheck:
        """For one share of one spread, from the same leg prices as the order."""
        legs = p.spread.legs
        total = sum((leg.quantity if leg.is_short else -leg.quantity) * round(_limit_price(leg), 4) for leg in legs)
        credit = round(total / math.gcd(*(leg.quantity for leg in legs)), 4)
        value = f"{'receive' if credit > 0 else 'pay'} ${abs(credit):.4f} per share before rounding to a cent"
        return _check(
            "Income at the worst price", "NO_CREDIT_AT_WORST_PRICE", value, "receive more than $0.00",
            0 < credit < math.inf,
            f"At the worst price the order accepts, this trade would {value}; a credit is needed",
        )

    def _check_liquidity(self, p: TradeProposal) -> RiskCheck:
        """The leg with the widest bid-ask spread decides."""
        limit = self.params.max_spread_pct
        worst = max(p.spread.legs, key=lambda leg: leg.spread_pct)
        return _check(
            "Widest bid-ask spread",
            "LIQUIDITY_INSUFFICIENT" if worst.mid_price > 0 else "INVALID_PRICE",
            f"{worst.spread_pct:.1%}", f"at most {limit:.1%}", worst.spread_pct <= limit,
            f"{worst.symbol}: bid-ask spread is {worst.spread_pct:.1%} of the price, over {limit:.1%} "
            f"(bid {worst.bid_price}, ask {worst.ask_price})",
        )

    def _check_exposure(self, p: TradeProposal) -> RiskCheck:
        """The same loss as in the loss rule. A higher figure in the proposal counts, a lower one does not."""
        loss = self._compute_max_loss_from_legs(p.spread, price=_limit_price)
        new = max(p.new_trade_exposure_pct, loss / p.account_buying_power)
        total, limit = p.current_exposure_pct + new, self.params.max_exposure_pct
        return _check(
            "Total exposure", "MAX_EXPOSURE_EXCEEDED", f"{total:.2%}", f"at most {limit:.0%}", total <= limit,
            f"Total exposure {total:.2%} (now {p.current_exposure_pct:.2%}, "
            f"this trade {new:.2%}) is over {limit:.0%}",
        )

    def _check_position_count(self, p: TradeProposal) -> RiskCheck:
        limit = self.params.max_concurrent_positions
        return _check(
            "Open positions", "MAX_POSITIONS_EXCEEDED", str(p.open_positions), f"fewer than {limit}",
            p.open_positions < limit, f"{p.open_positions} positions are open already; the limit is {limit}",
        )

    def _check_daily_pnl(self, p: TradeProposal) -> RiskCheck:
        value, limit = p.daily_realized_pnl_pct, self.params.daily_pnl_halt_threshold_pct
        return _check(
            "Result today", "DAILY_PNL_HALT", f"{value:.2%}", f"above {limit:.2%}", value > limit,
            f"Today's result {value:.2%} has reached the daily loss limit of {limit:.2%}",
        )

    def _check_weekly_pnl(self, p: TradeProposal) -> RiskCheck:
        value, limit = p.week_realized_pnl_pct, self.params.weekly_pnl_halt_threshold_pct
        return _check(
            "Result this week", "WEEKLY_PNL_EMERGENCY_STOP", f"{value:.2%}", f"above {limit:.2%}", value > limit,
            f"This week's result {value:.2%} has reached the weekly loss limit of {limit:.2%}",
        )

    def _check_kill_switch(self, p: TradeProposal) -> RiskCheck:
        value, limit = p.consecutive_rejections, self.params.max_consecutive_rejections
        return _check(
            "Rejections in a row", "CONSECUTIVE_REJECTION_KILL_SWITCH", str(value), f"fewer than {limit}",
            value < limit, f"{value} rejections in a row; the stop switch is at {limit}",
        )

    def _check_quote_age(self, p: TradeProposal, now: datetime) -> RiskCheck:
        age, limit = now - p.timestamp, self.params.max_quote_age
        return _check(
            "Age of the quotes", "OLD_DATA", f"{age.total_seconds():.0f} s",
            f"at most {limit.total_seconds():.0f} s",
            timedelta(seconds=-60) <= age <= limit,  # like the builder: a clock may differ by a minute
            f"Old data: the quotes are {age.total_seconds():.0f} seconds old",
        )

    # -------------------------------------------------------------------------
    # OrderIntent construction (only on APPROVED)
    # -------------------------------------------------------------------------

    def _build_order_intent(self, proposal: TradeProposal, now: datetime) -> OrderIntent:
        """Construct an execution-ready OrderIntent from an approved proposal."""
        spread = proposal.spread
        params = self.params

        # TP/SL thresholds based on max credit
        tp_threshold = params.tp_frac * spread.max_credit  # Close at 50% of max credit
        sl_threshold = -params.sl_frac * spread.max_credit  # Exit at -125% of max credit

        # Limit price: pad ±5% toward adverse side per PRD §7
        # For SELL legs: pad bid DOWN (lower = more conservative)
        # For BUY legs: pad ask UP (higher = more conservative)
        leg_intents = []
        for leg in spread.legs:
            leg_intent = LegIntent(
                symbol=leg.symbol,
                action=leg.action,
                quantity=leg.quantity,
                order_class="simple",  # TP/SL managed at the spread level, not per-leg bracket
                limit_price=round(_limit_price(leg), 4),
                expiration=leg.expiration,
            )
            leg_intents.append(leg_intent)

        # Force-close deadline: earliest expiry among all SHORT legs (PRD §9)
        # Execution layer must close before this regardless of TP/SL state
        short_expirations = [
            leg.expiration for leg in spread.legs if leg.is_short
        ]
        force_close = (
            last_trading_moment(min(short_expirations).date()) if short_expirations else None
        )

        return OrderIntent(
            intent_id=f"intent-{proposal.proposal_id}",
            proposal_id=proposal.proposal_id,
            account_id="",  # Set by orchestrator before execution
            legs=leg_intents,
            tp_credit_threshold=round(tp_threshold, 4),
            sl_credit_threshold=round(sl_threshold, 4),
            mleg_atomic=True,
            # Execution layer sets the actual order expiry / good_till_canceled.
            # Set to 5 minutes in future so this OrderIntent is never invalid at submission.
            approved_at=now,
            expires_at=now + timedelta(minutes=5),
            force_close_deadline=force_close,
            idempotency_key=f"intent-{proposal.proposal_id}",
        )
