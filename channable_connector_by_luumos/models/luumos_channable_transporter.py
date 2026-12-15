# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError

from .channable_client import ChannableError


class LuumosChannableTransporter(models.Model):
    _name = 'luumos.channable.transporter'
    _description = 'Channable Transporter'
    _order = 'name, code'
    _rec_names_search = ['name', 'code']

    name = fields.Char(required=True)
    code = fields.Char(required=True)

    _sql_constraints = [
        ('code_unique', 'unique(code)', "This transporter already exists."),
    ]

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for transporter in self:
            transporter.display_name = f'{transporter.name} ({transporter.code})'

    @api.model
    def _update_from(self, connector):
        client = connector._client()
        try:
            rows = client.transporters()
        except ChannableError as error:
            raise UserError(error.message) from error
        known = {transporter.code: transporter for transporter in self.search([])}
        vals_list = []
        for row in rows:
            code, label = row.get('transporter_code'), row.get('transporter_label')
            if not code:
                continue
            if code not in known:
                vals_list.append({'code': code, 'name': label or code})
                known[code] = self.browse()
            elif known[code] and known[code].name != (label or code):
                known[code].name = label or code
        self.create(vals_list)
        connector._store_calls(client)


class LuumosChannableConnector(models.Model):
    _inherit = 'luumos.channable.connector'

    def action_update_transporters(self):
        self.ensure_one()
        self._check_connected()
        self.env['luumos.channable.transporter'].sudo()._update_from(self)
        return self.env['ir.actions.act_window']._for_xml_id(
            'channable_connector_by_luumos.action_luumos_channable_transporter')
