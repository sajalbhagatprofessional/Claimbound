"""Reserve, settle and release run money and model-request counts.

A reservation is committed in one ``BEGIN IMMEDIATE`` transaction before a network call.
Concurrent runs or workers therefore see each other's worst-case reservations.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any

from claimbound.store.database import Store, transaction, utc_now
from claimbound.types import SpendingState

MICROS_PER_USD = 1_000_000


class BudgetError(Exception):
    """Base class for budget refusals."""


class BudgetExceeded(BudgetError):
    """A call would pass the run's money or model-request limit."""

    def __init__(self, message: str, *, reason: str = "money") -> None:
        self.reason = reason
        super().__init__(message)


class UnknownPrice(BudgetError):
    """A model or search service has no known price and is not marked free."""


class ModelCapMissing(BudgetError):
    """A model has no total output cap, so paid runs cannot bound its worst case."""


def _price_decimal(value: Any, name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number or None")
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return amount


@dataclass(frozen=True)
class ModelPrice:
    """A model's price in US dollars per million tokens.

    A model is usable only when marked free or when both prices are known.
    """

    input_usd_per_million: Decimal | int | float | str | None = None
    output_usd_per_million: Decimal | int | float | str | None = None
    free: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "input_usd_per_million",
            _price_decimal(self.input_usd_per_million, "input_usd_per_million"),
        )
        object.__setattr__(
            self,
            "output_usd_per_million",
            _price_decimal(self.output_usd_per_million, "output_usd_per_million"),
        )
        object.__setattr__(self, "free", bool(self.free))

    @property
    def known(self) -> bool:
        return self.free or (
            self.input_usd_per_million is not None and self.output_usd_per_million is not None
        )


@dataclass(frozen=True)
class Reservation:
    """One saved spending row for a call that may be in flight."""

    id: int
    run_id: str
    service: str
    model: str | None
    reserved_micros: int
    price: ModelPrice | None = None


