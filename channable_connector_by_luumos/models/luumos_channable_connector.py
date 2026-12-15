# -*- coding: utf-8 -*-
import json
import logging
import secrets
from datetime import timedelta

from odoo import api, fields, models, modules
from odoo.exceptions import UserError

from .channable_client import ChannableClient, ChannableError

_logger = logging.getLogger(__name__)

# The same moment can fall on both sides of two pulls. Asking a little further
# back costs nothing, because a record that is already known is skipped.
PULL_OVERLAP = timedelta(minutes=10)


class LuumosChannableConnector(models.Model):
    _name = 'luumos.channable.connector'
    _description = 'Channable Connection'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'
    _check_company_auto = True

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company)
    state = fields.Selection(
        [('draft', 'Not Connected'), ('connected', 'Connected'), ('error', 'Access Refused')],
        default='draft', required=True, readonly=True, copy=False, tracking=True)
    last_error = fields.Char(readonly=True, copy=False)
    user_id = fields.Many2one(
        'res.users', string='Responsible', default=lambda self: self.env.user, tracking=True,
        help="Gets a to-do when something needs a person: an unknown product, a "
             "price difference, a shipment the marketplace refused.")

    # Access
    api_token = fields.Char(string='API Token', copy=False, groups='sales_team.group_sale_manager')
    channable_company_id = fields.Char(string='Channable Company ID', tracking=True)
    channable_project_id = fields.Char(string='Channable Project ID', tracking=True)

    # Products
    item_field = fields.Selection(
        [('default_code', 'Internal Reference'), ('barcode', 'Barcode'), ('id', 'Odoo Product ID')],
        string='Item ID in Channable', default='default_code', required=True,
        help="The product field that holds the item id of your Channable project. "
             "It identifies products in orders, stock updates and the feed.")

    # Orders
    import_orders = fields.Boolean(tracking=True)
    import_from = fields.Datetime(
        string='Orders Since', default=fields.Datetime.now, copy=False,
        help="Orders changed before this moment are not imported. It moves "
             "forward after every successful import.")
    marketplace_filter = fields.Char(
        string='Only These Marketplaces',
        help="Channable channel names, separated by commas, for example: bol, "
             "amazon, kaufland. Empty: all marketplaces.")
    import_test_orders = fields.Boolean(
        help="Also import test and demo orders. Switch this on while you work "
             "with the Channable Sandbox.")
    auto_confirm = fields.Boolean(
        string='Confirm Orders', default=True,
        help="Confirm imported orders at once. An order that is not paid yet, or "
             "whose total does not match the marketplace, stays a quotation.")
    prices_include_tax = fields.Boolean(
        string='Marketplace Prices Include Tax', default=True)
    warehouse_id = fields.Many2one('stock.warehouse', check_company=True)
    team_id = fields.Many2one('crm.team', string='Sales Team', check_company=True)
    carrier_id = fields.Many2one('delivery.carrier', string='Shipping Method', check_company=True)
    pricelist_id = fields.Many2one(
        'product.pricelist', check_company=True,
        help="Used for orders in its currency. For any other currency, the first "
             "pricelist in that currency is used.")
    shipping_product_id = fields.Many2one(
        'product.product', check_company=True, domain=[('type', '=', 'service')],
        default=lambda self: self._default_product('product_marketplace_shipping'))
    fee_product_id = fields.Many2one(
        'product.product', check_company=True, domain=[('type', '=', 'service')],
        default=lambda self: self._default_product('product_marketplace_fee'),
        help="For fees the marketplace charged to the customer.")
    discount_product_id = fields.Many2one(
        'product.product', check_company=True, domain=[('type', '=', 'service')],
        default=lambda self: self._default_product('product_marketplace_discount'))

    # Back to the marketplace
    push_shipments = fields.Boolean(string='Send Shipments', default=True)
    require_tracking = fields.Boolean(
        string='Wait for the Tracking Number', default=True,
        help="Send a shipment only once the delivery has a tracking number.")
    push_cancellations = fields.Boolean(
        string='Send Cancellations', default=True,
        help="Cancelling an order in Odoo cancels it on the marketplace after the "
             "waiting time. Set the order back to quotation to stop it.")
    cancel_delay = fields.Integer(string='Waiting Time (Minutes)', default=15)

    # Returns
    import_returns = fields.Boolean(tracking=True)
    returns_from = fields.Datetime(
        string='Returns Since', default=fields.Datetime.now, copy=False)
    create_return_picking = fields.Boolean(string='Create the Receipt', default=True)
    accept_on_receipt = fields.Boolean(
        string='Accept on Receipt',
        help="Accept a return on the marketplace as soon as all its units are "
             "received. The marketplace then refunds the customer.")

    # Stock
    push_stock = fields.Boolean(string='Send Stock', tracking=True)
    stock_location_id = fields.Many2one(
        'stock.location', string='Stock Location', check_company=True,
        domain=[('usage', '=', 'internal')],
        help="Count only this location and the ones below it. Empty: the "
             "warehouse of the orders, or all warehouses of the company.")
    stock_basis = fields.Selection(
        [('free_qty', 'Free to use (on hand minus reserved)'),
         ('qty_available', 'On hand'),
         ('virtual_available', 'Forecast')],
        default='free_qty', required=True)
    stock_buffer = fields.Integer(
        help="Units held back from every product, against overselling.")
    category_ids = fields.Many2many(
        'product.category', string='Product Categories',
        help="Limit stock updates and the feed to these categories and the ones "
             "below them. Empty: all products that can be sold.")
    full_stock_hours = fields.Integer(
        string='Send Everything Again Every (Hours)', default=24,
        help="Between these runs only changed quantities are sent. 0: never.")
    last_full_stock = fields.Datetime(string='Last Full Update', readonly=True, copy=False)
    last_stock_push = fields.Datetime(string='Last Stock Update', readonly=True, copy=False)

    # Feed
    feed_enabled = fields.Boolean(string='Product Feed')
    feed_token = fields.Char(copy=False, groups='sales_team.group_sale_manager')
    feed_url = fields.Char(string='Feed Link', compute='_compute_feed_url', groups='sales_team.group_sale_manager')
    feed_pricelist_id = fields.Many2one('product.pricelist', check_company=True)
    feed_include_cost = fields.Boolean(
        string='Include Cost',
        help="Adds the product cost, for margin rules in Channable. Anyone who "
             "has the feed link can read it.")
    feed_last_read = fields.Datetime(string='Last Read by Channable', readonly=True, copy=False)

    # Housekeeping
    keep_logs_days = fields.Integer(default=30)
    log_payloads = fields.Boolean(
        string='Keep Full Requests',
        help="Store request and response of successful calls too. They contain "
             "customer data, so use this only while you are looking for a problem. "
             "Failed calls are always stored in full.")

    order_count = fields.Integer(compute='_compute_counts')
    return_count = fields.Integer(compute='_compute_counts')
    listing_count = fields.Integer(compute='_compute_counts')
    failed_job_count = fields.Integer(compute='_compute_counts')

    @api.model
    def _default_product(self, name):
        return self.env.ref(f'channable_connector_by_luumos.{name}', raise_if_not_found=False)

    @api.depends('feed_token', 'feed_enabled')
    def _compute_feed_url(self):
        for connector in self:
            connector.feed_url = connector.feed_enabled and connector.feed_token and (
                f'{connector.get_base_url()}/luumos_channable/feed/{connector.feed_token}.xml')

    def _compute_counts(self):
        def count(model, field='connector_id', domain=()):
            return {connector.id: total for connector, total in self.env[model]._read_group(
                [(field, 'in', self.ids), *domain], [field], ['__count'])}

        orders = count('sale.order', 'luumos_channable_connector_id')
        returns = count('luumos.channable.return')
        listings = count('luumos.channable.listing')
        failed = count('luumos.channable.job', domain=[('state', '=', 'failed')])
        for connector in self:
            connector.order_count = orders.get(connector.id, 0)
            connector.return_count = returns.get(connector.id, 0)
            connector.listing_count = listings.get(connector.id, 0)
            connector.failed_job_count = failed.get(connector.id, 0)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('feed_token', secrets.token_urlsafe(32))
        return super().create(vals_list)

    def write(self, vals):
        # Other credentials or another project have to be tested again.
        if {'api_token', 'channable_company_id', 'channable_project_id'} & set(vals) and 'state' not in vals:
            vals = dict(vals, state='draft')
        return super().write(vals)

    # ------------------------------------------------------------------
    # API access
    # ------------------------------------------------------------------

    def _client(self):
        self.ensure_one()
        connector = self.sudo()
        missing = [
            connector._fields[name]._description_string(self.env)
            for name in ('api_token', 'channable_company_id', 'channable_project_id')
            if not (connector[name] or '').strip()
        ]
        if missing:
            raise UserError(self.env._("Fill in first: %s", ', '.join(missing)))
        return ChannableClient(
            connector.api_token.strip(),
            connector.channable_company_id.strip(),
            connector.channable_project_id.strip(),
        )

    def _store_calls(self, client, job=False):
        """Write the requests a client made to the log, and forget them."""
        self.ensure_one()
        vals_list = []
        for call in client.calls:
            full = call['error'] or self.log_payloads
            vals_list.append({
                'connector_id': self.id,
                'job_id': job and job.id,
                'method': call['method'],
                'path': call['path'],
                'status_code': call['status_code'],
                'duration': call['duration'],
                'error': call['error'],
                'request': full and json.dumps(
                    call['payload'] if call['payload'] is not None else call['params'],
                    ensure_ascii=False, indent=2),
                'response': full and (call['response'] or '')[:20000],
            })
        client.calls = []
        self.env['luumos.channable.log'].sudo().create(vals_list)

    def _access_refused(self, error):
        """Stop the connection until somebody has looked at the token."""
        self.ensure_one()
        if self.state == 'error':
            return
        self.write({'state': 'error', 'last_error': error.message})
        self._notify_responsible(
            self, self.env._("Channable refuses the access"),
            self.env._("Nothing is exchanged until the connection works again. Tokens "
                       "expire after one year: create a new one in Channable, enter it "
                       "here and test the connection. Answer: %s", error.message))

    def _notify_responsible(self, record, summary, note):
        """One open to-do per record; a repeated problem does not add another."""
        self.ensure_one()
        user = self.user_id or self.env.user
        if record.activity_ids.filtered(lambda a: a.summary == summary and a.user_id == user):
            return
        record.activity_schedule(
            'mail.mail_activity_data_todo', summary=summary, note=note, user_id=user.id)

    @api.model
    def _commit(self):
        """Keep finished work when a later record fails. Never during a test."""
        if not modules.module.current_test:
            self.env.cr.commit()  # pylint: disable=E8102

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------

    def action_test_connection(self):
        self.ensure_one()
        client = self._client()
        try:
            client.ping()
        except ChannableError as error:
            self.write({'state': 'error' if error.is_auth else 'draft', 'last_error': error.message})
            message, kind = error.message, 'danger'
        else:
            self.write({'state': 'connected', 'last_error': False})
            self.activity_ids.filtered(lambda a: a.summary == self.env._(
                "Channable refuses the access")).action_feedback()
            message, kind = self.env._("The connection works."), 'success'
        self._store_calls(client)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': self.name, 'message': message, 'type': kind,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def _check_connected(self):
        if any(connector.state != 'connected' for connector in self):
            raise UserError(self.env._("Test the connection first."))

    def action_import_orders(self):
        self._check_connected()
        for connector in self:
            connector._pull_orders()

    def action_import_returns(self):
        self._check_connected()
        for connector in self:
            connector._pull_returns()

    def action_push_stock(self):
        self._check_connected()
        for connector in self:
            connector._push_stock(full=True)

    def action_new_feed_token(self):
        for connector in self:
            connector.feed_token = secrets.token_urlsafe(32)

    def _action_records(self, name, model, domain):
        return {
            'type': 'ir.actions.act_window', 'name': name, 'res_model': model,
            'view_mode': 'list,form', 'domain': domain, 'context': {'create': False},
        }

    def action_view_orders(self):
        self.ensure_one()
        return self._action_records(
            self.env._("Marketplace Orders"), 'sale.order',
            [('luumos_channable_connector_id', '=', self.id)])

    def action_view_returns(self):
        self.ensure_one()
        return self._action_records(
            self.env._("Marketplace Returns"), 'luumos.channable.return',
            [('connector_id', '=', self.id)])

    def action_view_listings(self):
        self.ensure_one()
        return self._action_records(
            self.env._("Stock Updates"), 'luumos.channable.listing',
            [('connector_id', '=', self.id)])

    def action_view_failed_jobs(self):
        self.ensure_one()
        return self._action_records(
            self.env._("Failed Tasks"), 'luumos.channable.job',
            [('connector_id', '=', self.id), ('state', '=', 'failed')])

    # ------------------------------------------------------------------
    # Scheduled actions
    # ------------------------------------------------------------------

    @api.model
    def _cron_run(self, flag, method):
        for connector in self.search([('state', '=', 'connected'), (flag, '=', True)]):
            try:
                with self.env.cr.savepoint():
                    getattr(connector, method)()
            except Exception:
                # One connection must not stop the others.
                _logger.exception("Channable connection %s: %s failed", connector.id, method)
            self._commit()

    @api.model
    def _cron_pull_orders(self):
        self._cron_run('import_orders', '_pull_orders')

    @api.model
    def _cron_pull_returns(self):
        self._cron_run('import_returns', '_pull_returns')

    @api.model
    def _cron_push_stock(self):
        self._cron_run('push_stock', '_push_stock')

    @api.model
    def _cron_clean_up(self):
        for connector in self.with_context(active_test=False).search([('keep_logs_days', '>', 0)]):
            limit = fields.Datetime.now() - timedelta(days=connector.keep_logs_days)
            domain = [('connector_id', '=', connector.id), ('create_date', '<', limit)]
            self.env['luumos.channable.log'].search(domain).unlink()
            self.env['luumos.channable.job'].search(
                [*domain, ('state', 'in', ('done', 'cancelled'))]).unlink()

    # ------------------------------------------------------------------
    # Orders and returns
    # ------------------------------------------------------------------

    def _pull(self, cursor_field, fetch, handle):
        """Read everything that changed since the cursor, then move the cursor.

        The cursor only moves when every page was read: after an error the
        next run starts from the same point.
        """
        self.ensure_one()
        connector = self.with_company(self.company_id)
        started = fields.Datetime.now()
        since = connector[cursor_field]
        client = connector._client()
        try:
            for data in fetch(client)(since and since - PULL_OVERLAP):
                handle(connector, data)
        except ChannableError as error:
            if error.is_auth:
                connector._access_refused(error)
            else:
                connector.last_error = error.message
        else:
            connector.write({cursor_field: started, 'last_error': False})
        connector._store_calls(client)

    def _pull_orders(self):
        Order = self.env['sale.order']
        Job = self.env['luumos.channable.job']

        def handle(connector, data):
            order = Order._luumos_channable_find(connector, data.get('id'))
            if order._luumos_channable_changed(data) if order else connector._wants_order(data):
                Job._enqueue(connector, 'order', external_id=data['id'], sale=order)

        self._pull('import_from', lambda client: client.orders, handle)

    def _wants_order(self, data):
        """Whether an order that is not in Odoo yet should be imported.

        Only orders that still have to be shipped: anything else was handled
        outside Odoo. An order that becomes ready later is changed at that
        moment, so it comes back in the next pull.
        """
        self.ensure_one()
        if not data.get('id') or data.get('status_shipped') != 'not_shipped':
            return False
        extra = (data.get('data') or {}).get('extra') or {}
        if not self.import_test_orders and (extra.get('is_test_order') or extra.get('is_demo_order')):
            return False
        wanted = [name.strip().lower() for name in (self.marketplace_filter or '').split(',') if name.strip()]
        return not wanted or (data.get('channel_name') or '').lower() in wanted

    def _pull_returns(self):
        Return = self.env['luumos.channable.return']
        self._pull('returns_from', lambda client: client.returns, Return._import)

    # ------------------------------------------------------------------
    # Products
    # ------------------------------------------------------------------

    def _product_domain(self):
        """Products offered through this connection (stock updates and feed)."""
        self.ensure_one()
        domain = [
            ('sale_ok', '=', True),
            ('luumos_channable_exclude', '=', False),
            ('company_id', 'in', (False, self.company_id.id)),
        ]
        if self.item_field != 'id':
            domain.append((self.item_field, 'not in', (False, '')))
        if self.category_ids:
            domain.append(('categ_id', 'child_of', self.category_ids.ids))
        if 'is_kits' in self.env['product.product']._fields:  # mrp
            return [*domain, '|', ('is_storable', '=', True), ('is_kits', '=', True)]
        return [*domain, ('is_storable', '=', True)]

    def _item_id(self, product):
        self.ensure_one()
        return str(product[self.item_field] or '').strip()

    def _find_product(self, item):
        """The product of an order or return item, or an empty record."""
        self.ensure_one()
        Product = self.env['product.product'].with_company(self.company_id)
        company = ('company_id', 'in', (False, self.company_id.id))
        item_id = str(item.get('id') or '').strip()
        attempts = []
        if self.item_field == 'id':
            attempts.append(('id', int(item_id) if item_id.isdecimal() else 0))
        else:
            attempts.append((self.item_field, item_id))
        attempts += [
            ('barcode', item.get('ean') or item.get('gtin')),
            ('default_code', item.get('reference_code')),
        ]
        for name, value in attempts:
            if value:
                product = Product.search([(name, '=', value), company], limit=2)
                if len(product) == 1:
                    return product
        return Product

    def _quantities(self, products):
        """Sellable quantity per product id, after the buffer."""
        self.ensure_one()
        context = {'allowed_company_ids': self.company_id.ids}
        if self.stock_location_id:
            context['location'] = self.stock_location_id.id
        elif self.warehouse_id:
            context['warehouse_id'] = self.warehouse_id.id
        products = products.sudo().with_context(**context).with_company(self.company_id)
        return {
            product.id: max(0, int(product[self.stock_basis]) - max(0, self.stock_buffer))
            for product in products
        }

    def _push_stock(self, full=False):
        self.ensure_one()
        now = fields.Datetime.now()
        if self.full_stock_hours > 0 and (
                not self.last_full_stock
                or self.last_full_stock <= now - timedelta(hours=self.full_stock_hours)):
            full = True
        self.env['luumos.channable.listing']._push(self.with_company(self.company_id), full=full)
