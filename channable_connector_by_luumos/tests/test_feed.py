# -*- coding: utf-8 -*-
import base64

from lxml import etree

from odoo.tests import HttpCase, tagged

from .common import ChannableCase

PIXEL = base64.b64encode(base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='))


@tagged('post_install', '-at_install')
class TestFeed(ChannableCase, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.connector.feed_enabled = True
        cls.shirt.write({
            'description_sale': 'Soft & warm\x0b <new>', 'image_1920': PIXEL, 'standard_price': 33})

    def feed(self):
        self.env.flush_all()
        answer = self.url_open(f'/luumos_channable/feed/{self.connector.feed_token}.xml')
        self.assertEqual(answer.status_code, 200)
        return {node.findtext('id'): node for node in etree.fromstring(answer.content)}

    def test_content(self):
        nodes = self.feed()
        shirt = nodes['SHIRT']
        self.assertEqual(shirt.findtext('description'), 'Soft & warm <new>')
        self.assertEqual(shirt.findtext('stock'), '10')
        self.assertEqual(shirt.findtext('price'), '60.50')
        self.assertEqual(shirt.findtext('price_without_tax'), '50.00')
        self.assertIsNone(shirt.find('cost'))
        self.assertFalse(nodes['SHOE'].findtext('image_link'))
        self.assertTrue(self.connector.feed_last_read)

    def test_image_without_login(self):
        link = self.feed()['SHIRT'].findtext('image_link')
        answer = self.url_open(link[link.index('/luumos_channable'):])
        self.assertEqual(answer.status_code, 200)
        self.assertTrue(answer.headers['Content-Type'].startswith('image/'))
        self.shirt.luumos_channable_exclude = True
        self.env.flush_all()
        self.assertEqual(self.url_open(link[link.index('/luumos_channable'):]).status_code, 404)

    def test_attributes(self):
        size = self.env['product.attribute'].create({
            'name': 'Größe', 'value_ids': [(0, 0, {'name': '38'}), (0, 0, {'name': '39'})]})
        template = self.env['product.template'].create({
            'name': 'Boot', 'is_storable': True,
            'attribute_line_ids': [(0, 0, {'attribute_id': size.id, 'value_ids': [(6, 0, size.value_ids.ids)]})]})
        template.product_variant_ids[0].default_code = 'BOOT-38'
        nodes = self.feed()
        self.assertEqual(nodes['BOOT-38'].findtext('attribute_grosse'), '38')
        self.assertEqual(nodes['BOOT-38'].findtext('item_group_id'), str(template.id))

    def test_pricelist_and_cost(self):
        self.pricelist.item_ids = [(0, 0, {'compute_price': 'fixed', 'fixed_price': 80})]
        self.connector.write({'feed_pricelist_id': self.pricelist.id, 'feed_include_cost': True})
        shirt = self.feed()['SHIRT']
        self.assertEqual((shirt.findtext('price'), shirt.findtext('currency')), ('96.80', 'EUR'))
        self.assertEqual(shirt.findtext('cost'), '33.00')

    def test_closed_doors(self):
        self.assertEqual(self.url_open('/luumos_channable/feed/wrong.xml').status_code, 404)
        old = self.connector.feed_token
        self.connector.action_new_feed_token()
        self.env.flush_all()
        self.assertEqual(self.url_open(f'/luumos_channable/feed/{old}.xml').status_code, 404)
        self.connector.feed_enabled = False
        self.env.flush_all()
        self.assertEqual(
            self.url_open(f'/luumos_channable/feed/{self.connector.feed_token}.xml').status_code, 404)
