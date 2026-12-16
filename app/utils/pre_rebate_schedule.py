"""Schedule boundaries and contract-scoped registration numbering."""
import re
from datetime import timedelta
from dateutil.relativedelta import relativedelta
from unidecode import unidecode
from sqlalchemy import select, func, text
from app import db
from app.models import PreRebate, PreRebateHeader
from app.utils.pre_rebate_storage import lock_pre_rebate_writes

CATEGORIES = ('Med-Surg / PPI', 'Non-Clinical', 'Pharmacy')
SCHEDULE_MONTHS = {'Monthly': 1, 'Quarterly': 3, 'Annual': 12, 'Semi Annual': 6, 'One-Time Payment': None}
MAX_PERIODS = 600


def tracking_periods(start, end, schedule):
    if schedule not in SCHEDULE_MONTHS or end <= start:
        raise ValueError('Choose a valid schedule and contract date range.')
    months = SCHEDULE_MONTHS[schedule]
    if months is None:
        return [(start, end)]
    periods = []
    boundary = start
    index = 1
    while boundary <= end:
        if len(periods) >= MAX_PERIODS:
            raise ValueError('The contract produces too many tracking periods (maximum 600).')
        try:
            next_boundary = start + relativedelta(months=months * index)
        except (ValueError, OverflowError):
            next_boundary = None
        period_end = min(end, next_boundary - timedelta(days=1)) if next_boundary else end
        if period_end <= boundary:
            raise ValueError('Each tracking start date must be earlier than its end date. Adjust the contract dates or schedule to avoid a one-day period.')
        periods.append((boundary, period_end))
        if period_end == end:
            break
        boundary = next_boundary
        index += 1
    return periods


def projected_receipt(end, lead_time):
    if lead_time < 0:
        raise ValueError('Lead time must be a nonnegative whole number.')
    try:
        return end + timedelta(days=lead_time)
    except (OverflowError, ValueError):
        raise ValueError('Lead time produces a receipt date outside the supported date range.')


def id_prefix(vendor, rebate_name):
    def slug(value, limit):
        return re.sub(r'[^A-Z0-9]+', '-', unidecode(value).upper()).strip('-')[:limit].rstrip('-') or 'REBATE'
    return f'{slug(vendor.split()[0], 24)}-{slug(rebate_name, 50)}'


def allocate_ids(contract_id, vendor, rebate_name, count, lock=False):
    # A transaction-owned lock serializes allocation across app workers and
    # contracts (different contracts can have the same vendor/rebate prefix).
    if lock:
        lock_pre_rebate_writes()
    lines = list(db.session.scalars(select(PreRebate)))
    if contract_id:
        contract_ids = [line.id for line in lines if (line.contract_id or '').strip().casefold() == contract_id.strip().casefold()]
    else:
        contract_ids = [line.id for line in lines if not line.contract_id
                        and line.vendor.strip().casefold() == vendor.strip().casefold()
                        and line.rebate_name.strip().casefold() == rebate_name.strip().casefold()]
    suffixes = [int(value.rsplit('-', 1)[-1]) for value in contract_ids
                if value.rsplit('-', 1)[-1].isdigit()]
    sequence = max([len(contract_ids), *suffixes], default=0) + 1
    existing = {line.id.casefold() for line in lines}
    prefix = id_prefix(vendor, rebate_name)
    allocated = []
    while len(allocated) < count:
        candidate = f'{prefix}-{sequence}'
        if candidate.casefold() not in existing:
            allocated.append(candidate)
        sequence += 1
    return allocated
