document.addEventListener('DOMContentLoaded', async () => {
    const form = document.getElementById('preRebateForm');
    const saved = form.dataset.saved === 'true';
    const byId = id => document.getElementById(id);
    const container = byId('trackingPeriods');
    const message = byId('periodMessage');
    let dirty = false, lookupVersion = 0, previewVersion = 0, periodsCurrent = false;
    const fields = [
        ['id', 'ID (assigned when saved)', 'text'],
        ['tracking_period_start_date', 'Tracking Period Start Date', 'date'],
        ['tracking_period_end_date', 'Tracking Period End Date', 'date'],
        ['lead_time', 'Lead Time (calendar days)', 'select'],
        ['qualification_decision', 'Qualification Decision', 'select'],
        ['rebate_value_projection', 'Rebate Value Projection', 'number'],
        ['notes_about_the_rebate', 'Notes about the rebate', 'textarea'],
    ];
    function adjacentDate(value, days) {
        if (!value) return '';
        const date = new Date(`${value}T00:00:00Z`);
        date.setUTCDate(date.getUTCDate() + days);
        return Number.isFinite(date.getTime()) && date.getUTCFullYear() >= 1 && date.getUTCFullYear() <= 9999
            ? date.toISOString().slice(0, 10) : '';
    }
    function validateDateRanges() {
        const contractStart = byId('contract_start_date');
        const contractEnd = byId('contract_end_date');
        contractStart.max = adjacentDate(contractEnd.value, -1);
        contractEnd.min = adjacentDate(contractStart.value, 1);
        const invalidContract = Boolean(contractStart.value && contractEnd.value && contractStart.value >= contractEnd.value);
        contractStart.setCustomValidity(invalidContract ? 'Contract start date must be earlier than the end date.' : '');
        [contractStart, contractEnd].forEach(input => {
            input.classList.toggle('is-invalid', invalidContract);
            input.setAttribute('aria-invalid', String(invalidContract));
        });
        byId('contractDateError').hidden = !invalidContract;
        const pairs = [[byId('contract_start_date'), byId('contract_end_date')],
            ...Array.from(container.querySelectorAll('[data-period]'), row => [
                row.querySelector('[data-field="tracking_period_start_date"]'),
                row.querySelector('[data-field="tracking_period_end_date"]'),
            ])];
        pairs.forEach(([start, end]) => {
            end.setCustomValidity(start.value && end.value && start.value >= end.value
                ? 'End date must be later than the start date.' : '');
        });
    }
    function renderPeriods(periods) {
        container.replaceChildren();
        const table = document.createElement('table');
        table.className = 'table table-bordered table-sm align-middle mb-0 tracking-period-table';
        const caption = document.createElement('caption');
        caption.className = 'visually-hidden'; caption.textContent = 'Tracking periods: one editable row per period';
        const head = document.createElement('thead');
        const headerRow = document.createElement('tr');
        [['', 'Period'], ...fields].forEach(([name, label, type]) => {
            const heading = document.createElement('th');
            heading.scope = 'col'; heading.textContent = label; headerRow.append(heading);
            if (!saved && ['lead_time', 'qualification_decision', 'rebate_value_projection'].includes(name)) {
                const controls = document.createElement('div');
                controls.className = 'mt-2';
                const input = document.createElement(type === 'select' ? 'select' : 'input');
                input.id = `all_${name}`;
                input.setAttribute('aria-label', `${label} for all tracking periods`);
                input.className = type === 'select' ? 'form-select form-select-sm' : 'form-control form-control-sm';
                if (type === 'select') {
                    input.add(new Option('Select...', ''));
                    (name === 'lead_time' ? [30, 45, 60, 90] : ['Qualified', 'Did Not Qualify']).forEach(value => input.add(new Option(value, value)));
                } else {
                    input.type = 'number'; input.min = '0'; input.step = '0.01';
                    input.placeholder = 'Amount for all rows';
                }
                let previousValue = '';
                const applyHeaderValue = () => {
                    if (!input.checkValidity()) return;
                    container.querySelectorAll(`[data-period] [data-field="${name}"]`).forEach(rowInput => {
                        const matchesPrevious = rowInput.value === previousValue ||
                            (type === 'number' && rowInput.value !== '' && previousValue !== '' &&
                                Number(rowInput.value) === Number(previousValue));
                        if (rowInput.value === '' || matchesPrevious) rowInput.value = input.value;
                    });
                    previousValue = input.value;
                    dirty = true;
                    message.textContent = `${label} updated for empty and matching rows. Individual row values were kept.`;
                };
                input.addEventListener('input', applyHeaderValue);
                input.addEventListener('change', applyHeaderValue);
                controls.append(input); heading.append(controls);
            }
        });
        head.append(headerRow);
        const body = document.createElement('tbody');
        table.append(caption, head, body);
        periods.forEach((period, index) => {
            const row = document.createElement('tr'); row.dataset.period = index;
            const number = document.createElement('th');
            number.scope = 'row'; number.textContent = index + 1; row.append(number);
            fields.forEach(([name, labelText, type]) => {
                const col = document.createElement('td');
                const input = document.createElement(['textarea', 'select'].includes(type) ? type : 'input');
                if (!['textarea', 'select'].includes(type)) input.type = type;
                if (type === 'select') {
                    input.add(new Option('Select...', ''));
                    (name === 'lead_time' ? [30, 45, 60, 90] : ['Qualified', 'Did Not Qualify']).forEach(value => input.add(new Option(value, value)));
                    if (saved && name === 'lead_time' && period[name] != null && ![30, 45, 60, 90].includes(Number(period[name]))) {
                        input.add(new Option(period[name], period[name]));
                    }
                    input.disabled = saved;
                }
                input.className = type === 'select' ? 'form-select form-select-sm' : 'form-control form-control-sm'; input.id = `period_${index}_${name}`;
                input.setAttribute('aria-label', `Period ${index + 1}: ${labelText}`);
                input.name = input.id; input.dataset.field = name; input.value = period[name] ?? '';
                input.readOnly = saved || name === 'id';
                if (name === 'id' && !input.value) input.value = 'Assigned when saved';
                if (type === 'number') { input.min = '0'; input.step = '0.01'; }
                if (type === 'textarea') { input.maxLength = 10000; input.rows = 1; }
                if (name === 'lead_time' || name.startsWith('tracking_period_')) input.required = true;
                col.append(input); row.append(col);
            });
            body.append(row);
        });
        if (periods.length) container.append(table);
        if (!saved) validateDateRanges();
        byId('period_count').value = periods.length;
        periodsCurrent = periods.length > 0;
        if (!saved) { byId('saveRegistration').disabled = !periodsCurrent; }
    }
    renderPeriods(JSON.parse(byId('initialPeriods').textContent));
    initializeCategoryManagerPicker(byId('category_manager'),
        JSON.parse(byId('categoryManagerOptions').textContent), saved);
    if (saved) return;
    dirty = container.children.length > 0;
    container.addEventListener('input', () => { dirty = true; validateDateRanges(); });
    ['contract_start_date', 'contract_end_date'].forEach(id => {
        byId(id).addEventListener('input', validateDateRanges);
        byId(id).addEventListener('change', validateDateRanges);
    });
    form.addEventListener('submit', event => {
        validateDateRanges();
        if (!form.reportValidity()) event.preventDefault();
        if (!periodsCurrent) { event.preventDefault(); message.textContent = 'Generate tracking periods before saving.'; }
    });
    async function generate(manual = false) {
        if (dirty && !manual) {
            periodsCurrent = false; byId('saveRegistration').disabled = true;
            message.textContent = 'Use Generate tracking periods to replace the edited periods after changing contract details.';
            return;
        }
        if (manual && dirty && !window.confirm('Replace the tracking periods and their entered values?')) return;
        const keys = ['contract_id', 'vendor', 'rebate_name', 'category', 'schedule', 'contract_start_date', 'contract_end_date'];
        if (keys.some(key => !byId(key).value)) { message.textContent = 'Complete the required contract fields to generate tracking periods.'; return; }
        validateDateRanges();
        if (!byId('contract_end_date').reportValidity()) return;
        const version = ++previewVersion;
        const url = new URL(form.dataset.previewUrl, window.location.origin);
        keys.forEach(key => url.searchParams.set(key, byId(key).value));
        message.textContent = 'Generating tracking periods...';
        try {
            const response = await fetch(url, {credentials: 'same-origin'});
            const data = await response.json();
            if (version !== previewVersion) return;
            if (!response.ok) throw new Error(Object.values(data.errors || {}).join(' ') || 'Unable to generate periods.');
            renderPeriods(data.periods); dirty = false;
            message.textContent = `${data.periods.length} tracking period(s). Final IDs are reserved when saved.`;
        } catch (error) {
            if (version !== previewVersion) return;
            message.textContent = error.message; periodsCurrent = false; byId('saveRegistration').disabled = true;
        }
    }
    byId('generatePeriods').addEventListener('click', () => generate(true));
    function invalidate() { ++previewVersion; periodsCurrent = false; byId('saveRegistration').disabled = true; }
    ['rebate_name', 'category', 'schedule', 'contract_start_date', 'contract_end_date', 'vendor'].forEach(key => {
        byId(key).addEventListener('input', invalidate);
        byId(key).addEventListener('change', () => { invalidate(); generate(); });
    });
    const contract = byId('contract_id'), vendor = byId('vendor');
    const autocomplete = createCustomAutocomplete(contract);
    async function lookupVendors(preservePeriods = false) {
        const version = ++lookupVersion, previous = vendor.value;
        vendor.replaceChildren(new Option('Loading vendors...', '')); vendor.disabled = true;
        try {
            const url = new URL(form.dataset.lookupUrl, window.location.origin);
            url.searchParams.set('contract_number', contract.value.trim());
            const response = await fetch(url, {credentials: 'same-origin'});
            if (!response.ok) throw new Error('Contract lookup failed. Try again.');
            const data = await response.json();
            if (version !== lookupVersion) return;
            vendor.replaceChildren(new Option('Select vendor...', ''));
            data.vendors.forEach(value => vendor.add(new Option(value, value)));
            vendor.value = data.vendors.length === 1 ? data.vendors[0] : data.vendors.includes(previous) ? previous : '';
            byId('lookupMessage').textContent = data.vendors.length ? 'Vendor options come from the selected PRIME contract.' : 'No vendors found. Check the Contract ID or try again later.';
            vendor.disabled = false;
            if (!preservePeriods) generate();
        } catch (error) {
            if (version !== lookupVersion) return;
            vendor.replaceChildren(new Option('Lookup unavailable', ''));
            byId('lookupMessage').textContent = error.message;
        }
    }
    contract.addEventListener('input', () => {
        ++lookupVersion; invalidate(); vendor.replaceChildren(new Option('Select a contract first', ''));
    });
    contract.addEventListener('change', () => lookupVendors());
    try {
        const response = await fetch(form.dataset.lookupUrl, {credentials: 'same-origin'});
        if (!response.ok) throw new Error('Unable to load contract suggestions. Enter a Contract ID to retry.');
        const data = await response.json(); autocomplete.setOptions(data.contract_numbers || []);
    } catch (error) { byId('lookupMessage').textContent = error.message; }
    if (contract.value) await lookupVendors(true);
});
