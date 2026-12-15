# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

_logger = logging.getLogger(__name__)


class LuumosChannableReturn(models.Model):
    _name = 'luumos.channable.return'
    _description = 'Marketplace Return'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'return_date desc, id desc'

    name = fields.Char(compute='_compute_name', store=True)
    connector_id = fields.Many2one(
        'luumos.channable.connector', string='Connection', required=True, index=True, readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='connector_id.company_id', store=True)
    external_id = fields.Char(string='Channable ID', required=True, index=True, readonly=True)
    marketplace = fields.Char(readonly=True)
    marketplace_ref = fields.Char(string='Marketplace Return', readonly=True)
    order_ref = fields.Char(string='Marketplace Order', readonly=True)
    return_date = fields.Datetime(readonly=True)
    sale_id = fields.Many2one('sale.order', string='Sales Order', index='btree_not_null', readonly=True)
    partner_id = fields.Many2one(related='sale_id.partner_id')
    product_id = fields.Many2one('product.product', readonly=True)
    item_id = fields.Char(string='Item ID', readonly=True)
    title = fields.Char(string='Item', readonly=True)
    quantity = fields.Integer(readonly=True)
    reason = fields.Char(readonly=True)
    comment = fields.Text(readonly=True)
    status = fields.Selection(
        [('new', 'New'), ('processing', 'Processing'), ('manual', 'Handled by Hand'),
         ('accepted', 'Accepted'), ('rejected', 'Rejected'), ('repaired', 'Repaired'),
         ('keeps', 'Customer Keeps It'), ('exchanged', 'Exchanged'), ('cancelled', 'Cancelled')],
        default='new', readonly=True, tracking=True)
    decision = fields.Selection(
        [('accepted', 'Accept'), ('rejected', 'Reject'), ('repaired', 'Repaired'),
         ('keeps', 'Customer Keeps It'), ('exchanged', 'Exchanged'), ('cancelled', 'Cancelled')],
        string='Decision on Its Way', readonly=True)
    picking_id = fields.Many2one('stock.picking', string='Receipt', index='btree_not_null', readonly=True, copy=False)
    received_date = fields.Datetime(string='Received On', readonly=True)

    _sql_constraints = [
        ('external_unique', 'unique(connector_id, external_id)', "This return already exists."),
    ]

    @api.depends('marketplace', 'marketplace_ref', 'external_id')
    def _compute_name(self):
        for record in self:
            record.name = ' '.join(filter(None, [
                record.marketplace, record.marketplace_ref or record.external_id]))

    # ------------------------------------------------------------------
    # Import
    # ------------------------------------------------------------------

    @api.model
    def _import(self, connector, data):
        """Create or update one return. One bad return never stops the rest."""
        try:
            with self.env.cr.savepoint():
                self._import_one(connector, data)
        except Exception as error:
            _logger.exception("Channable return %s could not be imported", data.get('id'))
            connector._notify_responsible(
                connector, self.env._("A marketplace return could not be imported"),
                self.env._("Channable return %(id)s: %(error)s", id=data.get('id'), error=error))

    @api.model
    def _import_one(self, connector, data):
        self = self.sudo()
        external_id = str(data['id'])
        record = self.search([
            ('connector_id', '=', connector.id), ('external_id', '=', external_id)], limit=1)
        status = data.get('status')
        if status not in dict(self._fields['status'].selection):
            status = 'processing'
        if record:
            if record.status != status:
                record.status = status
            return record

        content = data.get('data') or {}
        item, meta = content.get('item') or {}, content.get('meta') or {}
        test = meta.get('is_test_return') or meta.get('is_demo_return')
        if test and not connector.import_test_orders:
            return self
        sale = self._find_order(connector, data, meta)
        product = connector._find_product(item)
        line = sale.order_line.filtered(
            lambda line: line.luumos_channable_item == str(item.get('id') or ''))[:1]
        record = self.create({
            'connector_id': connector.id,
            'external_id': external_id,
            'marketplace': data.get('channel_name'),
            'marketplace_ref': meta.get('channel_return_id') or data.get('channel_id'),
            'order_ref': meta.get('channel_order_id'),
            'return_date': sale._luumos_channable_datetime(data.get('created')),
            'sale_id': sale.id,
            'product_id': (line.product_id or product).id,
            'item_id': item.get('id'),
            'title': item.get('title'),
            'quantity': item.get('quantity') or 1,
            'reason': item.get('reason'),
            'comment': item.get('comment'),
            'status': status,
        })
        if sale:
            sale.message_post(body=self.env._(
                "The customer returns %(quantity)s x %(item)s. Reason: %(reason)s",
                quantity=record.quantity, item=record.product_id.display_name or record.title,
                reason=record.reason or '-'))
        if status == 'new' and connector.create_return_picking:
            record._create_receipt()
        return record

    @api.model
    def _find_order(self, connector, data, meta):
        Order = self.env['sale.order']
        # For API connections the "platform order" is Channable's own order id.
        order = Order._luumos_channable_find(connector, meta.get('platform_order_id'))
        if not order and meta.get('channel_order_id'):
            order = Order.search([
                ('luumos_channable_connector_id', '=', connector.id),
                ('luumos_channable_marketplace', '=', data.get('channel_name')),
                ('client_order_ref', '=', meta['channel_order_id']),
            ], limit=1)
        return order

    def _create_receipt(self):
        """Create the incoming transfer from the delivery that brought the goods."""
        self.ensure_one()
        if self.picking_id or not self.sale_id or not self.product_id:
            return
        best, best_left = False, 0
        for move in self.sale_id.picking_ids.move_ids:
            if (move.state != 'done' or move.product_id != self.product_id
                    or move.location_dest_id.usage != 'customer'):
                continue
            returned = sum(move.returned_move_ids.filtered(
                lambda m: m.state != 'cancel').mapped(lambda m: m.quantity if m.state == 'done' else m.product_uom_qty))
            left = move.quantity - returned
            if left > best_left:
                best, best_left = move, left
        if not best:
            self.message_post(body=self.env._(
                "No receipt was created: Odoo has no finished delivery of this product "
                "for the order."))
            return
        wizard = self.env['stock.return.picking'].create({'picking_id': best.picking_id.id})
        wizard.product_return_moves.filtered(
            lambda line: line.move_id == best).quantity = min(self.quantity, best_left)
        picking = wizard._create_return()
        self.picking_id = picking
        picking.message_post(body=self.env._(
            "Marketplace return %(name)s. Reason: %(reason)s", name=self.name, reason=self.reason or '-'))
        if float_compare(self.quantity, best_left, precision_digits=2) > 0:
            self.message_post(body=self.env._(
                "The customer returns %(wanted)s units, but only %(left)s can come back from "
                "the delivery.", wanted=self.quantity, left=best_left))

    def _received(self, picking):
        """Called when the receipt is done."""
        for record in self:
            record.received_date = fields.Datetime.now()
            done = sum(picking.move_ids.filtered(
                lambda move: move.state == 'done' and move.product_id == record.product_id
            ).mapped('quantity'))
            if not record.connector_id.accept_on_receipt or record.status != 'new':
                continue
            if done >= record.quantity:
                record._decide('accepted')
            else:
                record.message_post(body=self.env._(
                    "Not accepted automatically: %(done)s of %(wanted)s units were received.",
                    done=done, wanted=record.quantity))

    # ------------------------------------------------------------------
    # Decisions
    # ------------------------------------------------------------------

    def _decide(self, decision):
        for record in self:
            if record.status not in ('new', 'processing'):
                raise UserError(self.env._("%s has already been decided.", record.name))
            record.sudo().decision = decision
            self.env['luumos.channable.job']._enqueue(
                record.connector_id, 'return_status', external_id=record.external_id,
                sale=record.sale_id, record=record, value=decision)

    def action_accept(self):
        self._decide('accepted')

    def action_reject(self):
        self._decide('rejected')

    def action_repaired(self):
        self._decide('repaired')

    def action_keeps(self):
        self._decide('keeps')

    def action_exchanged(self):
        self._decide('exchanged')

    def action_cancelled(self):
        self._decide('cancelled')

    def action_create_receipt(self):
        for record in self:
            record.sudo()._create_receipt()
