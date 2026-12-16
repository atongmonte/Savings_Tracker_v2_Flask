document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('.upcoming-toggle').forEach(button => {
        button.addEventListener('click', () => {
            const expand = button.getAttribute('aria-expanded') !== 'true';
            button.getAttribute('aria-controls').trim().split(/\s+/).forEach(id => {
                document.getElementById(id).hidden = !expand;
            });
            button.setAttribute('aria-expanded', String(expand));
            button.textContent = `${expand ? 'Hide' : 'Show'} future rebate periods (${button.dataset.count})`;
        });
    });
    document.querySelectorAll('.rebate-table th, .rebate-table td').forEach(cell => {
        if (cell.hasAttribute('colspan') || cell.querySelector('button')) return;
        const fullText = cell.getAttribute('title') || cell.textContent.trim();
        cell.title = fullText;
        cell.setAttribute('aria-label', fullText);
        if (cell.tagName === 'TD' && !cell.querySelector('a')) cell.tabIndex = 0;
    });
    document.querySelectorAll('.period-toggle').forEach(button => {
        button.addEventListener('click', () => {
            const details = document.getElementById(button.getAttribute('aria-controls'));
            const expand = button.getAttribute('aria-expanded') !== 'true';
            details.hidden = !expand;
            button.setAttribute('aria-expanded', String(expand));
            button.querySelector('span').textContent = expand ? '−' : '+';
            button.setAttribute('aria-label', button.getAttribute('aria-label').replace(
                /^(Expand|Collapse)/, expand ? 'Collapse' : 'Expand'));
        });
    });
});
