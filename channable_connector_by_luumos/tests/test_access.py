# -*- coding: utf-8 -*-
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tools import file_open

from .common import ChannableCase


@tagged('post_install', '-at_install')
class TestAccess(ChannableCase):

    def test_warehouse_user_can_ship(self):
        order = self.import_order()
        user = new_test_user(self.env, 'channable_stock', groups='stock.group_stock_user')
        picking = order.picking_ids
        picking.carrier_tracking_ref = 'X'
        picking.move_ids.picked = True
        picking.with_user(user).button_validate()
        self.assertEqual(self.job('shipment').state, 'pending')

    def test_salesperson(self):
        order = self.import_order()
        user = new_test_user(self.env, 'channable_sales', groups='sales_team.group_sale_salesman_all_leads')
        with self.assertRaises(AccessError):
            self.connector.with_user(user).read(['api_token'])
        with self.assertRaises(AccessError):
            self.connector.with_user(user).read(['feed_token'])
        with self.assertRaises(AccessError):
            self.env['luumos.channable.log'].with_user(user).search([]).read(['path'])
        order.with_user(user)._action_cancel()
        self.assertEqual(self.job('cancel').state, 'pending')

    def test_salesperson_decides_returns(self):
        user = new_test_user(self.env, 'channable_sales2', groups='sales_team.group_sale_salesman_all_leads')
        record = self.env['luumos.channable.return'].create({
            'connector_id': self.connector.id, 'external_id': '9', 'status': 'new'})
        record.with_user(user).action_accept()
        self.assertEqual(self.job('return_status').value, 'accepted')

    def test_other_company_sees_nothing(self):
        company = self.env['res.company'].create({'name': 'Other'})
        user = new_test_user(
            self.env, 'channable_other', groups='sales_team.group_sale_manager',
            company_id=company.id, company_ids=[(6, 0, company.ids)])
        self.assertFalse(self.env['luumos.channable.connector'].with_user(user).search([]))
        self.assertFalse(self.env['luumos.channable.job'].with_user(user).search([]))

    def test_copied_database_cannot_reach_the_marketplaces(self):
        self.connector.feed_enabled = True
        self.order_data()
        self.connector._pull_orders()
        self.env.flush_all()
        with file_open('channable_connector_by_luumos/data/neutralize.sql') as script:
            self.env.cr.execute(script.read())
        self.env.invalidate_all()
        self.assertFalse(self.connector.api_token)
        self.assertFalse(self.connector.feed_token)
        self.assertEqual(self.connector.state, 'draft')
        self.assertEqual(self.job('order').state, 'cancelled')
