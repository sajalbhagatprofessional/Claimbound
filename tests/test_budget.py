import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest

from claimbound.budget import (
    Budget,
    BudgetExceeded,
    ModelCapMissing,
    ModelPrice,
    UnknownPrice,
    usage_micros,
    worst_case_micros,
)
from claimbound.store import Store


def new_run(store: Store, *, limit_micros: int = 1000, limit_requests: int | None = None) -> str:
    return store.create_run(
        question="Which option is cheaper?",
        request={"question": "Which option is cheaper?"},
        config={},
        limit_micros=limit_micros,
        limit_seconds=60,
        limit_requests=limit_requests,
    )


def spending_row(store: Store, reservation_id: int):
    return store.connection.execute(
        "SELECT * FROM spending WHERE id = ?", (reservation_id,)
    ).fetchone()


def test_reserve_settle_and_count_with_token_usage(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=1000)
        price = ModelPrice(input_usd_per_million=Decimal("2"), output_usd_per_million=Decimal("5"))

        reservation = budget.reserve_model(
            run_id=run_id,
            model="paid/model",
            price=price,
            prompt_bytes=100,
            max_output_tokens=50,
            service="openrouter",
        )
        assert reservation.id > 0
        assert reservation.reserved_micros == 450  # 100 * $2/M + 50 * $5/M
        assert reservation.model == "paid/model"
        assert reservation.service == "openrouter"
        assert reservation.price is price
        assert budget.counted_micros(run_id) == 450
        assert budget.model_requests(run_id) == 1

        row = spending_row(store, reservation.id)
        assert row["state"] == "reserved"
        assert row["reserved_micros"] == 450
        assert row["actual_micros"] is None
        assert row["input_tokens"] is None
        assert row["output_tokens"] is None

        actual = budget.settle_model(reservation, input_tokens=80, output_tokens=20)
        assert actual == 260  # 80 * $2/M + 20 * $5/M
        row = spending_row(store, reservation.id)
        assert row["state"] == "settled"
        assert row["actual_micros"] == 260
        assert row["input_tokens"] == 80
        assert row["output_tokens"] == 20
        assert budget.counted_micros(run_id) == 260
        assert budget.model_requests(run_id) == 1

        second = budget.reserve_model(
            run_id=run_id,
            model="paid/model",
            price=price,
            prompt_bytes=100,
            max_output_tokens=50,
        )
        assert budget.counted_micros(run_id) == 710
        assert budget.settle_model(second, input_tokens=0, output_tokens=0, cost_micros=123) == 123
        row = spending_row(store, second.id)
        assert row["state"] == "settled"
        assert row["actual_micros"] == 123
        assert budget.counted_micros(run_id) == 383


def test_provider_cost_wins_and_missing_usage_becomes_unknown(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=10_000)
        price = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))

        reported = budget.reserve_model(
            run_id=run_id,
            model="paid/model",
            price=price,
            prompt_bytes=10,
            max_output_tokens=90,
        )
        assert (
            budget.settle_model(reported, input_tokens=5, output_tokens=None, cost_micros=77) == 77
        )
        row = spending_row(store, reported.id)
        assert row["state"] == "settled"
        assert row["actual_micros"] == 77
        assert row["input_tokens"] == 5
        assert row["output_tokens"] is None

        partial = budget.reserve_model(
            run_id=run_id,
            model="paid/model",
            price=price,
            prompt_bytes=10,
            max_output_tokens=90,
        )
        assert budget.settle_model(partial, input_tokens=10, output_tokens=None) is None
        row = spending_row(store, partial.id)
        assert row["state"] == "unknown"
        assert row["actual_micros"] is None
        assert row["input_tokens"] == 10
        assert row["reserved_micros"] == 100
        assert budget.counted_micros(run_id) == 177
        assert budget.model_requests(run_id) == 2


