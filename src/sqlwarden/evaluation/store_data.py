"""The store test set's data: a small, fictional online store (ADR 0042).

`generate()` builds every row from a fixed seed with Python's standard library, so the
same seed always gives the same rows (a test pins their hash). The data is messy in
common ways, so questions have to be read carefully:

- prices change: `order_items.unit_price` is what the customer paid, often not the
  product's current `list_price`;
- orders are cancelled or returned; a cancelled order may have no payment, or a refunded
  one; some payments fail before one succeeds; some orders are split between a gift
  card and a card;
- shipments can be late (delivered after `promised_by`), and orders shipped near the end
  of the data are still in transit (`delivered_at` is null);
- some values are missing: a customer's city or birth year, a new seller's rating, a
  product's brand, a review's title.

All timestamps are UTC. Orders run from 2023-01-01 to 2025-12-31.
"""

import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

SEED = 20261222  # fixed once, before any question was written

SCHEMA = """
CREATE TABLE categories (
    category_id integer PRIMARY KEY,
    name text NOT NULL,
    parent_id integer REFERENCES categories (category_id)
);
CREATE TABLE customers (
    customer_id integer PRIMARY KEY,
    first_name text NOT NULL,
    last_name text NOT NULL,
    email text NOT NULL UNIQUE,
    city text,
    country text NOT NULL,
    signup_date date NOT NULL,
    membership text NOT NULL,
    birth_year integer
);
CREATE TABLE sellers (
    seller_id integer PRIMARY KEY,
    name text NOT NULL,
    country text NOT NULL,
    joined_on date NOT NULL,
    rating numeric(2, 1)
);
CREATE TABLE products (
    product_id integer PRIMARY KEY,
    seller_id integer NOT NULL REFERENCES sellers (seller_id),
    category_id integer NOT NULL REFERENCES categories (category_id),
    name text NOT NULL,
    brand text,
    list_price numeric(10, 2) NOT NULL,
    created_on date NOT NULL,
    is_active boolean NOT NULL
);
CREATE TABLE orders (
    order_id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers (customer_id),
    ordered_at timestamptz NOT NULL,
    status text NOT NULL,
    shipping_fee numeric(8, 2) NOT NULL,
    coupon_code text
);
CREATE TABLE order_items (
    order_id integer NOT NULL REFERENCES orders (order_id),
    line_no integer NOT NULL,
    product_id integer NOT NULL REFERENCES products (product_id),
    quantity integer NOT NULL,
    unit_price numeric(10, 2) NOT NULL,
    discount numeric(4, 2) NOT NULL,
    PRIMARY KEY (order_id, line_no)
);
CREATE TABLE payments (
    payment_id integer PRIMARY KEY,
    order_id integer NOT NULL REFERENCES orders (order_id),
    method text NOT NULL,
    amount numeric(10, 2) NOT NULL,
    paid_at timestamptz NOT NULL,
    status text NOT NULL
);
CREATE TABLE shipments (
    shipment_id integer PRIMARY KEY,
    order_id integer NOT NULL UNIQUE REFERENCES orders (order_id),
    carrier text NOT NULL,
    shipped_at timestamptz NOT NULL,
    promised_by date NOT NULL,
    delivered_at timestamptz
);
CREATE TABLE reviews (
    review_id integer PRIMARY KEY,
    product_id integer NOT NULL REFERENCES products (product_id),
    customer_id integer NOT NULL REFERENCES customers (customer_id),
    rating integer NOT NULL,
    title text,
    reviewed_at timestamptz NOT NULL,
    verified_purchase boolean NOT NULL
);
"""

