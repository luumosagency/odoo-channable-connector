# -*- coding: utf-8 -*-
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import ChannableCase


@tagged('post_install', '-at_install')
class TestReturns(ChannableCase):

    def return_data(self, return_id=1, order_id='8355', quantity=1, meta=None, **changes):
        self.api.returns[str(return_id)] = {
            'id': return_id, 'channel_name': 'bol', 'channel_id': '31234567', 'status': 'new',
            'created': '2026-12-09T12:39:48+00:00', 'log': [], 'error': False, 'obfuscated': False,
            'data': {
                'item': {'id': 'SHIRT', 'gtin': '', 'title': 'Shirt', 'quantity': quantity,
                         'reason': 'Too small', 'comment': 'Nice colour'},
                'address': {}, 'customer': {},
                'meta': {'channel_order_id': 'BOL-8355', 'platform_order_id': order_id,
                         'channel_return_id': f'RET-{return_id}', **(meta or {})},
            }, **changes}

    def pull(self):
        self.connector._pull_returns()
        return self.env['luumos.channable.return'].search([('connector_id', '=', self.connector.id)], limit=1)

    def delivered_order(self, quantity=1):
        order = self.import_order(items=[{'id': 'SHIRT', 'quantity': quantity, 'price': 121.0}])
        self.deliver(order)
        self.run_jobs()
        return order

    def receive(self, record, quantity=None):
        picking = record.picking_id
        picking.move_ids.quantity = picking.move_ids.product_uom_qty if quantity is None else quantity
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')

    def test_return_creates_the_receipt(self):
        order = self.delivered_order(2)
        self.return_data()
        record = self.pull()
        self.assertEqual((record.sale_id, record.product_id, record.reason), (order, self.shirt, 'Too small'))
        self.assertEqual(record.picking_id.move_ids.product_uom_qty, 1)
        self.receive(record)
        self.assertTrue(record.received_date)
        self.assertEqual(order.order_line.qty_delivered, 1)
        self.assertFalse(record.decision)
        self.pull()
        self.assertEqual(self.env['luumos.channable.return'].search_count([]), 1)

    def test_order_is_found_by_marketplace_number(self):
        order = self.delivered_order()
        self.return_data(order_id='')
        self.assertEqual(self.pull().sale_id, order)

    def test_unknown_order_is_kept(self):
        self.return_data(order_id='1', meta={'channel_order_id': 'X'})
        record = self.pull()
        self.assertFalse(record.sale_id)
        self.assertFalse(record.picking_id)
        self.assertEqual(record.title, 'Shirt')

    def test_nothing_delivered_yet(self):
        self.import_order()
        self.return_data()
        self.assertFalse(self.pull().picking_id)

    def test_second_return_uses_what_is_left(self):
        self.delivered_order(2)
        self.return_data(1)
        self.return_data(2, quantity=2)
        self.pull()
        records = self.env['luumos.channable.return'].search([], order='external_id')
        self.assertEqual([r.picking_id.move_ids.product_uom_qty for r in records], [1, 1])

    def test_decision_goes_to_the_marketplace(self):
        self.delivered_order()
        self.return_data()
        record = self.pull()
        record.action_accept()
        self.assertEqual((record.status, record.decision), ('new', 'accepted'))
        self.run_jobs()
        self.assertEqual(self.api.sent('/returns/1/status')[0][3], {'status': 'accepted'})
        self.assertEqual((record.status, record.decision), ('accepted', False))
        with self.assertRaises(UserError):
            record.action_reject()

    def test_refused_decision(self):
        self.delivered_order()
        self.return_data()
        record = self.pull()
        record.action_accept()
        self.api.fail = [('/status', 409, {'status': 'error', 'message': 'already handled'})]
        self.run_jobs()
        self.assertEqual(self.job('return_status').state, 'failed')
        self.assertEqual((record.status, record.decision), ('new', False))

    def test_accept_on_receipt(self):
        self.connector.accept_on_receipt = True
        self.delivered_order()
        self.return_data()
        self.receive(self.pull())
        self.run_jobs()
        self.assertEqual(len(self.api.sent('/status')), 1)

    def test_short_receipt_is_not_accepted(self):
        self.connector.accept_on_receipt = True
        self.delivered_order(2)
        self.return_data(quantity=2)
        self.receive(self.pull(), quantity=1)
        self.run_jobs()
        self.assertFalse(self.api.sent('/status'))

    def test_status_changed_elsewhere(self):
        self.delivered_order()
        self.return_data()
        record = self.pull()
        self.api.returns['1']['status'] = 'rejected'
        self.pull()
        self.assertEqual(record.status, 'rejected')

    def test_one_bad_return_does_not_stop_the_others(self):
        self.return_data(1, data={'item': 'broken'})
        self.return_data(2)
        with self.assertLogs('odoo.addons.channable_connector_by_luumos', 'ERROR'):
            self.pull()
        self.assertEqual(self.env['luumos.channable.return'].search([]).mapped('external_id'), ['2'])
        self.assertTrue(self.connector.activity_ids)
