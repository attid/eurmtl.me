const LabPayments = (() => {
    const titles = {
        payment: 'Payment',
        trust_payment: 'Payment with Trust',
        create_account: 'Create account',
        create_claimable_balance: 'Create claimable balance',
        claim_claimable_balance: 'Claim balance'
    };
    const field = (block, name) => block.find('[data-type="' + name + '"]');
    const transactionSource = () => $('[data-type="publicKey"]').val() || 'Transaction source';
    const iso = date => date.toISOString().replace(/\.\d{3}Z$/, 'Z');

    function claimant(index) {
        const second = index === 2;
        const prefix = 'claimant_' + index;
        const uid = get_uid();
        return `
            <section class="claimant border rounded p-3 mb-3" ${second ? 'hidden' : ''}>
                <div class="d-flex align-items-center justify-content-between mb-2">
                    <strong>Claimant ${index}</strong>
                    ${second ? '<button type="button" class="btn btn-sm btn-outline-danger remove-claimant">Remove</button>' : ''}
                </div>
                ${generateAccountSelector(prefix + '_destination', 'Account', '', '', second ? 'account_null' : 'account')}
                <div class="row g-2">
                    <div class="col-md">
                        <label class="form-label" for="condition-${uid}">Can claim</label>
                        <select id="condition-${uid}" class="form-select" data-type="${prefix}_predicate_type" data-validation="text">
                            <option value="unconditional">Any time</option>
                            <option value="abs_before">Before a date</option>
                            <option value="abs_after">From a date</option>
                            <option value="rel_before">Within a period</option>
                            <option value="rel_after">After a period</option>
                        </select>
                    </div>
                    <div class="col-md claim-time" hidden>
                        <label class="form-label" for="time-${uid}"></label>
                        <div class="input-group">
                            <input class="form-control" id="time-${uid}" data-type="${prefix}_predicate_value" data-validation="text_null">
                            <button type="button" class="btn btn-outline-secondary claim-now">Now</button>
                        </div>
                    </div>
                </div>
            </section>`;
    }

    function showTime(section) {
        const condition = section.find('select').val();
        const relative = condition.startsWith('rel');
        const time = section.find('.claim-time');
        time.prop('hidden', condition === 'unconditional');
        time.find('label').text(relative ? 'Seconds since creation' : 'Date and time (UTC)');
        time.find('input').attr('placeholder', relative ? '3600' : '2027-01-01T12:00:00Z')
            .attr('inputmode', relative ? 'numeric' : 'text');
        time.find('button').prop('hidden', relative);
    }

    function fields(type) {
        const source = generateAccountSelector('sourceAccount', 'Source account', '', 'Leave empty to use the transaction source.');
        if (type === 'claim_claimable_balance') {
            return source + generateClaimableBalanceSelector('balanceId', 'Claimable balance ID') + `
                <div class="balance-summary text-primary text-break mb-2" aria-live="polite"></div>
                <div class="balance-options list-group" aria-live="polite"></div>`;
        }
        if (type === 'create_account') {
            return generateAccountSelector('destination', 'New account') +
                generateInput('startingBalance', 'Starting balance · XLM', 'float') + source;
        }
        const amount = `<div class="row">
            <div class="col-md-6">${generateAssetSelector()}</div>
            <div class="col-md-6">${generateInput('amount', 'Amount', 'float')}</div>
        </div>`;
        if (type === 'create_claimable_balance') {
            return amount + claimant(1) + claimant(2) + `
                <button type="button" class="btn btn-outline-primary add-claimant mb-3">+ Add second claimant</button>
                ${source}`;
        }
        const trust = type === 'trust_payment' ? `
            <div class="bg-blue-lt rounded p-3 mb-3">
                <strong>3 operations</strong>
                <div>1. Authorize trustline → 2. Send payment → 3. Remove authorization</div>
            </div>` : '';
        return generateAccountSelector('destination', 'Recipient') + amount + trust + source;
    }

    function card(type) {
        const id = getBlockCounter();
        return `<div class="card mb-3">
            <div class="card-body gather-block lab-payment" data-index="${id}" data-type="${type}">
                ${generateCardHeader(titles[type], id)}
                ${fields(type)}
            </div></div>`;
    }

    function updateAmount(block) {
        const asset = field(block, 'asset').val()?.split('-')[0];
        field(block, 'amount').closest('.row').find('label').text(asset ? 'Amount · ' + asset : 'Amount');
    }

    function toggleSecond(block, visible) {
        const section = block.find('.claimant').last();
        section.prop('hidden', !visible);
        block.find('.add-claimant').prop('hidden', visible);
        if (!visible) {
            section.find('input').val('');
            section.find('select').val('unconditional');
            showTime(section);
        }
    }

    function restore(card, claimants, original) {
        const block = card.find('.lab-payment');
        field(block, 'sourceAccount').attr('placeholder', transactionSource());
        updateAmount(block);
        if (original) block.find('.balance-summary').text(original.find('.balance-summary').text());
        if (block.data('type') !== 'create_claimable_balance') return;
        block.find('.claimant').each(function(index) {
            const section = $(this);
            const data = claimants?.[index];
            if (data) {
                const condition = data.predicate_type;
                const value = data.predicate_value;
                section.find('select').val(condition);
                field(section, 'claimant_' + (index + 1) + '_destination').val(data.destination);
                section.find('.claim-time input').val(condition.startsWith('abs') ? iso(new Date(value * 1000)) : value ?? '');
            }
            showTime(section);
        });
        toggleSecond(block, !!claimants?.[1] || !!original?.find('.add-claimant').prop('hidden'));
    }

    $(document).on('click', '.lab-payment .add-claimant, .lab-payment .remove-claimant', function() {
        toggleSecond($(this).closest('.lab-payment'), this.classList.contains('add-claimant'));
    }).on('change', '.lab-payment .claimant select', function() {
        const section = $(this).closest('.claimant');
        const input = section.find('.claim-time input');
        if (this.value === 'unconditional' || this.value.startsWith('rel') !== (input.attr('inputmode') === 'numeric')) {
            input.val('');
        }
        showTime(section);
    }).on('click', '.lab-payment .claim-now', function() {
        $(this).siblings('input').val(iso(new Date())).trigger('input');
    }).on('input change', '.lab-payment [data-type="asset"]', function() {
        updateAmount($(this).closest('.lab-payment'));
    }).on('input change', '.lab-payment [data-type="balanceId"]', function() {
        $(this).closest('.lab-payment').find('.balance-summary, .balance-options').empty();
    }).on('input change', '[data-type="publicKey"], .lab-payment [data-type="sourceAccount"]', function() {
        const blocks = this.dataset.type === 'publicKey' ? $('.lab-payment') : $(this).closest('.lab-payment');
        field(blocks, 'sourceAccount').attr('placeholder', transactionSource());
        blocks.find('.balance-options').empty();
    });

    async function findBalances(button) {
        const block = $(button).closest('.lab-payment');
        const key = getSourceKey(button);
        if (!key) return;
        const list = block.find('.balance-options').text('Loading balances…');
        try {
            const balances = await $.ajax({url: '/lab/claimable_balances/' + key + '?format=list', cache: false});
            if (key !== getSourceKey(button)) return;
            list.empty();
            if (!balances.length) list.text('No balances available to claim.');
            for (const {id, amount, asset} of balances) {
                const label = amount + ' ' + (asset === 'native' ? 'XLM' : asset.replace(':', ' · '));
                const option = $('<button type="button" class="list-group-item list-group-item-action text-start text-wrap text-break">');
                $('<strong>').text(label).appendTo(option);
                $('<div class="text-muted small">').text(id).appendTo(option);
                option.on('click', () => {
                    field(block, 'balanceId').val(id).trigger('input');
                    block.find('.balance-summary').text(label);
                    list.empty();
                }).appendTo(list);
            }
        } catch {
            list.text('Could not load balances. Try again.');
        }
    }

    return {card, restore, findBalances};
})();