# Documentation a team would plausibly have written: some tables and columns, not all.
COMMENTS = """
COMMENT ON TABLE orders IS 'One row per customer order';
COMMENT ON COLUMN orders.status IS 'placed, shipped, delivered, cancelled or returned';
COMMENT ON COLUMN orders.shipping_fee IS 'Charged to the customer, in USD';
COMMENT ON TABLE order_items IS 'The products in an order, one row per line';
COMMENT ON COLUMN order_items.unit_price IS 'Price per unit when the order was placed, USD';
COMMENT ON COLUMN order_items.discount IS 'Fraction taken off the line, 0 to 0.5';
COMMENT ON COLUMN products.list_price IS 'Current price, USD';
COMMENT ON COLUMN products.is_active IS 'False when the product is no longer sold';
COMMENT ON COLUMN customers.membership IS 'basic or plus';
COMMENT ON COLUMN payments.status IS 'captured, refunded or failed';
COMMENT ON COLUMN payments.method IS 'card, wallet, bank_transfer, cash_on_delivery or gift_card';
COMMENT ON COLUMN shipments.promised_by IS 'Delivery date promised at checkout';
COMMENT ON COLUMN reviews.rating IS '1 to 5 stars';
COMMENT ON COLUMN categories.parent_id IS 'Null for a top-level category';
"""

TABLES = ("categories", "customers", "sellers", "products", "orders", "order_items",
          "payments", "shipments", "reviews")  # fmt: skip

CATEGORIES = {
    "Electronics": ["Phones", "Laptops", "Headphones", "Cameras", "Smart Home"],
    "Home & Kitchen": ["Cookware", "Furniture", "Bedding", "Lighting"],
    "Books": ["Fiction", "Non-fiction", "Children's Books", "Comics"],
    "Fashion": ["Men's Clothing", "Women's Clothing", "Shoes", "Watches"],
    "Sports & Outdoors": ["Fitness", "Camping", "Cycling"],
    "Beauty": ["Skincare", "Makeup", "Fragrance"],
    "Toys & Games": ["Board Games", "Puzzles", "Outdoor Toys"],
    "Grocery": ["Coffee & Tea", "Snacks"],
}
PRICE_RANGE = {  # top-level category -> typical list price range, USD
    "Electronics": (25, 1800), "Home & Kitchen": (12, 900), "Books": (6, 60),
    "Fashion": (10, 400), "Sports & Outdoors": (10, 700), "Beauty": (5, 150),
    "Toys & Games": (8, 120), "Grocery": (3, 45),
}  # fmt: skip
NOUNS = {
    "Phones": ["Smartphone", "Phone Case", "Charger"], "Laptops": ["Laptop", "Laptop Stand"],
    "Headphones": ["Wireless Earbuds", "Headphones"], "Cameras": ["Camera", "Tripod"],
    "Smart Home": ["Smart Speaker", "Smart Plug", "Doorbell Camera"],
    "Cookware": ["Frying Pan", "Saucepan", "Knife Set"], "Furniture": ["Desk", "Chair", "Shelf"],
    "Bedding": ["Duvet", "Pillow", "Sheet Set"], "Lighting": ["Desk Lamp", "Floor Lamp"],
    "Fiction": ["Novel"], "Non-fiction": ["Biography", "History Book"],
    "Children's Books": ["Picture Book"], "Comics": ["Graphic Novel"],
    "Men's Clothing": ["Jacket", "Shirt", "Jeans"], "Women's Clothing": ["Dress", "Coat"],
    "Shoes": ["Running Shoes", "Boots", "Sandals"], "Watches": ["Watch"],
    "Fitness": ["Yoga Mat", "Dumbbells"], "Camping": ["Tent", "Sleeping Bag"],
    "Cycling": ["Bike Helmet", "Bike Light"], "Skincare": ["Moisturizer", "Sunscreen"],
    "Makeup": ["Lipstick", "Mascara"], "Fragrance": ["Perfume"],
    "Board Games": ["Board Game"], "Puzzles": ["Jigsaw Puzzle"],
    "Outdoor Toys": ["Kite", "Water Blaster"], "Coffee & Tea": ["Coffee Beans", "Green Tea"],
    "Snacks": ["Trail Mix", "Dark Chocolate"],
}  # fmt: skip
ADJECTIVES = ["Classic", "Pro", "Lite", "Ultra", "Compact", "Deluxe", "Eco", "Max", "Mini",
              "Prime", "Essential", "Travel"]  # fmt: skip
