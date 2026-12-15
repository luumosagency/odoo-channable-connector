# -*- coding: utf-8 -*-
from collections import Counter

from odoo import api, fields, models

from .channable_client import STOCK_BATCH, ChannableError


class LuumosChannableListing(models.Model):
    """What Channable was last told about the stock of a product.

    Every run compares the current quantity with the last one sent. Whatever
    changed the stock, a sale, a receipt, a count or an import, the difference
    is found here, and a failed update is simply still different next time.
    """
    _name = 'luumos.channable.listing'
    _description = 'Channable Stock Update'
    _order = 'connector_id, item_id'
    _rec_name = 'item_id'

    connector_id = fields.Many2one(
        'luumos.channable.connector', string='Connection', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='connector_id.company_id', store=True)
    product_id = fields.Many2one('product.product', required=True, index=True, ondelete='cascade')
    item_id = fields.Char(string='Item ID', required=True)
    offered = fields.Boolean(
        default=True,
        help="Off when the product is no longer sold through this connection. "
             "Its stock is then sent as 0 once.")
    quantity = fields.Integer(string='Quantity Sent', aggregator=None)
    sent_date = fields.Datetime(string='Sent On')
    error = fields.Char()

    _sql_constraints = [
        ('product_unique', 'unique(connector_id, product_id)',
         "This product is already listed for the connection."),
    ]

    @api.model
    def _refresh(self, connector):
        """Bring the listings in line with the products that are offered."""
        Product = self.env['product.product'].sudo()
        products = Product.search(connector._product_domain())
        listings = self.with_context(active_test=False).search([('connector_id', '=', connector.id)])
        by_product = {listing.product_id.id: listing for listing in listings}

        item_ids = {product.id: connector._item_id(product) for product in products}
        used = Counter(item_ids.values())
        shared = self.env._("Several products use this item id. Nothing is sent until it is unique.")

        vals_list = []
        for product_id, item_id in item_ids.items():
            error = shared if used[item_id] > 1 else False
            listing = by_product.pop(product_id, None)
            if listing is None:
                vals_list.append({
                    'connector_id': connector.id, 'product_id': product_id,
                    'item_id': item_id, 'error': error,
                })
                continue
            vals = {}
            if listing.item_id != item_id:
                vals.update(item_id=item_id, sent_date=False)
            if not listing.offered:
                vals.update(offered=True)
            if error and listing.error != error:
                vals.update(error=error)
            elif not error and listing.error == shared:
                vals.update(error=False)
            if vals:
                listing.write(vals)
        gone = self.browse([listing.id for listing in by_product.values() if listing.offered])
        gone.write({'offered': False})
        listings |= self.create(vals_list)
        # An id shared by two products would flip between their quantities.
        # A product that is gone must not overwrite one that took its id.
        return listings.filtered(
            lambda listing: used[listing.item_id] == 1 if listing.offered else not used[listing.item_id])

    @api.model
    def _push(self, connector, full=False):
        listings = self._refresh(connector)
        quantities = connector._quantities(listings.filtered('offered').product_id)
        now = fields.Datetime.now()

        def target(listing):
            return quantities.get(listing.product_id.id, 0) if listing.offered else 0

        to_send = listings.filtered(lambda listing: (
            not listing.sent_date or listing.quantity != target(listing) or (full and listing.offered)))
        client = connector._client()
        complete = True
        for start in range(0, len(to_send), STOCK_BATCH):
            batch = to_send[start:start + STOCK_BATCH]
            payload = [{
                'id': listing.item_id,
                'stock': target(listing),
                'title': listing.product_id.name,
                **({'gtin': listing.product_id.barcode} if listing.product_id.barcode else {}),
            } for listing in batch]
            try:
                rejected = self._rejected(client.update_stock(payload))
            except ChannableError as error:
                complete = False
                batch.write({'error': error.message})
                if error.is_auth:
                    connector._access_refused(error)
                    break
                if error.is_rate_limit or not error.status_code:
                    break
                continue
            for listing in batch:
                if listing.item_id in rejected:
                    listing.error = rejected[listing.item_id]
                    complete = False
                else:
                    listing.write({
                        'quantity': target(listing), 'sent_date': now, 'error': False})
        connector._store_calls(client)
        vals = {'last_stock_push': now}
        if full and complete:
            vals['last_full_stock'] = now
        connector.write(vals)

    @staticmethod
    def _rejected(answer):
        """Error text by item id, from the per-item part of the answer."""
        if answer.get('status') == 'error' and not answer.get('content'):
            raise ChannableError(answer.get('message') or 'error', 200)
        return {
            str(row.get('id')): row.get('message') or 'error'
            for row in answer.get('content') or []
            if row.get('status') == 'error'
        }
