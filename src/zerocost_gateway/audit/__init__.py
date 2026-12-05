"""Durable, sanitized quota audit history (M08.2): delivery, audit database and CLI.

The ledger-side transactional outbox lives in ``quotas/outbox.py``. Nothing in this
package calculates quota, authorizes, routes, reserves or dispatches.
"""