BRANDS = ["Northwind", "Acme", "Bluepeak", "Corvel", "Duneway", "Everfield", "Fairlight",
          "Granite & Co", "Halcyon", "Ironbark", "Juniper", "Kestrel", "Lumen", "Maple Row",
          "Nimbus", "Orchard", "Pinecrest", "Quarry", "Redwing", "Solace"]  # fmt: skip
FIRST = ["Aarav", "Olivia", "Liam", "Emma", "Noah", "Ava", "Mateo", "Sophia", "Lucas", "Mia",
         "Arjun", "Isabella", "Ethan", "Amelia", "Diego", "Harper", "Kenji", "Zara", "Omar",
         "Chloe", "Ravi", "Grace", "Leo", "Priya", "Samuel", "Hana", "Felix", "Nora", "Yusuf",
         "Elena"]  # fmt: skip
LAST = ["Smith", "Patel", "Garcia", "Müller", "Kim", "Nguyen", "Brown", "Singh", "Rossi",
        "Silva", "Johnson", "Khan", "Lopez", "Martin", "Tanaka", "Wilson", "Chen", "Ahmed",
        "Novak", "Okafor"]  # fmt: skip
CITIES = {
    "United States": ["New York", "Chicago", "Austin", "Seattle", "Denver", "Boston"],
    "United Kingdom": ["London", "Manchester", "Leeds", "Bristol"],
    "India": ["Mumbai", "Bengaluru", "Delhi", "Pune", "Chennai"],
    "Germany": ["Berlin", "Munich", "Hamburg"],
    "Canada": ["Toronto", "Vancouver", "Montreal"],
}
COUNTRY_WEIGHTS = {"United States": 40, "United Kingdom": 15, "India": 25, "Germany": 10,
                   "Canada": 10}  # fmt: skip
SELLER_WORDS = ["Traders", "Outlet", "Goods", "Supply", "Store", "Market", "Depot", "Works"]
CARRIERS = {"SwiftShip": 40, "ParcelPoint": 30, "GlobalPost": 20, "QuickDrop": 10}
COUPONS = ["WELCOME10", "SPRING15", "SUMMER20", "BLACKFRIDAY", "LOYAL5"]
TITLES = ["Great value", "Works as described", "Not worth it", "Love it", "Okay",
          "Broke after a month", "Exceeded expectations", "Would buy again"]  # fmt: skip

START = date(2023, 1, 1)
END = date(2025, 12, 31)
CENT = Decimal("0.01")


def money(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class Store:
    rows: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)

    def digest(self) -> str:
        """SHA-256 over every row, in table order: pins the data a seed gives."""
        h = hashlib.sha256()
        for table in TABLES:
            for row in self.rows[table]:
                h.update(json.dumps([table, *map(str, row)], ensure_ascii=False).encode())
        return h.hexdigest()


def _when(rng: random.Random, first: date, last: date, power: float = 1.0) -> datetime:
    """A UTC time between two dates. A power below 1 makes later dates more likely, above 1
    earlier ones."""
    span = (last - first).days
    day = first + timedelta(days=int(span * rng.random() ** power))
    seconds = rng.randrange(24 * 3600)
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(seconds=seconds)


