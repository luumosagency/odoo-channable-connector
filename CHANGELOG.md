# Changelog

## 18.0.1.0.0 (unreleased)

First public version of Channable Connector by Luumos.

- Connections to one or more Channable projects, with a connection test and
  neutralization on test and staging copies.
- Marketplace orders become sales orders, with customer, addresses, ship-by
  date, shipping, fees and discounts. Prices follow the taxes of the order,
  and the total is checked before the order is confirmed.
- Shipments with tracking number and transporter, also in several parcels.
- Cancellations in both directions, with a waiting time before the
  marketplace is told.
- Marketplace returns with reason, receipt and decision; optional acceptance
  when the goods have been received.
- Stock updates for changed quantities, with buffer, location, categories and
  a regular full update.
- Private XML product feed with prices, stock, attributes and images.
- Task queue with retries and to-dos that close themselves, and a request log.
- Translations: German, French and Italian, plus Swiss German (`ss` instead
  of `ß`).
