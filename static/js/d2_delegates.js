(() => {
    const form = document.getElementById('delegates');
    const boxes = [...form.querySelectorAll('[name=delegate]')];
    function warn(event) {
        event.preventDefault();
        event.returnValue = true;
    }
    function refresh() {
        const dirty = boxes.some(box => box.checked !== box.defaultChecked);
        for (const box of boxes) box.closest('label').classList.toggle('bg-blue-lt', box.checked);
        document.getElementById('selected').textContent = boxes.filter(box => box.checked).length;
        form.querySelector('[type=submit]').disabled = !dirty;
        form.querySelector('[type=reset]').hidden = !dirty;
        form.querySelector('[role=status]').textContent = dirty ? 'Есть несохранённые изменения' : '';
        if (dirty) window.addEventListener('beforeunload', warn);
        else window.removeEventListener('beforeunload', warn);
    }
    form.addEventListener('change', refresh);
    form.addEventListener('reset', () => setTimeout(refresh, 0));
    form.addEventListener('submit', () => window.removeEventListener('beforeunload', warn));
    window.addEventListener('pageshow', refresh);
    refresh();
})();
