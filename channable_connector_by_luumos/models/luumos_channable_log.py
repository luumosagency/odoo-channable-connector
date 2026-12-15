# -*- coding: utf-8 -*-
from odoo import fields, models


class LuumosChannableLog(models.Model):
    _name = 'luumos.channable.log'
    _description = 'Channable Request'
    _order = 'id desc'
    _rec_name = 'path'

    connector_id = fields.Many2one(
        'luumos.channable.connector', string='Connection', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='connector_id.company_id', store=True)
    job_id = fields.Many2one('luumos.channable.job', index='btree_not_null', ondelete='set null')
    method = fields.Char()
    path = fields.Char()
    status_code = fields.Integer(aggregator=None)
    duration = fields.Integer(string='Duration (ms)', aggregator='avg')
    error = fields.Text()
    request = fields.Text()
    response = fields.Text()
