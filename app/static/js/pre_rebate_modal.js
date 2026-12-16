// Reuse the initiative dashboard's modal fields, calculations and validation.
document.addEventListener('DOMContentLoaded', () => {
    const modalElement = document.getElementById('actionModal');
    const saveButton = document.getElementById('prerebateRecordBtn');
    const changeLink = document.getElementById('prerebateChangeLink');
    const selector = document.getElementById('prerebateRebateSelector');
    let context = null;
    let busy = false;
    let requestVersion = 0;

    function displayRecord(index) {
        const choosing = context.mode === 'choose';
        document.getElementById('prerebateLinkChoices').classList.toggle('d-none', !choosing);
        if (choosing) {
            document.getElementById('modalTitle').textContent = `Link or create rebate — ${context.line_id}`;
            document.getElementById('prerebateModalNotice').textContent = 'No active rebate is linked. Link this period to an existing rebate or create a new one.';
            document.getElementById('modalForm').classList.add('d-none');
            document.getElementById('mf_confirmView').classList.add('d-none');
            document.getElementById('modalAlertContainer').replaceChildren();
            const form = document.getElementById('prerebateLinkForm');
            form.reset();
            form.action = context.link_url;
            form.elements.csrf_token.value = context.csrf_token;
            const matches = context.matching_rebates || [];
            const rebateSelect = form.elements.initiative_id;
            rebateSelect.replaceChildren(new Option('Select an existing rebate', ''),
                ...matches.map(rebate => new Option(rebate.label, rebate.id)));
            rebateSelect.disabled = matches.length === 0;
            form.querySelector('button[type="submit"]').disabled = matches.length === 0;
            document.getElementById('prerebateNoMatches').classList.toggle('d-none', matches.length > 0);
            document.getElementById('prerebateCreateLink').href = context.create_url;
            changeLink.classList.add('d-none');
            saveButton.classList.add('d-none');
            return;
        }
        const record = context.records[index];
        const editing = context.mode === 'record';
        populateInitiativeModal(record, editing);
        document.getElementById('mf_confirmView').classList.add('d-none');
        document.getElementById('modalForm').classList.remove('d-none');
        document.getElementById('modalTitle').textContent = editing
            ? `Record rebate — ${context.line_id}`
            : `View rebate — ${record.id || context.line_id}`;
        document.getElementById('prerebateModalNotice').textContent = editing
            ? 'Complete the actual payment, allocation and attachment details. Saving will mark this prerebate period Received.'
            : 'Read-only. For changes, go to the rebate page. A linked rebate may cover multiple prerebate periods.';
        changeLink.classList.toggle('d-none', editing);
        changeLink.href = record.id ? `/rebate/form?id=${encodeURIComponent(record.id)}` : context.registration_url;
        changeLink.textContent = record.id ? 'Go to rebate page for changes' : 'Go to registration to link rebate';
        saveButton.classList.toggle('d-none', !editing);
        saveButton.disabled = false;
        document.getElementById('mf_file_input').value = '';
    }

    selector.addEventListener('change', () => displayRecord(Number(selector.value)));
    modalElement.addEventListener('hide.bs.modal', event => { if (busy) event.preventDefault(); });
    document.getElementById('modalForm').addEventListener('submit', event => {
        event.preventDefault();
        if (context?.mode === 'record') saveButton.click();
    });

    document.querySelectorAll('.prerebate-modal-action').forEach(action => {
        action.addEventListener('click', async event => {
            event.preventDefault();
            if (busy) return;
            const version = ++requestVersion;
            action.setAttribute('aria-busy', 'true');
            try {
                const response = await fetch(action.dataset.modalUrl);
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || 'Unable to load rebate.');
                let categories = [];
                if (data.mode === 'record') {
                    categories = await loadContractCategorySelect('mf_contract_category');
                    await initializePrimeContractLookup({
                        contractInputId: 'mf_contract_number', vendorInputId: 'mf_vendor_name',
                        contractListId: 'mf_contract_number_options', vendorListId: 'mf_vendor_name_options',
                    });
                }
                if (version !== requestVersion) return;
                context = data;
                window._currentUser = data.user;
                populateModalContractCategorySelect('mf_contract_category', categories || []);
                populateModalWaveCategorySelect('mf_wave_category', categories || []);
                selector.replaceChildren(...data.records.map((record, index) => {
                    const option = document.createElement('option');
                    option.value = index;
                    option.textContent = `Savings Tracker ${record.id || '—'} — ${record.rebate.vendor_name || ''}`;
                    return option;
                }));
                document.getElementById('prerebateRebateSelectorGroup').classList.toggle('d-none', data.records.length < 2);
                displayRecord(0);
                bootstrap.Modal.getOrCreateInstance(modalElement).show();
            } catch (error) {
                showGlobalPopup(error.message, 'warning');
            } finally {
                action.removeAttribute('aria-busy');
            }
        });
    });

    saveButton.addEventListener('click', async () => {
        if (busy || context?.mode !== 'record' || !validateModalForm('Rebate')) return;
        if (!(window._stagedFiles || []).length) {
            showModalAlert('Attach at least one supporting document before recording the rebate.', 'warning');
            return;
        }
        const payload = buildModalSnapshot('Rebate');
        payload.facility_allocations = Object.entries(payload._allocations).map(([code, amount]) => ({
            facility_code: code, allocation_amount: amount,
        }));
        delete payload._allocations;
        Object.assign(payload, {
            pre_rebate_line_id: context.line_id, pre_rebate_csrf: context.csrf_token, record_receipt: true,
        });
        busy = true;
        saveButton.disabled = true;
        let createdId = null;
        try {
            const response = await fetch('/api/rebates', {
                method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
            });
            const data = await response.json();
            if (!response.ok || !data.initiative) throw new Error(data.error || 'Unable to save rebate.');
            createdId = data.initiative.id;
            const uploads = new FormData();
            window._stagedFiles.forEach(file => uploads.append('files', file));
            const uploadResponse = await fetch(`/api/initiatives/${createdId}/files`, { method: 'POST', body: uploads });
            const uploadResult = await uploadResponse.json();
            if (!uploadResponse.ok) throw new Error(uploadResult.error || 'Attachment upload failed.');
            window.location.reload();
        } catch (error) {
            if (createdId) {
                // Do not offer a second create after the receipt has committed.
                context.mode = 'view';
                document.querySelectorAll('#modalForm input, #modalForm select, #modalForm textarea').forEach(field => { field.disabled = true; });
                saveButton.classList.add('d-none');
                changeLink.href = `/rebate/form?id=${createdId}`;
                changeLink.textContent = 'Go to rebate page to upload attachments';
                changeLink.classList.remove('d-none');
                showModalAlert(`Rebate ${createdId} was saved, but its attachments were not uploaded. ${escapeModalHtml(error.message)}`, 'warning');
                modalElement.addEventListener('hidden.bs.modal', () => window.location.reload(), { once: true });
            } else {
                showModalAlert(escapeModalHtml(error.message), 'danger');
                saveButton.disabled = false;
            }
        } finally {
            busy = false;
        }
    });
});
