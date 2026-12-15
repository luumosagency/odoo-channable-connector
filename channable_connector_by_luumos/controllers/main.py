# -*- coding: utf-8 -*-
import re
import unicodedata

from lxml import etree

from odoo import fields, http
from odoo.http import request
from odoo.tools import consteq

BATCH = 500
# Characters XML 1.0 does not allow. Product texts pasted from elsewhere have them.
INVALID_XML = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]')


class LuumosChannableFeed(http.Controller):

    def _connector(self, token):
        Connector = request.env['luumos.channable.connector'].sudo()
        for connector in Connector.search([('feed_enabled', '=', True)]):
            if connector.feed_token and consteq(connector.feed_token, token):
                return connector.with_company(connector.company_id).with_context(
                    allowed_company_ids=connector.company_id.ids)
        return Connector

    @http.route('/luumos_channable/feed/<string:token>.xml', type='http', auth='public',
                methods=['GET'], csrf=False, save_session=False)
    def feed(self, token, **kwargs):
        connector = self._connector(token)
        if not connector:
            raise request.not_found()
        connector.feed_last_read = fields.Datetime.now()
        Product = connector.env['product.product']
        ids = Product.search(connector._product_domain(), order='product_tmpl_id, id').ids
        chunks = [b'<?xml version="1.0" encoding="UTF-8"?>\n<products>\n']
        for start in range(0, len(ids), BATCH):
            products = Product.with_context(bin_size=True).browse(ids[start:start + BATCH])
            quantities = connector._quantities(products)
            for product in products:
                chunks.append(etree.tostring(
                    self._product_node(connector, product, quantities[product.id]),
                    encoding='utf-8', pretty_print=True))
            # Keeps the memory flat for large catalogues.
            connector.env.flush_all()
            products.invalidate_recordset()
        chunks.append(b'</products>\n')
        return request.make_response(b''.join(chunks), headers=[
            ('Content-Type', 'application/xml; charset=utf-8'),
            ('Cache-Control', 'no-store'),
            ('X-Robots-Tag', 'noindex'),
        ])

    @http.route('/luumos_channable/feed/<string:token>/image/<int:product_id>', type='http',
                auth='public', methods=['GET'], csrf=False, save_session=False)
    def image(self, token, product_id, **kwargs):
        """Product images need a login in Odoo, so the feed has its own door."""
        connector = self._connector(token)
        product = connector and connector.env['product.product'].search(
            [('id', '=', product_id), *connector._product_domain()])
        if not product or not product.image_1920:
            raise request.not_found()
        return request.env['ir.binary'].sudo()._get_image_stream_from(
            product, 'image_1920').get_response()

    def _product_node(self, connector, product, quantity):
        node = etree.Element('product')
        for name, value in self._product_values(connector, product, quantity).items():
            etree.SubElement(node, name).text = INVALID_XML.sub('', str(value or ''))
        return node

    def _product_values(self, connector, product, quantity):
        """Extension point: one XML tag per key."""
        template = product.product_tmpl_id
        pricelist = connector.feed_pricelist_id
        currency = pricelist.currency_id or connector.company_id.currency_id
        price = pricelist._get_product_price(product, 1.0) if pricelist else product.lst_price
        taxes = product.taxes_id._filter_taxes_by_company(connector.company_id)
        totals = taxes.compute_all(price, currency, 1.0, product) if taxes else {
            'total_included': price, 'total_excluded': price}
        base_url = connector.get_base_url()
        values = {
            'id': connector._item_id(product),
            'item_group_id': template.id,
            'title': product.display_name if not product.default_code else product.with_context(
                display_default_code=False).display_name,
            'product_name': template.name,
            'description': product.description_sale,
            'price': '%.2f' % totals['total_included'],
            'price_without_tax': '%.2f' % totals['total_excluded'],
            'currency': currency.name,
            'stock': str(quantity),
            'availability': 'in stock' if quantity > 0 else 'out of stock',
            'sku': product.default_code,
            'ean': product.barcode,
            'category': (product.categ_id.complete_name or '').replace(' / ', ' > '),
            'tags': ', '.join(product.product_tag_ids.mapped('name')),
            'weight': '%.3f' % product.weight,
            'weight_unit': product.weight_uom_name,
            'hs_code': product['hs_code'] if 'hs_code' in product._fields else '',
            'country_of_origin': (
                product['country_of_origin'].code if 'country_of_origin' in product._fields else ''),
            'image_link': (
                f'{base_url}/luumos_channable/feed/{connector.feed_token}/image/{product.id}'
                if product.image_128 else ''),
        }
        if 'website_url' in product._fields:  # website_sale
            values['link'] = base_url + product['website_url']
        if connector.feed_include_cost:
            values['cost'] = '%.2f' % product.standard_price
        for value in product.product_template_attribute_value_ids:
            values.setdefault('attribute_' + self._tag(value.attribute_id.name), value.name)
        return values

    @staticmethod
    def _tag(name):
        plain = unicodedata.normalize('NFKD', name.replace('ß', 'ss')).encode('ascii', 'ignore').decode()
        return re.sub('[^a-z0-9]+', '_', plain.lower()).strip('_') or 'other'
