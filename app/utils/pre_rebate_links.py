"""Authorization and prefill shared by prerebate and actual-rebate routes."""
import secrets
from flask import abort, session
from app import db
from app.models import PreRebate


def accessible_line(identifier, user, lock=False):
    if not isinstance(identifier, str) or not identifier or len(identifier) > 100:
        abort(400)
    if not user.has_permission('create'):
        abort(403)
    if lock:
        from sqlalchemy.orm import lazyload
        line = PreRebate.query.options(lazyload(PreRebate.header)).with_hint(
            PreRebate, 'WITH (UPDLOCK, HOLDLOCK)', dialect_name='mssql'
        ).populate_existing().filter_by(id=identifier).first_or_404()
    else:
        line = db.get_or_404(PreRebate, identifier)
    if line.created_by_id != user.id and not user.has_permission('edit_all'):
        abort(403)
    return line


def validate_link_csrf(token):
    expected = session.get('pre_rebate_csrf')
    if not expected or not isinstance(token, str) or not secrets.compare_digest(expected, token):
        abort(400)


def rebate_prefill(line):
    # Projections are not actual receipts. Only recorded received amounts/dates
    # belong in the payment fields; users must supply missing payment details.
    return {
        'contractId': line.contract_id or '',
        'vendorName': line.vendor or '',
        'description': line.rebate_name or '',
        'rebateAmount': str(line.rebate_value_received) if line.rebate_value_received is not None else '',
        'transactionDate': line.date_of_rebate_receipt.isoformat() if line.date_of_rebate_receipt else '',
    }
