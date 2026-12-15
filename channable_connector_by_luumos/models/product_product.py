# -*- coding: utf-8 -*-
from odoo import fields, models


class ProductProduct(models.Model):
    _inherit = 'product.product'

    luumos_channable_exclude = fields.Boolean(
        string='Not for Marketplaces', copy=False,
        help="Leave this product out of the Channable stock updates and feed. If "
             "it was sent before, its stock is set to 0 once.")
