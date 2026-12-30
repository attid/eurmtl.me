for (const version of document.querySelectorAll('[data-version]')) {
    const copy = version.querySelector('[data-copy]');
    const status = version.querySelector('[role=status]');
    const original = version.querySelector('[data-original]');
    const toggle = version.querySelector('[data-switch]');
    if (toggle) {
        toggle.hidden = false;
        const buttons = toggle.querySelectorAll('button');
        buttons.forEach((button, index) => button.addEventListener('click', () => {
            for (const item of buttons) {
                item.classList.toggle('btn-primary', item === button);
                item.setAttribute('aria-pressed', String(item === button));
            }
            original.hidden = copy.hidden = index === 1;
            version.querySelector('[data-diff]').hidden = index === 0;
            status.textContent = '';
        }));
    }
    copy.hidden = false;
    copy.addEventListener('click', async () => {
        const body = original.querySelector('.version');
        try {
            if (window.ClipboardItem && navigator.clipboard?.write) {
                await navigator.clipboard.write([new ClipboardItem({
                    'text/html': new Blob([body.innerHTML], {type: 'text/html'}),
                    'text/plain': new Blob([body.innerText], {type: 'text/plain'})
                })]);
            } else {
                await navigator.clipboard.writeText(body.innerText);
            }
            status.textContent = '✓ Скопировано';
        } catch {
            window.getSelection().selectAllChildren(body);
            status.textContent = 'Скопируйте выделенный текст вручную';
        }
    });
}
