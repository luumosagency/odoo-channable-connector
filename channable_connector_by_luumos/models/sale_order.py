# -*- coding: utf-8 -*-
from datetime import datetime, time, timezone

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import email_normalize, float_compare

from .luumos_channable_job import ChannableProblem

SHIPMENT_STATUSES = [
    ('not_shipped', 'To Ship'), ('waiting', 'Waiting'), ('processing', 'Processing'),
    ('pending_shipment', 'Shipment Being Sent'), ('shipped', 'Shipped'), ('partial', 'Partial'),
    ('pending_cancellation', 'Cancellation Being Sent'),
    ('cancellation_request', 'Customer Wants to Cancel'), ('cancelled', 'Cancelled'),
    ('awaiting_confirmation', 'Awaiting Confirmation'), ('manual', 'Handled by Hand'),
]


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    luumos_channable_connector_id = fields.Many2one(
        'luumos.channable.connector', string='Channable Connection',
        index='btree_not_null', readonly=True, copy=False, ondelete='restrict')
    luumos_channable_order_id = fields.Char(
        string='Channable Order', index='btree_not_null', readonly=True, copy=False)
    luumos_channable_marketplace = fields.Char(
        string='Marketplace', index='btree_not_null', readonly=True, copy=False)
    luumos_channable_status = fields.Selection(
        SHIPMENT_STATUSES, string='Marketplace Status', readonly=True, copy=False, tracking=True)
    luumos_channable_unpaid = fields.Boolean(
        string='Waiting for Payment', readonly=True, copy=False)
    luumos_channable_total = fields.Monetary(
        string='Marketplace Total', readonly=True, copy=False)
    luumos_channable_return_ids = fields.One2many(
        'luumos.channable.return', 'sale_id', string='Marketplace Returns')
    luumos_channable_return_count = fields.Integer(compute='_compute_luumos_channable_return_count')

    _sql_constraints = [
        ('luumos_channable_unique', 'unique(luumos_channable_connector_id, luumos_channable_order_id)',
         "This Channable order was already imported."),
    ]

    @api.depends('luumos_channable_return_ids')
    def _compute_luumos_channable_return_count(self):
        for order in self:
            order.luumos_channable_return_count = len(order.luumos_channable_return_ids)

    @api.model
    def _luumos_channable_find(self, connector, external_id):
        if not external_id:
            return self.browse()
        return self.sudo().search([
            ('luumos_channable_connector_id', '=', connector.id),
            ('luumos_channable_order_id', '=', str(external_id)),
        ], limit=1)

    @api.model
    def _luumos_channable_datetime(self, value):
        """ISO 8601 with an offset, as Channable sends it, to naive UTC."""
        if not value:
            return False
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return False
        if parsed.tzinfo:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed.replace(microsecond=0)

    # ------------------------------------------------------------------
    # Import
    # ------------------------------------------------------------------

    @api.model
    def _luumos_channable_import(self, connector, data):
        """Create the sales order for a marketplace order.

        All or nothing: a problem raises, the transaction is rolled back, and
        the task tries again. There is never an order with a missing item.
        """
        content = data.get('data') or {}
        if data.get('obfuscated'):
            raise ChannableProblem(self.env._(
                "Channable has already removed the customer data of this order."))
        if not content.get('products'):
            raise ChannableProblem(self.env._("The order has no items."))
        # Before anything is created, so one message names every missing item.
        products = self._luumos_channable_products(connector, content['products'])
        order = self.sudo().create(self._luumos_channable_order_vals(connector, data))
        order._luumos_channable_add_lines(connector, content, products)
        order._luumos_channable_post_summary(data)
        order._luumos_channable_confirm(connector, data)
        return order

    @api.model
    def _luumos_channable_products(self, connector, items):
        products, missing = [], []
        for item in items:
            product = connector._find_product(item)
            products.append(product)
            if not product:
                missing.append(' / '.join(filter(None, [
                    str(item.get('id') or ''), item.get('ean'), item.get('title')])))
        if missing:
            raise ChannableProblem(self.env._(
                "No product, or more than one, was found for: %s. The order is imported "
                "by itself once every item matches one product.", '; '.join(missing)))
        return products

    @api.model
    def _luumos_channable_order_vals(self, connector, data):
        content = data['data']
        partner, invoice, shipping = self._luumos_channable_partners(connector, content)
        pricelist = self._luumos_channable_pricelist(connector, content['price'].get('currency'))
        vals = {
            'company_id': connector.company_id.id,
            'partner_id': partner.id,
            'partner_invoice_id': invoice.id,
            'partner_shipping_id': shipping.id,
            'pricelist_id': pricelist.id,
            'client_order_ref': data.get('channel_id'),
            'date_order': self._luumos_channable_datetime(data.get('created')) or fields.Datetime.now(),
            'user_id': False,
            'luumos_channable_connector_id': connector.id,
            'luumos_channable_order_id': str(data['id']),
            'luumos_channable_marketplace': data.get('channel_name'),
            'luumos_channable_status': self._luumos_channable_known_status(data),
            'luumos_channable_total': content['price'].get('total'),
        }
        for name in ('warehouse_id', 'team_id', 'carrier_id'):
            if connector[name]:
                vals[name] = connector[name].id
        promise = (content.get('delivery_request') or {}).get('shipment_promise')
        try:
            promised = datetime.fromisoformat(promise).date() if promise else False
        except ValueError:
            promised = False
        if promised and promised >= fields.Date.today():
            vals['commitment_date'] = datetime.combine(promised, time(12))
        return vals

    @api.model
    def _luumos_channable_known_status(self, data):
        status = data.get('status_shipped')
        return status if status in dict(SHIPMENT_STATUSES) else False

    @api.model
    def _luumos_channable_pricelist(self, connector, currency_name):
        if connector.pricelist_id.currency_id.name == currency_name:
            return connector.pricelist_id
        if currency_name == connector.company_id.currency_id.name:
            return self.env['product.pricelist']
        pricelist = self.env['product.pricelist'].sudo().search([
            ('currency_id.name', '=', currency_name),
            ('company_id', 'in', (False, connector.company_id.id)),
        ], limit=1)
        if not pricelist:
            raise ChannableProblem(self.env._(
                "The order is in %s. Create a pricelist in this currency.", currency_name))
        return pricelist

    # Customer

    @api.model
    def _luumos_channable_partners(self, connector, content):
        """Customer, invoice address and delivery address of an order."""
        customer = content.get('customer') or {}
        billing = content.get('billing') or {}
        shipping = content.get('shipping') or {}
        if shipping.get('address_is_missing') or not (shipping.get('city') or shipping.get('zip_code')):
            raise ChannableProblem(self.env._("The marketplace has not given the delivery address yet."))
        shipping_vals = self._luumos_channable_address(shipping, customer)
        if billing.get('address_is_missing') or not (billing.get('city') or billing.get('zip_code')):
            billing_vals = dict(shipping_vals)
        else:
            billing_vals = self._luumos_channable_address(billing, customer)

        Partner = self.env['res.partner'].sudo()
        partner = Partner
        email = email_normalize(billing_vals['email'] or '')
        if email:
            partner = Partner.search([
                ('email_normalized', '=', email), ('name', '=ilike', self._luumos_escape(billing_vals['name'])),
                ('parent_id', '=', False), ('company_id', 'in', (False, connector.company_id.id)),
            ], limit=1)
        if not partner:
            partner = Partner.create(billing_vals)
            self._luumos_channable_set_vat(partner, billing)
        invoice = self._luumos_channable_child(partner, billing_vals, 'invoice')
        delivery = self._luumos_channable_child(partner, shipping_vals, 'delivery')
        return partner, invoice, delivery

    @api.model
    def _luumos_escape(self, text):
        return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')

    @api.model
    def _luumos_channable_set_vat(self, partner, billing):
        vat = (billing.get('vat_number') or '').strip()
        if vat:
            try:
                with self.env.cr.savepoint():
                    partner.vat = vat
            except ValidationError:
                partner.message_post(body=self.env._(
                    "The marketplace sent the VAT number %s, which is not valid.", vat))

    @api.model
    def _luumos_channable_address(self, address, customer):
        """Partner values of a Channable address.

        Marketplaces fill either address1 and address2, or street and house
        number. Channable usually translates, but does not promise to.
        """
        def text(source, name):
            return str(source.get(name) or '').strip()

        def person(source):
            return ' '.join(filter(None, (text(source, name) for name in ('first_name', 'middle_name', 'last_name'))))

        country = self.env['res.country'].search([('code', '=', text(address, 'country_code').upper())], limit=1)
        if not country:
            raise ChannableProblem(self.env._(
                "The address has no valid country code (%s).", text(address, 'country_code') or '-'))
        state = self.env['res.country.state']
        if text(address, 'region_code'):
            state = state.search([
                ('country_id', '=', country.id),
                ('code', '=', text(address, 'region_code').upper().removeprefix(country.code + '-')),
            ], limit=1)
        company = text(address, 'company')
        street = text(address, 'address1') or ' '.join(filter(None, (
            text(address, name) for name in ('street', 'house_number', 'house_number_ext'))))
        extra = []
        for name in ('pickup_point_name', 'shipping_center_id', 'address2', 'address_supplement'):
            if text(address, name) and text(address, name) not in (street, *extra):
                extra.append(text(address, name))
        name = person(address) or person(customer) or company or text(customer, 'company')
        if not name:
            raise ChannableProblem(self.env._("The order has no customer name."))
        return {
            'name': name,
            'company_name': company if company != name else False,
            'email': text(address, 'email') or text(customer, 'email'),
            'phone': text(address, 'phone') or text(customer, 'phone') or text(customer, 'mobile'),
            'street': street,
            'street2': ', '.join(extra),
            'zip': text(address, 'zip_code'),
            'city': text(address, 'city'),
            'country_id': country.id,
            'state_id': state.id,
        }

    @api.model
    def _luumos_channable_child(self, partner, vals, address_type):
        """The partner itself when the address is its own, else a child contact."""
        vals = dict(vals)
        company = vals.pop('company_name')
        if company and company != partner.commercial_company_name:
            # A child contact prints its parent's company, so this one, for
            # example a delivery to the customer's workplace, goes into the name.
            vals['name'] = f"{company}, {vals['name']}"
        compared = ('name', 'street', 'street2', 'zip', 'city')

        def same(contact):
            return contact.country_id.id == vals['country_id'] and all(
                (contact[name] or '').strip().lower() == vals[name].lower() for name in compared)

        if same(partner):
            return partner
        child = partner.child_ids.filtered(lambda c: c.type == address_type and same(c))[:1]
        return child or partner.create({
            **vals, 'parent_id': partner.id, 'type': address_type, 'company_id': partner.company_id.id})

    # Lines

    def _luumos_channable_price(self, connector, product, taxes, price):
        """Marketplace price as a unit price that fits the taxes of the line."""
        self.ensure_one()
        taxes = taxes.flatten_taxes_hierarchy()
        included = taxes.filtered('price_include')
        if included == taxes if connector.prices_include_tax else not included:
            return price

        def compute(tax_records, amount, price_includes_tax, result):
            return tax_records.with_context(
                force_price_include=price_includes_tax, round_base=False,
            ).compute_all(amount, self.currency_id, 1.0, product, self.partner_shipping_id)[result]

        if connector.prices_include_tax:
            price = compute(taxes, price, True, 'total_excluded')
        if included:
            price = compute(included, price, False, 'total_included')
        return price

    def _luumos_channable_line(self, connector, product, price, quantity=1, taxes=None, **vals):
        self.ensure_one()
        if taxes is None:
            taxes = self.fiscal_position_id.map_tax(
                product.taxes_id._filter_taxes_by_company(self.company_id))
        return self.env['sale.order.line'].create({
            'order_id': self.id,
            'product_id': product.id,
            'product_uom_qty': quantity,
            'product_uom': product.uom_id.id,
            'tax_id': [fields.Command.set(taxes.ids)],
            'price_unit': self._luumos_channable_price(connector, product, taxes, price),
            'discount': 0.0,
            **vals,
        })

    def _luumos_channable_service(self, connector, name):
        product = connector[name]
        if not product:
            raise ChannableProblem(self.env._(
                "Choose the product for “%s” on the Channable connection.",
                connector._fields[name]._description_string(self.env)))
        return product

    def _luumos_channable_add_lines(self, connector, content, products):
        self.ensure_one()
        currency, price = self.currency_id, content['price']
        lines = self.env['sale.order.line']
        goods = 0.0
        for item, product in zip(content['products'], products):
            quantity, amount = item.get('quantity') or 1, item.get('price') or 0.0
            goods += quantity * amount
            lines += self._luumos_channable_line(
                connector, product, amount, quantity,
                luumos_channable_item=str(item.get('id') or ''),
                luumos_channable_order_item_id=(
                    str(item['channable_order_item_id']) if item.get('channable_order_item_id') else False),
            )
        shipping, fee = price.get('shipping') or 0.0, price.get('transaction_fee') or 0.0
        if not currency.is_zero(shipping):
            self._luumos_channable_line(
                connector, self._luumos_channable_service(connector, 'shipping_product_id'),
                shipping, is_delivery=True)
        if not currency.is_zero(fee):
            self._luumos_channable_line(
                connector, self._luumos_channable_service(connector, 'fee_product_id'), fee)

        # Marketplaces differ in whether the item prices already contain the
        # discount. The total tells: it is only taken off when it is missing there.
        missing = goods + shipping + fee - (price.get('total') or 0.0)
        discounts = (
            price.get('discount') or 0.0,
            sum(item.get('discount') or 0.0 for item in content['products']),
        )
        if currency.compare_amounts(missing, 0) > 0 and any(
                currency.compare_amounts(missing, abs(discount)) == 0 for discount in discounts):
            self._luumos_channable_add_discount(connector, lines, missing)

    def _luumos_channable_add_discount(self, connector, lines, amount):
        """Split the discount over the tax rates of the goods it belongs to."""
        self.ensure_one()
        product = self._luumos_channable_service(connector, 'discount_product_id')
        groups = {}
        for line in lines:
            groups[line.tax_id] = groups.get(line.tax_id, 0.0) + line.price_total
        total, left = sum(groups.values()), amount
        for index, (taxes, share) in enumerate(groups.items(), start=1):
            part = left if index == len(groups) else self.currency_id.round(
                amount * share / total if total else 0.0)
            left -= part
            self._luumos_channable_line(connector, product, -part, taxes=taxes)

    def _luumos_channable_post_summary(self, data):
        self.ensure_one()
        content = data['data']
        request, extra = content.get('delivery_request') or {}, content.get('extra') or {}
        rows = [
            (self.env._("Marketplace order"), ' '.join(filter(None, [data.get('channel_name'), data.get('channel_id')]))),
            (self.env._("Payment"), content['price'].get('payment_method')),
            (self.env._("Requested delivery"), ' '.join(filter(None, [request.get('carrier'), request.get('method'), request.get('promise')]))),
            (self.env._("Ship by"), request.get('shipment_promise')),
            (self.env._("Comment"), extra.get('comment')),
            (self.env._("Gift message"), '; '.join(filter(None, (item.get('gift_message') for item in content['products'])))),
            (self.env._("Problem reported by Channable"), data.get('error_reason')),
        ]
        self.message_post(body=Markup('<br/>').join(
            Markup('%s: %s') % (label, value) for label, value in rows if value))

    def _luumos_channable_confirm(self, connector, data):
        """Confirm the order, or say why it stays a quotation."""
        self.ensure_one()
        total = data['data']['price'].get('total') or 0.0
        # Prices without tax are rounded to the cent per unit, so a cent per
        # unit can be lost on the way. Anything above is a real difference.
        units = sum(self.order_line.mapped('product_uom_qty'))
        tolerance = self.currency_id.rounding * max(units, 1)
        problem = False
        self.luumos_channable_unpaid = data.get('status_paid') != 'paid'
        if float_compare(abs(self.amount_total - total), tolerance, precision_digits=4) > 0:
            problem = self.env._(
                "The marketplace total is %(marketplace)s, but Odoo calculates %(odoo)s. Check "
                "taxes, shipping and discounts, then confirm the order.",
                marketplace=self.currency_id.format(total), odoo=self.currency_id.format(self.amount_total))
        elif self.luumos_channable_unpaid:
            problem = self.env._(
                "The order is not paid yet. It is checked again when the marketplace reports the payment.")
        if problem:
            connector._notify_responsible(self, self.env._("Check the marketplace order"), problem)
        elif connector.auto_confirm:
            self.action_confirm()

    # ------------------------------------------------------------------
    # Changes on the marketplace
    # ------------------------------------------------------------------

    def _luumos_channable_changed(self, data):
        """Whether the marketplace order has news for this sales order."""
        self.ensure_one()
        return (
            self.luumos_channable_status != self._luumos_channable_known_status(data)
            or self.luumos_channable_unpaid and data.get('status_paid') == 'paid')

    def _luumos_channable_update_status(self, data):
        self.ensure_one()
        if self.luumos_channable_unpaid and data.get('status_paid') == 'paid':
            self.luumos_channable_unpaid = False
            if self.state in ('draft', 'sent') and data.get('status_shipped') == 'not_shipped':
                self.activity_ids.action_feedback()
                self._luumos_channable_confirm(self.luumos_channable_connector_id, data)
        connector, status = self.luumos_channable_connector_id, self._luumos_channable_known_status(data)
        if not status or status == self.luumos_channable_status:
            return
        self.luumos_channable_status = status
        if self.state == 'cancel':
            return
        if status == 'cancellation_request':
            connector._notify_responsible(
                self, self.env._("The customer wants to cancel"),
                self.env._("Cancel the order here, or refuse the request on the marketplace."))
        elif status == 'cancelled':
            shipped = self.picking_ids.filtered(
                lambda picking: picking.state == 'done' and picking.location_dest_id.usage == 'customer')
            invoiced = self.invoice_ids.filtered(lambda move: move.state == 'posted')
            if shipped or invoiced:
                connector._notify_responsible(
                    self, self.env._("Cancelled on the marketplace"),
                    self.env._("The order was cancelled on the marketplace, but it is already "
                               "shipped or invoiced here. Stop the parcel or credit the invoice."))
                return
            if self.locked:
                self.action_unlock()
            self.with_context(luumos_channable_from_marketplace=True)._action_cancel()
            self.message_post(body=self.env._("Cancelled, because the marketplace cancelled the order."))

    def _action_cancel(self):
        result = super()._action_cancel()
        if not self.env.context.get('luumos_channable_from_marketplace'):
            for order in self:
                connector = order.luumos_channable_connector_id.sudo()
                if connector.push_cancellations and order.luumos_channable_order_id:
                    self.env['luumos.channable.job']._enqueue(
                        connector, 'cancel', external_id=order.luumos_channable_order_id,
                        sale=order, delay=max(0, connector.cancel_delay))
        return result

    def action_view_luumos_channable_returns(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Marketplace Returns"),
            'res_model': 'luumos.channable.return',
            'view_mode': 'list,form',
            'domain': [('sale_id', '=', self.id)],
        }
