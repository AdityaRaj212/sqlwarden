"""The store test set's generated data (ADR 0042): same seed, same rows, consistent."""

from collections import defaultdict
from decimal import Decimal

import pytest

from sqlwarden.evaluation.store_data import END, START, Store, generate, money

# Pinned when the questions were written: a change here changes every gold answer.
DIGEST = "fc1a18393bc3738dae484f38e92f84ae719139d58b2a1e739891997eeebe9d4f"


@pytest.fixture(scope="module")
def store() -> Store:
    return generate()


def test_the_seed_gives_the_pinned_rows(store: Store) -> None:
    assert store.digest() == DIGEST


def test_another_seed_gives_other_rows(store: Store) -> None:
    assert generate(seed=1).digest() != store.digest()


def test_every_reference_points_at_a_row(store: Store) -> None:
    ids = {t: {r[0] for r in store.rows[t]} for t in ("customers", "sellers", "products",
                                                       "orders", "categories")}  # fmt: skip
    assert {r[2] for r in store.rows["categories"]} - {None} <= ids["categories"]
    assert {r[1] for r in store.rows["products"]} <= ids["sellers"]
    assert {r[2] for r in store.rows["products"]} <= ids["categories"]
    assert {r[1] for r in store.rows["orders"]} <= ids["customers"]
    for table in ("order_items", "payments", "shipments"):
        assert {r[0] if table == "order_items" else r[1] for r in store.rows[table]} <= ids[
            "orders"
        ]
    assert {r[2] for r in store.rows["order_items"]} <= ids["products"]
    assert {r[1] for r in store.rows["reviews"]} <= ids["products"]
    assert {r[2] for r in store.rows["reviews"]} <= ids["customers"]


def test_dates_follow_each_other(store: Store) -> None:
    customers = {c[0]: c for c in store.rows["customers"]}
    products = {p[0]: p for p in store.rows["products"]}
    orders = {o[0]: o for o in store.rows["orders"]}
    for order in orders.values():
        assert START <= order[2].date() <= END
        assert order[2].date() >= customers[order[1]][6]  # after the customer signed up
    for item in store.rows["order_items"]:
        assert products[item[2]][6] <= orders[item[0]][2].date()  # listed before it sold
    for shipment in store.rows["shipments"]:
        assert shipment[3] > orders[shipment[1]][2]
        assert shipment[5] is None or shipment[5] > shipment[3]
    assert all(r[5].date() <= END for r in store.rows["reviews"])


def test_payments_add_up_to_the_order(store: Store) -> None:
    due: dict[int, Decimal] = defaultdict(Decimal)
    fee = {o[0]: o[4] for o in store.rows["orders"]}
    for order_id, _, _, qty, unit, discount in store.rows["order_items"]:
        due[order_id] += money(unit * qty * (1 - discount))
    paid: dict[int, Decimal] = defaultdict(Decimal)
    for _, order_id, _, amount, _, status in store.rows["payments"]:
        if status != "failed":
            paid[order_id] += amount
    for order_id, amount in paid.items():
        assert amount == due[order_id] + fee[order_id]


def test_statuses_match_payments_and_shipments(store: Store) -> None:
    shipped = {s[1]: s for s in store.rows["shipments"]}
    statuses = {p[1]: p[5] for p in store.rows["payments"] if p[5] != "failed"}
    for order_id, _, _, status, _, _ in store.rows["orders"]:
        if status == "cancelled":
            assert order_id not in shipped and statuses.get(order_id, "refunded") == "refunded"
        if status == "returned":
            assert statuses[order_id] == "refunded" and shipped[order_id][5] is not None
        if status == "shipped":
            assert shipped[order_id][5] is None
        if status in ("delivered", "returned"):
            assert shipped[order_id][5] is not None


def test_the_data_is_messy_in_the_documented_ways(store: Store) -> None:
    items = store.rows["order_items"]
    list_price = {p[0]: p[5] for p in store.rows["products"]}
    assert sum(i[4] != list_price[i[2]] for i in items) > len(items) / 2  # prices changed
    assert any(c[4] is None for c in store.rows["customers"])  # no city
    assert any(s[4] is None for s in store.rows["sellers"])  # new seller, no rating
    assert any(p[4] is None for p in store.rows["products"])  # no brand
    assert any(p[2] == "gift_card" for p in store.rows["payments"])  # split payments
    assert any(p[5] == "failed" for p in store.rows["payments"])
    late = [s for s in store.rows["shipments"] if s[5] is not None and s[5].date() > s[4]]
    assert 0.05 < len(late) / len(store.rows["shipments"]) < 0.2
