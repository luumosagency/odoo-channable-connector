# -*- coding: utf-8 -*-
from datetime import datetime, timedelta

from odoo import fields
from odoo.tests import tagged

from .common import ChannableCase


@tagged('post_install', '-at_install')
class TestOrders(ChannableCase):

    def test_order_is_imported_and_confirmed(self):
        order = self.import_order(price={'shipping': 12.1, 'transaction_fee': 1.21})
        self.assertEqual(order.state, 'sale')
        self.assertEqual(order.client_order_ref, 'BOL-8355')
        self.assertEqual(order.luumos_channable_marketplace, 'bol')
        self.assertEqual(order.currency_id, self.eur)
        self.assertEqual(order.carrier_id, self.carrier)
        self.assertEqual(order.order_line.mapped('price_unit'), [100.0, 10.0, 1.0])
        self.assertAlmostEqual(order.amount_total, 134.31)
        self.assertTrue(order.order_line[1].is_delivery)
        self.assertEqual(order.order_line[0].luumos_channable_order_item_id, '5000000001')
        self.assertFalse(order.activity_ids)
        self.assertEqual(self.job('order').state, 'done')

    def test_date_is_utc(self):
        self.connector.auto_confirm = False
        self.assertEqual(self.import_order().date_order, datetime(2026, 12, 1, 9, 30))

    def test_second_pull_changes_nothing(self):
        order = self.import_order()
        self.connector._pull_orders()
        self.run_jobs()
        self.assertEqual(self.Job.search_count([('job_type', '=', 'order')]), 1)
        self.assertEqual(self.env['sale.order'].search_count(
            [('luumos_channable_order_id', '=', '8355')]), 1)
        self.assertEqual(len(order.order_line), 1)

    def test_cursor_only_moves_after_a_complete_pull(self):
        start = fields.Datetime.now() - timedelta(days=2)
        self.connector.import_from = start
        for number in range(1, 102):
            self.order_data(number)
        real_send = self.api.send

        def second_page_breaks(client, method, url, params, payload):
            if params and params.get('offset') == 100:
                self.api.fail = [('/orders', 503, 'maintenance')]
            return real_send(client, method, url, params, payload)

        self.patch(self.api, 'send', second_page_breaks)
        self.connector._pull_orders()
        self.assertEqual(self.connector.import_from, start)
        self.patch(self.api, 'send', real_send)
        self.connector._pull_orders()
        self.assertGreater(self.connector.import_from, start)
        self.assertEqual(self.Job.search_count([('job_type', '=', 'order')]), 101)

    def test_which_orders_are_wanted(self):
        self.order_data(1, status_shipped='shipped')
        self.order_data(2, extra={'is_test_order': True})
        self.order_data(3, channel_name='amazon')
        self.order_data(4, channel_name='kaufland')
        self.connector.marketplace_filter = 'bol, Amazon'
        self.connector._pull_orders()
        self.assertEqual(self.Job.search([('job_type', '=', 'order')]).mapped('external_id'), ['3'])
        self.connector.import_test_orders = True
        self.connector._pull_orders()
        self.assertEqual(set(self.Job.search([('job_type', '=', 'order')]).mapped('external_id')), {'2', '3'})

    def test_tax_included_in_the_odoo_price(self):
        self.shirt.taxes_id = self.tax_included
        order = self.import_order()
        self.assertEqual(order.order_line.price_unit, 121.0)
        self.assertAlmostEqual(order.amount_total, 121.0)

    def test_marketplace_prices_without_tax(self):
        self.connector.prices_include_tax = False
        order = self.import_order(price={'total': 146.41})
        self.assertEqual(order.order_line.price_unit, 121.0)
        self.assertEqual(order.state, 'sale')

    def test_prices_without_tax_on_a_tax_included_product(self):
        self.connector.prices_include_tax = False
        self.shirt.taxes_id = self.tax_included
        order = self.import_order(price={'total': 146.41})
        self.assertAlmostEqual(order.order_line.price_unit, 146.41)

    def test_fiscal_position_decides_the_tax(self):
        german = self.env['account.tax'].create({
            'name': 'DE 19', 'amount': 19, 'type_tax_use': 'sale', 'price_include_override': 'tax_excluded'})
        self.env['account.fiscal.position'].create({
            'name': 'OSS DE', 'auto_apply': True, 'country_id': self.env.ref('base.de').id,
            'tax_ids': [(0, 0, {'tax_src_id': self.tax_excluded.id, 'tax_dest_id': german.id})]})
        order = self.import_order(
            items=[{'id': 'SHIRT', 'quantity': 2, 'price': 119.0}],
            shipping={'country_code': 'DE', 'city': 'Berlin', 'zip_code': '10115'})
        self.assertEqual(order.order_line.tax_id, german)
        self.assertAlmostEqual(order.amount_total, 238.0)
        self.assertEqual(order.state, 'sale')

    def test_cent_rounding_does_not_hold_the_order(self):
        order = self.import_order(items=[{'id': 'SHIRT', 'quantity': 7, 'price': 9.99}])
        self.assertNotAlmostEqual(order.amount_total, 69.93)
        self.assertEqual(order.state, 'sale')

    def test_discount_already_in_the_prices(self):
        order = self.import_order(price={'discount': 10.0})
        self.assertEqual(len(order.order_line), 1)
        self.assertEqual(order.state, 'sale')

    def test_discount_missing_in_the_prices(self):
        self.shoe.taxes_id = self.env['account.tax'].create({
            'name': 'VAT 9', 'amount': 9, 'type_tax_use': 'sale', 'price_include_override': 'tax_excluded'})
        order = self.import_order(
            items=[{'id': 'SHIRT', 'quantity': 1, 'price': 121.0}, {'id': 'SHOE', 'quantity': 1, 'price': 109.0}],
            price={'discount': 23.0, 'total': 207.0})
        self.assertEqual(len(order.order_line), 4)
        self.assertAlmostEqual(order.amount_total, 207.0)
        self.assertEqual(len(order.order_line[2:].mapped('tax_id')), 2)
        self.assertEqual(order.state, 'sale')

    def test_unexplained_total_stays_a_quotation(self):
        order = self.import_order(price={'total': 118.0})
        self.assertEqual(order.state, 'draft')
        self.assertIn('118.00', order.activity_ids.note)

    def test_unpaid_order_stays_a_quotation(self):
        order = self.import_order(status_paid='not_paid')
        self.assertEqual(order.state, 'draft')
        self.assertEqual(len(order.activity_ids), 1)

    def test_payment_arrives_later(self):
        order = self.import_order(status_paid='not_paid')
        self.order_data(status_paid='paid')
        self.connector._pull_orders()
        self.run_jobs()
        self.assertEqual(order.state, 'sale')
        self.assertFalse(order.luumos_channable_unpaid)
        self.assertFalse(order.activity_ids)

    def test_paid_later_but_confirmed_by_hand(self):
        order = self.import_order(status_paid='not_paid')
        order.action_confirm()
        self.order_data(status_paid='paid')
        self.connector._pull_orders()
        self.run_jobs()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(self.job('order').state, 'done')

    def test_unknown_product_never_gives_a_half_order(self):
        order = self.import_order(items=[
            {'id': 'SHIRT', 'quantity': 1, 'price': 121.0}, {'id': 'NEW', 'quantity': 1, 'price': 10.0}])
        self.assertFalse(order)
        job = self.job('order')
        self.assertEqual((job.state, job.attempts), ('pending', 1))
        self.assertIn('NEW', job.note)
        self.assertEqual(len(job.activity_ids), 1)
        # A second attempt does not add a second to-do, and fixing the product is enough.
        job.next_attempt = fields.Datetime.now()
        self.run_jobs()
        self.assertEqual(len(job.activity_ids), 1)
        self.env['product.product'].create({
            'name': 'New', 'default_code': 'NEW', 'taxes_id': [(6, 0, self.tax_excluded.ids)]})
        job.next_attempt = fields.Datetime.now()
        self.run_jobs()
        self.assertEqual(job.state, 'done')
        self.assertFalse(job.activity_ids)
        self.assertEqual(len(job.sale_id.order_line), 2)

    def test_product_is_found_by_ean(self):
        order = self.import_order(items=[
            {'id': 'feed-77', 'ean': '4006381333948', 'quantity': 1, 'price': 121.0}])
        self.assertEqual(order.order_line.product_id, self.shoe)

    def test_ambiguous_reference_is_not_guessed(self):
        self.shoe.default_code = 'SHIRT'
        self.assertFalse(self.import_order())
        self.assertIn('SHIRT', self.job('order').note)

    def test_item_by_product_id(self):
        self.connector.item_field = 'id'
        order = self.import_order(items=[{'id': str(self.shoe.id), 'quantity': 1, 'price': 121.0}])
        self.assertEqual(order.order_line.product_id, self.shoe)

    def test_currency_without_pricelist(self):
        self.env.ref('base.GBP').active = True
        self.assertFalse(self.import_order(price={'currency': 'GBP'}))
        self.assertIn('GBP', self.job('order').note)

    # Customer

    def test_customer_and_addresses(self):
        order = self.import_order(shipping={
            'company': 'Work Inc', 'address1': '', 'street': 'Kade', 'house_number': 7,
            'house_number_ext': 'C', 'address_supplement': 'Second floor'})
        partner = order.partner_id
        self.assertEqual(partner.name, 'Eva de Vries')
        self.assertEqual(partner.street, 'Dorpsstraat 1 bis')
        self.assertEqual(order.partner_invoice_id, partner)
        shipping = order.partner_shipping_id
        self.assertEqual((shipping.parent_id, shipping.type), (partner, 'delivery'))
        self.assertEqual(shipping.name, 'Work Inc, Eva de Vries')
        self.assertEqual((shipping.street, shipping.street2), ('Kade 7 C', 'Second floor'))

    def test_returning_customer_is_reused(self):
        first = self.import_order(1)
        second = self.import_order(2, shipping={'address1': 'Other 2'})
        third = self.import_order(3, shipping={'address1': 'Other 2'})
        self.assertEqual(first.partner_id | second.partner_id | third.partner_id, first.partner_id)
        self.assertEqual(second.partner_shipping_id, third.partner_shipping_id)

    def test_same_mail_other_name_is_another_customer(self):
        first = self.import_order(1)
        second = self.import_order(2, billing={'first_name': 'Jan'}, shipping={'first_name': 'Jan'})
        self.assertNotEqual(first.partner_id, second.partner_id)

    def test_pickup_point_reaches_the_label(self):
        order = self.import_order(shipping={'pickup_point_name': 'Kiosk', 'shipping_center_id': '42'})
        self.assertEqual(order.partner_shipping_id.street2, 'Kiosk, 42')

    def test_invalid_vat_number_does_not_stop_the_order(self):
        order = self.import_order(billing={'company': 'Shop BV', 'vat_number': 'NL0'})
        self.assertEqual(order.state, 'sale')
        self.assertEqual(order.partner_id.company_name, 'Shop BV')

    def test_missing_address_waits(self):
        self.assertFalse(self.import_order(shipping={'address_is_missing': True}))
        self.assertEqual(self.job('order').state, 'pending')

    def test_removed_customer_data(self):
        self.assertFalse(self.import_order(obfuscated=True))

    def test_text_from_the_marketplace_is_escaped(self):
        order = self.import_order(extra={'comment': '<b>bold</b>'})
        self.assertIn('&lt;b&gt;bold', ''.join(order.message_ids.mapped('body')))

    # Changes on the marketplace

    def test_cancelled_on_the_marketplace(self):
        order = self.import_order()
        self.order_data(status_shipped='cancelled')
        self.connector._pull_orders()
        self.run_jobs()
        self.assertEqual(order.state, 'cancel')
        self.assertFalse(self.job('cancel'))

    def test_cancelled_after_shipping_asks_a_person(self):
        order = self.import_order()
        self.deliver(order)
        self.run_jobs()
        self.order_data(status_shipped='cancelled')
        self.connector._pull_orders()
        self.run_jobs()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(len(order.activity_ids), 1)

    def test_cancellation_request(self):
        order = self.import_order()
        self.order_data(status_shipped='cancellation_request')
        self.connector._pull_orders()
        self.run_jobs()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(len(order.activity_ids), 1)

    # Retries

    def test_retries_end(self):
        self.order_data()
        self.connector._pull_orders()
        job = self.job('order')
        for attempt in range(1, 7):
            self.api.fail = [('/orders/8355', 500, 'down')]
            job.next_attempt = fields.Datetime.now()
            self.run_jobs()
            self.assertEqual(job.attempts, attempt)
        self.assertEqual(job.state, 'failed')
        self.assertEqual(len(job.activity_ids), 1)
        job.action_retry()
        self.assertEqual(job.state, 'done')

    def test_rate_limit_costs_no_attempt(self):
        self.order_data(1)
        self.order_data(2)
        self.connector._pull_orders()
        self.api.calls.clear()
        self.api.fail = [('/orders/', 429, 'slow down')]
        self.run_jobs()
        self.assertEqual(len(self.api.calls), 1)
        self.assertEqual(self.Job.search([('job_type', '=', 'order')]).mapped('attempts'), [0, 0])
