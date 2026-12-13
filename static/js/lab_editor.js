const LabEditor = (() => {
    const blocks = () => $('#lab-blocks .gather-block');
    const compact = value => value.length > 18 ? value.slice(0, 6) + '…' + value.slice(-5) : value;
    let revision = 0;
    let category = 'All';

    function summary(block) {
        const val = key => String(block.find('[data-type="' + key + '"]').val() || '');
        const asset = key => val(key).split('-')[0];
        const join = (...parts) => parts.filter(Boolean).join(' · ');
        const action = block.find('button[aria-pressed=true]').first().text().trim();
        const amount = (val('amount') + ' ' + asset('asset')).trim();
        const price = val('price');
        const from = asset('selling');
        const to = asset('buying');
        const pool = block.find('.pool-assets[title]').text() || compact(val('liquidity_pool_id'));
        const type = block.data('type');
        let text;
        switch (type) {
            case 'payment':
            case 'trust_payment':
                text = join(amount, compact(val('destination')), type === 'trust_payment' && '3 operations');
                break;
            case 'swap':
                text = amount + ' ' + from + ' → min. ' + val('destination') + ' ' + to;
                break;
            case 'swap_strict_receive':
                text = 'Max. ' + val('destination') + ' ' + from + ' → ' + amount + ' ' + to;
                break;
            case 'buy':
            case 'sell':
            case 'sell_passive':
                text = join(action, amount + ' ' + (type === 'buy' ? to : from),
                    price && '@ ' + price + ' ' + (type === 'buy' ? from : to),
                    Number(val('offer_id')) && '#' + val('offer_id'));
                break;
            case 'change_trust':
            case 'liquidity_pool_trustline':
                text = join(type === 'change_trust' ? asset('asset') : pool, action, !block.find('[data-type="limit"]').prop('disabled') && val('limit'));
                break;
            case 'liquidity_pool_deposit':
                text = join(pool, val('max_amount_a'), val('max_amount_b'), action);
                break;
            case 'liquidity_pool_withdraw':
                text = join(pool, amount && amount + ' shares', action);
                break;
            case 'manage_data':
                text = join(action, val('data_name'));
                break;
            case 'set_options':
                text = join(val('master') && 'Master ' + val('master'), val('home'),
                    block.find('[data-setting="separate"][aria-pressed=true]').length
                        ? ['low','medium','high'].map(k => val(k) || '–').join(' / ') : val('threshold') && 'Threshold ' + val('threshold'));
                break;
            case 'set_options_signer':
                text = join(action, compact(val('signerAccount')), !block.find('[data-type="weight"]').prop('disabled') && val('weight'));
                break;
            case 'set_trust_line_flags':
                text = join(asset('asset'), compact(val('trustor')), ...block.find('[data-bit]').toArray()
                    .filter(el => el.value).map(el => el.value + ' ' + $(el).closest('label').children().first().text()));
                break;
            case 'bump_sequence': text = val('bump_to'); break;
            case 'create_account': text = join(val('startingBalance') + ' XLM', compact(val('destination'))); break;
            case 'create_claimable_balance':
                text = join(amount, compact(val('claimant_1_destination')), compact(val('claimant_2_destination')));
                break;
            case 'claim_claimable_balance': text = compact(val('balanceId')); break;
            case 'clawback': text = join(amount, compact(val('from'))); break;
            case 'pay_divs': text = join(amount, asset('holders') + ' holders'); break;
            case 'copy_multi_sign': text = 'From ' + compact(val('from')); break;
            case 'begin_sponsoring_future_reserves': text = compact(val('sponsored_id')); break;
            case 'end_sponsoring_future_reserves': text = val('sourceAccount') ? '' : 'Transaction source'; break;
            case 'revoke_sponsorship':
                text = join(block.find('option:selected').text(), ...block.find('[data-target-kind]:not([hidden]) input').toArray().map(el => compact(el.value)));
                break;
        }
        block.find('.lab-summary').text(join(text, val('sourceAccount') && 'Source ' + compact(val('sourceAccount'))));
    }

    function fold(block, collapsed) {
        if (collapsed) summary(block);
        block.toggleClass('lab-collapsed', collapsed);
        block.find('.lab-toggle').attr('aria-expanded', String(!collapsed));
    }

    function foldLabel() {
        $('#lab-fold').text(blocks().not('.lab-collapsed').length ? 'Collapse all' : 'Expand all');
    }

    function reveal(block) {
        fold(block, false);
        foldLabel();
        block.find('.lab-toggle')[0].focus({preventScroll: true});
        block[0].scrollIntoView({block: 'start'});
    }

    function resetDecode(button, cardId, contentId) {
        const card = document.getElementById(cardId);
        card.style.display = 'none';
        document.getElementById(contentId).replaceChildren();
        button.dataset.mode = 'text';
        button.querySelector('[data-role="decode-label"]').textContent = 'Decode to Text';
    }

    async function decode(button, cardId, contentId, xdr) {
        if (!xdr.trim()) return showToast('Enter XDR to decode.', 'warning');
        // Render off-screen so an old response cannot replace a newer transaction.
        const output = document.createElement('div');
        const previous = button.dataset.mode;
        await toggleXdrDecode({
            button, responseCard: document.createElement('div'), responseDiv: output,
            getXdr: () => xdr,
            decodeText: async () => {
                const result = await $.ajax({url: '/remote/decode', method: 'POST',
                    contentType: 'application/json', data: JSON.stringify({xdr}), dataType: 'json'});
                return result.text || '';
            }
        });
        const current = button.id === 'decode-btn' ? $('#built-xdr').text() : $('#xdr-input').val();
        if (current !== xdr) return resetDecode(button, cardId, contentId);
        if (previous !== button.dataset.mode) {
            document.getElementById(contentId).replaceChildren(...output.childNodes);
            document.getElementById(cardId).style.display = 'block';
        }
    }

    function invalidate() {
        revision++;
        const count = blocks().length;
        $('#get_xdr').prop('disabled', !count).text('Build XDR');
        $('#lab-status').text(count ? count + (count === 1 ? ' operation block' : ' operation blocks') : 'Add an operation to begin');
        if ($('#lab-result').prop('hidden')) return;
        $('#lab-result, #lab-signed').prop('hidden', true);
        $('#built-xdr').empty();
        $('#private_key').val('');
        $('#signP, #sendButton').hide();
        $('#signButton0').show();
        resetDecode(document.getElementById('decode-btn'), 'responseCard', 'responseDiv');
    }

    async function build(data) {
        invalidate();
        const version = revision;
        $('#get_xdr').prop('disabled', true).text('Building…');
        try {
            const response = await $.ajax({url: '/lab/build_xdr', type: 'POST',
                contentType: 'application/json', data: JSON.stringify(data)});
            if (version !== revision) return;
            if (!response.xdr) return showToast(response.error || 'Could not build XDR.', 'warning');
            $('#built-xdr').text(response.xdr);
            $('#lab-result').prop('hidden', false)[0].scrollIntoView({block: 'nearest'});
            $('#lab-status').text('XDR ready');
        } catch (error) {
            if (version === revision) showToast(error.responseJSON?.error || 'Could not build XDR.', 'warning');
        } finally {
            if (version === revision) $('#get_xdr').prop('disabled', false).text('Build XDR');
        }
    }

    function refresh() {
        const list = blocks();
        list.each(function(i) {
            const block = $(this).attr('data-index', i + 1).data('index', i + 1);
            block.find('.lab-number').text(String(i + 1).padStart(2, '0'));
            block.find('[data-move="-1"]').prop('disabled', i === 0);
            block.find('[data-move="1"]').prop('disabled', i === list.length - 1);
        });
        $('#lab-count').text(list.length);
        $('#lab-fold').prop('hidden', !list.length);
        foldLabel();
        invalidate();
    }

    function filter() {
        const query = $('#operation-all-filter').val().trim().toLowerCase();
        let count = 0;
        $('.lab-choice').each(function() {
            const matches = (category === 'All' || this.dataset.category === category)
                && (this.textContent + ' ' + this.value.replaceAll('_', ' ')).toLowerCase().includes(query);
            this.hidden = !matches;
            if (matches) count++;
        });
        $('#lab-empty').prop('hidden', count !== 0);
    }

    function catalog(open) {
        $('#lab-catalog').prop('hidden', !open);
        $('#lab-add').prop('hidden', open).attr('aria-expanded', String(open));
        if (open) {
            $('#operation-all-filter').val('').trigger('focus');
            $('#lab-categories button').first().trigger('click');
        }
    }

    function added(card) {
        catalog(false);
        refresh();
        reveal(card.find('.gather-block'));
    }

    function imported() {
        catalog(!blocks().length);
        $('#lab-import').prop('hidden', true);
        $('#show-import').attr('aria-expanded', 'false');
        refresh();
    }

    function init() {
        $('#show-import').on('click', function() {
            const open = $('#lab-import').prop('hidden');
            $('#lab-import').prop('hidden', !open);
            this.setAttribute('aria-expanded', String(open));
            if (open) $('#xdr-input').trigger('focus');
        });
        $('#xdr-input').on('input', () => resetDecode(document.getElementById('decode-input-btn'), 'input-response', 'input-decode'));
        $('#lab-add').on('click', () => catalog(true));
        $('#close-catalog').on('click', () => catalog(false));
        $('#operation-all-filter').on('input', filter);
        $('#lab-categories button').on('click', function() {
            category = this.dataset.group;
            $('#lab-categories button').removeClass('btn-primary').attr('aria-pressed','false');
            $(this).addClass('btn-primary').attr('aria-pressed','true');
            filter();
        });
        $('.lab-choice').on('click', function() { addOperation(this.value); });
        $('#lab-fold').on('click', function() {
            const collapse = !!blocks().not('.lab-collapsed').length;
            blocks().each(function() { fold($(this), collapse); });
            foldLabel();
        });
        $('#lab-blocks').on('click', '.lab-toggle', function() {
            fold($(this).closest('.gather-block'), this.getAttribute('aria-expanded') === 'true');
            foldLabel();
        }).on('click', '.lab-delete', function() {
            $(this).closest('.card').remove();
            refresh();
            if (!blocks().length) catalog(true);
        }).on('click', '[data-move]', function() {
            const card = $(this).closest('.card');
            if (this.dataset.move === '-1') card.prev().before(card);
            else card.next().after(card);
            refresh();
            card[0].scrollIntoView({block: 'nearest'});
        });
        $('#lab-form').on('input change', 'input, select', function() {
            invalidate();
            const folded = $(this).closest('.lab-collapsed');
            if (folded.length) summary(folded);
        })
            .on('click', '[data-mode], [data-setting], [data-pool-mode], [data-direction], [data-bps], .refresh-routes, .remove-claimant, .add-claimant', invalidate);
    }

    return {init, added, imported, fold, reveal, build, decode, resetDecode};
})();
