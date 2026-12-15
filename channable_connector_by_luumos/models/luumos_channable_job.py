# -*- coding: utf-8 -*-
import logging
from datetime import timedelta

import psycopg2

from odoo import api, fields, models
from odoo.exceptions import UserError

from .channable_client import ChannableError

_logger = logging.getLogger(__name__)

# Minutes until the next attempt. After the last one the task fails for good.
RETRY_MINUTES = (5, 15, 60, 240, 720)

# PostgreSQL: another transaction was faster. Nothing is wrong with the task.
CONCURRENCY_CODES = ('40001', '40P01', '55P03')


class ChannableProblem(Exception):
    """Something a person has to fix before the task can succeed.

    The responsible user gets a to-do at the first attempt, and the task keeps
    trying, so it finishes on its own once the cause is gone.
    """


class LuumosChannableJob(models.Model):
    _name = 'luumos.channable.job'
    _description = 'Channable Task'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(compute='_compute_name')
    connector_id = fields.Many2one(
        'luumos.channable.connector', string='Connection', required=True, index=True, readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='connector_id.company_id', store=True)
    job_type = fields.Selection(
        [('order', 'Read Order'),
         ('shipment', 'Send Shipment'),
         ('cancel', 'Send Cancellation'),
         ('return_status', 'Send Return Decision')],
        string='Task', required=True, readonly=True)
    external_id = fields.Char(string='Channable ID', index=True, readonly=True)
    value = fields.Char(readonly=True)
    sale_id = fields.Many2one(
        'sale.order', string='Sales Order', index='btree_not_null', readonly=True, ondelete='cascade')
    picking_id = fields.Many2one(
        'stock.picking', string='Transfer', index='btree_not_null', readonly=True, ondelete='cascade')
    return_id = fields.Many2one(
        'luumos.channable.return', string='Return', index='btree_not_null', readonly=True, ondelete='cascade')
    state = fields.Selection(
        [('pending', 'To Do'), ('done', 'Done'), ('failed', 'Failed'), ('cancelled', 'Cancelled')],
        default='pending', required=True, index=True, readonly=True)
    attempts = fields.Integer(readonly=True)
    next_attempt = fields.Datetime(default=fields.Datetime.now, readonly=True)
    note = fields.Text(string='Result', readonly=True)
    log_ids = fields.One2many('luumos.channable.log', 'job_id', string='Requests')

    @api.depends('job_type', 'external_id', 'sale_id')
    def _compute_name(self):
        labels = dict(self._fields['job_type']._description_selection(self.env))
        for job in self:
            job.name = ' '.join(filter(None, [
                labels.get(job.job_type), job.sale_id.name or job.external_id]))

    # ------------------------------------------------------------------
    # Queue
    # ------------------------------------------------------------------

    @api.model
    def _enqueue(self, connector, job_type, external_id=False, sale=False, picking=False,
                 record=False, value=False, delay=0):
        """Add a task, or wake up the same one when it is still open."""
        external_id = external_id and str(external_id)
        job = self.sudo().search([
            ('connector_id', '=', connector.id),
            ('job_type', '=', job_type),
            ('external_id', '=', external_id),
            ('picking_id', '=', picking and picking.id),
            ('state', 'in', ('pending', 'failed')),
        ], limit=1)
        vals = {
            'state': 'pending', 'attempts': 0, 'note': False, 'value': value,
            'next_attempt': fields.Datetime.now() + timedelta(minutes=delay),
        }
        if job:
            job.write(vals)
            return job
        return self.sudo().create({
            **vals,
            'connector_id': connector.id,
            'job_type': job_type,
            'external_id': external_id,
            'sale_id': sale and sale.id,
            'picking_id': picking and picking.id,
            'return_id': record and record.id,
        })

    @api.model
    def _cron_process(self, limit=200):
        jobs = self.search([
            ('state', '=', 'pending'),
            ('next_attempt', '<=', fields.Datetime.now()),
            ('connector_id.state', '=', 'connected'),
            ('connector_id.active', '=', True),
        ], order='next_attempt, id', limit=limit)
        stopped = self.env['luumos.channable.connector']
        for job in jobs:
            if job.connector_id in stopped or not job._lock():
                continue
            connector = job.connector_id
            if not job._process():
                stopped |= connector
            connector._commit()

    def _lock(self):
        """False when another worker has the task, or already finished it."""
        self.ensure_one()
        self.flush_recordset(['state'])
        self.env.cr.execute("""
            SELECT id FROM luumos_channable_job
             WHERE id = %s AND state = 'pending'
               FOR UPDATE SKIP LOCKED
        """, [self.id])
        return bool(self.env.cr.fetchone())

    def _process(self):
        """Run one task. Returns False when the connection should pause."""
        self.ensure_one()
        connector = self.connector_id.with_company(self.company_id)
        client = connector._client()
        go_on = True
        try:
            with self.env.cr.savepoint():
                note = getattr(self, f'_run_{self.job_type}')(connector, client)
        except ChannableError as error:
            if error.is_auth:
                connector._access_refused(error)
                go_on = False
            elif error.is_rate_limit:
                self.next_attempt = fields.Datetime.now() + timedelta(minutes=2)
                go_on = False
            else:
                self._failed(error.message, final=error.is_permanent)
        except ChannableProblem as problem:
            self._failed(str(problem), alert=True)
        except psycopg2.OperationalError as error:
            if error.pgcode not in CONCURRENCY_CODES:
                raise
            self.next_attempt = fields.Datetime.now() + timedelta(minutes=1)
        except Exception as error:
            _logger.exception("Channable task %s failed", self.id)
            self._failed(str(error) or type(error).__name__)
        else:
            self._done(note)
        connector._store_calls(client, self)
        return go_on

    def _done(self, note=False):
        self.ensure_one()
        self.write({
            'state': 'done', 'attempts': self.attempts + 1, 'next_attempt': False, 'note': note})
        self.activity_ids.action_feedback()

    def _failed(self, message, final=False, alert=False):
        self.ensure_one()
        attempts = self.attempts + 1
        final = final or attempts > len(RETRY_MINUTES)
        self.write({
            'attempts': attempts,
            'note': message,
            'state': 'failed' if final else 'pending',
            'next_attempt': False if final else (
                fields.Datetime.now() + timedelta(minutes=RETRY_MINUTES[attempts - 1])),
        })
        if final and self.picking_id:
            self.picking_id.luumos_channable_shipment = 'failed'
        if final and self.return_id:
            self.return_id.decision = False
        if final or alert:
            self.connector_id._notify_responsible(
                self, self.env._("Channable: %s", self.name), message)

    def action_retry(self):
        jobs = self.filtered(lambda job: job.state in ('pending', 'failed', 'cancelled'))
        jobs.write({
            'state': 'pending', 'attempts': 0, 'next_attempt': fields.Datetime.now()})
        for job in jobs:
            if job.connector_id.state != 'connected':
                raise UserError(self.env._("Test the connection first."))
            if job._lock():
                job._process()

    def action_cancel(self):
        jobs = self.filtered(lambda job: job.state in ('pending', 'failed'))
        jobs.write({'state': 'cancelled', 'next_attempt': False})
        jobs.activity_ids.action_feedback()

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def _run_order(self, connector, client):
        data = client.order(self.external_id)
        Order = self.env['sale.order'].with_company(connector.company_id)
        order = Order._luumos_channable_find(connector, self.external_id)
        if order:
            order._luumos_channable_update_status(data)
            return False
        if not connector._wants_order(data):
            return self.env._("The order no longer has to be shipped, so it was not imported.")
        self.sale_id = Order._luumos_channable_import(connector, data)
        return False

    def _marketplace_already(self, client, statuses):
        """After a conflict: whether the marketplace is already where we want it.

        The first request may have arrived although its answer got lost.
        """
        return client.order(self.external_id).get('status_shipped') in statuses

    def _run_shipment(self, connector, client):
        picking = self.picking_id
        lines, item_ids, reason = picking._luumos_channable_items_to_ship()
        if not lines:
            picking.luumos_channable_shipment = 'sent' if reason is None else 'part'
            return reason or self.env._("Everything in this delivery was already sent.")
        payload = picking._luumos_channable_shipment_payload(item_ids)
        try:
            client.ship(self.external_id, payload)
        except ChannableError as error:
            if not error.is_conflict or not self._marketplace_already(
                    client, ('shipped', 'pending_shipment')):
                raise
        lines.luumos_channable_shipped = True
        picking.luumos_channable_shipment = 'sent'
        return False

    def _run_cancel(self, connector, client):
        order = self.sale_id
        if order.state != 'cancel':
            return self.env._("The order is active again, so nothing was cancelled.")
        lines = order.order_line.filtered('luumos_channable_item')
        open_lines = lines.filtered(lambda line: not line.luumos_channable_shipped)
        if not open_lines:
            return self.env._("Everything was already shipped, so nothing was cancelled.")
        item_ids = None
        if open_lines != lines:
            item_ids = open_lines._luumos_channable_order_item_ids()
            if item_ids is None:
                raise ChannableProblem(self.env._(
                    "%s was shipped in part and Channable gave no item ids, so the rest "
                    "has to be cancelled in Channable by hand.", order.name))
        try:
            client.cancel(self.external_id, item_ids)
        except ChannableError as error:
            if not error.is_conflict or not self._marketplace_already(
                    client, ('cancelled', 'pending_cancellation')):
                raise
        order.message_post(body=self.env._("Cancelled on the marketplace through Channable."))
        return False

    def _run_return_status(self, connector, client):
        record = self.return_id
        try:
            client.set_return_status(self.external_id, self.value)
        except ChannableError as error:
            if not error.is_conflict:
                raise
            # A return can only be decided once. Say so instead of retrying.
            raise ChannableError(self.env._(
                "The marketplace does not accept this decision any more: %s",
                error.message), 400) from error
        record.write({'status': self.value, 'decision': False})
        return False
