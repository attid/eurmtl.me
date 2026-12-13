const LabSettings = (() => {
    const titles = {
        change_trust: 'Change Trust',
        manage_data: 'Manage Data',
        set_options: 'Set Options',
        set_options_signer: 'Set Signer',
        set_trust_line_flags: 'Trustline Flags',
        bump_sequence: 'Bump Sequence'
    };
    const field = (block, key) => block.find('[data-type="' + key + '"]');
    const source = () => generateAccountSelector('sourceAccount', 'Source account', '', 'Leave empty to use the transaction source.');
    const inherited = () => $('[data-type="publicKey"]').val() || 'Transaction source';
    const mode = block => block.find('[data-setting][aria-pressed=true]').attr('data-setting');
    const levels = ['low', 'medium', 'high'];

    function modes(options) {
        return `<div class="d-flex flex-wrap gap-2 mb-3">${Object.entries(options).map(([key, title]) =>
            `<button type="button" data-setting="${key}" class="btn px-2 flex-fill">${title}</button>`
        ).join('')}</div>`;
    }

    function options() {
        return `
            <div class="row">
                <div class="col-md-6">${generateInput('master', 'Master weight', 'int_null')}</div>
                <div class="col-md-6">${generateInput('home', 'Home domain', 'text_null')}</div>
            </div>
            ${modes({same: 'Same threshold', separate: 'Individual thresholds'})}
            <div data-panel="same">${generateInput('threshold', 'Threshold for all operations', 'int_null')}</div>
            <div class="row g-2" data-panel="separate">
                ${levels.map(key => `<div class="col-4">${generateInput(key, key[0].toUpperCase() + key.slice(1), 'int_null')}</div>`).join('')}
            </div>
            <div class="form-text mb-3">Blank fields stay unchanged. Zero sets the weight or threshold to 0.</div>
            <div class="bg-yellow-lt p-2 rounded mb-3">Check signer weights before changing thresholds. You could lose access to this account.</div>`;
    }

    function flags() {
        const names = {1: 'Authorized', 2: 'Maintain liabilities', 4: 'Clawback enabled'};
        return generateAccountSelector('trustor', 'Trustline holder') + generateAssetSelector() +
            Object.entries(names).map(([bit, name]) => `
                <label class="row align-items-center g-2 mb-3">
                    <span class="col-sm-5">${name}</span>
                    <span class="col-sm-7"><select class="form-select" data-bit="${bit}" data-type="flag${bit}">
                        <option value="">Unchanged</option>
                        ${bit === '4' ? '' : '<option value="set">Set</option>'}
                        <option value="clear">Clear</option>
                    </select></span>
                </label>`).join('');
    }

    function fields(type, id) {
        switch (type) {
            case 'change_trust':
                return generateAssetSelector() + modes({max: 'Unlimited', custom: 'Custom limit', remove: 'Remove trustline'}) +
                    `<div data-panel="custom">${generateInput('limit', 'Trust limit', 'float_null')}</div>`;
            case 'manage_data':
                return modes({write: 'Set value', remove: 'Delete entry'}) + `
                    <div class="row mb-3">
                        <label class="form-label" for="name-${id}">Entry name</label>
                        <div class="input-group">
                            <input id="name-${id}" class="form-control" data-type="data_name" data-validation="text" maxlength="64">
                            <button type="button" class="btn btn-outline-primary" onclick="fetchDataEntry(this)">Find entry</button>
                        </div>
                    </div>
                    <div data-panel="write">
                        <label class="form-label d-block mb-3">Value
                            <input class="form-control mt-2" data-type="data_value" data-validation="text_null" maxlength="64">
                        </label>
                    </div>`;
            case 'set_options':
                return options();
            case 'set_options_signer':
                return modes({edit: 'Add / update signer', remove: 'Remove signer'}) +
                    generateAccountSelector('signerAccount', 'Signer public key (Ed25519)') +
                    `<div data-panel="edit">${generateInput('weight', 'Signer weight', 'int_null')}</div>`;
            case 'set_trust_line_flags':
                return flags();
            case 'bump_sequence':
                return `<div class="row">
                    <div class="col-md-6 mb-3">
                        <div class="form-label">Current sequence</div>
                        <div class="input-group">
                            <output class="form-control sequence-current" aria-live="polite">—</output>
                            <button type="button" class="btn btn-outline-primary load-sequence">Load</button>
                        </div>
                    </div>
                    <div class="col-md-6">${generateInput('bump_to', 'New sequence', 'int')}</div>
                </div>
                <div class="sequence-delta text-muted" aria-live="polite"></div>`;
        }
    }

    function card(type) {
        const id = getBlockCounter();
        const sourceFirst = type === 'manage_data' || type === 'bump_sequence';
        return `<div class="card mb-3">
            <div class="card-body gather-block lab-settings" data-index="${id}" data-type="${type}">
                ${generateCardHeader(titles[type], id)}
                ${sourceFirst ? source() : ''}
                ${fields(type, id)}
                ${sourceFirst ? '' : source()}
            </div></div>`;
    }

    function switchMode(block, next) {
        block.find('[data-setting]').each(function() {
            const active = this.dataset.setting === next;
            $(this).toggleClass('btn-primary', active).toggleClass('btn-outline-secondary', !active)
                .attr('aria-pressed', String(active));
        });
        block.find('[data-panel]').each(function() {
            const hidden = this.dataset.panel !== next;
            $(this).prop('hidden', hidden).find('input').prop('disabled', hidden);
        });
    }

    function restore(card, original, attrs) {
        const block = card.find('.lab-settings');
        field(block, 'sourceAccount').attr('placeholder', inherited());
        if (original) {
            switchMode(block, mode(original));
            return;
        }
        let action = block.find('[data-setting]').first().attr('data-setting');
        if (attrs) {
            switch (block.data('type')) {
                case 'change_trust':
                    if (attrs.limit && attrs.limit !== '922337203685.4775807') {
                        action = Number(attrs.limit) === 0 ? 'remove' : 'custom';
                    }
                    if (action !== 'custom') field(block, 'limit').val('');
                    break;
                case 'manage_data':
                    if (!attrs.dataValue) action = 'remove';
                    break;
                case 'set_options_signer':
                    if (Number(attrs.weight) === 0) {
                        action = 'remove';
                        field(block, 'weight').val('');
                    }
                    break;
                case 'set_options': {
                    const values = String(attrs.threshold ?? '').split('/');
                    if (values.length === 3) {
                        action = 'separate';
                        field(block, 'threshold').val('');
                        levels.forEach((key, i) => field(block, key).val(values[i]));
                    }
                    break;
                }
                case 'set_trust_line_flags':
                    block.find('[data-bit]').each(function() {
                        const bit = Number(this.dataset.bit);
                        this.value = attrs.clearFlags & bit ? 'clear' : attrs.setFlags & bit ? 'set' : '';
                    });
                    break;
            }
        }
        switchMode(block, action);
    }

    function collect(block, data) {
        const action = mode(block);
        switch (data.type) {
            case 'change_trust':
                if (action === 'custom' && !(Number(data.limit) > 0)) throw new Error('Enter a positive trust limit or choose Remove trustline.');
                if (action !== 'custom') data.limit = action === 'remove' ? '0' : '';
                break;
            case 'manage_data':
                if (action === 'remove') data.data_value = '';
                else if (!data.data_value) throw new Error('Enter a value or choose Delete entry.');
                break;
            case 'set_options_signer':
                if (action === 'remove') data.weight = '0';
                else if (!(Number(data.weight) > 0)) throw new Error('Enter a positive weight or choose Remove signer.');
                break;
            case 'set_options':
                if (action === 'separate') {
                    const values = levels.map(key => data[key]);
                    data.threshold = values.some(Boolean) ? values.join('/') : '';
                    levels.forEach(key => delete data[key]);
                }
                break;
            case 'set_trust_line_flags': {
                let set = 0, clear = 0;
                block.find('[data-bit]').each(function() {
                    if (this.value === 'set') set |= Number(this.dataset.bit);
                    if (this.value === 'clear') clear |= Number(this.dataset.bit);
                });
                data.setFlags = set ? String(set) : '';
                data.clearFlags = clear ? String(clear) : '';
                break;
            }
        }
    }

    function delta(block) {
        const current = block.find('.sequence-current').text();
        const target = field(block, 'bump_to').val();
        const output = block.find('.sequence-delta').empty();
        if (/^\d+$/.test(current) && /^\d+$/.test(target)) {
            const diff = BigInt(target) - BigInt(current);
            output.text('Difference from current sequence: ' + (diff > 0n ? '+' : '') + diff);
        }
    }

    $(document).on('click', '.lab-settings [data-setting]', function() {
        switchMode($(this).closest('.lab-settings'), this.dataset.setting);
    }).on('input change', '.lab-settings [data-type="bump_to"]', function() {
        delta($(this).closest('.lab-settings'));
    }).on('input change', '[data-type="publicKey"], .lab-settings [data-type="sourceAccount"]', function() {
        const blocks = this.dataset.type === 'publicKey' ? $('.lab-settings') : $(this).closest('.lab-settings');
        field(blocks, 'sourceAccount').attr('placeholder', inherited());
        blocks.find('.sequence-current').text('—');
        blocks.find('.sequence-delta').empty();
        blocks.find('.dropdown-menu').remove();
    }).on('click', '.lab-settings .load-sequence', async function() {
        const block = $(this).closest('.lab-settings');
        const key = getSourceKey(this);
        if (!key) return;
        const output = block.find('.sequence-current').text('…');
        block.find('.sequence-delta').empty();
        try {
            const result = await $.ajax({url: '/lab/sequence/' + key, cache: false});
            if (key !== getSourceKey(this)) return;
            // The transaction form requests the next sequence, not the current one.
            output.text(result.sequence === '0' ? 'Unavailable' : String(BigInt(result.sequence) - 1n));
            delta(block);
        } catch {
            if (key === getSourceKey(this)) output.text('Unavailable');
        }
    });

    return {card, restore, collect};
})();
