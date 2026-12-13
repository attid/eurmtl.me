const LabOther = (() => {
    const titles = {
        clawback: 'Clawback',
        copy_multi_sign: 'Copy Multi Sign',
        pay_divs: 'Pay dividends',
        begin_sponsoring_future_reserves: 'Begin sponsorship',
        end_sponsoring_future_reserves: 'End sponsorship',
        revoke_sponsorship: 'Revoke sponsorship'
    };

    function revoke(id) {
        const targets = {
            account: ['Account', generateAccountSelector('revoke_account_id', 'Sponsored account')],
            trustline: ['Trustline', generateAccountSelector('revoke_trustline_account', 'Trustline holder') +
                generateAssetSelector('revoke_trustline_asset')],
            data: ['Data entry', generateAccountSelector('revoke_data_account', 'Entry owner') +
                generateInput('revoke_data_name', 'Entry name', 'text')],
            offer: ['Offer', generateAccountSelector('revoke_offer_seller', 'Seller') +
                generateInput('revoke_offer_id', 'Offer ID', 'int')],
            claimable_balance: ['Claimable balance', generateClaimableBalanceSelector('revoke_claimable_balance_id')],
            liquidity_pool: ['Liquidity pool', generatePoolSelector('revoke_liquidity_pool_id')],
            signer: ['Signer (Ed25519)', generateAccountSelector('revoke_signer_account', 'Account with signer') +
                generateAccountSelector('revoke_signer_key', 'Signer public key')]
        };
        return `<label class="form-label" for="revoke-${id}">Sponsored item</label>
            <select id="revoke-${id}" class="form-select mb-3" data-type="revoke_type" data-validation="text">
                ${Object.entries(targets).map(([key, [label]]) => `<option value="${key}">${label}</option>`).join('')}
            </select>
            ${Object.entries(targets).map(([key, [, fields]]) => `<div data-target-kind="${key}">${fields}</div>`).join('')}
            ${labSource('Account revoking sponsorship · Source')}`;
    }

    function fields(type, id) {
        switch (type) {
            case 'clawback':
                return generateAccountSelector('from', 'Withdraw from') +
                    labPair(generateAssetSelector(), generateInput('amount', 'Amount to reclaim', 'float')) +
                    labSource('Asset issuer · Source');
            case 'copy_multi_sign':
                return generateAccountSelector('from', 'Copy signers and thresholds from') +
                    labSource('Apply to · Source') +
                    '<div class="bg-yellow-lt p-3 rounded">This replaces the target’s signer configuration. Signers missing from the original account will be removed.</div>';
            case 'pay_divs':
                return generateAssetSelector('holders', 'Distribute to holders of', '', 'Includes holdings in liquidity pools.') +
                    labPair(generateAssetSelector('asset', 'Pay in'), generateInput('amount', 'Total to distribute', 'float')) +
                    `<label class="form-check mb-3">
                        <input type="checkbox" class="form-check-input" data-type="requireTrustline" checked>
                        <span class="form-check-label">Require a trustline to the payout asset</span>
                    </label>` + labSource('Payout account · Source');
            case 'begin_sponsoring_future_reserves':
                return labSource('Sponsor · Source') + generateAccountSelector('sponsored_id', 'Sponsored account') +
                    '<div class="text-muted">The sponsor covers new reserves until the sponsored account ends sponsorship.</div>';
            case 'end_sponsoring_future_reserves':
                return labSource('Sponsored account · Source') +
                    '<div class="text-muted">Ends sponsorship for future reserves. Existing sponsored entries keep their sponsor.</div>';
            case 'revoke_sponsorship':
                return revoke(id);
        }
    }

    function card(type) {
        const id = getBlockCounter();
        return `<div class="card mb-3">
            <div class="card-body gather-block lab-other" data-type="${type}" data-index="${id}">
                ${generateCardHeader(titles[type], id)}
                ${fields(type, id)}
            </div></div>`;
    }

    function showTarget(block) {
        const selected = block.find('select[data-type="revoke_type"]').val();
        block.find('[data-target-kind]').each(function() {
            const hidden = this.dataset.targetKind !== selected;
            $(this).prop('hidden', hidden).find('input').prop('disabled', hidden);
        });
    }

    function restore(card, original, attrs) {
        const block = card.find('.lab-other');
        updateLabSource(block);
        if (block.data('type') === 'revoke_sponsorship') {
            if (attrs) block.find('[data-type="revoke_type"]').val(attrs.revokeType);
            showTarget(block);
        }
        if (original && block.data('type') === 'pay_divs') {
            block.find('[data-type="requireTrustline"]').prop('checked',
                original.find('[data-type="requireTrustline"]').prop('checked'));
        }
    }

    function collect(block, data) {
        if (data.type === 'pay_divs') {
            data.requireTrustline = block.find('[data-type="requireTrustline"]').prop('checked') ? '1' : '0';
        }
    }

    $(document).on('change', '.lab-other [data-type="revoke_type"]', function() {
        showTarget($(this).closest('.lab-other'));
    });

    return {card, restore, collect};
})();
