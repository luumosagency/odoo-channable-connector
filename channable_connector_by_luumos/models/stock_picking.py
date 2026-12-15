# -*- coding: utf-8 -*-
from odoo import fields, models

from .luumos_channable_job import ChannableProblem


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    luumos_channable_marketplace = fields.Char(
        related='sale_id.luumos_channable_marketplace', string='Marketplace')
    luumos_channable_shipment = fields.Selection(
        [('waiting', 'Waiting for the Tracking Number'), ('queued', 'Being Sent'),
         ('part', 'Waiting for the Rest of an Item'), ('sent', 'Sent'), ('failed', 'Failed')],
        string='Marketplace Shipment', readonly=True, copy=False)

    def _action_done(self):
        result = super()._action_done()
        done = self.filtered(lambda picking: picking.state == 'done')
        done._luumos_channable_queue_shipment()
        returns = self.env['luumos.channable.return'].sudo().search([('picking_id', 'in', done.ids)])
        for record in returns:
            record._received(record.picking_id)
        return result

    def write(self, vals):
        result = super().write(vals)
        if vals.get('carrier_tracking_ref'):
            # Warehouses and carriers often deliver the number after the fact.
            self.filtered(
                lambda picking: picking.luumos_channable_shipment == 'waiting'
            )._luumos_channable_queue_shipment()
        return result

    def _luumos_channable_queue_shipment(self):
        for picking in self:
            order = picking.sale_id
            connector = order.luumos_channable_connector_id.sudo()
            if (not connector.push_shipments or not order.luumos_channable_order_id
                    or picking.location_dest_id.usage != 'customer'):
                continue
            if connector.require_tracking and not picking.carrier_tracking_ref:
                picking.luumos_channable_shipment = 'waiting'
                continue
            picking.luumos_channable_shipment = 'queued'
            self.env['luumos.channable.job']._enqueue(
                connector, 'shipment', external_id=order.luumos_channable_order_id,
                sale=order, picking=picking)

    def _luumos_channable_items_to_ship(self):
        """What to tell the marketplace about this delivery.

        Channable knows shipped items, not shipped units: a line counts once
        all its units have left. Returns the lines, their ids (None means the
        whole order) and, without lines, the reason (None: nothing is left).
        """
        self.ensure_one()
        every = self.sale_id.order_line.filtered('luumos_channable_item')
        open_lines = every.filtered(lambda line: not line.luumos_channable_shipped)
        if not open_lines:
            return open_lines, None, None
        lines = (self.move_ids.sale_line_id & open_lines)._luumos_channable_complete()
        if not lines:
            return lines, None, self.env._(
                "No item of the order is complete with this delivery. It is sent with the "
                "delivery that brings the last unit.")
        if lines == every:
            return lines, None, None
        item_ids = lines._luumos_channable_order_item_ids()
        if item_ids is None:
            # Without item ids only the whole order can be marked as shipped.
            if open_lines._luumos_channable_complete() == open_lines:
                return open_lines, None, None
            return self.env['sale.order.line'], None, self.env._(
                "Channable gave no item ids for this order. It is sent as shipped with the "
                "last delivery.")
        return lines, item_ids, None

    def _luumos_channable_shipment_payload(self, item_ids):
        """Extension point: add a return label number, for example."""
        self.ensure_one()
        # Odoo joins the numbers of several parcels with commas.
        tracking = (self.carrier_tracking_ref or '').split(',')[0].strip()
        transporter = self.carrier_id.luumos_channable_transporter_id
        if tracking and not transporter:
            if not self.carrier_id:
                raise ChannableProblem(self.env._(
                    "%s has a tracking number but no shipping method, so the marketplace "
                    "cannot be told the carrier.", self.name))
            raise ChannableProblem(self.env._(
                "Choose the Channable transporter on the shipping method “%s”.",
                self.carrier_id.name))
        return {
            'tracking_code': tracking or None,
            'transporter': transporter.code or None,
            'order_item_ids': item_ids,
        }
