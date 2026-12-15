# -*- coding: utf-8 -*-
from odoo import fields
from odoo.tests import tagged

from .common import ChannableCase

TWO = [{'id': 'SHIRT', 'quantity': 2, 'price': 121.0, 'channable_order_item_id': 1},
       {'id': 'SHOE', 'quantity': 1, 'price': 121.0, 'channable_order_item_id': 2}]
NO_IDS = [{key: value for key, value in item.items() if key != 'channable_order_item_id'} for item in TWO]


@tagged('post_install', '-at_install')
class TestShipments(ChannableCase):

    def shipments(self):
        return [call[3] for call in self.api.sent('/shipment')]

    def test_whole_order(self):
        order = self.import_order(items=TWO)
        picking = self.deliver(order)
        self.assertEqual(picking.luumos_channable_shipment, 'queued')
        self.run_jobs()
        self.assertEqual(self.shipments(), [
            {'tracking_code': '3S123', 'transporter': 'POSTNL', 'order_item_ids': None}])
        self.assertEqual(picking.luumos_channable_shipment, 'sent')

    def test_two_parcels(self):
        order = self.import_order(items=TWO)
        self.deliver(order, {self.shirt: 2}, tracking='A')
        self.run_jobs()
        self.deliver(order, tracking='B')
        self.run_jobs()
        self.assertEqual([(s['tracking_code'], s['order_item_ids']) for s in self.shipments()], [('A', [1]), ('B', [2])])

    def test_split_item_waits_for_its_last_unit(self):
        order = self.import_order(items=TWO)
        first = self.deliver(order, {self.shirt: 1}, tracking='A')
        self.run_jobs()
        self.assertFalse(self.shipments())
        self.assertEqual(first.luumos_channable_shipment, 'part')
        self.deliver(order, tracking='B')
        self.run_jobs()
        self.assertEqual([(s['tracking_code'], s['order_item_ids']) for s in self.shipments()], [('B', None)])

    def test_without_item_ids_only_the_whole_order(self):
        order = self.import_order(items=NO_IDS)
        self.deliver(order, {self.shirt: 2}, tracking='A')
        self.run_jobs()
        self.assertFalse(self.shipments())
        self.deliver(order, tracking='B')
        self.run_jobs()
        self.assertEqual([(s['tracking_code'], s['order_item_ids']) for s in self.shipments()], [('B', None)])

    def test_tracking_number_comes_later(self):
        order = self.import_order()
        picking = self.deliver(order, tracking=False)
        self.assertEqual(picking.luumos_channable_shipment, 'waiting')
        self.assertFalse(self.job('shipment'))
        picking.carrier_tracking_ref = '3S1,3S2'
        self.run_jobs()
        self.assertEqual(self.shipments()[0]['tracking_code'], '3S1')
        picking.carrier_tracking_ref = '3S9'
        self.run_jobs()
        self.assertEqual(len(self.shipments()), 1)

    def test_without_tracking(self):
        self.connector.require_tracking = False
        self.deliver(self.import_order(), tracking=False)
        self.run_jobs()
        self.assertEqual(self.shipments()[0]['tracking_code'], None)

    def test_carrier_without_transporter_tells_a_person(self):
        self.carrier.luumos_channable_transporter_id = False
        self.deliver(self.import_order())
        self.run_jobs()
        job = self.job('shipment')
        self.assertEqual(job.state, 'pending')
        self.assertIn('Parcel', job.note)
        self.assertTrue(job.activity_ids)
        self.carrier.luumos_channable_transporter_id = self.transporter
        job.next_attempt = fields.Datetime.now()
        self.run_jobs()
        self.assertEqual(job.state, 'done')

    def test_lost_answer_is_not_a_failure(self):
        order = self.import_order()
        picking = self.deliver(order)
        self.api.orders['8355']['status_shipped'] = 'shipped'
        self.run_jobs()
        self.assertEqual(self.job('shipment').state, 'done')
        self.assertEqual(picking.luumos_channable_shipment, 'sent')

    def test_real_conflict_fails(self):
        picking = self.deliver(self.import_order())
        self.api.orders['8355']['status_shipped'] = 'cancelled'
        self.api.fail = [('/shipment', 400, {'status': 'error', 'message': 'Order is cancelled'})]
        self.run_jobs()
        self.assertEqual(self.job('shipment').state, 'failed')
        self.assertEqual(picking.luumos_channable_shipment, 'failed')

    def test_return_to_stock_is_no_shipment(self):
        order = self.import_order()
        picking = self.deliver(order)
        self.run_jobs()
        wizard = self.env['stock.return.picking'].create({'picking_id': picking.id})
        wizard.product_return_moves.quantity = 1
        back = wizard._create_return()
        back.carrier_tracking_ref = 'RET'
        back.button_validate()
        self.run_jobs()
        self.assertEqual(len(self.shipments()), 1)

    def test_other_orders_are_left_alone(self):
        order = self.env['sale.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'Shop customer'}).id,
            'order_line': [(0, 0, {'product_id': self.shirt.id})]})
        order.action_confirm()
        picking = self.deliver(order)
        self.assertFalse(picking.luumos_channable_shipment)
        order._action_cancel()
        self.assertFalse(self.Job.search([('job_type', 'in', ('shipment', 'cancel'))]))

    # Cancellations

    def cancel(self, order):
        order._action_cancel()
        job = self.job('cancel')
        self.assertGreater(job.next_attempt, fields.Datetime.now())
        return job

    def test_cancellation_after_the_waiting_time(self):
        order = self.import_order()
        job = self.cancel(order)
        self.run_jobs()
        self.assertFalse(self.api.sent('/cancel'))
        job.next_attempt = fields.Datetime.now()
        self.run_jobs()
        self.assertEqual(self.api.sent('/cancel')[0][3], {'order_item_ids': None})

    def test_cancellation_taken_back(self):
        order = self.import_order()
        job = self.cancel(order)
        order.action_draft()
        order.action_confirm()
        job.next_attempt = fields.Datetime.now()
        self.run_jobs()
        self.assertEqual(job.state, 'done')
        self.assertFalse(self.api.sent('/cancel'))

    def test_rest_of_a_shipped_order(self):
        order = self.import_order(items=TWO)
        self.deliver(order, {self.shirt: 2})
        self.run_jobs()
        job = self.cancel(order)
        job.next_attempt = fields.Datetime.now()
        self.run_jobs()
        self.assertEqual(self.api.sent('/cancel')[0][3], {'order_item_ids': [2]})

    def test_switched_off(self):
        self.connector.write({'push_cancellations': False, 'push_shipments': False})
        order = self.import_order()
        self.deliver(order)
        order._action_cancel()
        self.assertFalse(self.Job.search([('job_type', 'in', ('shipment', 'cancel'))]))
