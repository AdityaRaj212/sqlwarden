-- A small, made-up bookshop database for trying sqlwarden (docs/onboarding.md).
-- Every name and number here is invented. PostgreSQL runs this file once, when the
-- sample-db container first starts with an empty volume.

CREATE SCHEMA shop;

CREATE TABLE shop.authors (
    id      integer PRIMARY KEY,
    name    text NOT NULL,
    country text NOT NULL
);

CREATE TABLE shop.books (
    id             integer PRIMARY KEY,
    title          text NOT NULL,
    author_id      integer NOT NULL REFERENCES shop.authors,
    genre          text NOT NULL,
    published_year integer NOT NULL,
    price          numeric(6, 2) NOT NULL
);

CREATE TABLE shop.customers (
    id        integer PRIMARY KEY,
    name      text NOT NULL,
    email     text NOT NULL,          -- personal data: excluded in the example config
    city      text NOT NULL,
    joined_on date NOT NULL
);

CREATE TABLE shop.orders (
    id          integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES shop.customers,
    ordered_at  timestamptz NOT NULL,
    status      text NOT NULL CHECK (status IN ('placed', 'shipped', 'delivered', 'cancelled'))
);

CREATE TABLE shop.order_items (
    order_id   integer NOT NULL REFERENCES shop.orders,
    book_id    integer NOT NULL REFERENCES shop.books,
    quantity   integer NOT NULL CHECK (quantity > 0),
    unit_price numeric(6, 2) NOT NULL,
    PRIMARY KEY (order_id, book_id)
);

INSERT INTO shop.authors VALUES
    (1, 'Mara Ellison', 'Ireland'),
    (2, 'Tomas Reyka', 'Czechia'),
    (3, 'Ines Calloway', 'Portugal'),
    (4, 'Kofi Asante', 'Ghana'),
    (5, 'Lena Vahl', 'Germany'),
    (6, 'Arjun Mehra', 'India'),
    (7, 'Sofia Brandt', 'Sweden'),
    (8, 'Hugo Ferrant', 'France');

INSERT INTO shop.books VALUES
    (1, 'The Salt Orchard', 1, 'fiction', 2019, 14.99),
    (2, 'Northern Ledger', 1, 'fiction', 2022, 16.50),
    (3, 'Glass Rivers', 2, 'fantasy', 2017, 12.00),
    (4, 'The Clockmaker''s Debt', 2, 'fantasy', 2021, 18.25),
    (5, 'Small Kitchens', 3, 'cooking', 2020, 24.00),
    (6, 'Bread Without Hurry', 3, 'cooking', 2023, 27.50),
    (7, 'Harbour Lights', 4, 'fiction', 2018, 11.75),
    (8, 'The Long Rains', 4, 'history', 2016, 21.00),
    (9, 'Counting Stars', 5, 'science', 2021, 19.90),
    (10, 'Atoms at Breakfast', 5, 'science', 2024, 22.40),
    (11, 'Monsoon Accounts', 6, 'history', 2019, 20.00),
    (12, 'The Quiet Engineer', 6, 'science', 2022, 25.00),
    (13, 'Winter Trails', 7, 'travel', 2018, 17.30),
    (14, 'Islands of Fog', 7, 'travel', 2023, 19.00),
    (15, 'Paper Cities', 8, 'fiction', 2020, 13.40),
    (16, 'The Ninth Garden', 8, 'fantasy', 2024, 15.80);

INSERT INTO shop.customers VALUES
    (1, 'Ana Duarte', 'ana.duarte@example.com', 'Lisbon', '2022-01-14'),
    (2, 'Ben Okafor', 'ben.okafor@example.com', 'Lagos', '2022-03-02'),
    (3, 'Chloe Martin', 'chloe.martin@example.com', 'Lyon', '2022-06-21'),
    (4, 'Dev Raman', 'dev.raman@example.com', 'Pune', '2022-09-09'),
    (5, 'Elif Kaya', 'elif.kaya@example.com', 'Izmir', '2023-01-30'),
    (6, 'Finn Larsen', 'finn.larsen@example.com', 'Bergen', '2023-04-18'),
    (7, 'Grace Lin', 'grace.lin@example.com', 'Taipei', '2023-07-07'),
    (8, 'Hamid Noor', 'hamid.noor@example.com', 'Lisbon', '2023-10-11'),
    (9, 'Isla Grant', 'isla.grant@example.com', 'Glasgow', '2024-02-25'),
    (10, 'Jonas Weber', 'jonas.weber@example.com', 'Lyon', '2024-05-05');

-- 40 orders, two items each, spread over 2024; every value follows from the order number.
INSERT INTO shop.orders
SELECT n,
       (n * 7) % 10 + 1,
       timestamptz '2024-01-03 10:00+00' + (n * 9) * interval '1 day' + (n % 8) * interval '1 hour',
       CASE WHEN n % 11 = 0 THEN 'cancelled'
            WHEN n > 36 THEN 'placed'
            WHEN n > 30 THEN 'shipped'
            ELSE 'delivered' END
FROM generate_series(1, 40) AS n;

INSERT INTO shop.order_items
SELECT o.id, b.id, (o.id + b.id) % 3 + 1, b.price
FROM shop.orders AS o
JOIN shop.books AS b ON b.id IN ((o.id * 5) % 16 + 1, (o.id * 3 + 7) % 16 + 1)
ORDER BY o.id, b.id;
