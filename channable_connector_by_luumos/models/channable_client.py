# -*- coding: utf-8 -*-
"""HTTP client for the Channable order API.

Contract: https://api.channable.com/v1/docs (orders are read through v2).
This file knows nothing about Odoo records: it sends requests, keeps to the
rate limit and turns every failure into a :class:`ChannableError`.
"""
import threading
import time

import requests

BASE_URL = 'https://api.channable.com'
TIMEOUT = (10, 60)
PAGE_SIZE = 100
STOCK_BATCH = 50

# Channable allows 4 requests per second with a burst of 200, per company.
# The burst kept here is smaller, because every Odoo worker counts on its own.
RATE_PER_SECOND = 4.0
RATE_BURST = 40


class ChannableError(Exception):
    """A request Channable did not accept, or could not be reached for."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code

    @property
    def is_auth(self):
        return self.status_code in (401, 403)

    @property
    def is_rate_limit(self):
        return self.status_code == 429

    @property
    def is_conflict(self):
        return self.status_code == 409

    @property
    def is_permanent(self):
        """True when sending the same request again cannot succeed."""
        return self.status_code in (400, 404, 405, 406, 413, 415, 422)


class _TokenBucket:

    def __init__(self, rate, burst):
        self.rate = rate
        self.burst = burst
        self.tokens = burst
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.burst, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                missing = (1 - self.tokens) / self.rate
            time.sleep(missing)


_buckets = {}
_buckets_lock = threading.Lock()


def _bucket(company_id):
    with _buckets_lock:
        return _buckets.setdefault(company_id, _TokenBucket(RATE_PER_SECOND, RATE_BURST))


class ChannableClient:

    def __init__(self, token, company_id, project_id):
        self.token = token
        self.company_id = company_id
        self.project_id = project_id
        # One dict per request. The caller stores them after the transaction
        # that made the request has been settled, so a rollback keeps the log.
        self.calls = []

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _send(self, method, url, params, payload):
        """The only place that touches the network."""
        return requests.request(
            method, url, params=params, json=payload, timeout=TIMEOUT,
            headers={
                'Authorization': f'Bearer {self.token}',
                'Accept': 'application/json',
                'User-Agent': 'channable-connector-by-luumos',
            },
        )

    def _request(self, method, path, params=None, payload=None):
        _bucket(self.company_id).wait()
        call = {
            'method': method, 'path': path, 'params': params, 'payload': payload,
            'status_code': 0, 'error': False, 'response': False, 'duration': 0,
        }
        self.calls.append(call)
        started = time.monotonic()
        try:
            response = self._send(method, BASE_URL + path, params, payload)
        except requests.RequestException as exc:
            call['error'] = f'{type(exc).__name__}: {exc}'
            raise ChannableError(call['error']) from exc
        finally:
            call['duration'] = int((time.monotonic() - started) * 1000)

        call['status_code'] = response.status_code
        call['response'] = response.text
        try:
            data = response.json() if response.text else {}
        except ValueError:
            data = None
        if response.status_code >= 400 or data is None:
            call['error'] = self._error_text(response, data)
            raise ChannableError(call['error'], response.status_code)
        # Channable can answer 2xx and still report a failure in the body.
        # Stock updates report per item, so they read the body themselves.
        if isinstance(data, dict) and data.get('status') == 'error' and 'content' not in data:
            call['error'] = self._error_text(response, data)
            raise ChannableError(call['error'], response.status_code)
        return data

    @staticmethod
    def _error_text(response, data):
        detail = ''
        if isinstance(data, dict):
            detail = data.get('message') or data.get('detail') or ''
            if isinstance(detail, list):  # validation errors
                detail = '; '.join(
                    '%s: %s' % ('.'.join(str(part) for part in item.get('loc', [])), item.get('msg', ''))
                    for item in detail if isinstance(item, dict))
        return 'HTTP %s: %s' % (response.status_code, detail or response.text[:300] or response.reason)

    def _path(self, suffix, version='v1'):
        return f'/{version}/companies/{self.company_id}/projects/{self.project_id}{suffix}'

    def _pages(self, path, key, modified_after):
        """Yield every record of a list endpoint.

        The end is a page that is not full: `total` describes the returned
        page, not the whole result, so it cannot be used to count down.
        """
        offset = 0
        while True:
            params = {'limit': PAGE_SIZE, 'offset': offset}
            if modified_after:
                params['last_modified_after'] = modified_after.strftime('%Y-%m-%dT%H:%M:%SZ')
            records = self._request('GET', path, params=params).get(key) or []
            yield from records
            if len(records) < PAGE_SIZE:
                return
            offset += PAGE_SIZE

    # ------------------------------------------------------------------
    # Endpoints
    # ------------------------------------------------------------------

    def ping(self):
        return self._request('GET', self._path('/orders', 'v2'), params={'limit': 1})

    def orders(self, modified_after=None):
        return self._pages(self._path('/orders', 'v2'), 'orders', modified_after)

    def order(self, order_id):
        return self._request('GET', self._path(f'/orders/{order_id}', 'v2')).get('order') or {}

    def ship(self, order_id, payload):
        return self._request('POST', self._path(f'/orders/{order_id}/shipment'), payload=payload)

    def cancel(self, order_id, order_item_ids=None):
        return self._request('POST', self._path(f'/orders/{order_id}/cancel'),
                             payload={'order_item_ids': order_item_ids})

    def returns(self, modified_after=None):
        return self._pages(self._path('/returns'), 'returns', modified_after)

    def set_return_status(self, return_id, status):
        return self._request('POST', self._path(f'/returns/{return_id}/status'),
                             payload={'status': status})

    def update_stock(self, items):
        return self._request('POST', self._path('/stock_updates'), payload=items)

    def transporters(self):
        return self._request('GET', '/v1/transporters/all').get('transporters') or []
