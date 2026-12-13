const LabPools = (() => {
    const titles = {
        liquidity_pool_deposit: 'Pool deposit',
        liquidity_pool_withdraw: 'Pool withdrawal',
        liquidity_pool_trustline: 'Pool trustline'
    };
    const assetsById = new Map();
    const field = (block, name) => block.find('input[data-type="' + name + '"]');
    const mode = block => block.find('[data-pool-mode][aria-pressed=true]').attr('data-pool-mode');
    const boundaries = type => type === 'liquidity_pool_deposit'
        ? ['min_price', 'max_price'] : ['min_amount_a', 'min_amount_b'];

    function controls(options) {
        return `<div class="d-flex flex-wrap gap-2 mb-3">${Object.entries(options).map(([key, label]) =>
            `<button type="button" class="btn flex-fill px-2" data-pool-mode="${key}">${label}</button>`
        ).join('')}</div>`;
    }

    function fields(type) {
        if (type === 'liquidity_pool_trustline') {
            return controls({max: 'Unlimited', manual: 'Custom limit', remove: 'Remove trustline'}) +
                `<div class="pool-manual">${generateInput('limit', 'Pool share limit', 'float')}</div>`;
        }
        const deposit = type === 'liquidity_pool_deposit';
        const [lower, upper] = boundaries(type);
        return (deposit ? labPair(
            generateInput('max_amount_a', 'Maximum A', 'float'),
            generateInput('max_amount_b', 'Maximum B', 'float')
        ) : generateInput('amount', 'Pool shares to withdraw', 'float')) +
            controls({auto: deposit ? 'Auto range · ±5%' : 'Auto minimums · −5%', manual: 'Custom limits'}) +
            `<div class="pool-manual">
                ${labPair(generateInput(lower, deposit ? 'Minimum price' : 'Minimum A', 'float_null'),
                    generateInput(upper, deposit ? 'Maximum price' : 'Minimum B', 'float_null'))}
                <div class="form-text mb-3">Blank or zero uses the automatic limit for that field.</div>
            </div>
            <div class="pool-auto text-muted mb-3">${deposit
                ? 'Price range is calculated from the pool reserves when you build XDR.'
                : 'Minimums are 95% of your share of each reserve when you build XDR.'}</div>`;
    }

    function card(type) {
        const id = getBlockCounter();
        return `<div class="card mb-3">
            <div class="card-body gather-block lab-pool" data-type="${type}" data-index="${id}">
                ${generateCardHeader(titles[type], id)}
                ${generatePoolSelector('liquidity_pool_id', 'Liquidity pool')}
                <div class="pool-assets text-primary text-break mb-3" aria-live="polite"></div>
                ${fields(type)}
                ${labSource()}
            </div></div>`;
    }

    function choose(block, next) {
        block.find('[data-pool-mode]').each(function() {
            const active = this.dataset.poolMode === next;
            $(this).toggleClass('btn-primary', active).toggleClass('btn-outline-secondary', !active)
                .attr('aria-pressed', String(active));
        });
        block.find('.pool-manual').prop('hidden', next !== 'manual').find('input').prop('disabled', next !== 'manual');
        block.find('.pool-auto').prop('hidden', next !== 'auto');
    }

    function labels(block, a, b) {
        const names = {
            max_amount_a: 'Maximum ' + a, max_amount_b: 'Maximum ' + b,
            min_amount_a: 'Minimum ' + a, min_amount_b: 'Minimum ' + b,
            min_price: 'Minimum price · ' + a + ' / ' + b,
            max_price: 'Maximum price · ' + a + ' / ' + b
        };
        for (const [key, label] of Object.entries(names)) {
            field(block, key).closest('.row').find('label').text(label);
        }
    }

    async function loadAssets(block) {
        const pool = field(block, 'liquidity_pool_id');
        const id = pool.val();
        const output = block.find('.pool-assets').empty().removeAttr('title');
        labels(block, 'A', 'B');
        if (!/^[a-f0-9]{64}$/i.test(id)) return;
        output.text('Loading pool assets…');
        // Only the immutable asset pair is shared between cards. Reserves are read at build time.
        if (!assetsById.has(id)) {
            assetsById.set(id, $.ajax({url: '/lab/pool_assets/' + id}));
        }
        try {
            const {assets} = await assetsById.get(id);
            if (pool.val() !== id) return;
            const [a, b] = assets.map(item => item === 'native' ? 'XLM' : item.split(':')[0]);
            output.text(a + ' / ' + b).attr('title', assets.join(' / '));
            labels(block, a, b);
        } catch {
            assetsById.delete(id);
            if (pool.val() === id) output.text('Pool assets unavailable.');
        }
    }

    function restore(card, original) {
        const block = card.find('.lab-pool');
        updateLabSource(block);
        let next = original && mode(original);
        if (!next && block.data('type') === 'liquidity_pool_trustline') {
            const limit = field(block, 'limit');
            next = !limit.val() || limit.val() === '922337203685.4775807' ? 'max'
                : Number(limit.val()) === 0 ? 'remove' : 'manual';
            if (next !== 'manual') limit.val('');
        }
        if (!next) {
            next = boundaries(block.data('type')).some(key => Number(field(block, key).val())) ? 'manual' : 'auto';
        }
        choose(block, next);
        loadAssets(block);
    }

    function collect(block, data) {
        const selected = mode(block);
        if (data.type === 'liquidity_pool_trustline') {
            if (selected === 'manual' && !(Number(data.limit) > 0)) throw new Error('Enter a positive limit or choose Remove trustline.');
            if (selected !== 'manual') data.limit = selected === 'remove' ? '0' : '';
        } else {
            for (const key of boundaries(data.type)) data[key] = data[key] || '0';
        }
    }

    $(document).on('click', '.lab-pool [data-pool-mode]', function() {
        choose($(this).closest('.lab-pool'), this.dataset.poolMode);
    }).on('input change', '.lab-pool [data-type="liquidity_pool_id"]', function() {
        loadAssets($(this).closest('.lab-pool'));
    });

    return {card, restore, collect};
})();
