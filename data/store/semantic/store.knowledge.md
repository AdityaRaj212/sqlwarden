# Business definitions for the store (written with the test questions, ADR 0042)

## GMV (gross merchandise value)
The value of the products sold: the sum over order lines of quantity × unit_price × (1 − discount), for orders that were not cancelled. Returned orders count. Shipping fees do not count.

## Net revenue
GMV without returned orders: the same sum, only for orders whose status is not cancelled and not returned.

## Average order value (AOV)
GMV divided by the number of orders that were not cancelled, over the same period.

## Active customer
A customer with at least one order that was not cancelled in the period asked about. A customer who only has cancelled orders in that period is not active.

## Repeat buyer
A customer with two or more orders that were not cancelled, over all time unless a period is given.

## Late delivery
A delivered shipment whose delivered_at date (in UTC) is after its promised_by date. A shipment still in transit (delivered_at is null) is neither late nor on time.

## On-time delivery rate
Delivered shipments that were not late, divided by all delivered shipments, as a percentage.

## Return rate
Orders with status returned, divided by orders that reached the customer (status delivered or returned), as a percentage.

## Basket size
The number of units in an order: the sum of quantity over its lines.

## Fiscal year
The store's fiscal year starts on 1 April. FY2025 runs from 2025-04-01 to 2026-03-31, so FY2024 runs from 2024-04-01 to 2025-03-31. Dates are UTC.

## Top-rated product
A product with at least 5 reviews and an average rating of 4.5 or more. All reviews count, verified or not.

## Dormant seller
A seller that had joined before the year asked about began, none of whose products appear in an order that was not cancelled during that year. A seller who joined during the year is not dormant, however little it sold.

## Plus member
A customer whose membership is plus. Plus members pay no shipping fee.

## Refund
A payment whose status is refunded. Failed payments are not refunds and were never charged.
