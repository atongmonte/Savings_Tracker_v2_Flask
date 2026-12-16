"""Copy the legacy pre_rebates table into headers/lines without modifying it.

Preview: python -m migration.split_pre_rebates
Apply to testdev: python -m migration.split_pre_rebates --apply
"""
import argparse
from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path
from sqlalchemy import MetaData, Table, select, func, inspect
from app import create_app, db
from app.models import PreRebateHeader, PreRebateLine
from app.utils.pre_rebate_storage import (
    IDENTITY_FIELDS, DEFAULT_FIELDS, header_business_key, lock_pre_rebate_writes,
)
from app.utils.timezone import now_eastern


def group_source(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[header_business_key(row)].append(row)
    return groups


def verify_source(rows):
    """Compare every legacy value with the joined header/line representation."""
    lines = {line.id: line for line in db.session.scalars(select(PreRebateLine))}
    for row in rows:
        line = lines.get(row['id'])
        if line is None:
            raise RuntimeError(f"Missing migrated ID: {row['id']}")
        for field, expected in row.items():
            actual = getattr(line, field)
            if actual != expected:
                raise RuntimeError(f"Migration mismatch: {row['id']} / {field}. No changes committed.")
        if line.header.legacy_id_prefix:
            from migration.group_pre_rebates_by_id import id_prefix, prefix_key
            expected_key = prefix_key(id_prefix(row['id']))
        else:
            expected_key = header_business_key(row)
        if line.header.business_key != expected_key:
            raise RuntimeError(f"Incorrect header for {row['id']}")
    return len(lines)


def copy_source(rows):
    """Only populate empty new tables; never overwrite later application changes."""
    if db.session.scalar(select(func.count()).select_from(PreRebateLine)) or db.session.scalar(
            select(func.count()).select_from(PreRebateHeader)):
        verify_source(rows)
        return False
    for key, members in group_source(rows).items():
        first = members[0]
        defaults = {}
        for field in DEFAULT_FIELDS:
            distinct = {member[field] for member in members}
            defaults[field] = next(iter(distinct)) if len(distinct) == 1 else None
        header = PreRebateHeader(
            business_key=key, **{field: first[field] for field in IDENTITY_FIELDS}, **defaults,
            created_by_id=first['created_by_id'],
            created_at=min(member['created_at'] for member in members), updated_at=now_eastern(),
        )
        db.session.add(header)
        # Relationships arrange header-before-line insertion on flush.
        for number, row in enumerate(sorted(members, key=lambda member: (
                str(member['tracking_period_start_date'] or ''), member['id'])), 1):
            data = {field: value for field, value in row.items() if field not in IDENTITY_FIELDS}
            db.session.add(PreRebateLine(**data, header=header, line_number=number, updated_at=now_eastern()))
    db.session.flush()
    db.session.expire_all()
    count = verify_source(rows)
    if count != len(rows):
        raise RuntimeError('Unexpected migrated line count. No changes committed.')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    app = create_app('testing')
    with app.app_context():
        database = db.session.scalar(select(func.db_name()))
        if database != 'savingstracker_v2_testdev':
            raise RuntimeError('Migration is restricted to savingstracker_v2_testdev.')
        if args.apply:
            lock_pre_rebate_writes()
        connection = db.session.connection()
        legacy = Table('pre_rebates', MetaData(), schema='dbo', autoload_with=connection)
        source_query = select(legacy).order_by(legacy.c.id)
        if args.apply:
            source_query = source_query.with_hint(legacy, 'WITH (TABLOCK, HOLDLOCK)', dialect_name='mssql')
        rows = [dict(row) for row in connection.execute(source_query).mappings()]
        if not rows:
            raise RuntimeError('Legacy table is empty; migration not applied.')
        report = {'database': database, 'backup_table': 'dbo.pre_rebates',
                  'source_rows': len(rows), 'expected_headers': len(group_source(rows)),
                  'projected_total': str(sum((row['rebate_value_projection'] or Decimal(0) for row in rows), Decimal(0))),
                  'received_total': str(sum((row['rebate_value_received'] or Decimal(0) for row in rows), Decimal(0))),
                  'applied': False}
        if args.apply:
            for model in (PreRebateHeader, PreRebateLine):
                model.__table__.create(connection, checkfirst=True)
            report['copied'] = copy_source(rows)
            after = [dict(row) for row in connection.execute(select(legacy).order_by(legacy.c.id)).mappings()]
            if after != rows:
                raise RuntimeError('Backup changed during migration. Rolling back.')
            report['verified_lines'] = verify_source(rows)
            report['actual_headers'] = db.session.scalar(select(func.count()).select_from(PreRebateHeader))
            report['backup_unchanged'] = True
            db.session.commit()
            # Re-read after commit to verify durable data rather than session state.
            report['verified_lines_after_commit'] = verify_source(rows)
            report['applied'] = True
        Path('logs/pre_rebate_split_' + ('applied' if args.apply else 'preview') + '.json').write_text(
            json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
