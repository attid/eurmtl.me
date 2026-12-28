(() => {
    const byId = id => document.getElementById(id);
    const review = byId('sign-review');
    const input = byId('xdr');
    const run = byId('analyze');
    const list = byId('operation-list');
    const feedback = byId('analysis-feedback');
    const published = review.querySelector('.analysis-panel').hidden;
    const member = review.dataset.member === '1';
    let snapshot = null;
    let xdr, tx, mode = 'Decoded';

    function node(tag, text, css = '') {
        const el = document.createElement(tag);
        el.className = css;
        el.textContent = text;
        return el;
    }

    function account(id) {
        const link = node('a', id.slice(0, 6) + '…' + id.slice(-6), 'font-monospace');
        link.href = 'https://viewer.eurmtl.me/account/' + encodeURIComponent(id);
        link.title = id;
        link.target = '_blank';
        return link;
    }

    function asset(value) {
        if (!value?.code) return String(value);
        const link = node('a', value.code);
        link.title = value.issuer || 'Native XLM';
        link.href = 'https://viewer.eurmtl.me/asset/' + encodeURIComponent(
            value.issuer ? value.code + '-' + value.issuer : value.code);
        link.target = '_blank';
        return link;
    }

    // У memo типа hash и return значение — бинарные 32 байта: показываем hex, а не «текст» из них.
    function memoText(memo) {
        const value = memo?.value;
        if (value == null) return '—';
        if (memo.type === 'text' || memo.type === 'id') {
            return typeof value === 'string' ? value : new TextDecoder().decode(value);
        }
        return Array.from(value, b => b.toString(16).padStart(2, '0')).join('');
    }

    function field(label, value) {
        const group = node('div', '');
        const dd = node('dd', '');
        dd.append(value);
        group.append(node('dt', label), dd);
        byId('transaction-meta').append(group);
    }

    function renderMeta() {
        byId('transaction-meta').replaceChildren();
        field('Source', account(tx.source));
        field('Memo', memoText(tx.memo));
        field('Sequence', tx.sequence);
        field('Fee', tx.fee + ' stroops');
        const until = Number(tx.timeBounds?.maxTime);
        if (until) {
            const expired = !published && until * 1000 < Date.now();
            field(published ? 'Max time' : expired ? 'Expired' : 'Valid until', node('span',
                new Date(until * 1000).toUTCString(), expired ? 'text-danger' : ''));
        }
    }

    function dataName(index) {
        // op.name из бандла обрезан до ASCII (старший бит потерян): берём байты XDR и декодируем UTF-8.
        try {
            const env = tx.toEnvelope();
            const ops = env.v1 ? env.v1().tx().operations() : env.feeBump().tx().innerTx().v1().tx().operations();
            return new TextDecoder().decode(ops[index].body().manageDataOp().dataName());
        } catch (e) {
            return null;
        }
    }

    function dataValue(op) {
        return op.value == null ? null : new TextDecoder().decode(op.value);
    }

    // Копия операции для JSON: имя и значение manageData — строки UTF-8 вместо
    // обрезанного до ASCII op.name и массива байтов Buffer.
    function plainOperation(op, index) {
        const copy = { ...op };
        if (op.type === 'manageData') {
            copy.name = (index == null ? null : dataName(index)) ?? op.name;
            copy.value = dataValue(op);
        }
        return copy;
    }

    function operationValue(op, index) {
        const value = node('div', '', 'op-value');
        switch (op.type) {
            case 'payment':
                value.append(op.amount + ' ', asset(op.asset), ' → ', account(op.destination));
                break;
            case 'changeTrust':
                value.append(op.limit === '0' ? 'Закрыть линию ' : 'Линия доверия ', asset(op.line));
                if (op.line.issuer) value.append(' · ', account(op.line.issuer));
                value.append(' · limit ' + op.limit);
                break;
            case 'manageData': {
                const name = (index == null ? null : dataName(index)) ?? op.name;
                value.append(name + ' = ' + (op.value == null ? 'Удалить' : dataValue(op)));
                if (/^ipfshash(-|$)/.test(name) && op.value) {
                    const link = node('a', 'IPFS ↗');
                    const cid = dataValue(op).replace(/^ipfs:\/\//, '').split('/')[0];
                    link.href = '/ipfs/' + encodeURIComponent(cid);
                    value.append(' · ', link);
                }
                break;
            }
            case 'manageSellOffer':
            case 'createPassiveSellOffer':
            case 'manageBuyOffer':
                if (op.offerId) value.append('Оффер #' + op.offerId + ' · ');
                if (op.type === 'manageBuyOffer') {
                    value.append('Купить ' + op.buyAmount + ' ', asset(op.buying), ' × ' + op.price + ' ', asset(op.selling));
                } else {
                    value.append('Продать ' + op.amount + ' ', asset(op.selling), ' × ' + op.price + ' ', asset(op.buying));
                }
                break;
            default:
                value.append(node('pre', JSON.stringify(plainOperation(op, index), null, 2)));
        }
        return value;
    }

    function renderOperations() {
        list.replaceChildren();
        byId('operation-count').textContent = 'Operations · ' + tx.operations.length;
        let lastSource;
        tx.operations.forEach((op, index) => {
            const source = op.source || tx.source;
            if (source !== lastSource) {
                const header = node('div', '', 'op-source review-head');
                const label = node('span', 'Source · ');
                label.append(account(source));
                header.append(label);
                const free = snapshot?.accounts[source]?.available_xlm;
                if (free != null) header.append('Свободно ' + free + ' XLM · на момент проверки');
                list.append(header);
                lastSource = source;
            }
            const row = node('div', '', 'op-entry');
            row.id = 'operation-' + index;
            const content = node('div', '');
            const details = node('details', '');
            details.append(node('summary', op.type), node('pre', JSON.stringify(plainOperation(op, index), null, 2)));
            const value = operationValue(op, index);
            content.append(value.querySelector('pre') ? node('strong', op.type) : details, value);
            for (const issue of snapshot?.issues || []) {
                if (issue.operation !== index) continue;
                if (issue.level === 'error') row.classList.add('has-error');
                content.append(issueText(issue));
            }
            row.append(node('span', '#' + index, 'text-secondary small'), content);
            list.append(row);
        });
    }

    function issueText(issue) {
        const text = issue.code === 'insufficient_balance'
            ? 'Недостаточно ' + issue.asset + ' · доступно ' + issue.available + ' из ' + issue.required
            : issue.message;
        return node('div', text, issue.level === 'error' ? 'text-danger' : 'text-warning');
    }

    function updateSnapshot(data) {
        snapshot = data;
        renderAnalysis();
        renderOperations();
        if (mode === 'Text') show(mode);
    }

    function renderAnalysis() {
        const issues = byId('analysis-issues');
        issues.replaceChildren();
        const checked = byId('checked-at');
        checked.textContent = 'Not checked yet · balances and sequence require a manual check';
        run.textContent = snapshot ? 'Refresh analysis' : 'Run analysis';
        byId('analysis-login').hidden = !snapshot || member;
        run.hidden = !!snapshot && !member;
        if (!snapshot) return;
        const time = new Date(snapshot.analyzed_at);
        const minutes = Math.max(0, Math.floor((Date.now() - time) / 60000));
        const age = minutes < 1 ? 'Just now' : minutes < 60 ? minutes + ' min ago' : Math.floor(minutes / 60) + ' h ago';
        checked.textContent = age + ' · ' + time.toUTCString();
        if (minutes >= 60) {
            issues.append(node('div', 'Данные старше часа. Балансы могли измениться.', 'text-warning'));
        }
        if (!snapshot.issues.length) issues.append(node('div', 'При проверке ошибок не найдено', 'text-success'));
        for (const issue of snapshot.issues) {
            const message = issueText(issue);
            if (issue.operation != null) {
                const jump = node('a', '#' + issue.operation + ' ↗ ');
                jump.href = '#operation-' + issue.operation;
                jump.onclick = () => show('Decoded');
                message.prepend(jump);
            }
            for (const hash of issue.hashes || []) {
                const link = node('a', ' ' + hash.slice(0, 8) + '…');
                link.href = '/sign_tools/' + hash;
                message.append(link);
            }
            issues.append(message);
        }
    }

    function show(view) {
        mode = view;
        const text = byId('review-text');
        const json = byId('review-json');
        list.hidden = mode !== 'Decoded';
        text.hidden = mode !== 'Text' && mode !== 'XDR';
        json.hidden = mode !== 'JSON';
        for (const btn of byId('review-modes').children) {
            btn.setAttribute('aria-pressed', String(btn.dataset.view === mode));
            if (mode === 'JSON' && btn.dataset.view === mode) {
                btn.dataset.mode = 'json';
                json.replaceChildren();
                toggleXdrDecode({ button: btn, responseCard: json, responseDiv: json,
                    getXdr: () => xdr, decodeText: () => '', labels: {text:'JSON', json:'JSON'} });
            }
        }
        if (mode === 'XDR') text.textContent = xdr;
        if (mode === 'Text') {
            text.textContent = snapshot?.text || tx.operations.map((op, index) =>
                '#' + index + ' ' + op.type + ' · ' + (op.source || tx.source) + '\n' +
                operationValue(op, index).textContent).join('\n\n');
        }
    }

    function preview() {
        xdr = (input ? input.value : byId('defXdrDiv').textContent).trim();
        review.hidden = true;
        feedback.textContent = byId('preview-error').textContent = '';
        if (input) snapshot = null;
        if (!xdr) return;
        try {
            const envelope = StellarSdk.TransactionBuilder.fromXDR(xdr, StellarSdk.Networks.PUBLIC);
            tx = envelope.innerTransaction || envelope;
            renderMeta();
            renderAnalysis();
            renderOperations();
            show('Decoded');
            review.hidden = false;
        } catch (error) {
            byId('preview-error').textContent = 'Could not display XDR · ' + error.message;
        }
    }

    run.onclick = async () => {
        const requested = xdr;
        run.disabled = true;
        feedback.textContent = 'Checking Horizon…';
        try {
            const response = await fetch(review.dataset.url, {
                method: 'POST', headers: {'Content-Type':'application/json'},
                body: JSON.stringify(input ? {xdr} : {})
            });
            const data = await response.json();
            if (requested !== xdr) return;
            if (!response.ok) {
                if (response.status === 401) {
                    updateSnapshot(data.snapshot);
                    byId('analysis-login').hidden = false;
                    feedback.textContent = '';
                    return;
                }
                feedback.textContent = data.error;
                return;
            }
            updateSnapshot(data);
            feedback.textContent = '';
        } catch {
            if (requested === xdr) feedback.textContent = 'Analysis unavailable. Try again later.';
        } finally {
            run.disabled = false;
        }
    };
    for (const btn of byId('review-modes').children) btn.onclick = () => show(btn.dataset.view);
    input?.addEventListener('input', preview);
    preview();
    if (!published && !input && !review.hidden) {
        run.disabled = true;
        fetch(review.dataset.url, { cache: 'no-store' })
            .then(response => {
                if (!response.ok) throw new Error();
                return response.json();
            })
            .then(updateSnapshot)
            .catch(() => { feedback.textContent = 'Could not load saved analysis.'; })
            .finally(() => { run.disabled = false; });
    }
})();
