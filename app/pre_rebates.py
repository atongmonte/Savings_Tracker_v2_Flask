"""Pre-rebate form, validation, and independent persistence."""
import secrets
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy import func

from app import db
from app.models import PreRebate, Rebate, Initiative, PreRebateRebateLink, User, UserRole
from app.utils.pre_rebate_links import accessible_line, validate_link_csrf
from app.utils.decorators import permission_required
from app.utils.contract_categories import get_prime_vendors_for_contract
from app.utils.pre_rebate_schedule import CATEGORIES, SCHEDULE_MONTHS, tracking_periods, projected_receipt, allocate_ids
from app.utils.timezone import now_eastern
from app.utils.pre_rebate_storage import add_pre_rebate_line

pre_rebates_bp = Blueprint('pre_rebates', __name__)


def matching_rebates(line, user):
    """Offer only active, authorized rebates on a known matching contract."""
    contract = (line.contract_id or '').strip().upper()
    if not contract:
        return []
    query = Rebate.query.join(Initiative).filter(
        Initiative.is_deleted == False, Initiative.initiative_type == 'Rebate',
        func.upper(func.ltrim(func.rtrim(Rebate.contract_number))) == contract,
    )
    if not user.has_permission('edit_all'):
        query = query.filter(Initiative.owner_id == user.id)
    options = []
    for rebate in query.order_by(Rebate.initiative_id.desc()).all():
        label = f'{rebate.initiative_id} — {rebate.initiative.description or rebate.vendor_name or "Rebate"}'
        if rebate.rebate_amount is not None:
            label += f' — ${rebate.rebate_amount:,.2f}'
        options.append({'id': rebate.initiative_id, 'label': label})
    return options


@pre_rebates_bp.get('/pre-rebates/<string:identifier>/rebate-modal')
@permission_required('create')
def rebate_modal(identifier):
    line = accessible_line(identifier, g.current_user)
    mode = request.args.get('mode', 'view')
    if mode not in ('view', 'record'):
        abort(400)
    session.setdefault('pre_rebate_csrf', secrets.token_urlsafe(32))
    links = PreRebateRebateLink.query.join(Rebate).join(Initiative).filter(
        PreRebateRebateLink.pre_rebate_line_id == line.id,
        Initiative.is_deleted == False, Initiative.initiative_type == 'Rebate',
    ).all()
    records = [link.rebate.initiative.to_dict(include_details=True) for link in links]
    linked = bool(records)
    if linked:
        mode = 'view'
    elif mode == 'view':
        mode = 'choose'
    if mode == 'record' and line.calculated_fields()['rebate_status'] not in ('Awaiting Receipt', 'Overdue'):
        return jsonify(error='This period is no longer awaiting receipt or overdue. Refresh the dashboard.'), 409
    if not records:
        records = [{
            'id': None, 'initiative_type': 'Rebate',
            'status': 'New rebate' if mode == 'record' else line.calculated_fields()['rebate_status'],
            'description': line.rebate_name, 'created_by': g.current_user.to_dict() if mode == 'record' else None,
            'rebate': {'vendor_name': line.vendor, 'contract_number': line.contract_id,
                       'rebate_amount': str(line.rebate_value_received) if line.rebate_value_received is not None else None,
                       'transaction_date': line.date_of_rebate_receipt.isoformat() if line.date_of_rebate_receipt else None},
            'facility_allocations': [], 'files': [],
        }]
    return jsonify(line_id=line.id, mode=mode, linked=linked, records=records,
                   matching_rebates=matching_rebates(line, g.current_user) if not linked else [],
                   csrf_token=session['pre_rebate_csrf'], user=g.current_user.to_dict(),
                   link_url=url_for('.link_rebate', identifier=line.id),
                   create_url=url_for('main.rebate_form', pre_rebate_line_id=line.id,
                                      **({'record_receipt': 1} if line.calculated_fields()['rebate_status'] in ('Awaiting Receipt', 'Overdue') else {})),
                   registration_url=url_for('.registration', id=line.id))


