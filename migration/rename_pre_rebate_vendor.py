"""Rename the testdev pre-rebate vendor column and verify every row is preserved."""
from pathlib import Path
from sqlalchemy import text
from app import create_app, db


def main():
    app = create_app('testing')
    with app.app_context(), db.engine.begin() as connection:
        database = connection.execute(text('SELECT DB_NAME()')).scalar_one()
        if database != 'savingstracker_v2_testdev':
            raise RuntimeError('This migration is restricted to savingstracker_v2_testdev.')
        before = connection.execute(text('SELECT * FROM dbo.pre_rebates ORDER BY id')).fetchall()
        sql = Path(__file__).with_suffix('.sql').read_text(encoding='utf-8')
        connection.exec_driver_sql(sql)
        after = connection.execute(text('SELECT * FROM dbo.pre_rebates ORDER BY id')).fetchall()
        if before != after:
            raise RuntimeError('Row verification failed; rolling back column rename.')
        if connection.execute(text("SELECT COL_LENGTH('dbo.pre_rebates', 'vendor')")).scalar_one() is None:
            raise RuntimeError('Vendor column missing; rolling back.')
        print(f'{database}: vendor column ready; all {len(after)} records preserved.')


if __name__ == '__main__':
    main()
