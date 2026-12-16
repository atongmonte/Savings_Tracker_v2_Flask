"""Create the approved prerebate linkage table in testdev only."""
from sqlalchemy import inspect, text
from app import create_app, db
from app.models import PreRebateRebateLink


def main():
    app = create_app('testing')
    with app.app_context(), db.engine.begin() as connection:
        database = connection.scalar(text('SELECT DB_NAME()'))
        if database != 'savingstracker_v2_testdev':
            raise RuntimeError('This migration is restricted to savingstracker_v2_testdev.')
        for name in ('pre_rebate_lines', 'rebates', 'users'):
            if not inspect(connection).has_table(name):
                raise RuntimeError(f'Missing required table: {name}')
        PreRebateRebateLink.__table__.create(connection, checkfirst=True)
        columns = {c['name'] for c in inspect(connection).get_columns('pre_rebate_rebate_links')}
        if columns != set(PreRebateRebateLink.__table__.columns.keys()):
            raise RuntimeError('Existing link table has unexpected columns.')
        print(f'{database}: pre_rebate_rebate_links is ready.')


if __name__ == '__main__':
    main()