@pre_rebates_bp.get('/pre-rebates/<string:identifier>/receipt')
@permission_required('create')
def receipt(identifier):
    line = accessible_line(identifier, g.current_user)
    links = PreRebateRebateLink.query.join(Rebate).join(Initiative).filter(
        PreRebateRebateLink.pre_rebate_line_id == line.id,
        Initiative.is_deleted == False, Initiative.initiative_type == 'Rebate',
    ).all()
    if not links:
        return redirect(url_for('.registration', id=line.id))
    return render_template('pre_rebate_receipt.html', record=line, links=links,
                           current_user=g.current_user.full_name)


@pre_rebates_bp.post('/pre-rebates/<string:identifier>/links')
@permission_required('create')
def link_rebate(identifier):
    validate_link_csrf(request.form.get('csrf_token'))
    line = accessible_line(identifier, g.current_user)
    initiative_id = request.form.get('initiative_id', type=int)
    rebate = Rebate.query.join(Initiative).filter(
        Rebate.initiative_id == initiative_id, Initiative.initiative_type == 'Rebate',
        Initiative.is_deleted == False,
    ).first()
    if not rebate:
        flash('No active rebate found for that Savings Tracker ID.', 'warning')
        return redirect(url_for('.registration', id=line.id))
    # Linking adds an association without editing the rebate or its approval.
    if not (g.current_user.has_permission('edit_all') or rebate.initiative.owner_id == g.current_user.id):
        abort(403)
    contract = (line.contract_id or '').strip().upper()
    if not contract or contract != (rebate.contract_number or '').strip().upper():
        flash('Select a rebate with the same contract, or create a new rebate initiative.', 'warning')
        return redirect(url_for('.registration', id=line.id))
    notes = request.form.get('notes', '').strip()
    if len(notes) > 2000:
        abort(400)
    existing = PreRebateRebateLink.query.filter_by(pre_rebate_line_id=line.id, rebate_id=rebate.id).first()
    if existing:
        flash('This rebate is already linked.', 'info')
    else:
        try:
            db.session.add(PreRebateRebateLink(
                pre_rebate_line_id=line.id, rebate_id=rebate.id, match_source='manual',
                notes=notes or None, created_by_id=g.current_user.id,
            ))
            db.session.commit()
            flash('Rebate linked successfully.', 'success')
        except IntegrityError:
            db.session.rollback()
            flash('The link could not be saved. Refresh and check whether it already exists.', 'warning')
    return redirect(url_for('.registration', id=line.id))


