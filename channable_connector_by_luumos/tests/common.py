# -*- coding: utf-8 -*-
import copy
import json
from unittest.mock import patch

from odoo.tests import TransactionCase

from odoo.addons.channable_connector_by_luumos.models.channable_client import ChannableClient

ADDRESS = {
    'first_name': 'Eva', 'middle_name': 'de', 'last_name': 'Vries', 'email': 'eva@example.com',
    'phone': '0612345678', 'company': '', 'address1': 'Dorpsstraat 1 bis', 'address2': '',
    'street': 'Dorpsstraat', 'house_number': 1, 'house_number_ext': 'bis', 'address_supplement': '',
    'zip_code': '1234 AB', 'city': 'Utrecht', 'country_code': 'NL', 'region': '', 'region_code': '',
    'address_is_missing': False,
}


class Response:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self.text = data if isinstance(data, str) else json.dumps(data)
        self.reason = 'reason'

    def json(self):
        return json.loads(self.text)


class FakeChannable:
    """Answers like https://api.channable.com/v1/docs describes."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.orders = {}
        self.returns = {}
        self.calls = []
        self.fail = []  # (path part, status code, body), used once each
        self.stock = {}
        self.reject_items = {}

    def sent(self, part):
        return [call for call in self.calls if part in call[1]]

    def send(self, client, method, url, params, payload):
        path = url.removeprefix('https://api.channable.com')
        self.calls.append((method, path, params, copy.deepcopy(payload)))
        for failure in self.fail:
            if failure[0] in path:
                self.fail.remove(failure)
                if isinstance(failure[1], Exception):
                    raise failure[1]
                return Response(*failure[1:])
        parts = path.split('/')
        if path == '/v1/transporters/all':
            return Response(200, {'transporters': [
                {'transporter_code': 'DHL', 'transporter_label': 'DHL'},
                {'transporter_code': 'POSTNL', 'transporter_label': 'PostNL'}]})
        assert path.startswith(('/v1/companies/11/projects/22/', '/v2/companies/11/projects/22/')), path
        tail = parts[6:]
        if method == 'GET' and tail[0] in ('orders', 'returns'):
            records = getattr(self, tail[0])
            if len(tail) == 2:
                record = records.get(tail[1])
                if not record:
                    return Response(404, {'status': 'error', 'message': 'Not found'})
                return Response(200, {tail[0][:-1]: record, 'events': []})
            rows = list(records.values())
            page = rows[params.get('offset', 0):][:params['limit']]
            # `total` is the size of the page, like the documented examples.
            return Response(200, {tail[0]: page, 'total': len(page), 'error_count': 0})
        if tail[0] == 'stock_updates':
            assert len(payload) <= 50
            content = []
            for item in payload:
                error = self.reject_items.get(item['id'])
                if not error:
                    self.stock[item['id']] = item['stock']
                content.append({'id': item['id'], 'status': 'error' if error else 'success', 'message': error or ''})
            return Response(200, {'status': 'success', 'message': '', 'content': content})
        if tail[-1] == 'shipment':
            order = self.orders[tail[1]]
            if order['status_shipped'] == 'shipped':
                return Response(409, {'status': 'error', 'message': 'Order is already shipped'})
            order['status_shipped'] = 'partial' if payload['order_item_ids'] else 'shipped'
            return Response(200, {'status': 'success', 'message': 'ok'})
        if tail[-1] == 'cancel':
            self.orders[tail[1]]['status_shipped'] = 'cancelled'
            return Response(200, {'status': 'success', 'message': 'ok'})
        if tail[-1] == 'status':
            self.returns[tail[1]]['status'] = payload['status']
            return Response(200, {'status': 'success', 'message': 'ok'})
        raise AssertionError(f'Unexpected call {method} {path}')


class ChannableCase(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api = FakeChannable()
        cls.startClassPatcher(patch.object(
            ChannableClient, '_send', lambda client, *args: cls.api.send(client, *args)))
        cls.startClassPatcher(patch(
            'odoo.addons.channable_connector_by_luumos.models.channable_client._TokenBucket.wait',
            lambda bucket: None))
        cls.company = cls.env.company
        cls.eur = cls.env.ref('base.EUR')
        cls.eur.active = True
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.pricelist = cls.env['product.pricelist'].create({'name': 'Euro', 'currency_id': cls.eur.id})
        cls.tax_excluded = cls.env['account.tax'].create({
            'name': 'VAT 21', 'amount': 21, 'type_tax_use': 'sale',
            'price_include_override': 'tax_excluded'})
        cls.tax_included = cls.env['account.tax'].create({
            'name': 'VAT 21 incl', 'amount': 21, 'type_tax_use': 'sale',
            'price_include_override': 'tax_included'})
        cls.shirt, cls.shoe = cls.env['product.product'].create([{
            'name': name, 'default_code': code, 'barcode': barcode, 'is_storable': True,
            'lst_price': 50, 'invoice_policy': 'delivery', 'taxes_id': [(6, 0, cls.tax_excluded.ids)],
        } for name, code, barcode in (
            ('Shirt', 'SHIRT', '4006381333931'), ('Shoe', 'SHOE', '4006381333948'))])
        for xmlid in ('shipping', 'fee', 'discount'):
            cls.env.ref(f'channable_connector_by_luumos.product_marketplace_{xmlid}').taxes_id = cls.tax_excluded
        cls.set_stock(cls.shirt, 10)
        cls.set_stock(cls.shoe, 10)
        cls.transporter = cls.env['luumos.channable.transporter'].create({'name': 'PostNL', 'code': 'POSTNL'})
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Parcel', 'luumos_channable_transporter_id': cls.transporter.id,
            'product_id': cls.env.ref('channable_connector_by_luumos.product_marketplace_shipping').id})
        cls.connector = cls.env['luumos.channable.connector'].create({
            'name': 'Marketplaces', 'api_token': 'secret', 'channable_company_id': '11',
            'channable_project_id': '22', 'carrier_id': cls.carrier.id, 'import_orders': True,
            'import_returns': True, 'push_stock': True, 'pricelist_id': cls.pricelist.id,
            'category_ids': False, 'full_stock_hours': 0,
        })
        cls.connector.action_test_connection()
        cls.Job = cls.env['luumos.channable.job']

    def setUp(self):
        super().setUp()
        self.api.reset()

    @classmethod
    def set_stock(cls, product, quantity):
        cls.env['stock.quant'].with_context(inventory_mode=True).create({
            'product_id': product.id, 'location_id': cls.warehouse.lot_stock_id.id,
            'inventory_quantity': quantity}).action_apply_inventory()

    @classmethod
    def order_data(cls, order_id=8355, items=None, **changes):
        items = items or [{'id': 'SHIRT', 'quantity': 1, 'price': 121.0, 'channable_order_item_id': 5000000001}]
        goods = sum(item['price'] * item['quantity'] for item in items)
        price = {'payment_method': 'bol', 'currency': 'EUR', 'subtotal': goods, 'shipping': 0.0,
                 'discount': 0.0, 'transaction_fee': 0.0, 'commission': 3.0, **changes.pop('price', {})}
        price.setdefault('total', goods + price['shipping'] + price['transaction_fee'])
        data = {
            'id': order_id, 'channel_name': 'bol', 'channel_id': f'BOL-{order_id}', 'project_id': 22,
            'status_paid': 'paid', 'status_shipped': 'not_shipped', 'error': False, 'obfuscated': False,
            'created': '2026-12-01T10:30:00.123456+01:00', 'modified': '2026-12-01T10:30:00+00:00',
            'data': {
                'billing': {**ADDRESS, **changes.pop('billing', {})},
                'shipping': {**ADDRESS, **changes.pop('shipping', {})},
                'customer': {'first_name': 'Eva', 'middle_name': 'de', 'last_name': 'Vries',
                             'email': 'eva@example.com', 'gender': 'female'},
                'price': price,
                'products': [{'title': item['id'], 'ean': '', 'reference_code': '', 'shipping': 0.0,
                              'discount': 0.0, **item} for item in items],
                'extra': {'memo': '', **changes.pop('extra', {})},
                'delivery_request': changes.pop('delivery_request', {}),
            },
            **changes,
        }
        cls.api.orders[str(order_id)] = data
        return data

    def run_jobs(self):
        self.env.flush_all()
        self.Job._cron_process()

    def import_order(self, *args, **kwargs):
        data = self.order_data(*args, **kwargs)
        self.connector._pull_orders()
        self.run_jobs()
        return self.env['sale.order']._luumos_channable_find(self.connector, data['id'])

    def job(self, job_type, **domain):
        return self.Job.search([
            ('connector_id', '=', self.connector.id), ('job_type', '=', job_type),
            *[(key, '=', value) for key, value in domain.items()]], limit=1)

    def deliver(self, order, quantities=None, tracking='3S123'):
        """Validate the open delivery; `quantities` by product, the rest is a backorder."""
        picking = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))[:1]
        picking.carrier_tracking_ref = tracking
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty if quantities is None else quantities.get(move.product_id, 0)
            move.picked = bool(move.quantity)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')
        return picking
