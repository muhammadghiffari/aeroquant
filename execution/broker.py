"""
execution/broker.py — Alpaca broker abstraction.

Design: abstract interface + concrete implementation.
The abstract class is the contract; the concrete class wraps alpaca-py.
Both live here so the interface types are always co-located with the implementation.

ARCHITECTURE (PRD §5.4 / CLAUDE.md):
  Only deterministic execution services may hold broker client instances.
  LLM agents have no broker client and no trading credentials.
  The orchestrator holds one broker instance per account, scoped by alpaca_account_id.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING

from alpaca.common.exceptions import APIError
from alpaca.trading.requests import GetOrderByIdRequest
from requests.adapters import HTTPAdapter

from data_engine.market_time import last_trading_moment
from data_engine.options_pricing import parse_occ_symbol

if TYPE_CHECKING:
    from alpaca.trading.requests import OrderRequest

logger = logging.getLogger("aeroquant.broker")

PAPER_URL = "https://paper-api.alpaca.markets"
TIMEOUT_SECONDS = 15.0

SCHEMA_VERSION = "2.6.0"


class BrokerSnapshotUnavailable(RuntimeError):
    """A broker position snapshot could not be obtained; callers must fail closed."""


class AccountFigureMissing(ValueError):
    """The right paper account, but without a figure that a new trade needs."""


class BrokerLookupError(RuntimeError):
    """Client-order-ID lookup failed for a reason other than explicit not-found."""


# ---------------------------------------------------------------------------
# Types shared with force_close_guard.py / scheduler
# ---------------------------------------------------------------------------

class OrderStatus(str, Enum):
    NEW = "new"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "canceled"  # Alpaca's spelling
    DONE_FOR_DAY = "done_for_day"
    REPLACED = "replaced"
    PENDING_REVIEW = "pending_review"
    ACCEPTED_FOR_BIDDING = "accepted_for_bidding"
    STOPPED = "stopped"
    CALCULATED = "calculated"
    HELD = "held"
    EXPIRED = "expired"
    PENDING_NEW = "pending_new"
    PENDING_CANCEL = "pending_cancel"
    PENDING_REPLACE = "pending_replace"
    REJECTED = "rejected"
    SUSPENDED = "suspended"


# An order in one of these states never changes again.
FINAL_STATUSES = frozenset({
    OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED, OrderStatus.REJECTED, OrderStatus.REPLACED,
})


@dataclass
class BrokerPosition:
    """A position returned by the broker. Normalized from Alpaca's format."""

    symbol: str
    quantity: int          # signed: positive = long, negative = short
    side: str              # "long" | "short"
    market_value: float
    unrealized_pl: float
    expiration: datetime | None = None
    strike: float | None = None
    position_type: str | None = None  # "call" | "put" for OCC option symbols
    mark_price: float | None = None  # the broker's current price; None if it gives none


@dataclass
class BrokerOrder:
    """An order returned by the broker. Normalized from Alpaca's format."""

    order_id: str
    status: OrderStatus
    symbol: str | None
    filled_qty: int
    filled_avg_price: float | None  # multi-leg: net price for one spread, negative = received
    created_at: datetime
    updated_at: datetime
    client_order_id: str = ""


@dataclass
class AccountSnapshot:
    """Current account state from the broker."""

    buying_power: float
    cash: float
    portfolio_value: float
    equity: float
    last_equity: float  # at the close of the day before
    alpaca_account_id: str
    timestamp: datetime


class AlpacaBroker(ABC):
    """
    Abstract broker interface.

    All concrete implementations must be drop-in swappable for testing.
    The execution layer holds one AlpacaBroker instance per account.
    """

    @abstractmethod
    def get_account(self) -> AccountSnapshot:
        """Fetch current account state. Used by the orchestrator to build TradeProposal context."""
        ...

    @abstractmethod
    def get_positions(self) -> list[BrokerPosition]:
        """Return all open positions, or raise BrokerSnapshotUnavailable."""
        ...

    @abstractmethod
    def get_order(self, order_id: str) -> BrokerOrder | None:
        """Return one order by ID, or None if not found."""
        ...

    @abstractmethod
    def submit_order(
        self,
        order_data: "OrderRequest",
        idempotency_key: str,
    ) -> str:
        """Submit an SDK order request and return the broker-confirmed order ID."""
        ...

    @abstractmethod
    def find_order_by_client_order_id(self, client_order_id: str) -> str | None:
        """Return the broker-confirmed order ID for this account-scoped client ID."""
        ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> None:
        """Cancel a specific order. Idempotent (404 = already gone = ok."""
        ...

    @abstractmethod
    def reconcile(self) -> dict:
        """
        Reconcile broker state after restart.

        Returns dict with keys:
          positions: list[BrokerPosition]
          open_order_ids: list[str]
        Used to rebuild ForceCloseGuard._claimed_legs and position state.
        """
        ...


    @property
    @abstractmethod
    def account_id(self) -> str:
        """Alpaca account ID for this broker instance."""
        ...

    @abstractmethod
    def is_market_open(self) -> bool | None:
        """Whether the market is open now. None: the broker did not answer, and then no trade is opened."""
        ...


