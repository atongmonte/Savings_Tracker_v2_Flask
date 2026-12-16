"""Rebate-program headers and period lines. The legacy table is not mapped."""
from app import db
from app.utils.timezone import now_eastern


class PreRebateHeader(db.Model):
    __tablename__ = 'pre_rebate_headers'

    header_id = db.Column(db.Integer, primary_key=True)
    # Digest of the normalized business key avoids SQL Server index-width limits.
    business_key = db.Column(db.String(64), nullable=False, unique=True)
    legacy_id_prefix = db.Column(db.Unicode(100))
    vendor = db.Column(db.Unicode(255), nullable=False)
    rebate_name = db.Column(db.Unicode(255), nullable=False)
    contract_id = db.Column(db.Unicode(100))
    category_manager = db.Column(db.Unicode(255))
    category = db.Column(db.Unicode(100))
    schedule = db.Column(db.Unicode(100))
    contract_start_date = db.Column(db.Date)
    contract_end_date = db.Column(db.Date)
    lead_time = db.Column(db.Integer)
    notes_about_the_contract = db.Column(db.UnicodeText)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=now_eastern, nullable=False)
    updated_at = db.Column(db.DateTime, default=now_eastern, onupdate=now_eastern, nullable=False)
    lines = db.relationship('PreRebateLine', back_populates='header', passive_deletes=True)


class PreRebateLine(db.Model):
    __tablename__ = 'pre_rebate_lines'

    id = db.Column(db.Unicode(100), primary_key=True)
    header_id = db.Column(db.Integer, db.ForeignKey('pre_rebate_headers.header_id'), nullable=False, index=True)
    line_number = db.Column(db.Integer, nullable=False)
    header = db.relationship('PreRebateHeader', back_populates='lines', lazy='joined')
    # Historical prefix groups can span different vendor/contract identities.
    # A snapshot preserves even explicit NULLs without altering future defaults.
    source_identity = db.Column(db.JSON)
    __table_args__ = (db.UniqueConstraint('header_id', 'line_number', name='uq_pre_rebate_header_line_number'),)

    # Period-specific snapshots preserve historical terms (including blanks).
    # Changing a header default must never rewrite an existing line.
    category_manager = db.Column(db.Unicode(255))
    category = db.Column(db.Unicode(100))
    schedule = db.Column(db.Unicode(100))
    contract_start_date = db.Column(db.Date)
    contract_end_date = db.Column(db.Date)
    tracking_period_start_date = db.Column(db.Date)
    tracking_period_end_date = db.Column(db.Date)
    qualification_decision = db.Column(db.Unicode(255))
    lead_time = db.Column(db.Integer)
    projected_date_of_rebate_receipt = db.Column(db.Date)
    rebate_value_projection = db.Column(db.Numeric(18, 2))
    date_of_rebate_receipt = db.Column(db.Date)
    rebate_value_received = db.Column(db.Numeric(18, 2))
    notes_about_the_contract = db.Column(db.UnicodeText)
    notes_about_the_rebate = db.Column(db.UnicodeText)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=now_eastern, nullable=False)
    updated_at = db.Column(db.DateTime, default=now_eastern, onupdate=now_eastern, nullable=False)

    @property
    def vendor(self):
        return self.source_identity['vendor'] if self.source_identity is not None else self.header.vendor

    @property
    def rebate_name(self):
        return self.source_identity['rebate_name'] if self.source_identity is not None else self.header.rebate_name

    @property
    def contract_id(self):
        return self.source_identity['contract_id'] if self.source_identity is not None else self.header.contract_id

    def calculated_fields(self, today=None):
        """Calculate fresh values at read time; negative countdowns mean overdue.

        Did Not Qualify takes priority, then receipt, projected overdue date, future tracking,
        completed tracking, and active tracking. Incomplete dates remain Registered.
        Only the nearest eligible future period per header is Upcoming.
        """
        today = today or now_eastern().date()
        if self.qualification_decision == 'Did Not Qualify':
            status = 'Did Not Qualify'
        elif self.date_of_rebate_receipt:
            status = 'Received'
        elif self.projected_date_of_rebate_receipt and self.projected_date_of_rebate_receipt < today:
            status = 'Overdue'
        elif self.tracking_period_start_date and self.tracking_period_start_date > today:
            siblings = self.header.lines if self.header is not None else [self]
            future = [line for line in siblings
                      if line.tracking_period_start_date and line.tracking_period_start_date > today
                      and line.qualification_decision != 'Did Not Qualify'
                      and not line.date_of_rebate_receipt
                      and (not line.projected_date_of_rebate_receipt
                           or line.projected_date_of_rebate_receipt >= today)]
            nearest = min(future, key=lambda line: (
                line.tracking_period_start_date, line.line_number or 0, line.id or ''), default=self)
            status = 'Upcoming' if nearest is self else 'Future Rebate'
        elif self.tracking_period_end_date and self.tracking_period_end_date < today:
            status = 'Awaiting Receipt' if (self.qualification_decision or '').strip() else 'In Measurement Period'
        elif self.tracking_period_start_date and self.tracking_period_start_date <= today:
            status = 'Tracking'
        else:
            status = 'Registered'
        return {
            'rebate_status': status,
            'days_to_calculation_period_end': (
                (self.tracking_period_end_date - today).days
                if self.tracking_period_end_date else None
            ),
            'days_to_rebate_receipt': (
                0 if self.date_of_rebate_receipt else
                (self.projected_date_of_rebate_receipt - today).days
                if self.projected_date_of_rebate_receipt else None
            ),
        }


# Preserve the public name used by the form and read-only reporting utilities.
PreRebate = PreRebateLine


class PreRebateRebateLink(db.Model):
    __tablename__ = 'pre_rebate_rebate_links'

    id = db.Column(db.Integer, primary_key=True)
    pre_rebate_line_id = db.Column(db.Unicode(100), db.ForeignKey('pre_rebate_lines.id'), nullable=False, index=True)
    rebate_id = db.Column(db.Integer, db.ForeignKey('rebates.id'), nullable=False, index=True)
    match_source = db.Column(db.String(30), nullable=False)
    source_reference = db.Column(db.Unicode(500))
    notes = db.Column(db.UnicodeText)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=now_eastern, nullable=False)
    pre_rebate_line = db.relationship('PreRebateLine')
    rebate = db.relationship('Rebate')
    __table_args__ = (
        db.UniqueConstraint('pre_rebate_line_id', 'rebate_id', name='uq_pre_rebate_rebate_link'),
        db.CheckConstraint("match_source IN ('manual', 'app_create', 'workbook')", name='ck_pre_rebate_link_source'),
    )
