# Channable Connector for Odoo, by Luumos

An open-source Odoo module that connects Odoo to
[Channable](https://www.channable.com): **orders from your marketplaces become
sales orders**, and shipments, cancellations, return decisions and stock go
back to Amazon, Bol, Kaufland, Zalando and every other channel you run through
Channable.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.png">
  <img src="docs/banner-light.png" alt="Channable, connected to Odoo by Luumos" width="100%">
</picture></p>

Need it adapted to your marketplaces or your warehouse? See
[Work with Luumos](#work-with-luumos).

> **Status: pre-release.** The code is being prepared for its first tagged
> release. It is tested against Channable's published API description, with
> simulated answers, and has not been used with a live Channable account yet.
> Until that tag exists, expect breaking changes and do not install it on a
> production database.

## What it does

### Orders

- **Every new order is imported** every five minutes, with the customer, the
  invoice and delivery address, pickup points, the marketplace's ship-by date,
  comments and gift messages.
- **Prices match the marketplace:** the price the customer paid is converted
  to the taxes of the order, whether your products have prices with or without
  tax and whichever tax applies in the destination country. Shipping, fees and
  discounts become their own lines; a discount is split over the tax rates of
  the goods.
- **Checked before it is confirmed:** an order is confirmed automatically when
  it is paid and its total in Odoo equals the total on the marketplace. If not,
  it stays a quotation and the responsible person gets a to-do with both
  amounts. An order that is paid later is confirmed when the payment arrives.
- **Never half an order:** when an item matches no product, or more than one,
  nothing is created. The responsible person gets a to-do, and the order is
  imported by itself once the product is fixed.
- **Customers are not duplicated:** a customer with the same email address and
  name is reused, with new addresses added as contacts.

### Back to the marketplace

- **Shipments** with tracking number and carrier, as soon as the delivery is
  done. If the tracking number comes later, the shipment waits for it. Orders
  that ship in several parcels are reported item by item.
- **Cancellations** in both directions. A cancelled order is cancelled on the
  marketplace after a waiting time, so a mistake can be taken back. An order
  cancelled on the marketplace is cancelled in Odoo, unless it has already
  shipped: then a person is told.
- **Returns** appear in Odoo with the customer's reason and comment, linked to
  the order, with the receipt ready for your warehouse. Accept, reject or
  exchange with one button, or let the module accept a return when all its
  units have been received.
- **Stock** is sent whenever it changes, every five minutes, with an optional
  safety buffer, per warehouse or location, limited to the categories you
  choose. Kits are supported. A product you take off the marketplaces is set
  to 0 once.

### Product feed

A private XML link that Channable reads as an import: title, description,
price with and without tax, stock, EAN, category, attributes, weight, customs
data and images, even when you have no Odoo website. Choose a pricelist for
marketplace prices. The cost price stays out unless you switch it on.

### Built to keep running

- Every step is a task that is tried again after 5 minutes, 15 minutes, 1, 4
  and 12 hours. When it needs a person, they get a to-do that says what to
  fix, and the to-do closes itself when the task succeeds.
- Channable's request limit is respected, also with several projects.
- A lost answer does not lead to a false alarm: the module asks Channable
  whether the shipment or cancellation arrived.
- Every request is logged. Customer data is only kept for failed requests, and
  the log is deleted after 30 days.
- Test and staging copies are disconnected automatically when Odoo
  neutralizes the database.

In English, German (also Swiss German), French and Italian.

## Requirements

- Odoo 18.0, Community or Enterprise, on-premise or Odoo.sh.
- Inventory with delivery methods (the module depends on `stock_delivery`).
- A Channable plan with order synchronization and API access.

## Installation

1. Copy `channable_connector_by_luumos` into your addons path.
2. Update the Apps list and install **Channable Connector by Luumos**.
3. In Channable, create an API token under the API settings of your company.
   Note the company ID, and the project ID of the project with your
   marketplaces.
4. In Odoo, open **Channable → Configuration → Connections**, create a
   connection with these three values and press **Test Connection**.
5. Press **Update Transporter List**, then open each delivery method you use
   and choose its **Channable Transporter**.
6. Check the taxes of the three products *Marketplace Shipping*, *Marketplace
   Fee* and *Marketplace Discount*.
7. Switch on what you need: import orders, import returns, send stock.

Start with one marketplace: enter its name in **Only These Marketplaces**, for
example `bol`.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| Item ID in Channable | Internal Reference | The product field that Channable uses as item ID. The EAN and the reference are tried next. |
| Orders Since | Now | Only orders changed after this moment are read. It moves forward with every import. |
| Only These Marketplaces | Empty | Names separated by commas. Empty means all. |
| Confirm Orders | On | Confirms paid orders whose total matches. |
| Marketplace Prices Include Tax | On | Turn off if your channels send prices without tax. |
| Wait for the Tracking Number | On | Reports a shipment only once it has a tracking number. |
| Waiting Time (Minutes) | 15 | Time to take back a cancellation before the marketplace is told. |
| Create the Receipt | On | Prepares the incoming transfer for a return. |
| Accept on Receipt | Off | Accepts a return when all its units were received. The marketplace then refunds the customer. |
| Stock Buffer | 0 | Units held back from the marketplaces. |
| Send Everything Again Every (Hours) | 24 | A full stock update as a safety net. Otherwise only changes are sent. |

## Good to know

- **Prices go through the feed.** Channable's API accepts stock, but no
  prices. Price changes reach the marketplaces with the next import of the
  product feed in Channable.
- **Payments and invoices** are left to your accounting: marketplaces pay out
  in sums, so the module does not register payments.
- **Partial shipments** depend on the marketplace. Channable does not support
  them for some, such as Spartoo and Veepee.
- **An item split over two parcels** is reported when its last unit ships,
  because Channable knows shipped items, not shipped units.
- **Bundles and returns:** one Channable return is one item. Returning three
  items creates three returns.

## Extending

- `luumos.channable.connector._wants_order(data)` decides whether an order is
  imported.
- `luumos.channable.connector._find_product(item)` finds the product of an
  item.
- `luumos.channable.connector._product_domain()` and `_quantities(products)`
  decide what is offered, and how many.
- `sale.order._luumos_channable_order_vals(connector, data)` returns the values
  of a new sales order.
- `stock.picking._luumos_channable_shipment_payload(item_ids)` returns what is
  sent for a shipment; add a return label number there.
- `_product_values()` on the feed controller returns one XML tag per key.

## Work with Luumos

The module is free and stays free. When you want the people who built it at
your side, talk to us directly.

### Migration and setup

Moving to this module from another connector, or connecting your marketplaces
to Odoo for the first time? We set up Channable and Odoo together, move open
orders, and go live one marketplace at a time.

### Customization

Own rules per marketplace, invoices uploaded for business customers, payout
reconciliation, fulfilment by a logistics partner, or a process only your
business has. Support retainers are available.

### Looking for a partner

Need an implementation partner for Odoo and marketplaces, or are you an Odoo
partner who wants to offer this module to your clients? We work with you on
projects, as a second line behind your support team, or hand in hand on the
whole rollout.

**Contact:** Franco Steiner, [franco@luumos.ch](mailto:franco@luumos.ch),
[luumos.ch](https://luumos.ch)

## Contributing

Issues and pull requests are welcome. Please run the module's test suite before
opening a pull request.

## License

[LGPL-3.0](LICENSE). Copyright Luumos Agency by Franco Steiner.

Channable is a trademark of its owner. This module is not affiliated with or
endorsed by Channable.
