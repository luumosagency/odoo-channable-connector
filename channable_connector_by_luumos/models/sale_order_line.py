# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.tools import float_compare


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    luumos_channable_item = fields.Char(string='Marketplace Item', readonly=True, copy=False)
    # Text, because Channable's numbers outgrow a 32-bit integer column.
    luumos_channable_order_item_id = fields.Char(
        string='Channable Order Item', readonly=True, copy=False)
    luumos_channable_shipped = fields.Boolean(
        string='Shipment Sent to Marketplace', readonly=True, copy=False)

    def _luumos_channable_order_item_ids(self):
        """Ids for the API, or None when one of the lines has none."""
        if not all(line.luumos_channable_order_item_id for line in self):
            return None
        return [int(line.luumos_channable_order_item_id) for line in self]

    def _luumos_channable_complete(self):
        return self.filtered(lambda line: float_compare(
            line.qty_delivered, line.product_uom_qty,
            precision_rounding=line.product_uom.rounding) >= 0)