def _require_bytes(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative whole number")
    return value


def _require_micros(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative whole number")
    return value


def _require_tokens(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative whole number or None")
    return value


def _ceil_micros(amount: Decimal) -> int:
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def worst_case_micros(
    *,
    prompt_bytes: int,
    max_output_tokens: int,
    price: ModelPrice,
) -> int:
    """Bound one call using UTF-8 prompt bytes as tokens plus the output cap."""
    prompt_bytes = _require_bytes(prompt_bytes, "prompt_bytes")
    if (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
        or max_output_tokens <= 0
    ):
        raise ValueError("max_output_tokens must be a positive whole number")
    if not price.known:
        raise UnknownPrice("model price is unknown; set both prices or mark it free")
    if price.free:
        return 0
    input_price = price.input_usd_per_million
    output_price = price.output_usd_per_million
    assert input_price is not None and output_price is not None
    amount = Decimal(prompt_bytes) * input_price + Decimal(max_output_tokens) * output_price
    return _ceil_micros(amount)


def usage_micros(
    *,
    input_tokens: int,
    output_tokens: int,
    price: ModelPrice,
) -> int:
    """Convert reported token usage to micro-dollars, rounding up."""
    input_tokens = _require_tokens(input_tokens, "input_tokens")
    output_tokens = _require_tokens(output_tokens, "output_tokens")
    assert input_tokens is not None and output_tokens is not None
    if not price.known:
        raise UnknownPrice("model price is unknown; set both prices or mark it free")
    if price.free:
        return 0
    input_price = price.input_usd_per_million
    output_price = price.output_usd_per_million
    assert input_price is not None and output_price is not None
    amount = Decimal(input_tokens) * input_price + Decimal(output_tokens) * output_price
    return _ceil_micros(amount)


_COUNTED_SQL = """
SELECT COALESCE(SUM(CASE
  WHEN state = 'settled' THEN COALESCE(actual_micros, reserved_micros)
  WHEN state IN ('reserved', 'unknown') THEN reserved_micros
  ELSE 0
END), 0) AS total
FROM spending
WHERE run_id = ?
"""

_MODEL_REQUESTS_SQL = """
SELECT COUNT(*) AS total
FROM spending
WHERE run_id = ? AND model IS NOT NULL
"""


class Budget:
    """Run-scoped money and model-request limits backed by the SQLite store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    @staticmethod
    def _validate_text(value: Any, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must not be empty")
        return value

    @staticmethod
    def _read_run(db: Any, run_id: str) -> Any:
        row = db.execute(
            "SELECT limit_micros, limit_requests FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"run {run_id!r} does not exist")
        return row

    def reserve_model(
        self,
        *,
        run_id: str,
        model: str,
        price: ModelPrice | None,
        prompt_bytes: int,
        max_output_tokens: int | None,
        service: str = "model",
        job_id: int | None = None,
    ) -> Reservation:
        """Save a worst-case model reservation, or refuse before any call.

        ``max_output_tokens=None`` means the provider has no cap on total output.
        Such a model may run only when the run's money limit is zero and the model is free.
        """
        self._validate_text(run_id, "run_id")
        self._validate_text(model, "model")
        self._validate_text(service, "service")
        prompt_bytes = _require_bytes(prompt_bytes, "prompt_bytes")
        if max_output_tokens is not None and (
            isinstance(max_output_tokens, bool)
            or not isinstance(max_output_tokens, int)
            or max_output_tokens <= 0
        ):
            raise ValueError("max_output_tokens must be a positive whole number or None")
        if price is None or not price.known:
            raise UnknownPrice(
                f"price for model {model!r} is unknown; set both prices or mark it free"
            )

        with transaction(self._store.connection) as db:
            run = self._read_run(db, run_id)
            if max_output_tokens is None:
                if run["limit_micros"] > 0:
                    raise ModelCapMissing(
                        f"model {model!r} has no total output cap and cannot run with a money limit"
                    )
                if not price.free:
                    raise BudgetExceeded(
                        f"paid model {model!r} cannot run with a zero money limit",
                        reason="money",
                    )
                worst = 0
            else:
                worst = worst_case_micros(
                    prompt_bytes=prompt_bytes,
                    max_output_tokens=max_output_tokens,
                    price=price,
                )

            limit_requests = run["limit_requests"]
            if limit_requests is not None:
                used_requests = db.execute(_MODEL_REQUESTS_SQL, (run_id,)).fetchone()["total"]
                if used_requests >= limit_requests:
                    raise BudgetExceeded(
                        f"model request limit reached ({used_requests}/{limit_requests})",
                        reason="requests",
                    )

            counted = db.execute(_COUNTED_SQL, (run_id,)).fetchone()["total"]
            if counted + worst > run["limit_micros"]:
                raise BudgetExceeded(
                    f"call would pass the money limit: {counted + worst} > "
                    f"{run['limit_micros']} micro-dollars",
                    reason="money",
                )

            cursor = db.execute(
                """
                INSERT INTO spending (
                  run_id, job_id, service, model, reserved_micros, state, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    job_id,
                    service,
                    model,
                    worst,
                    SpendingState.RESERVED.value,
                    utc_now(),
                ),
            )
            reservation_id = int(cursor.lastrowid)
            return Reservation(
                id=reservation_id,
                run_id=run_id,
                service=service,
                model=model,
                reserved_micros=worst,
                price=price,
            )

    def reserve_search(
        self,
        *,
        run_id: str,
        service: str,
        price_micros: int | None,
        job_id: int | None = None,
    ) -> Reservation:
        """Save a search reservation using its fixed per-request price."""
        self._validate_text(run_id, "run_id")
        self._validate_text(service, "service")
        if price_micros is None:
            raise UnknownPrice(f"price for search service {service!r} is unknown")
        price_micros = _require_micros(price_micros, "price_micros")

        with transaction(self._store.connection) as db:
            run = self._read_run(db, run_id)
            counted = db.execute(_COUNTED_SQL, (run_id,)).fetchone()["total"]
            if counted + price_micros > run["limit_micros"]:
                raise BudgetExceeded(
                    f"search call would pass the money limit: {counted + price_micros} > "
                    f"{run['limit_micros']} micro-dollars",
                    reason="money",
                )
            cursor = db.execute(
                """
                INSERT INTO spending (
                  run_id, job_id, service, model, reserved_micros, state, created_at
                ) VALUES (?, ?, ?, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    job_id,
                    service,
                    price_micros,
                    SpendingState.RESERVED.value,
                    utc_now(),
                ),
            )
            return Reservation(
                id=int(cursor.lastrowid),
                run_id=run_id,
                service=service,
                model=None,
                reserved_micros=price_micros,
                price=None,
            )

    @staticmethod
    def _require_open_row(db: Any, reservation: Reservation) -> Any:
        row = db.execute(
            "SELECT run_id, model, state, reserved_micros FROM spending WHERE id = ?",
            (reservation.id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"reservation {reservation.id} does not exist")
        if row["run_id"] != reservation.run_id:
            raise ValueError(f"reservation {reservation.id} belongs to another run")
        if row["state"] != SpendingState.RESERVED.value:
            raise ValueError(f"reservation {reservation.id} is {row['state']}, not reserved")
        return row

    def settle_model(
        self,
        reservation: Reservation,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cost_micros: int | None = None,
    ) -> int | None:
        """Settle one model call with real usage; return the counted cost.

        A provider-reported cost wins. Otherwise token usage is priced from the
        reservation's model price. If the provider gave too little usage to know
        the cost, the row becomes ``unknown`` and its full reservation stays counted.
        """
        if reservation.model is None or reservation.price is None:
            raise ValueError("settle_model needs a model reservation with a known price")
        input_tokens = _require_tokens(input_tokens, "input_tokens")
        output_tokens = _require_tokens(output_tokens, "output_tokens")
        if cost_micros is not None:
            cost_micros = _require_micros(cost_micros, "cost_micros")
        price = reservation.price
        if not price.known:
            raise UnknownPrice(f"price for model {reservation.model!r} is unknown")

        if cost_micros is not None:
            state = SpendingState.SETTLED.value
            actual: int | None = cost_micros
        elif price.free:
            if input_tokens is not None and output_tokens is not None:
                state = SpendingState.SETTLED.value
                actual = 0
            else:
                state = SpendingState.UNKNOWN.value
                actual = None
        elif input_tokens is not None and output_tokens is not None:
            state = SpendingState.SETTLED.value
            actual = usage_micros(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                price=price,
            )
        else:
            state = SpendingState.UNKNOWN.value
            actual = None

        with transaction(self._store.connection) as db:
            self._require_open_row(db, reservation)
            cursor = db.execute(
                """
                UPDATE spending
                SET state = ?, actual_micros = ?, input_tokens = ?, output_tokens = ?
                WHERE id = ? AND state = 'reserved'
                """,
                (state, actual, input_tokens, output_tokens, reservation.id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"reservation {reservation.id} is no longer reserved")
        return actual

    def settle_search(
        self,
        reservation: Reservation,
        *,
        actual_micros: int | None = None,
    ) -> int:
        """Settle one search call; without a reported cost, charge its fixed price."""
        if reservation.model is not None:
            raise ValueError("settle_search needs a search reservation")
        if actual_micros is not None:
            actual_micros = _require_micros(actual_micros, "actual_micros")
        actual = reservation.reserved_micros if actual_micros is None else actual_micros
        with transaction(self._store.connection) as db:
            self._require_open_row(db, reservation)
            cursor = db.execute(
                """
                UPDATE spending
                SET state = ?, actual_micros = ?
                WHERE id = ? AND state = 'reserved'
                """,
                (SpendingState.SETTLED.value, actual, reservation.id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"reservation {reservation.id} is no longer reserved")
        return actual

    def release(self, reservation: Reservation) -> None:
        """Free a reservation for a call that did not start or was not billed.

        The row stays in ``spending`` and still counts toward ``max_requests`` for
        model rows, because every model row counts toward that limit.
        """
        with transaction(self._store.connection) as db:
            self._require_open_row(db, reservation)
            cursor = db.execute(
                """
                UPDATE spending
                SET state = ?, actual_micros = NULL
                WHERE id = ? AND state = 'reserved'
                """,
                (SpendingState.RELEASED.value, reservation.id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"reservation {reservation.id} is no longer reserved")

    def counted_micros(self, run_id: str) -> int:
        """Money counted against the limit: settled actuals, reservations and unknowns."""
        row = self._store.connection.execute(_COUNTED_SQL, (run_id,)).fetchone()
        return int(row["total"])

    def model_requests(self, run_id: str) -> int:
        """Every model row for the run, including retries and released reservations."""
        row = self._store.connection.execute(_MODEL_REQUESTS_SQL, (run_id,)).fetchone()
        return int(row["total"])


__all__ = [
    "MICROS_PER_USD",
    "Budget",
    "BudgetError",
    "BudgetExceeded",
    "ModelCapMissing",
    "ModelPrice",
    "Reservation",
    "UnknownPrice",
    "usage_micros",
    "worst_case_micros",
]
