# -*- coding: utf-8 -*-
from odoo import fields, models


class DeliveryCarrier(models.Model):
    _inherit = 'delivery.carrier'

    luumos_channable_transporter_id = fields.Many2one(
        'luumos.channable.transporter', string='Channable Transporter',
        help="The carrier the marketplace is told for shipments with this "
             "shipping method.")
