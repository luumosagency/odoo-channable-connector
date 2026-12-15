# -*- coding: utf-8 -*-
import requests

from odoo.tests import tagged

from .common import ChannableCase
from ..models.channable_client import ChannableClient, ChannableError


@tagged('post_install', '-at_install')
class TestClient(ChannableCase):

    def setUp(self):
        super().setUp()
        self.client = ChannableClient('secret', '11', '22')

    def test_paging_ignores_total(self):
        for number in range(1, 251):
            self.order_data(number)
        self.assertEqual(len(list(self.client.orders())), 250)
        self.assertEqual([call[2]['offset'] for call in self.api.sent('/orders')], [0, 100, 200])

    def test_error_in_a_successful_answer(self):
        self.order_data(1)
        self.api.fail = [('/shipment', 200, {'status': 'error', 'message': 'Unknown transporter'})]
        with self.assertRaisesRegex(ChannableError, 'Unknown transporter'):
            self.client.ship(1, {'order_item_ids': None})

    def test_validation_error_is_readable(self):
        self.api.fail = [('/orders', 422, {'detail': [{'loc': ['query', 'limit'], 'msg': 'too large'}]})]
        with self.assertRaisesRegex(ChannableError, 'query.limit: too large') as caught:
            self.client.ping()
        self.assertTrue(caught.exception.is_permanent)

    def test_network_error(self):
        self.api.fail = [('/orders', requests.ConnectionError('no route'))]
        with self.assertRaisesRegex(ChannableError, 'no route') as caught:
            self.client.ping()
        self.assertFalse(caught.exception.is_permanent)

    def test_log_keeps_customer_data_out(self):
        self.order_data(1)
        Log = self.env['luumos.channable.log']
        self.connector._pull_orders()
        log = Log.search([('connector_id', '=', self.connector.id)], limit=1)
        self.assertEqual((log.status_code, log.response), (200, False))
        self.api.fail = [('/orders', 500, 'broken')]
        self.connector._pull_orders()
        self.assertEqual(Log.search([('connector_id', '=', self.connector.id)], limit=1).response, 'broken')
        self.assertIn('500', self.connector.last_error)
        self.assertFalse(Log.search([('path', 'ilike', 'secret')]))

    def test_refused_token_stops_the_connection(self):
        self.api.fail = [('/orders', 401, {'message': 'Invalid token'})]
        self.connector._pull_orders()
        self.assertEqual(self.connector.state, 'error')
        self.assertEqual(len(self.connector.activity_ids), 1)
        self.api.calls.clear()
        self.env['luumos.channable.connector']._cron_pull_orders()
        self.assertFalse(self.api.calls)
        self.connector.action_test_connection()
        self.assertEqual(self.connector.state, 'connected')
        self.assertFalse(self.connector.activity_ids)

    def test_new_token_must_be_tested(self):
        self.connector.api_token = 'other'
        self.assertEqual(self.connector.state, 'draft')

    def test_transporter_list(self):
        self.connector.action_update_transporters()
        self.connector.action_update_transporters()
        self.assertEqual(len(self.env['luumos.channable.transporter'].search([('code', 'in', ('DHL', 'POSTNL'))])), 2)