@pre_rebates_bp.get('/pre-rebates')
@permission_required('create')
def dashboard():
    """Browse registrations using the same visibility as the saved detail page."""
    query = PreRebate.query
    if not g.current_user.has_permission('edit_all'):
        query = query.filter_by(created_by_id=g.current_user.id)
    filters = {key: request.args.get(key, '').strip() for key in
               ('search', 'category', 'schedule', 'status', 'qualification')}
    for key in ('category', 'schedule'):
        if filters[key]:
            query = query.filter(getattr(PreRebate, key) == filters[key])
    if filters['qualification']:
        query = query.filter(PreRebate.qualification_decision == filters['qualification'])
    today = now_eastern().date()
    rows = []
    for record in query.order_by(PreRebate.created_at.desc(), PreRebate.id).all():
        if filters['search'] and filters['search'].casefold() not in ' '.join(
            str(value or '') for value in (record.id, record.vendor, record.rebate_name,
                                          record.contract_id, record.category_manager)
        ).casefold():
            continue
        calculated = record.calculated_fields(today)
        if filters['status'] and calculated['rebate_status'] != filters['status']:
            continue
        rows.append((record, calculated))
    rows.sort(key=lambda item: (item[0].tracking_period_start_date or date.max,
                               item[0].tracking_period_end_date or date.max, item[0].id))
    grouped = {}
    for record, calculated in rows:
        group = grouped.setdefault(record.header_id, {
            'header': record.header, 'lines': [], 'projected': Decimal('0'), 'received': Decimal('0'),
        })
        group['lines'].append((record, calculated))
        group['projected'] += record.rebate_value_projection or Decimal('0')
        group['received'] += record.rebate_value_received or Decimal('0')
    groups = list(grouped.values())
    # Insertion order follows the earliest visible tracking start for each header.
    for group in groups:
        group['hidden_upcoming_ids'] = {
            record.id for record, calc in group['lines']
            if calc['rebate_status'] == 'Future Rebate' and filters['status'] != 'Future Rebate'
            and any(item['rebate_status'] == 'Upcoming' for _, item in group['lines'])
        }
        group['shared'] = {}
        group['shared_full'] = {}
        for field in ('vendor', 'rebate_name', 'contract_id', 'category_manager', 'category', 'schedule', 'contract_start_date', 'contract_end_date'):
            distinct = {getattr(record, field) for record, _ in group['lines']}
            group['shared'][field] = next(iter(distinct)) if len(distinct) == 1 else 'Varies'
            group['shared_full'][field] = '; '.join(sorted(str(value) if value is not None else '(blank)' for value in distinct))
    count = len(groups)
    totals = {
        'count': count,
        'lines': len(rows),
        'projected': sum((record.rebate_value_projection or Decimal('0') for record, _ in rows), Decimal('0')),
        'received': sum((record.rebate_value_received or Decimal('0') for record, _ in rows), Decimal('0')),
        'overdue': sum(calc['rebate_status'] == 'Overdue' for _, calc in rows),
    }
    page_count = max(1, (count + 49) // 50)
    page = min(max(request.args.get('page', 1, type=int), 1), page_count)
    linked_line_ids = {row[0] for row in db.session.query(PreRebateRebateLink.pre_rebate_line_id)
                       .join(Rebate).join(Initiative).filter(
                           Initiative.is_deleted == False, Initiative.initiative_type == 'Rebate').distinct()}
    return render_template(
        'pre_rebate_dashboard.html', groups=groups[(page - 1) * 50:page * 50], totals=totals,
        filters=filters, categories=CATEGORIES, schedules=SCHEDULE_MONTHS,
        statuses=('Registered', 'Upcoming', 'Future Rebate', 'Tracking', 'In Measurement Period',
                  'Awaiting Receipt', 'Overdue', 'Received', 'Did Not Qualify'),
        page=page, page_count=page_count, today=today, linked_line_ids=linked_line_ids,
        current_user=g.current_user.full_name,
    )

# Shared form metadata keeps labels, validation, and future field changes together.
FIELD_GROUPS = [
    ('Registration', [('id', 'ID', 'text', 100)]),
    ('Contract and rebate', [
        ('vendor', 'Vendor', 'text', 255),
        ('rebate_name', 'Rebate Name', 'text', 255),
        ('contract_id', 'Contract ID', 'text', 100),
        ('category_manager', 'Category Manager', 'text', 255),
        ('category', 'Category', 'text', 100),
        ('schedule', 'Schedule', 'text', 100),
        ('contract_start_date', 'Contract Start Date', 'date', None),
        ('contract_end_date', 'Contract End Date', 'date', None),
    ]),
    ('Tracking and qualification', [
        ('tracking_period_start_date', 'Tracking Period Start Date', 'date', None),
        ('tracking_period_end_date', 'Tracking Period End Date', 'date', None),
        ('qualification_decision', 'Qualification Decision', 'text', 255),
        ('lead_time', 'Lead Time (calendar days)', 'number', None),
    ]),
    ('Rebate receipt', [
        ('projected_date_of_rebate_receipt', 'Projected Date of Rebate Receipt', 'date', None),
        ('rebate_value_projection', 'Rebate Value Projection', 'money', None),
        ('date_of_rebate_receipt', 'Date of Rebate Receipt', 'date', None),
        ('rebate_value_received', 'Rebate Value Received', 'money', None),
    ]),
    ('Notes', [
        ('notes_about_the_contract', 'Notes about the contract', 'textarea', 10000),
        ('notes_about_the_rebate', 'Notes about the rebate', 'textarea', 10000),
    ]),
]


def validate_registration(form):
    values, errors = {}, {}
    for _, fields in FIELD_GROUPS:
        for name, label, kind, limit in fields:
            raw = form.get(name, '').strip()
            values[name] = None
            if not raw:
                if name in ('id', 'vendor', 'rebate_name'):
                    errors[name] = f'{label} is required.'
                continue
            try:
                if kind == 'date':
                    value = date.fromisoformat(raw)
                elif kind == 'number':
                    value = int(raw)
                    if value < 0 or value > 2147483647:
                        raise ValueError
                elif kind == 'money':
                    value = Decimal(raw)
                    if (not value.is_finite() or value < 0 or value >= Decimal('10000000000000000')
                            or value != value.quantize(Decimal('0.01'))):
                        raise ValueError
                else:
                    value = raw
                    if limit and len(raw) > limit:
                        errors[name] = f'{label} must be {limit} characters or fewer.'
                values[name] = value
                if name == 'qualification_decision' and value not in ('Qualified', 'Did Not Qualify'):
                    errors[name] = 'Qualification Decision must be Qualified or Did Not Qualify.'
                if name == 'id' and not re.fullmatch(r'[A-Za-z0-9-]+', raw):
                    errors[name] = 'ID must contain only letters, numbers, and hyphens.'
            except (ValueError, InvalidOperation):
                errors[name] = f'Enter a valid {label.lower()}' + (
                    ' (nonnegative, up to two decimal places).' if kind == 'money' else
                    ' (a nonnegative whole number).' if kind == 'number' else ' (YYYY-MM-DD).')
    for prefix in ('contract', 'tracking_period'):
        start, end = values[f'{prefix}_start_date'], values[f'{prefix}_end_date']
        if start and end and end <= start:
            errors[f'{prefix}_end_date'] = 'End date must be later than the start date.'
    return values, errors


PERIOD_FIELDS = ('tracking_period_start_date', 'tracking_period_end_date', 'lead_time',
                 'qualification_decision', 'rebate_value_projection',
                 'date_of_rebate_receipt', 'rebate_value_received', 'notes_about_the_rebate')


def contract_details(form):
    """Validate shared fields and resolve the authoritative PRIME vendor."""
    raw = dict(form)
    raw['id'] = 'GENERATED'
    for field in PERIOD_FIELDS:
        raw.pop(field, None)
    raw.pop('projected_date_of_rebate_receipt', None)
    values, errors = validate_registration(raw)
    for field in ('contract_id', 'contract_start_date', 'contract_end_date'):
        if values.get(field) is None:
            errors[field] = f'{field.replace("_", " ").title()} is required.'
    if values['category'] not in CATEGORIES:
        errors['category'] = 'Choose one of the three categories.'
    if values['schedule'] not in SCHEDULE_MONTHS:
        errors['schedule'] = 'Choose a valid schedule.'
    vendors = get_prime_vendors_for_contract(values.get('contract_id')) if values.get('contract_id') else []
    if len(vendors) == 1:
        values['vendor'] = vendors[0]
        errors.pop('vendor', None)
    elif values.get('vendor') not in vendors:
        errors['vendor'] = 'Select a vendor returned by the Contract ID lookup. If none appear, check the contract or try again.'
    if values.get('vendor') and len(values['vendor']) > 255:
        errors['vendor'] = 'The contract vendor name exceeds 255 characters.'
    values.pop('id', None)
    return values, errors


@pre_rebates_bp.get('/pre-rebate-registration/periods')
@permission_required('create')
def period_preview():
    values, errors = contract_details(request.args)
    if errors:
        return jsonify(errors=errors), 400
    try:
        periods = tracking_periods(values['contract_start_date'], values['contract_end_date'], values['schedule'])
        ids = allocate_ids(values['contract_id'], values['vendor'], values['rebate_name'], len(periods))
        return jsonify(periods=[{
            'id': identifier, 'tracking_period_start_date': start.isoformat(),
            'tracking_period_end_date': end.isoformat(),
            'lead_time': None,
        } for identifier, (start, end) in zip(ids, periods)])
    except ValueError as exc:
        return jsonify(errors={'schedule': str(exc)}), 400


@pre_rebates_bp.route('/pre-rebate-registration', methods=['GET', 'POST'])
@permission_required('create')
def registration():
    if 'pre_rebate_csrf' not in session:
        session['pre_rebate_csrf'] = secrets.token_urlsafe(32)
    values, errors, saved = {}, {}, None
    periods = []
    status_code = 200
    if request.method == 'POST':
        if not secrets.compare_digest(session['pre_rebate_csrf'], request.form.get('csrf_token', '')):
            abort(400)
        values, errors = contract_details(request.form)
        count = request.form.get('period_count', type=int)
        if not count or count < 1 or count > 600:
            errors['periods'] = 'Generate tracking periods before saving (maximum 600).'
        else:
            previous_end = None
            for index in range(count):
                raw_period = {field: request.form.get(f'period_{index}_{field}', '') for field in PERIOD_FIELDS}
                periods.append(raw_period)
                raw = {**dict(request.form), **raw_period, 'id': 'GENERATED', 'vendor': values.get('vendor') or ''}
                raw['projected_date_of_rebate_receipt'] = ''
                parsed, period_errors = validate_registration(raw)
                start, end = parsed['tracking_period_start_date'], parsed['tracking_period_end_date']
                if not start or not end:
                    period_errors['dates'] = 'Both tracking dates are required.'
                elif values.get('contract_start_date') and values.get('contract_end_date'):
                    if start < values['contract_start_date'] or end > values['contract_end_date']:
                        period_errors['dates'] = 'Tracking dates must fall within the contract.'
                    if previous_end and start <= previous_end:
                        period_errors['overlap'] = 'Tracking periods must be in order and must not overlap.'
                    previous_end = end
                if parsed.get('lead_time') not in (30, 45, 60, 90):
                    period_errors['lead_time'] = 'Choose a lead time of 30, 45, 60, or 90 calendar days.'
                elif end:
                    try:
                        parsed['projected_date_of_rebate_receipt'] = projected_receipt(end, parsed['lead_time'])
                    except ValueError as exc:
                        period_errors['lead_time'] = str(exc)
                for key, message in period_errors.items():
                    errors[f'period_{index}_{key}'] = f'Period {index + 1}: {message}'
                raw_period['_parsed'] = parsed
            if not errors:
                try:
                    expected_count = len(tracking_periods(values['contract_start_date'], values['contract_end_date'], values['schedule']))
                    if count != expected_count:
                        errors['periods'] = 'The contract dates or schedule changed. Regenerate the tracking periods.'
                except ValueError as exc:
                    errors['periods'] = str(exc)
        if errors:
            status_code = 400
        else:
            try:
                identifiers = allocate_ids(values['contract_id'], values['vendor'], values['rebate_name'], count, lock=True)
                for identifier, period in zip(identifiers, periods):
                    data = dict(values)
                    data.update({field: period['_parsed'][field] for field in PERIOD_FIELDS})
                    data['projected_date_of_rebate_receipt'] = period['_parsed']['projected_date_of_rebate_receipt']
                    add_pre_rebate_line({**data, 'id': identifier}, g.current_user.id)
                db.session.commit()
                session['pre_rebate_saved_ids'] = identifiers[:20]
                flash(f'{count} pre-rebate registration(s) saved.', 'success')
                return redirect(url_for('.registration', id=identifiers[0]))
            except IntegrityError:
                db.session.rollback()
                errors['_form'] = 'The generated IDs could not be reserved. Please try saving again.'
                status_code = 409
            except SQLAlchemyError:
                db.session.rollback()
                current_app.logger.exception('Unable to save pre-rebate registration')
                errors['_form'] = 'Unable to save the registration. Please try again or contact an administrator.'
                status_code = 503
        # Preserve exactly what the user entered when validation or saving fails.
        values = request.form
    elif request.args.get('id'):
        saved = db.get_or_404(PreRebate, request.args.get('id'))
        if saved.created_by_id != g.current_user.id and not g.current_user.has_permission('edit_all'):
            abort(403)
        values = {name: getattr(saved, name) for _, fields in FIELD_GROUPS for name, *_ in fields}
        periods = [values]
    periods = [{key: value.isoformat() if isinstance(value, date) else value
                for key, value in period.items() if key != '_parsed'} for period in periods]
    return render_template(
        'pre_rebate_registration.html', field_groups=FIELD_GROUPS, values=values,
        errors=errors, saved=saved, calculated=saved.calculated_fields() if saved else {},
        csrf_token=session['pre_rebate_csrf'], current_user=g.current_user.full_name,
        categories=CATEGORIES, schedules=SCHEDULE_MONTHS, periods=periods,
        period_fields=PERIOD_FIELDS, saved_ids=session.get('pre_rebate_saved_ids', []) if saved else [],
        rebate_links=PreRebateRebateLink.query.filter_by(pre_rebate_line_id=saved.id).all() if saved else [],
        matching_rebates=matching_rebates(saved, g.current_user) if saved else [],
        category_manager_options=sorted({user.full_name.strip() for user in
            User.query.join(UserRole).filter(User.is_active == True,
                                            UserRole.name == 'User').all()
            if user.full_name.strip()}, key=str.casefold) if not saved else [],
    ), status_code
