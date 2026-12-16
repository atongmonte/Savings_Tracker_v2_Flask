function initializeCategoryManagerPicker(field, options, readonly) {
    const names = [...new Set(field.value.split(';').map(name => name.trim()).filter(Boolean))];
    const wrapper = document.createElement('div');
    wrapper.className = 'form-control category-manager-picker';
    const labels = document.createElement('span');
    labels.className = 'category-manager-labels';
    const input = document.createElement('input');
    input.type = 'text';
    input.id = field.id;
    input.className = 'category-manager-search';
    input.placeholder = readonly ? '' : 'Add category manager...';
    input.readOnly = readonly;
    input.setAttribute('aria-label', 'Category Manager');
    if (!readonly) input.setAttribute('aria-describedby', 'categoryManagerHelp');
    field.id += '_values';
    field.type = 'hidden';
    field.after(wrapper);
    wrapper.append(labels, input);
    let autocomplete;

    function render() {
        field.value = names.join('; ');
        labels.replaceChildren();
        names.forEach((name, index) => {
            const label = document.createElement('span');
            label.className = 'category-manager-label';
            const text = document.createElement('span');
            text.textContent = name;
            label.append(text);
            if (!readonly) {
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.textContent = '×';
                remove.setAttribute('aria-label', `Remove ${name}`);
                remove.addEventListener('click', () => {
                    names.splice(index, 1);
                    input.setCustomValidity('');
                    render();
                    input.focus();
                });
                label.append(remove);
            }
            labels.append(label);
        });
        autocomplete?.setOptions(options.filter(name => !names.some(selected => selected.toLowerCase() === name.toLowerCase())));
    }

    function addPending() {
        const pending = input.value.split(';').map(name => name.trim()).filter(Boolean);
        if (!pending.length) return true;
        if (pending.some(name => name.includes('*'))) {
            input.setCustomValidity('Select a name from the suggestions before saving.');
            return false;
        }
        const combined = [...names];
        pending.forEach(name => {
            if (!combined.some(selected => selected.toLowerCase() === name.toLowerCase())) combined.push(name);
        });
        if (combined.join('; ').length > 255) {
            input.setCustomValidity('Selected category managers must total 255 characters or fewer.');
            return false;
        }
        names.splice(0, names.length, ...combined);
        input.value = '';
        input.setCustomValidity('');
        render();
        return true;
    }

    if (!readonly) {
        autocomplete = createCustomAutocomplete(input, { wildcard: true });
        input.addEventListener('input', () => input.setCustomValidity(''));
        input.addEventListener('change', addPending);
        input.addEventListener('keydown', event => {
            if (event.defaultPrevented) return;
            if (event.key === 'Enter' || event.key === ';') {
                event.preventDefault();
                if (!addPending()) input.reportValidity();
            }
        });
        field.form.addEventListener('submit', event => {
            if (!addPending()) {
                event.preventDefault();
                input.reportValidity();
            }
        });
    }
    render();
}
