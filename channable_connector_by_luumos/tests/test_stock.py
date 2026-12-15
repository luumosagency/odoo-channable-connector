# -*- coding: utf-8 -*-
from odoo.tests import tagged

from .common import ChannableCase


@tagged('post_install', '-at_install')
class TestStock(ChannableCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        category = cls.env['product.category'].create({'name': 'Marketplace'})
        (cls.shirt | cls.shoe).categ_id = category
        cls.connector.category_ids = category

    def push(self, **kwargs):
        self.env.invalidate_all()
        self.api.calls.clear()
        self.connector._push_stock(**kwargs)
        return {item['id']: item['stock'] for call in self.api.calls for item in call[3]}

    def test_only_changes_are_sent(self):
        self.assertEqual(self.push(), {'SHIRT': 10, 'SHOE': 10})
        self.assertEqual(self.push(), {})
        self.set_stock(self.shirt, 4)
        self.assertEqual(self.push(), {'SHIRT': 4})
        self.assertEqual(self.push(full=True), {'SHIRT': 4, 'SHOE': 10})

    def test_confirmed_order_reserves_stock(self):
        self.push()
        self.import_order()
        self.assertEqual(self.push(), {'SHIRT': 9})
        self.connector.stock_basis = 'qty_available'
        self.assertEqual(self.push(), {'SHIRT': 10})

    def test_buffer_never_goes_below_zero(self):
        self.set_stock(self.shirt, 1)
        self.connector.stock_buffer = 3
        self.assertEqual(self.push(), {'SHIRT': 0, 'SHOE': 7})

    def test_location(self):
        shelf = self.env['stock.location'].create({
            'name': 'Shelf', 'location_id': self.warehouse.lot_stock_id.id})
        self.env['stock.quant']._update_available_quantity(self.shoe, shelf, 2)
        self.connector.stock_location_id = shelf
        self.assertEqual(self.push(), {'SHIRT': 0, 'SHOE': 2})

    def test_product_taken_off_the_marketplace(self):
        self.push()
        self.shoe.luumos_channable_exclude = True
        self.assertEqual(self.push(), {'SHOE': 0})
        self.assertEqual(self.push(full=True), {'SHIRT': 10})
        self.shoe.luumos_channable_exclude = False
        self.assertEqual(self.push(), {'SHOE': 10})

    def test_archived_product(self):
        self.push()
        self.shoe.active = False
        self.assertEqual(self.push(), {'SHOE': 0})

    def test_shared_item_id_is_not_sent(self):
        self.push()
        self.shoe.default_code = 'SHIRT'
        self.set_stock(self.shirt, 3)
        self.assertEqual(self.push(), {})
        self.assertEqual(len(self.env['luumos.channable.listing'].search([('error', '!=', False)])), 2)
        self.shoe.default_code = 'SHOE'
        self.assertEqual(self.push(), {'SHIRT': 3, 'SHOE': 10})
        self.assertFalse(self.env['luumos.channable.listing'].search([('error', '!=', False)]))

    def test_item_id_taken_over_from_an_archived_product(self):
        self.push()
        self.shoe.active = False
        self.shirt.default_code = 'SHOE'
        self.assertEqual(self.push(), {'SHOE': 10})

    def test_rejected_item_is_sent_again(self):
        self.api.reject_items = {'SHOE': 'Unknown item'}
        self.push()
        listing = self.env['luumos.channable.listing'].search([('item_id', '=', 'SHOE')])
        self.assertEqual((listing.error, listing.sent_date), ('Unknown item', False))
        self.api.reject_items = {}
        self.assertEqual(self.push(), {'SHOE': 10})
        self.assertFalse(listing.error)

    def test_failed_request_is_repeated(self):
        self.api.fail = [('/stock_updates', 500, 'down')]
        self.push()
        self.assertEqual(self.push(), {'SHIRT': 10, 'SHOE': 10})

    def test_batches_of_fifty(self):
        self.env['product.product'].create([{
            'name': f'P{number}', 'default_code': f'P{number}', 'is_storable': True,
            'categ_id': self.shirt.categ_id.id} for number in range(60)])
        self.assertEqual(len(self.push()), 62)
        self.assertEqual([len(call[3]) for call in self.api.calls], [50, 12])

    def test_daily_full_update(self):
        self.connector.full_stock_hours = 24
        self.push()
        self.assertTrue(self.connector.last_full_stock)
        self.assertEqual(self.push(), {})

    def test_kit(self):
        if 'mrp.bom' not in self.env:
            self.skipTest('mrp is not installed')
        kit = self.env['product.product'].create({
            'name': 'Set', 'default_code': 'SET', 'categ_id': self.shirt.categ_id.id})
        self.env['mrp.bom'].create({
            'product_tmpl_id': kit.product_tmpl_id.id, 'type': 'phantom',
            'bom_line_ids': [(0, 0, {'product_id': self.shirt.id, 'product_qty': 3})]})
        self.assertEqual(self.push()['SET'], 3)