def test_free_model_is_allowed_with_zero_limit_and_paid_is_refused(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=0)
        paid = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))

        with pytest.raises(BudgetExceeded) as caught:
            budget.reserve_model(
                run_id=run_id,
                model="paid/model",
                price=paid,
                prompt_bytes=1,
                max_output_tokens=1,
            )
        assert caught.value.reason == "money"
        assert store.connection.execute("SELECT COUNT(*) FROM spending").fetchone()[0] == 0

        free = ModelPrice(free=True)
        reservation = budget.reserve_model(
            run_id=run_id,
            model="free/model",
            price=free,
            prompt_bytes=100,
            max_output_tokens=1000,
        )
        assert reservation.reserved_micros == 0
        assert budget.counted_micros(run_id) == 0
        assert budget.model_requests(run_id) == 1
        assert budget.settle_model(reservation, input_tokens=10, output_tokens=20) == 0
        row = spending_row(store, reservation.id)
        assert row["state"] == "settled"
        assert row["actual_micros"] == 0

        no_usage = budget.reserve_model(
            run_id=run_id,
            model="free/model",
            price=free,
            prompt_bytes=100,
            max_output_tokens=1000,
        )
        assert budget.settle_model(no_usage, input_tokens=None, output_tokens=None) is None
        row = spending_row(store, no_usage.id)
        assert row["state"] == "unknown"
        assert row["actual_micros"] is None

        with pytest.raises(BudgetExceeded) as caught:
            budget.reserve_search(run_id=run_id, service="paid-search", price_micros=1)
        assert caught.value.reason == "money"
        search = budget.reserve_search(run_id=run_id, service="free-search", price_micros=0)
        assert search.reserved_micros == 0
        assert budget.settle_search(search) == 0
        assert budget.counted_micros(run_id) == 0
        assert budget.model_requests(run_id) == 2


def test_unknown_price_refused_without_a_spending_row(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=1000)
        unknown_prices = [
            None,
            ModelPrice(),
            ModelPrice(input_usd_per_million=Decimal("1")),
            ModelPrice(output_usd_per_million=Decimal("1")),
        ]
        for price in unknown_prices:
            with pytest.raises(UnknownPrice):
                budget.reserve_model(
                    run_id=run_id,
                    model="unknown/model",
                    price=price,
                    prompt_bytes=1,
                    max_output_tokens=1,
                )
        with pytest.raises(UnknownPrice):
            budget.reserve_search(run_id=run_id, service="search", price_micros=None)

        assert store.connection.execute("SELECT COUNT(*) FROM spending").fetchone()[0] == 0
        assert budget.counted_micros(run_id) == 0
        assert budget.model_requests(run_id) == 0


def test_model_price_validation_and_rounded_up_worst_case():
    with pytest.raises(ValueError):
        ModelPrice(input_usd_per_million=-1, output_usd_per_million=1)
    with pytest.raises(ValueError):
        ModelPrice(input_usd_per_million="not-a-number", output_usd_per_million=1)
    with pytest.raises(ValueError):
        ModelPrice(input_usd_per_million=True, output_usd_per_million=1)
    with pytest.raises(ValueError):
        ModelPrice(input_usd_per_million=1, output_usd_per_million=float("inf"))

    price = ModelPrice(input_usd_per_million="0.1", output_usd_per_million="0.2")
    assert price.input_usd_per_million == Decimal("0.1")
    assert price.known
    # 7 * 0.1 + 3 * 0.2 = 1.3 micro-dollars, rounded up to 2.
    assert worst_case_micros(prompt_bytes=7, max_output_tokens=3, price=price) == 2
    assert usage_micros(input_tokens=7, output_tokens=3, price=price) == 2
    assert worst_case_micros(prompt_bytes=0, max_output_tokens=1, price=ModelPrice(free=True)) == 0
    with pytest.raises(UnknownPrice):
        worst_case_micros(prompt_bytes=1, max_output_tokens=1, price=ModelPrice())
    with pytest.raises(ValueError):
        worst_case_micros(prompt_bytes=-1, max_output_tokens=1, price=price)
    with pytest.raises(ValueError):
        usage_micros(input_tokens=1, output_tokens=-1, price=price)