def generate(seed: int = SEED) -> Store:
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not a secret
    store = Store()

    # Categories: top level first, then their sub-categories.
    categories: list[tuple[Any, ...]] = []
    top_of: dict[int, str] = {}
    leaves: list[tuple[int, str]] = []
    next_id = 1
    for top in CATEGORIES:
        categories.append((next_id, top, None))
        top_id, next_id = next_id, next_id + 1
        top_of[top_id] = top
    for top_id, top in list(top_of.items()):
        for sub in CATEGORIES[top]:
            categories.append((next_id, sub, top_id))
            top_of[next_id] = top
            leaves.append((next_id, sub))
            next_id += 1
    store.rows["categories"] = categories

    # Customers.
    customers = []
    countries, weights = list(COUNTRY_WEIGHTS), list(COUNTRY_WEIGHTS.values())
    for cid in range(1, 2001):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        country = rng.choices(countries, weights)[0]
        city = None if rng.random() < 0.06 else rng.choice(CITIES[country])
        signup = _when(rng, date(2022, 6, 1), END, 1.6).date()
        membership = "plus" if rng.random() < 0.22 else "basic"
        birth = None if rng.random() < 0.3 else rng.randint(1950, 2006)
        email = f"{first.lower()}.{last.lower()}{cid}@example.com".replace("ü", "u")
        customers.append((cid, first, last, email, city, country, signup, membership, birth))
    store.rows["customers"] = customers

    # Sellers.
    sellers = []
    for sid in range(1, 151):
        name = f"{rng.choice(BRANDS).split()[0]} {rng.choice(SELLER_WORDS)} {sid}"
        country = rng.choices(countries, weights)[0]
        joined = _when(rng, date(2021, 1, 1), date(2025, 9, 30), 1.5).date()
        seller_rating = (
            None
            if joined > date(2025, 3, 1)
            else money(rng.uniform(2.8, 5.0)).quantize(Decimal("0.1"))
        )
        sellers.append((sid, name, country, joined, seller_rating))
    store.rows["sellers"] = sellers

    # Products, with a hidden quality that drives their reviews.
    products = []
    quality: dict[int, float] = {}
    popularity: list[float] = []
    for pid in range(1, 1201):
        leaf_id, leaf = rng.choice(leaves)
        low, high = PRICE_RANGE[top_of[leaf_id]]
        price = money(low * (high / low) ** rng.random())
        name = f"{rng.choice(BRANDS) if rng.random() < 0.5 else rng.choice(ADJECTIVES)} " \
               f"{rng.choice(ADJECTIVES)} {rng.choice(NOUNS[leaf])}"  # fmt: skip
        brand = None if rng.random() < 0.08 else rng.choice(BRANDS)
        seller = rng.randint(1, 150)
        created = max(
            _when(rng, date(2022, 1, 1), date(2025, 10, 31), 1.8).date(), sellers[seller - 1][3]
        )
        active = rng.random() > 0.12
        products.append((pid, seller, leaf_id, name, brand, price, created, active))
        quality[pid] = rng.uniform(2.2, 4.9)
        popularity.append(rng.paretovariate(1.4))
    store.rows["products"] = products

    # Orders, their lines, payments and shipments. A few customers buy far more often.
    orders, items, payments, shipments = [], [], [], []
    bought: list[tuple[int, int, datetime]] = []  # customer, product, delivered
    payment_id = shipment_id = 0
    product_ids = [p[0] for p in products]
    loyalty = [rng.paretovariate(1.6) for _ in customers]
    for oid in range(1, 20001):
        customer = rng.choices(customers, loyalty)[0]
        ordered_at = _when(rng, max(customer[6], START), END, 0.85)
        r = rng.random()
        status = "cancelled" if r < 0.07 else "returned" if r < 0.12 else "delivered"
        fee = rng.choice([Decimal("0.00"), Decimal("0.00"), Decimal("4.99"), Decimal("7.99")])
        if customer[7] == "plus":
            fee = Decimal("0.00")
        coupon = rng.choice(COUPONS) if rng.random() < 0.15 else None
        total = Decimal("0.00")
        chosen: list[int] = []
        for _ in range(min(1 + int(rng.expovariate(0.9)), 6)):
            for _try in range(30):  # a product listed before the order, not yet in it
                pid = rng.choices(product_ids, popularity)[0]
                if pid not in chosen and products[pid - 1][6] <= ordered_at.date():
                    chosen.append(pid)
                    break
        for line_no, pid in enumerate(chosen, start=1):
            unit = money(products[pid - 1][5] * Decimal(str(rng.uniform(0.85, 1.1))))
            qty = 1 if rng.random() < 0.75 else rng.randint(2, 4)
            discount = Decimal("0.00") if rng.random() < 0.8 else Decimal(rng.choice(
                ["0.05", "0.10", "0.15", "0.20", "0.50"]))  # fmt: skip
            items.append((oid, line_no, pid, qty, unit, discount))
            total += money(unit * qty * (1 - discount))
        total += fee

        # Payments: cancelled orders may never be paid; some attempts fail first.
        paid_at = ordered_at + timedelta(minutes=rng.randint(0, 90))
        if not (status == "cancelled" and rng.random() < 0.5):
            if rng.random() < 0.05:
                payment_id += 1
                payments.append((payment_id, oid, "card", total, paid_at, "failed"))
                paid_at += timedelta(minutes=rng.randint(1, 30))
            final = "refunded" if status in ("cancelled", "returned") else "captured"
            method = rng.choices(["card", "wallet", "bank_transfer", "cash_on_delivery"],
                                 [55, 25, 10, 10])[0]  # fmt: skip
            if rng.random() < 0.08 and total > 30:
                gift = money(min(total - Decimal("5"), Decimal(rng.choice([10, 25, 50]))))
                payments.append((payment_id + 1, oid, "gift_card", gift, paid_at, final))
                payments.append((payment_id + 2, oid, "card", total - gift, paid_at, final))
                payment_id += 2
            else:
                payment_id += 1
                payments.append((payment_id, oid, method, total, paid_at, final))

        # Shipments: none for cancelled orders, nor for some placed in the last two days;
        # some are late, and some are still in transit when the data ends.
        if status != "cancelled":
            if ordered_at.date() > END - timedelta(days=2) and rng.random() < 0.5:
                status = "placed"
            else:
                shipped_at = ordered_at + timedelta(hours=rng.randint(4, 72))
                promised = (ordered_at + timedelta(days=rng.choice([5, 7]))).date()
                slow = rng.random() < 0.12
                delivered: datetime | None = shipped_at + timedelta(
                    hours=rng.randint(72, 24 * 10) if slow else rng.randint(20, 72)
                )
                if delivered is not None and delivered.date() > END:
                    delivered, status = None, "shipped"
                shipment_id += 1
                carrier = rng.choices(list(CARRIERS), list(CARRIERS.values()))[0]
                shipments.append((shipment_id, oid, carrier, shipped_at, promised, delivered))
                if delivered is not None:
                    bought.extend((customer[0], pid, delivered) for pid in chosen)
        orders.append((oid, customer[0], ordered_at, status, fee, coupon))
    store.rows.update(orders=orders, order_items=items, payments=payments, shipments=shipments)

    # Reviews: mostly from buyers, a few unverified.
    reviews = []
    seen: set[tuple[int, int]] = set()
    review_id = 0
    for customer_id, pid, delivered in bought:
        if rng.random() > 0.3 or (customer_id, pid) in seen:
            continue
        seen.add((customer_id, pid))
        review_id += 1
        rating = max(1, min(5, round(rng.gauss(quality[pid], 0.9))))
        title = None if rng.random() < 0.25 else rng.choice(TITLES)
        at = delivered + timedelta(days=rng.randint(1, 40))
        if at.date() > END:
            continue
        reviews.append((review_id, pid, customer_id, rating, title, at, True))
    for _ in range(400):
        pid, customer_id = rng.choice(product_ids), rng.randint(1, 2000)
        if (customer_id, pid) in seen:
            continue
        seen.add((customer_id, pid))
        review_id += 1
        rating = rng.choice([1, 1, 2, 5, 5, 5])
        at = _when(rng, START, END)
        reviews.append((review_id, pid, customer_id, rating, rng.choice(TITLES), at, False))
    store.rows["reviews"] = reviews
    return store
