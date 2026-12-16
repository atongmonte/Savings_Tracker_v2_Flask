"""Header identity and transactional line creation for pre-rebate registrations."""
import hashlib
import json
from sqlalchemy import select, func, text
from app import db
from app.models import PreRebateHeader, PreRebateLine

IDENTITY_FIELDS = ('vendor', 'rebate_name', 'contract_id')
DEFAULT_FIELDS = ('category_manager', 'category', 'schedule', 'contract_start_date',
                  'contract_end_date', 'lead_time', 'notes_about_the_contract')


def normalized_identity(values):
    return tuple((values.get(field) or '').strip().casefold() for field in IDENTITY_FIELDS)


def header_business_key(values):
    serialized = json.dumps(normalized_identity(values), ensure_ascii=True, separators=(',', ':'))
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()


def lock_pre_rebate_writes():
    if db.session.get_bind().dialect.name == 'mssql':
        db.session.execute(text("""
            DECLARE @result int;
            EXEC @result = sp_getapplock @Resource='pre_rebate_id_allocation',
                @LockMode='Exclusive', @LockOwner='Transaction', @LockTimeout=10000;
            IF @result < 0 THROW 50002, 'Unable to allocate pre-rebate IDs. Try again.', 1;
        """))


def get_or_create_header(values, created_by_id):
    """Caller holds the write lock; existing defaults are never silently changed."""
    key = header_business_key(values)
    header = db.session.scalar(select(PreRebateHeader).where(PreRebateHeader.business_key == key))
    if header is not None:
        actual = {field: getattr(header, field) for field in IDENTITY_FIELDS}
        if normalized_identity(actual) != normalized_identity(values):
            raise ValueError('Header business-key collision.')
        return header
    # Existing data is grouped by ID prefix. Reuse a compatible legacy group
    # only when the submitted identity identifies exactly one such group.
    candidates = {}
    legacy_lines = db.session.scalars(select(PreRebateLine).join(PreRebateLine.header).where(
        PreRebateHeader.legacy_id_prefix.isnot(None)))
    for line in legacy_lines:
        if normalized_identity({field: getattr(line, field) for field in IDENTITY_FIELDS}) == normalized_identity(values):
            candidates[line.header_id] = line.header
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    identity = {field: (values.get(field) or '').strip() for field in IDENTITY_FIELDS}
    identity['contract_id'] = identity['contract_id'] or None
    header = PreRebateHeader(business_key=key, **identity,
                            **{field: values.get(field) for field in DEFAULT_FIELDS},
                            created_by_id=created_by_id)
    db.session.add(header)
    db.session.flush()
    return header


def add_pre_rebate_line(values, created_by_id, header=None, line_number=None):
    """Add a historical snapshot beneath a shared header, without committing."""
    data = dict(values)
    header = header or get_or_create_header(data, created_by_id)
    if header.legacy_id_prefix:
        data['source_identity'] = {field: data.get(field) for field in IDENTITY_FIELDS}
    for field in IDENTITY_FIELDS:
        data.pop(field, None)
    if line_number is None:
        line_number = (db.session.scalar(select(func.max(PreRebateLine.line_number)).where(
            PreRebateLine.header_id == header.header_id)) or 0) + 1
    data.setdefault('created_by_id', created_by_id)
    line = PreRebateLine(**data, header=header, line_number=line_number)
    db.session.add(line)
    return line