class _TimeLimit(HTTPAdapter):
    def send(self, request, **options):  # type: ignore[override]
        return super().send(request, **options | {"timeout": options.get("timeout") or TIMEOUT_SECONDS})


class AlpacaConcreteBroker(AlpacaBroker):
    """
    Concrete Alpaca Paper Trading implementation.

    Injected at construction — never imports .env directly.
    Calling code provides already-validated credentials via constructor args.
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str,
        account_id: str,
    ) -> None:
        if base_url.rstrip("/") != PAPER_URL:
            raise ValueError(f"only the paper trading address is allowed: {PAPER_URL}")
        _require_paper_account(account_id)
        self._account_id = account_id
        self._sdk_client = None  # lazily initialized
        self._key = api_key
        self._secret = api_secret
        self._log = logging.getLogger("aeroquant.broker.alpaca")

    @property
    def account_id(self) -> str:
        return self._account_id

    def _client(self):
        """Lazily create the alpaca-py TradingClient. Import here so tests can mock the module."""
        if self._sdk_client is None:
            from alpaca.trading.client import TradingClient
            self._sdk_client = TradingClient(
                api_key=self._key,
                secret_key=self._secret,
                paper=True,
                url_override=PAPER_URL,  # not the given text: a slash at its end would be doubled
            )
            # The SDK sets no time limit. A silent connection would then stop the forced close.
            for prefix in ("https://", "http://"):
                self._sdk_client._session.mount(prefix, _TimeLimit())
        return self._sdk_client

    def get_account(self) -> AccountSnapshot:
        client = self._client()
        try:
            acct = client.get_account()
        except APIError as exc:
            if exc.status_code in (401, 403):
                raise ValueError(
                    "Alpaca refused the keys; check ALPACA_API_KEY and ALPACA_API_SECRET_KEY in .env"
                ) from exc
            raise RuntimeError(f"Alpaca answered with error {exc.status_code}; try again later") from exc
        except OSError as exc:  # every connection error and timeout of the library
            raise ConnectionError("Alpaca could not be reached; check the internet connection") from exc
        _require_paper_account(acct.account_number)
        if acct.account_number != self._account_id:
            raise ValueError("the keys belong to another paper account than ALPACA_ACCOUNT_ID")
        for figure in ("options_buying_power", "equity", "cash", "portfolio_value", "last_equity"):
            if getattr(acct, figure) is None:
                raise AccountFigureMissing(f"Alpaca gives no {figure} for this account; check that it may trade options")
        return AccountSnapshot(
            # Without borrowed money, and less what open spreads can lose
            buying_power=min(float(acct.options_buying_power), float(acct.equity)),
            cash=float(acct.cash),
            portfolio_value=float(acct.portfolio_value),
            equity=float(acct.equity),
            last_equity=float(acct.last_equity),
            alpaca_account_id=acct.account_number,
            timestamp=datetime.now(timezone.utc),
        )

    def get_positions(self) -> list[BrokerPosition]:
        client = self._client()
        try:
            raw_positions = client.get_all_positions()
        except Exception as exc:  # noqa: BLE001
            raise BrokerSnapshotUnavailable("broker position snapshot unavailable") from exc

        positions = []
        for position in raw_positions:
            raw_qty = int(Decimal(str(position.qty or "0")))
            side = getattr(position.side, "value", position.side).lower()
            quantity = -abs(raw_qty) if side == "short" else abs(raw_qty)
            expiration, strike, position_type = option_details(position.symbol)
            positions.append(BrokerPosition(
                symbol=position.symbol,
                quantity=quantity,
                side=side,
                market_value=float(position.market_value or "0"),
                unrealized_pl=float(position.unrealized_pl or "0"),
                expiration=expiration,
                strike=strike,
                position_type=position_type,
                mark_price=_number(getattr(position, "current_price", None)),
            ))
        return positions

    def get_order(self, order_id: str) -> BrokerOrder | None:
        client = self._client()
        try:
            raw = client.get_order_by_id(order_id, filter=GetOrderByIdRequest(nested=True))
        except Exception as exc:  # noqa: BLE001
            if _http_status_code(exc) == 404:
                return None
            raise BrokerLookupError("broker order lookup failed") from exc
        return BrokerOrder(
            order_id=str(raw.id),
            client_order_id=raw.client_order_id,
            status=OrderStatus(raw.status.value),
            symbol=raw.symbol,
            filled_qty=int(Decimal(str(raw.filled_qty or "0"))),
            filled_avg_price=_net_fill_price(raw),
            created_at=raw.created_at,
            updated_at=raw.updated_at,
        )

    def submit_order(
        self,
        order_data: "OrderRequest",
        idempotency_key: str,
    ) -> str:
        """Submit a typed alpaca-py request with its account-scoped client ID."""
        client = self._client()
        request = order_data.model_copy(
            update={"client_order_id": idempotency_key}
        )
        self._log.info(
            "broker_submit order_idempotency_key=%s order_type=%s order_class=%s",
            idempotency_key, request.type, request.order_class,
        )
        response = client.submit_order(order_data=request)
        self._log.info("broker_submitted order_id=%s", response.id)
        return str(response.id)

    def find_order_by_client_order_id(self, client_order_id: str) -> str | None:
        """Look up an account-scoped Alpaca client order ID without failing open."""
        try:
            order = self._client().get_order_by_client_id(client_id=client_order_id)
        except Exception as exc:  # noqa: BLE001
            if _http_status_code(exc) == 404:
                return None
            raise BrokerLookupError("broker client-order-ID lookup failed") from exc
        return str(order.id)

    def cancel_order(self, order_id: str) -> None:
        client = self._client()
        try:
            client.cancel_order_by_id(order_id)
        except Exception as exc:  # noqa: BLE001
            # 404: the order does not exist. 422: it is finished already.
            if _http_status_code(exc) not in (404, 422):
                raise BrokerLookupError("broker cancel failed") from exc
        self._log.info("broker_cancel order_id=%s", order_id)

    def reconcile(self) -> dict:
        """Re-build position + open-order snapshot for ForceCloseGuard state rebuild."""
        positions = self.get_positions()
        client = self._client()
        try:
            from alpaca.trading.enums import QueryOrderStatus
            from alpaca.trading.requests import GetOrdersRequest

            open_orders = client.get_orders(
                filter=GetOrdersRequest(
                    status=QueryOrderStatus.OPEN,
                    limit=100,
                )
            )
        except Exception:  # noqa: BLE001
            # Position state remains usable, but order state is unknown. Do not
            # pretend tracked close orders disappeared.
            open_orders = None

        open_ids = None if open_orders is None else [str(order.id) for order in open_orders]
        self._log.info(
            "broker_reconcile positions=%d open_orders=%s", len(positions),
            "unavailable" if open_ids is None else len(open_ids),
        )
        return {
            "positions": positions,
            "open_order_ids": open_ids,
        }

    def is_market_open(self) -> bool | None:
        try:
            client = self._client()
            clock = client.get_clock()
            return clock.is_open
        except Exception:  # noqa: BLE001
            self._log.warning("broker_clock_unavailable")
            return None


def option_details(symbol: str) -> tuple[datetime | None, float | None, str | None]:
    """Last trading moment, strike and kind of an option; three times None for anything else."""
    parsed = parse_occ_symbol(symbol)
    if parsed is None:
        return None, None, None
    expiry, position_type, strike = parsed
    return last_trading_moment(expiry), strike, position_type


def _require_paper_account(account_number: str) -> None:
    if not str(account_number).startswith("PA"):
        raise ValueError("only a paper account is allowed; its number starts with PA")


def _number(value: object) -> float | None:
    return None if value is None else float(value)


def _net_fill_price(order) -> float | None:
    """Price of one filled spread from its legs: bought minus sold. None if a price is missing."""
    if not order.legs:
        return _number(order.filled_avg_price)
    total = 0.0
    for leg in order.legs:
        if leg.filled_avg_price is None or leg.side is None:
            return None
        ratio = float(leg.ratio_qty or 1)
        total += (1 if leg.side.value == "buy" else -1) * ratio * float(leg.filled_avg_price)
    return round(total, 4)


def _http_status_code(exc: Exception) -> int | None:
    """Read an SDK/transport status code without relying on a concrete exception."""
    try:
        status = getattr(exc, "status_code", None)
    except Exception:  # noqa: BLE001
        return None
    return status if isinstance(status, int) else None
