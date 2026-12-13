const LabTrading = (() => {
    const titles = {buy: 'Buy', sell: 'Sell', sell_passive: 'Sell passive', swap: 'Swap', swap_strict_receive: 'Swap'};
    const field = (block, name) => block.find('input[data-type="' + name + '"]');
    const code = (block, name) => field(block, name).val().split('-')[0];
    const receive = block => block.data('type') === 'swap_strict_receive';
    const source = () => generateAccountSelector('sourceAccount', 'Source account', '', 'Leave empty to use the transaction source.');
    const transactionSource = () => $('[data-type="publicKey"]').val() || 'Transaction source';

    $(document).on('input change', '[data-type="publicKey"]', function() {
        $('.lab-trade input[data-type="sourceAccount"]').attr('placeholder', transactionSource());
        $('.lab-order .offer-list').empty();
    });
    const pair = (left, right) => `<div class="row">
        <div class="col-md-6">${left}</div><div class="col-md-6">${right}</div></div>`;

    function buttons(action, options, current) {
        return `<div class="d-flex flex-wrap gap-2 mb-3">${Object.entries(options).map(([key, label]) =>
            `<button type="button" class="btn px-2 flex-fill ${key === current ? 'btn-primary' : 'btn-outline-secondary'}"
                data-${action}="${key}" aria-pressed="${key === current}">${label}</button>`
        ).join('')}</div>`;
    }

    function select(block, action, value) {
        block.find('[data-' + action + ']').each(function() {
            const active = this.getAttribute('data-' + action) === value;
            $(this).toggleClass('btn-primary', active).toggleClass('btn-outline-secondary', !active)
                .attr('aria-pressed', String(active));
        });
    }

    function card(type) {
        const id = getBlockCounter();
        const swap = type.startsWith('swap');
        return `<div class="card mb-3">
            <div class="card-body gather-block lab-trade ${swap ? 'lab-swap' : 'lab-order'}" data-index="${id}" data-type="${type}">
                ${generateCardHeader(titles[type], id)}
                ${swap ? swapFields(type) : orderFields(type)}
            </div></div>`;
    }

    function orderFields(type) {
        const buy = type === 'buy';
        const passive = type === 'sell_passive';
        const uid = get_uid();
        const controls = passive ? '' : `
            ${buttons('mode', {new: 'New offer', edit: 'Edit offer', cancel: 'Cancel offer'}, 'new')}
            ${source()}
            <div class="offer-picker mb-3" hidden>
                <label class="form-label" for="offer-${uid}">Offer ID</label>
                <div class="input-group">
                    <input id="offer-${uid}" class="form-control" data-type="offer_id" data-validation="int" value="0">
                    <button type="button" class="btn btn-outline-primary load-offers">Find offers</button>
                </div>
                <div class="offer-list list-group mt-2" aria-live="polite"></div>
            </div>`;
        return controls + pair(
            generateAssetSelector(buy ? 'buying' : 'selling', buy ? 'Buy' : 'Sell'),
            generateInput('amount', 'Quantity', 'float')
        ) + pair(
            generateAssetSelector(buy ? 'selling' : 'buying', buy ? 'Pay with' : 'Receive'),
            generateInput('price', 'Price per unit', 'float')
        ) + '<div class="trade-total text-primary mb-3" aria-live="polite"></div>' + (passive ? source() : '');
    }

    function mode(block) {
        return block.find('[data-mode][aria-pressed=true]').attr('data-mode');
    }

    function setMode(block, next) {
        const id = field(block, 'offer_id');
        const amount = field(block, 'amount');
        if (next === 'new') {
            if (Number(id.val())) block.data('lastOffer', id.val());
            id.val('0');
        } else if (id.val() === '0') {
            id.val(block.data('lastOffer') || '');
        }
        if (next === 'cancel') {
            if (Number(amount.val())) block.data('quantity', amount.val());
            amount.val('0');
        } else if (mode(block) === 'cancel') {
            amount.val(block.data('quantity') || '');
        }
        amount.prop('readOnly', next === 'cancel');
        block.find('.offer-picker').prop('hidden', next === 'new');
        select(block, 'mode', next);
        total(block);
    }

    function total(block) {
        const buy = block.data('type') === 'buy';
        const unit = code(block, buy ? 'buying' : 'selling');
        const currency = code(block, buy ? 'selling' : 'buying');
        field(block, 'price').closest('.row').find('label').text('Price per ' + (unit || 'unit') + (currency ? ' in ' + currency : ''));
        const amount = field(block, 'amount').val().replace(',', '.');
        const price = field(block, 'price').val().replace(',', '.');
        const output = block.find('.trade-total');
        if (mode(block) === 'cancel') {
            output.text('Cancel offer ' + field(block, 'offer_id').val() + ' · Quantity will be set to 0');
        } else {
            output.text(amount > 0 && price > 0 ? `${buy ? 'Pay' : 'Receive'} ${(amount * price).toFixed(7)} ${currency} for ${amount} ${unit}` : '');
        }
    }

    function formatPrice(price) {
        return Number(price).toLocaleString('en-US', {useGrouping: false, maximumSignificantDigits: 17});
    }

    function fillOffer(block, offer) {
        const asset = item => item.asset_type === 'native' ? 'XLM' : item.asset_code + '-' + item.asset_issuer;
        const buy = block.data('type') === 'buy';
        const {n, d} = offer.price_r;
        const quantity = buy ? formatUnits((toUnits(offer.amount) * BigInt(n) + BigInt(d) / 2n) / BigInt(d)) : offer.amount;
        field(block, 'offer_id').val(offer.id);
        field(block, 'selling').val(asset(offer.selling)).trigger('change');
        field(block, 'buying').val(asset(offer.buying)).trigger('change');
        field(block, 'price').val(formatPrice(buy ? d / n : n / d));
        block.data('quantity', quantity);
        field(block, 'amount').val(mode(block) === 'cancel' ? '0' : quantity);
        total(block);
    }

    $(document).on('click', '.lab-order [data-mode]', function() {
        setMode($(this).closest('.lab-order'), this.dataset.mode);
    }).on('input change', '.lab-order input', function() {
        const block = $(this).closest('.lab-order');
        if (this.dataset.type === 'sourceAccount') block.find('.offer-list').empty();
        total(block);
    }).on('click', '.lab-order .load-offers', async function() {
        const block = $(this).closest('.lab-order');
        const key = getSourceKey(this);
        if (!key) return;
        const list = block.find('.offer-list').text('Loading offers…');
        try {
            const offers = await $.ajax({url: '/lab/offers/' + key, cache: false});
            list.empty();
            if (key !== getSourceKey(this)) return;
            if (!Object.keys(offers).length) list.text('No offers found.');
            for (const [label, json] of Object.entries(offers)) {
                $('<button type="button" class="list-group-item list-group-item-action text-start text-wrap">')
                    .text(label).on('click', () => {
                        fillOffer(block, JSON.parse(json));
                        list.empty();
                    }).appendTo(list);
            }
        } catch {
            list.text('Could not load offers. Try again.');
        }
    });

    function swapFields(type) {
        const exactReceive = type === 'swap_strict_receive';
        return `
            ${buttons('direction', {swap: 'Send exact', swap_strict_receive: 'Receive exact'}, type)}
            ${pair(generateAssetSelector('selling', 'Send'), generateAssetSelector('buying', 'Receive'))}
            ${generateInput('amount', exactReceive ? 'Amount to receive' : 'Amount to send', 'float')}
            <div class="d-flex align-items-center justify-content-between mb-2">
                <strong>Exchange route</strong>
                <button type="button" class="btn btn-sm btn-outline-primary refresh-routes">↻ Refresh routes</button>
            </div>
            <input type="hidden" data-type="path" data-validation="text">
            <div class="routes list-group mb-3 text-break" aria-live="polite">Choose both assets and enter an amount.</div>
            <div class="tolerance" hidden>
                <div class="form-label">Slippage tolerance</div>
                ${buttons('bps', {0: '0%', 50: '0.5%', 100: '1%', 500: '5%'}, '100')}
            </div>
            ${generateInput('destination', exactReceive ? 'Maximum to send' : 'Minimum to receive', 'float')}
            ${source()}`;
    }

    function swapLabels(block) {
        const exact = receive(block);
        const send = code(block, 'selling');
        const get = code(block, 'buying');
        field(block, 'amount').closest('.row').find('label').text(exact ? 'Amount to receive · ' + get : 'Amount to send · ' + send);
        field(block, 'destination').closest('.row').find('label').text(exact ? 'Maximum to send · ' + send : 'Minimum to receive · ' + get);
    }

    function routeName(block, path) {
        const hops = path.map(asset => asset.asset_code || 'XLM');
        return [code(block, 'selling'), ...hops, code(block, 'buying')].join(' → ');
    }

    // Horizon quantities are decimal strings with seven fractional digits.
    function toUnits(amount) {
        const [whole, fraction = ''] = amount.split('.');
        return BigInt(whole + fraction.padEnd(7, '0'));
    }

    function formatUnits(units) {
        const value = units.toString().padStart(8, '0');
        return value.slice(0, -7) + '.' + value.slice(-7);
    }

    function applyLimit(block) {
        const units = toUnits(block.data('quote'));
        const bps = BigInt(block.data('tolerance') ?? 100);
        // Round toward the quote so the displayed tolerance is never exceeded.
        const delta = units * bps / 10000n;
        field(block, 'destination').val(formatUnits(receive(block) ? units + delta : units - delta));
        select(block, 'bps', String(bps));
    }

    function showRoutes(block, routes) {
        const list = block.find('.routes').empty();
        if (!routes.length) {
            list.text('No route for this pair and amount.');
            return;
        }
        const unit = code(block, receive(block) ? 'selling' : 'buying');
        block.find('.tolerance').prop('hidden', false);
        routes.forEach(({path, amount}, index) => {
            const option = $('<button type="button" class="list-group-item list-group-item-action text-start d-flex align-items-center flex-wrap gap-2">');
            option.append('<span class="route-mark" aria-hidden="true">○</span>');
            $('<span class="me-auto">').text(routeName(block, path)).appendTo(option);
            if (!index) option.append('<span class="badge bg-green-lt">Best</span>');
            $('<strong>').text(amount + ' ' + unit).appendTo(option);
            option.on('click', () => {
                list.children().removeClass('active bg-blue-lt').attr('aria-pressed', 'false');
                list.find('.route-mark').text('○');
                option.find('.route-mark').text('●');
                option.addClass('active bg-blue-lt').attr('aria-pressed', 'true');
                field(block, 'path').val(JSON.stringify(path));
                block.data('quote', amount);
                applyLimit(block);
                field(block, 'path').trigger('change');
            }).appendTo(list);
        });
        list.children().first().trigger('click');
    }

    function search(block, immediate = false) {
        swapLabels(block);
        clearTimeout(block.data('timer'));
        const version = (block.data('version') || 0) + 1;
        block.data('version', version);
        const from = field(block, 'selling').val();
        const to = field(block, 'buying').val();
        const amount = field(block, 'amount').val().replace(',', '.');
        field(block, 'path').val('');
        field(block, 'destination').val('').prop('readOnly', true);
        block.find('.tolerance').prop('hidden', true);
        const list = block.find('.routes');
        const asset = /^(XLM|[a-zA-Z0-9]+-G[A-Z2-7]{55})$/;
        if (!asset.test(from) || !asset.test(to) || !(Number(amount) > 0)) {
            list.text('Choose both assets and enter an amount.');
            return;
        }
        list.text('Finding routes…');
        const endpoint = receive(block) ? 'path_receive' : 'path';
        block.data('timer', setTimeout(async () => {
            if (!block[0].isConnected) return;
            try {
                const routes = await $.ajax({url: `/lab/${endpoint}/${from}/${to}/${encodeURIComponent(amount)}?format=routes`, cache: false});
                if (version !== block.data('version')) return;
                showRoutes(block, routes);
                field(block, 'destination').prop('readOnly', !routes.length);
            } catch {
                if (version === block.data('version')) list.text('Could not load routes. Try refreshing.');
            }
        }, immediate ? 0 : 700));
    }

    $(document).on('click', '.lab-swap [data-direction]', function() {
        const block = $(this).closest('.lab-swap');
        const type = this.dataset.direction;
        if (type === block.data('type')) return;
        block.attr('data-type', type).data('type', type);
        select(block, 'direction', type);
        field(block, 'amount').val('');
        search(block);
        field(block, 'amount').trigger('focus');
    }).on('input change', '.lab-swap input', function(event) {
        const block = $(this).closest('.lab-swap');
        if (this.dataset.type === 'destination') {
            select(block, 'bps', '');
        } else if (['selling', 'buying', 'amount'].includes(this.dataset.type)) {
            if (event.type === 'input' || !event.originalEvent) search(block);
        }
    }).on('click', '.refresh-routes', function() {
        search($(this).closest('.lab-swap'), true);
    }).on('click', '.lab-swap [data-bps]', function() {
        const block = $(this).closest('.lab-swap');
        block.data('tolerance', Number(this.dataset.bps));
        applyLimit(block);
    });

    function restore(card, original) {
        const block = card.find('.lab-trade');
        field(block, 'sourceAccount').attr('placeholder', transactionSource());
        const price = field(block, 'price');
        if (price.val() && !original) price.val(formatPrice(price.val()));
        if (block.hasClass('lab-swap')) {
            swapLabels(block);
            const path = field(block, 'path').val();
            field(block, 'destination').prop('readOnly', !path);
            if (path) {
                block.find('.routes').text(routeName(block, JSON.parse(path)) + ' · Saved route');
            }
        } else if (block.data('type') === 'sell_passive') {
            total(block);
        } else {
            const existing = Number(field(block, 'offer_id').val());
            const action = Number(field(block, 'amount').val()) ? 'edit' : 'cancel';
            setMode(block, original ? mode(original) : (existing ? action : 'new'));
        }
    }

    function validate(block, data) {
        const action = mode(block);
        if (action && action !== 'new' && !Number(data.offer_id)) {
            throw new Error('Select an existing offer.');
        }
        if (block.hasClass('lab-order') && action !== 'cancel' && Number(data.amount) <= 0) {
            throw new Error(action ? 'Enter a positive quantity. Use Cancel offer to remove an order.' : 'Enter a positive quantity.');
        }
    }

    function canSetAmount(block, element) {
        const buy = receive(block) || block.data('type') === 'buy';
        return mode(block) !== 'cancel' && $(element).closest('.row').find('input').data('type') === (buy ? 'buying' : 'selling');
    }

    return {card, restore, validate, canSetAmount};
})();
