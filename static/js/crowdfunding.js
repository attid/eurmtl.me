/* Crowdfunding: factory page (inline create form, campaign cards) and campaign page.
   Every form with data-cf-prepare posts to that URL and shows the result in the
   panel named by data-cf-panel; [data-cf-status] inside the panel gets the flow status. */
(function () {
    'use strict';
    const root = document.getElementById('cf');
    if (!root) return;
    const CONTEXT = JSON.parse(root.dataset.context || '{}');
    const LIMITS = CONTEXT.limits || {};
    const $ = (id) => document.getElementById(id);

    const myAddress = () => CONTEXT.prefillUser || CONTEXT.detectedAddress || '';

    function showError(target, message) {
        const box = typeof target === 'string' ? $(target) : target;
        if (!box) return;
        box.textContent = message;
        box.hidden = false;
    }

    function relativeTime(timestamp) {
        const diff = timestamp * 1000 - Date.now();
        const past = diff < 0;
        const abs = Math.abs(diff);
        let text;
        if (abs < 3600000) text = `${Math.round(abs / 60000)} min`;
        else if (abs < 2 * 86400000) text = `${Math.round(abs / 3600000)} hours`;
        else text = `${Math.round(abs / 86400000)} days`;
        return past ? `Ended ${text} ago` : `${text} left`;
    }

    root.querySelectorAll('[data-cf-time]').forEach((element) => {
        element.title = element.dataset.cfTimeExact || '';
        element.textContent = relativeTime(Number(element.dataset.cfTime));
    });

    function setDeadlineDays(days) {
        const input = $('cf-deadline');
        if (!input) return;
        const now = Date.now();
        const min = Number(LIMITS.min_duration || 0) * 1000;
        const max = Number(LIMITS.max_duration || 0) * 1000;
        let at = now + days * 86400000;
        if (max) at = Math.min(at, now + max);
        at = Math.max(at, now + min);
        input.value = new Date(at).toISOString().slice(0, 16);
    }

    function byteCount(input, counter) {
        const max = Number(counter.dataset.cfMax || 0);
        const size = new TextEncoder().encode(input.value).length;
        counter.textContent = `${size} / ${max} bytes`;
        counter.classList.toggle('text-danger', size > max);
    }

    function updateExplanation() {
        const over = $('cf-oversubscription');
        const force = $('cf-force-payout');
        const box = $('cf-explanation');
        if (!over || !force || !box) return;
        box.textContent = (over.checked
            ? 'Investments continue above the target. '
            : 'Investments stop at the target. ') + (force.checked
            ? 'All funds go to the beneficiary regardless of the result.'
            : 'If the target is not reached, investors can claim refunds.');
    }

    function pollFlow(requestId, panel, onSubmitted) {
        fetch(`/contracts/flow/${requestId}/status`)
            .then((response) => (response.ok ? response.json() : null))
            .then((data) => {
                if (!data) return;
                const status = panel.querySelector('[data-cf-status]');
                const flow = data.flow;
                if (flow.status === 'submitted') {
                    if (status) status.textContent = `Submitted: ${flow.tx_hash}`;
                    if (onSubmitted) onSubmitted(flow);
                    return;
                }
                if (flow.status === 'failed') {
                    if (status) status.textContent = flow.error_message || 'Transaction failed';
                    return;
                }
                window.setTimeout(() => pollFlow(requestId, panel, onSubmitted), 2000);
            });
    }

    function showPrepared(panel, payload, onSubmitted) {
        panel.hidden = false;
        panel.dataset.requestId = payload.request_id || '';
        const status = panel.querySelector('[data-cf-status]');
        if (status) status.textContent = 'Transaction prepared. Sign it in your Stellar wallet.';
        const signLink = panel.querySelector('[data-cf-sign-link]');
        if (signLink) {
            signLink.href = payload.uri || '#';
            signLink.hidden = !payload.uri;
        }
        const qr = panel.querySelector('[data-cf-qr]');
        if (qr) {
            qr.src = payload.qr_url || '';
            qr.hidden = !payload.qr_url;
        }
        const generate = panel.querySelector('[data-cf-mmwb]');
        const open = panel.querySelector('[data-cf-mmwb-open]');
        if (generate) generate.hidden = false;
        if (open) open.hidden = true;
        const investors = panel.querySelector('[data-cf-investors]');
        if (investors) {
            investors.innerHTML = payload.investors
                ? `<div>Deposits of chunk ${payload.chunk} go back to <b>${payload.investors.length}</b> investor(s):</div>
                   <ul class="mb-0 mt-1 cf-address">${payload.investors.map((address) => `<li><code>${address}</code></li>`).join('')}</ul>`
                : '';
            investors.hidden = !payload.investors;
        }
        panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        if (payload.request_id) pollFlow(payload.request_id, panel, onSubmitted);
    }

    function prepare(form) {
        const errorBox = form.dataset.cfError ? $(form.dataset.cfError) : null;
        const panel = $(form.dataset.cfPanel);
        if (errorBox) errorBox.hidden = true;
        if (panel) panel.hidden = true;
        const button = form.querySelector('[type="submit"]');
        const label = button.textContent;
        button.disabled = true;
        button.textContent = 'Preparing…';
        fetch(form.dataset.cfPrepare, { method: 'POST', body: new FormData(form) })
            .then(async (response) => {
                const payload = await response.json();
                if (!response.ok || !payload.ok) throw new Error(payload.error || 'Could not prepare transaction');
                showPrepared(panel, payload, (flow) => {
                    if (form.dataset.cfSubmitted) window.location.href = form.dataset.cfSubmitted.replace('__id__', encodeURIComponent(flow.contract_id || ''));
                    else if (form.dataset.cfReload) window.setTimeout(() => window.location.reload(), 1500);
                });
            })
            .catch((exc) => showError(errorBox, exc.message))
            .finally(() => {
                button.disabled = false;
                button.textContent = label;
            });
    }

    root.addEventListener('submit', (event) => {
        const form = event.target.closest('form[data-cf-prepare]');
        if (!form) return;
        event.preventDefault();
        prepare(form);
    });

    root.addEventListener('click', (event) => {
        const fill = event.target.closest('[data-cf-fill]');
        if (fill) {
            const input = $(fill.dataset.cfFill);
            const address = myAddress();
            if (input && address) input.value = address;
            else showError(fill.dataset.cfError || fill.closest('form')?.dataset.cfError, 'Could not fill your address automatically.');
            return;
        }
        const copy = event.target.closest('[data-cf-copy]');
        if (copy) {
            navigator.clipboard?.writeText(copy.dataset.cfCopy);
            copy.classList.add('btn-success');
            window.setTimeout(() => copy.classList.remove('btn-success'), 800);
            return;
        }
        const toggle = event.target.closest('[data-cf-toggle]');
        if (toggle) {
            const element = $(toggle.dataset.cfToggle);
            if (!element) return;
            element.hidden = !element.hidden;
            toggle.setAttribute('aria-expanded', String(!element.hidden));
            const label = element.hidden ? toggle.dataset.labelShow : toggle.dataset.labelHide;
            if (label !== undefined && label !== null) toggle.textContent = label;
            if (!element.hidden) element.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            return;
        }
        const same = event.target.closest('[data-cf-same]');
        if (same) {
            const source = $(same.dataset.cfSame);
            const target = same.closest('.cf-field')?.querySelector('input');
            if (source && target && source.value.trim()) target.value = source.value.trim();
            else showError(same.closest('form')?.dataset.cfError, 'Enter the creator address first.');
            return;
        }
        const days = event.target.closest('[data-cf-days]');
        if (days) {
            setDeadlineDays(Number(days.dataset.cfDays));
            return;
        }
        const max = event.target.closest('[data-cf-max]');
        if (max) {
            const input = $(max.dataset.cfMax);
            if (input) {
                input.value = max.dataset.cfMaxValue || '';
                input.dispatchEvent(new Event('input'));
            }
            return;
        }
        const check = event.target.closest('[data-cf-check]');
        if (check) {
            const input = $(check.dataset.cfCheck);
            if (input && input.value.trim()) window.location.href = `?investor=${encodeURIComponent(input.value.trim())}`;
            return;
        }
        const cancel = event.target.closest('[data-cf-cancel]');
        if (cancel) {
            const panel = cancel.closest('[data-cf-panel]');
            if (panel) panel.hidden = true;
            return;
        }
        const mmwb = event.target.closest('[data-cf-mmwb]');
        if (mmwb) {
            const panel = mmwb.closest('[data-cf-panel]');
            const open = panel?.querySelector('[data-cf-mmwb-open]');
            if (!panel || !panel.dataset.requestId) return;
            mmwb.disabled = true;
            fetch(`/contracts/flow/${panel.dataset.requestId}/mmwb`, { method: 'POST' })
                .then(async (response) => {
                    const data = await response.json();
                    if (!response.ok || !data.ok) throw new Error(data.error || 'Failed to generate MMWB button');
                    open.href = data.url;
                    mmwb.hidden = true;
                    open.hidden = false;
                })
                .catch((exc) => showError(panel.querySelector('[data-cf-status]'), exc.message))
                .finally(() => { mmwb.disabled = false; });
        }
    });

    root.querySelectorAll('[data-cf-count]').forEach((input) => {
        const counter = $(input.dataset.cfCount);
        const update = () => byteCount(input, counter);
        input.addEventListener('input', update);
        update();
    });
    ['cf-oversubscription', 'cf-force-payout'].forEach((id) => {
        const box = $(id);
        if (box) box.addEventListener('change', updateExplanation);
    });
    updateExplanation();
})();
