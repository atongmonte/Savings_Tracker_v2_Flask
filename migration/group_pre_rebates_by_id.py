"""Regroup existing imported lines by their ID prefix; keep the backup untouched."""
import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from sqlalchemy import MetaData, Table, select, func, text, update, delete
from app import create_app, db
from app.models import PreRebateHeader, PreRebateLine
from app.utils.pre_rebate_storage import IDENTITY_FIELDS, DEFAULT_FIELDS, lock_pre_rebate_writes


def id_prefix(identifier):
    match = re.fullmatch(r'(.+)-[0-9]+', identifier)
    if not match:
        raise ValueError(f'ID has no final numeric suffix: {identifier}')
    return match.group(1)


def prefix_key(prefix):
    # Explicitly approved exception: both Terumo prefixes represent one program.
    normalized = prefix.casefold()
    if normalized == 'terumo-embol':
        normalized = 'terumo-growth'
    return hashlib.sha256(('legacy-id-prefix:' + normalized).encode('utf-8')).hexdigest()


def flat_snapshot(line):
    fields = [column.name for column in PreRebateLine.__table__.columns
              if column.name not in ('header_id', 'line_number', 'source_identity')]
    return {field: getattr(line, field) for field in fields + list(IDENTITY_FIELDS)}


def regroup(imported_ids):
    lines = list(db.session.scalars(select(PreRebateLine)))
    before = {line.id: flat_snapshot(line) for line in lines}
    selected = [line for line in lines if line.id in imported_ids]
    if len(selected) != len(imported_ids):
        raise RuntimeError('Some backup IDs are missing from the active lines; regrouping stopped.')
    groups = defaultdict(list)
    for line in selected:
        groups[prefix_key(id_prefix(line.id))].append(line)
    old_headers = {line.header_id for line in selected}
    # Temporary distinct numbers avoid unique-key collisions on repeat runs.
    for number, line in enumerate(selected, 1):
        db.session.execute(update(PreRebateLine).where(PreRebateLine.id == line.id).values(
            line_number=-number, updated_at=before[line.id]['updated_at']))
    for members in groups.values():
        members.sort(key=lambda line: (line.tracking_period_start_date is None,
                                      str(line.tracking_period_start_date or ''), line.id))
        first = before[members[0].id]
        prefix = id_prefix(members[0].id)
        key = prefix_key(prefix)
        header = db.session.scalar(select(PreRebateHeader).where(PreRebateHeader.business_key == key))
        if header is None:
            defaults = {}
            for field in DEFAULT_FIELDS:
                distinct = {before[line.id][field] for line in members}
                defaults[field] = next(iter(distinct)) if len(distinct) == 1 else None
            header = PreRebateHeader(business_key=key, legacy_id_prefix=prefix,
                                    **{field: first[field] for field in IDENTITY_FIELDS}, **defaults,
                                    created_by_id=first['created_by_id'],
                                    created_at=min(before[line.id]['created_at'] for line in members))
            db.session.add(header)
            db.session.flush()
        # Only selected imported lines are numbered; any later additions remain intact.
        used = set(db.session.scalars(select(PreRebateLine.line_number).where(
            PreRebateLine.header_id == header.header_id, PreRebateLine.line_number > 0)))
        number = 0
        for line in members:
            number += 1
            while number in used:
                number += 1
            source = {field: before[line.id][field] for field in IDENTITY_FIELDS}
            db.session.execute(update(PreRebateLine).where(PreRebateLine.id == line.id).values(
                header_id=header.header_id, line_number=number, source_identity=source,
                updated_at=before[line.id]['updated_at']))
    db.session.flush()
    for header_id in old_headers:
        if not db.session.scalar(select(func.count()).select_from(PreRebateLine).where(PreRebateLine.header_id == header_id)):
            db.session.execute(delete(PreRebateHeader).where(PreRebateHeader.header_id == header_id))
    db.session.expire_all()
    after_lines = list(db.session.scalars(select(PreRebateLine)))
    if {line.id: flat_snapshot(line) for line in after_lines} != before:
        raise RuntimeError('Record values changed during regrouping; rolling back.')
    for line in after_lines:
        if line.id in imported_ids and line.header.business_key != prefix_key(id_prefix(line.id)):
            raise RuntimeError('Incorrect prefix assignment; rolling back.')
    return {'regrouped_lines': len(selected), 'prefix_groups': len(groups),
            'active_headers': db.session.scalar(select(func.count()).select_from(PreRebateHeader)),
            'all_line_values_preserved': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    app = create_app('testing')
    with app.app_context():
        if db.session.scalar(select(func.db_name())) != 'savingstracker_v2_testdev':
            raise RuntimeError('Only testdev is supported.')
        if args.apply:
            lock_pre_rebate_writes()
        connection = db.session.connection()
        backup = Table('pre_rebates', MetaData(), schema='dbo', autoload_with=connection)
        backup_rows = connection.execute(select(backup).order_by(backup.c.id)).fetchall()
        imported_ids = {row.id for row in backup_rows}
        report = {'existing_lines': len(imported_ids), 'prefix_groups': len({prefix_key(id_prefix(identifier)) for identifier in imported_ids}),
                  'applied': False}
        if args.apply:
            connection.exec_driver_sql("""
                IF COL_LENGTH('dbo.pre_rebate_headers', 'legacy_id_prefix') IS NULL
                    ALTER TABLE dbo.pre_rebate_headers ADD legacy_id_prefix NVARCHAR(100) NULL;
                IF COL_LENGTH('dbo.pre_rebate_lines', 'source_identity') IS NULL
                    ALTER TABLE dbo.pre_rebate_lines ADD source_identity NVARCHAR(MAX) NULL;
            """)
            report.update(regroup(imported_ids))
            if connection.execute(select(backup).order_by(backup.c.id)).fetchall() != backup_rows:
                raise RuntimeError('Backup changed; rolling back.')
            report['backup_unchanged'] = True
            db.session.commit()
            report['applied'] = True
        Path('logs/pre_rebate_prefix_' + ('applied' if args.apply else 'preview') + '.json').write_text(
            json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