def test_max_requests_counts_every_model_row_and_ignores_searches(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=1_000_000, limit_requests=3)
        free = ModelPrice(free=True)

        first = budget.reserve_model(
            run_id=run_id, model="free/model", price=free, prompt_bytes=1, max_output_tokens=1
        )
        budget.settle_model(first, input_tokens=1, output_tokens=1)
        second = budget.reserve_model(
            run_id=run_id, model="free/model", price=free, prompt_bytes=1, max_output_tokens=1
        )
        budget.settle_model(second, cost_micros=0)
        third = budget.reserve_model(
            run_id=run_id, model="free/model", price=free, prompt_bytes=1, max_output_tokens=1
        )
        budget.release(third)
        assert budget.model_requests(run_id) == 3

        with pytest.raises(BudgetExceeded) as caught:
            budget.reserve_model(
                run_id=run_id,
                model="free/model",
                price=free,
                prompt_bytes=1,
                max_output_tokens=1,
            )
        assert caught.value.reason == "requests"
        assert "3/3" in str(caught.value)

        search = budget.reserve_search(run_id=run_id, service="searxng", price_micros=10)
        assert search.model is None
        budget.settle_search(search)
        assert budget.model_requests(run_id) == 3
        assert budget.counted_micros(run_id) == 10


def test_release_returns_money_and_closed_reservations_are_rejected(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=100)
        price = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))

        first = budget.reserve_model(
            run_id=run_id, model="paid/model", price=price, prompt_bytes=10, max_output_tokens=90
        )
        assert first.reserved_micros == 100
        with pytest.raises(BudgetExceeded) as caught:
            budget.reserve_model(
                run_id=run_id,
                model="paid/model",
                price=price,
                prompt_bytes=1,
                max_output_tokens=1,
            )
        assert caught.value.reason == "money"

        budget.release(first)
        row = spending_row(store, first.id)
        assert row["state"] == "released"
        assert row["actual_micros"] is None
        assert budget.counted_micros(run_id) == 0
        with pytest.raises(ValueError, match="not reserved"):
            budget.release(first)

        second = budget.reserve_model(
            run_id=run_id, model="paid/model", price=price, prompt_bytes=1, max_output_tokens=1
        )
        assert second.reserved_micros == 2
        assert budget.counted_micros(run_id) == 2
        with pytest.raises(ValueError, match="not reserved"):
            budget.settle_model(first, cost_micros=0)
        budget.settle_model(second, cost_micros=1)
        with pytest.raises(ValueError, match="not reserved"):
            budget.settle_model(second, cost_micros=2)
        assert budget.model_requests(run_id) == 2


def test_missing_total_output_cap_rules(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        paid = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))
        free = ModelPrice(free=True)
        run_id = new_run(store, limit_micros=100)

        with pytest.raises(ModelCapMissing):
            budget.reserve_model(
                run_id=run_id,
                model="paid/model",
                price=paid,
                prompt_bytes=1,
                max_output_tokens=None,
            )
        with pytest.raises(ModelCapMissing):
            budget.reserve_model(
                run_id=run_id,
                model="free/model",
                price=free,
                prompt_bytes=1,
                max_output_tokens=None,
            )
        assert store.connection.execute("SELECT COUNT(*) FROM spending").fetchone()[0] == 0

        zero_run = new_run(store, limit_micros=0)
        allowed = budget.reserve_model(
            run_id=zero_run,
            model="free/model",
            price=free,
            prompt_bytes=5,
            max_output_tokens=None,
        )
        assert allowed.reserved_micros == 0
        budget.release(allowed)
        with pytest.raises(BudgetExceeded) as caught:
            budget.reserve_model(
                run_id=zero_run,
                model="paid/model",
                price=paid,
                prompt_bytes=5,
                max_output_tokens=None,
            )
        assert caught.value.reason == "money"


def test_search_reservation_and_settlement_use_fixed_price(tmp_path):
    with Store(tmp_path) as store:
        budget = Budget(store)
        run_id = new_run(store, limit_micros=100)

        search = budget.reserve_search(run_id=run_id, service="tavily", price_micros=25)
        row = spending_row(store, search.id)
        assert row["model"] is None
        assert row["service"] == "tavily"
        assert row["state"] == "reserved"
        assert row["reserved_micros"] == 25
        assert budget.counted_micros(run_id) == 25
        assert budget.model_requests(run_id) == 0

        assert budget.settle_search(search) == 25
        row = spending_row(store, search.id)
        assert row["state"] == "settled"
        assert row["actual_micros"] == 25
        assert budget.counted_micros(run_id) == 25

        with pytest.raises(BudgetExceeded):
            budget.reserve_search(run_id=run_id, service="tavily", price_micros=76)
        second = budget.reserve_search(run_id=run_id, service="tavily", price_micros=75)
        assert budget.settle_search(second, actual_micros=50) == 50
        assert spending_row(store, second.id)["actual_micros"] == 50
        assert budget.counted_micros(run_id) == 75
        with pytest.raises(ValueError):
            budget.settle_model(second, cost_micros=0)

    with Store(tmp_path) as other_store:
        budget = Budget(other_store)
        run_id = new_run(other_store, limit_micros=100)
        model = budget.reserve_model(
            run_id=run_id,
            model="free/model",
            price=ModelPrice(free=True),
            prompt_bytes=1,
            max_output_tokens=1,
        )
        with pytest.raises(ValueError):
            budget.settle_search(model)


def test_fifty_concurrent_reservations_never_pass_the_limit(tmp_path):
    with Store(tmp_path) as store:
        run_id = new_run(store, limit_micros=1000)

    barrier = threading.Barrier(50)
    price = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))

    def worker(_index):
        with Store(tmp_path) as store:
            budget = Budget(store)
            barrier.wait(timeout=30)
            try:
                reservation = budget.reserve_model(
                    run_id=run_id,
                    model="paid/model",
                    price=price,
                    prompt_bytes=10,
                    max_output_tokens=90,
                )
            except BudgetExceeded:
                return None
            return reservation.reserved_micros

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(worker, range(50)))

    accepted = [value for value in results if value is not None]
    assert len(accepted) == 10  # each call costs 100 micros; limit is 1000
    assert sum(accepted) == 1000

    with Store(tmp_path) as store:
        budget = Budget(store)
        assert budget.counted_micros(run_id) == 1000
        row = store.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(reserved_micros), 0) FROM spending WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        assert row[0] == 10
        assert row[1] == 1000


def test_a_killed_process_mid_call_leaves_the_full_reservation_counted(tmp_path):
    with Store(tmp_path) as store:
        run_id = new_run(store, limit_micros=100)

    marker = tmp_path / "reserved.txt"
    script = (
        "import sys, time\n"
        "from decimal import Decimal\n"
        "from pathlib import Path\n"
        "from claimbound.budget import Budget, ModelPrice\n"
        "from claimbound.store import Store\n"
        "home, run_id, marker = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])\n"
        "price = ModelPrice(\n"
        "    input_usd_per_million=Decimal('1'), output_usd_per_million=Decimal('1')\n"
        ")\n"
        "with Store(home) as store:\n"
        "    budget = Budget(store)\n"
        "    reservation = budget.reserve_model(\n"
        "        run_id=run_id, model='paid/model', price=price,\n"
        "        prompt_bytes=10, max_output_tokens=90,\n"
        "    )\n"
        "    marker.write_text(str(reservation.id), encoding='utf-8')\n"
        "    time.sleep(60)\n"
    )
    project_root = Path(__file__).resolve().parents[1]
    src_dir = str(project_root / "src")
    env = {"PYTHONPATH": src_dir, "PATH": os.environ.get("PATH", "")}
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), run_id, str(marker)],
        cwd=str(project_root),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        if not marker.exists():
            process.kill()
            process.wait(timeout=10)
            stderr = process.stderr.read() if process.stderr else ""
            pytest.fail(f"child process did not make a reservation: {stderr}")
        reservation_id = int(marker.read_text(encoding="utf-8"))
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        if process.stderr is not None:
            process.stderr.close()

    price = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))
    with Store(tmp_path) as store:
        budget = Budget(store)
        row = spending_row(store, reservation_id)
        assert row["state"] == "reserved"
        assert row["reserved_micros"] == 100
        assert row["actual_micros"] is None
        assert budget.counted_micros(run_id) == 100
        with pytest.raises(BudgetExceeded) as caught:
            budget.reserve_model(
                run_id=run_id,
                model="paid/model",
                price=price,
                prompt_bytes=0,
                max_output_tokens=1,
            )
        assert caught.value.reason == "money"
