var globalCash = {}; // Глобальный словарь для хранения данных запросов
var blockCounter = 0;

function viewAccount(element) {
    var destinationValue = $(element).closest('.row').find('.account-input').val().trim();

    if (destinationValue.length === 56) {
        window.open('https://viewer.eurmtl.me/account/' + destinationValue, '_blank');
    } else {
        showToast('Адрес должен содержать 56 символов', 'warning');

    }
}

function viewAsset(element) {
    var destinationValue = $(element).closest('.row').find('.account-input').val().trim();

    if (destinationValue.length > 2) {
        window.open('https://viewer.eurmtl.me/asset/' + destinationValue, '_blank');
    } else {
        showToast('Ассет не выбран', 'warning');
    }
}

function viewClaimableBalance(element) {
    var balanceId = $(element).closest('.row').find('.account-input').val().trim();
    var shortBalanceId = balanceId.replace(/^0+/, '');

    if (!shortBalanceId.length) {
        showToast('Claimable Balance ID пустой', 'warning');
        return;
    }

    if ((balanceId.length === 64 || balanceId.length === 72) && /^[A-Fa-f0-9]+$/.test(balanceId)) {
        window.open('https://stellar.expert/explorer/public/claimable-balance/' + shortBalanceId, '_blank');
        return;
    }

    showToast('Claimable Balance ID должен содержать 64 или 72 hex-символа', 'warning');
}

function getSourceKey(buttonElement){
    var $button = $(buttonElement);
    var $inputField = $button.closest('.account-selector');
    var sourceAccount = $button.closest('.gather-block').find('[data-type="sourceAccount"]').val()
        || $inputField.find('.sourceAccount').val();
    var publicKey = $('[id^="publicKey-"]').val();


    var keyToUse = sourceAccount && sourceAccount.length === 56 ? sourceAccount : (publicKey.length === 56 ? publicKey : null);

    if (!keyToUse) {
        showToast('Please provide a valid publicKey or sourceAccount', 'warning');
        return;
    }
    return keyToUse;
}

function fetchDataAndShowDropdown(url, globalDataVarKey, $row, $input) {
    if (!window.globalCash[globalDataVarKey]) {
        showToast('Подождите, идет загрузка', 'info');
        $.ajax({
            url: url,
            type: 'GET',
            success: function(response) {
                window.globalCash[globalDataVarKey] = response;
                showDropdown($row, $input, response);
            },
            error: function(xhr, status, error) {
                console.error('Не удалось получить данные:', error);
                showToast('Ошибка при загрузке данных', 'danger');
            }
        });
    } else {
        showDropdown($row, $input, window.globalCash[globalDataVarKey]);
    }
}

function fetchAccounts(buttonElement) {
    var $button = $(buttonElement);
    var $row = $button.closest('.row');
    var $input = $row.find('.account-input');

    fetchDataAndShowDropdown('/lab/mtl_accounts', 'accountsMTL', $row, $input);
}

function fetchAssetsMTL(buttonElement) {
    var $button = $(buttonElement);
    var $row = $button.closest('.row');
    var $input = $row.find('.account-input');

    fetchDataAndShowDropdown('/lab/mtl_assets', 'assetsMTL', $row, $input);
}

function fetchAssetsSrc(buttonElement) {
    var keyToUse = getSourceKey(buttonElement);
    if (!keyToUse) {
        return;
    }

    var $button = $(buttonElement);
    var $row = $button.closest('.row');
    var $input = $row.find('.account-input');

    fetchDataAndShowDropdown(`/lab/assets/${keyToUse}`, keyToUse, $row, $input);
}

function fetchClaimableBalances(buttonElement) {
    if ($(buttonElement).closest('.lab-payment').length) return LabPayments.findBalances(buttonElement);
    var keyToUse = getSourceKey(buttonElement);
    if (!keyToUse) {
        return;
    }

    var $button = $(buttonElement);
    var $row = $button.closest('.row');
    var $input = $row.find('.account-input');

    fetchDataAndShowDropdown(`/lab/claimable_balances/${keyToUse}`, `claimable_${keyToUse}`, $row, $input);
}

function showDropdown($row, $input, accounts) {
    var dropdownId = 'dropdown-' + new Date().getTime();

    // Проверка на существование предыдущего dropdown
    if ($('#' + dropdownId).length) {
        $('#' + dropdownId).remove();
    }

    // Удаление всех существующих dropdowns
    $('.dropdown-menu').remove();

    var $dropdown = $('<div>').addClass('dropdown-menu').attr('id', dropdownId);

    $.each(accounts, function(name, address) {
        var $a = $('<a>').addClass('dropdown-item').text(name).attr('href', '#');
        $a.on('click', function(e) {
            e.preventDefault();
            $input.val(address).trigger('change');
            $dropdown.removeClass('show');
        });
        $dropdown.append($a);
    });

    $row.append($dropdown);

    // Обновленное позиционирование
    $input.parent().css('position', 'relative');
    $dropdown.css({
        top: $input.outerHeight(),
        left: 0,
        position: 'absolute',
        width: $input.outerWidth(),
        'z-index': 1000
    });

    // Показываем dropdown
    $dropdown.addClass('show');

    // Закрываем dropdown при клике вне его
    setTimeout(function() {
        var clickHandler = function(event) {
            if (!$(event.target).closest($dropdown).length &&
                !$(event.target).is($input) &&
                !$(event.target).is($row.find('button'))) {
                $dropdown.removeClass('show');
                $(document).off('click', clickHandler);
            }
        };
        $(document).on('click', clickHandler);
    }, 100);
}

let fieldId = 0;
function get_uid(){
    return ++fieldId;
}

function generateAccountSelector(fieldName = "sourceAccount",
                                 labelName = "Source Account (optional)",
                                 fieldValue = "",
                                 helperText = "",
                                 validationOverride = "") {
    var uid = get_uid();
    var validationValue = validationOverride || (fieldName === "sourceAccount" ? "account_null" : "account");
    return `
<!-- Account -->
<div class="row mb-3">
    <div class="col-12">
        <label for="${fieldName}-${uid}" class="form-label">${labelName}</label>
        <div class="input-group">
            <input type="text" class="form-control account-input me-2" maxlength="56" data-type="${fieldName}"
                data-validation="${validationValue}"
                value="${fieldValue}" id="${fieldName}-${uid}">

            <button type="button" class="btn btn-icon btn-primary me-2" data-bs-toggle="tooltip" title="Выбрать из списка"
                onclick="fetchAccounts(this)">
                <i class="ti ti-list"></i>
            </button>

            <button type="button" class="btn btn-icon btn-info" data-bs-toggle="tooltip" title="Просмотреть в эксперте"
                onclick="viewAccount(this)">
                <i class="ti ti-eye"></i>
            </button>
        </div>
        ${helperText ? `<div class="form-text">${helperText}</div>` : ""}
    </div>
</div>
    `;
}

function viewPool(element) {
    var poolId = $(element).closest('.row').find('.account-input').val().trim();
    if (poolId.length === 64) {
        window.open('https://viewer.eurmtl.me/pool/' + poolId, '_blank');
    } else {
        showToast('Pool ID должен содержать 64 символа', 'warning');
    }
}

function fetchPoolsMTL(buttonElement) {
    var $button = $(buttonElement);
    var $row = $button.closest('.row');
    var $input = $row.find('.account-input');
    fetchDataAndShowDropdown('/lab/mtl_pools', 'poolsMTL', $row, $input);
}

function generatePoolSelector(fieldName = "pool",
                             labelName = "Liquidity Pool",
                             fieldValue = "",
                             validationOverride = "pool") {
    var uid = get_uid();
    return `
<!-- Pool Selector -->
<div class="row mb-3">
    <div class="col-12">
        <label for="${fieldName}-${uid}" class="form-label">${labelName}</label>
        <div class="input-group">
            <input type="text" class="form-control account-input me-2" data-type="${fieldName}"
                data-validation="${validationOverride}"
                value="${fieldValue}" id="${fieldName}-${uid}">
            <button type="button" class="btn btn-icon btn-primary me-2" data-bs-toggle="tooltip"
                title="Выбрать из списка" onclick="fetchPoolsMTL(this)">
                <i class="ti ti-list"></i>
            </button>
            <button type="button" class="btn btn-icon btn-info" data-bs-toggle="tooltip"
                title="Просмотреть в эксперте" onclick="viewPool(this)">
                <i class="ti ti-eye"></i>
            </button>
        </div>
    </div>
</div>
    `;
}

function generateAssetSelector(fieldName = "asset",
                                 labelName = "Asset",
                                 fieldValue = "",
                                 helperText = "",
                                 validationOverride = "asset") {
    var uid = get_uid();
    return `
<!-- Asset Selector -->
<div class="row mb-3">
    <div class="col-12">
        <label for="${fieldName}-${uid}" class="form-label">${labelName}</label>
        <div class="input-group">
            <input type="text" class="form-control account-input me-2" data-type="${fieldName}"
                data-validation="${validationOverride}"
                value="${fieldValue}" id="${fieldName}-${uid}" onchange="checkAssetBalance(this)">
            <button type="button" class="btn btn-icon btn-primary me-2" data-bs-toggle="tooltip"
                title="Выбрать из списка" onclick="fetchAssetsMTL(this)">
                <i class="ti ti-list"></i>
            </button>
            <button type="button" class="btn btn-icon btn-secondary me-2" data-bs-toggle="tooltip"
                title="Выбрать из трастлайнов аккаунта" onclick="fetchAssetsSrc(this)">
                <i class="ti ti-search"></i>
            </button>
            <button type="button" class="btn btn-icon btn-info" data-bs-toggle="tooltip"
                title="Просмотреть в эксперте" onclick="viewAsset(this)">
                <i class="ti ti-eye"></i>
            </button>
        </div>
        <div class="form-text text-success balance-text" style="cursor: pointer; display: none; font-weight: bold;" onclick="setAmount(this)"></div>
        ${helperText ? `<div class="form-text">${helperText}</div>` : ""}
    </div>
</div>
    `;
}

function checkAssetBalance(element) {
    var $input = $(element);
    var asset = $input.val();
    // Support picking buying/selling assets in offers
    var $block = $input.closest('.gather-block');
    
    // Find Source Account
    var sourceAccount = $block.find('input[data-type="sourceAccount"]').val();
    if (!sourceAccount || sourceAccount.length !== 56) {
        sourceAccount = $('[id^="publicKey-"]').val();
    }

    if (!sourceAccount || sourceAccount.length !== 56 || !asset) {
        $input.closest('.row').find('.balance-text').hide();
        return;
    }

    $.ajax({
        url: '/lab/check_balance',
        type: 'POST',
        contentType: 'application/json',
        data: JSON.stringify({ account_id: sourceAccount, asset: asset }),
        success: function(response) {
            var $balanceText = $input.closest('.row').find('.balance-text');
            if ($input.val() !== asset) return;
            if (response.balance) {
                var text = 'Available: ' + response.balance;
                if (response.is_issuer) text += ' (Issuer)';
                $balanceText.text(text).show();
            } else {
                $balanceText.hide();
            }
        },
        error: function() {
             $input.closest('.row').find('.balance-text').hide();
        }
    });
}

function setAmount(element) {
    var text = $(element).text();
    // Extract number from "Available: 123.456 (Issuer)"
    var amount = text.replace('Available: ', '').split(' ')[0];
    if (amount === 'Unlimited') return; 
    
    var $block = $(element).closest('.gather-block');
    if ($block.hasClass('lab-trade') && !LabTrading.canSetAmount($block, element)) return;

    var $amountInput = $block.find('input[data-type="amount"]');
    if ($amountInput.length) {
        $amountInput.val(amount);
        $amountInput.trigger('input'); // Trigger any calculations
        showToast('Amount set to ' + amount, 'info');
    }
}

function generateClaimableBalanceSelector(fieldName = "balanceId",
                                          labelName = "Claimable Balance ID",
                                          fieldValue = "",
                                          validationOverride = "claimable_balance_id") {
    var uid = get_uid();
    return `
<!-- Claimable Balance Selector -->
<div class="row mb-3">
    <div class="col-12">
        <label for="${fieldName}-${uid}" class="form-label">${labelName}</label>
        <div class="input-group">
            <input type="text" class="form-control account-input me-2" data-type="${fieldName}"
                data-validation="${validationOverride}" value="${fieldValue}" id="${fieldName}-${uid}">
            <button type="button" class="btn btn-icon btn-primary me-2" data-bs-toggle="tooltip"
                title="Выбрать из списка" onclick="fetchClaimableBalances(this)">
                <i class="ti ti-list"></i>
            </button>
            <button type="button" class="btn btn-icon btn-info" data-bs-toggle="tooltip"
                title="Просмотреть в эксперте" onclick="viewClaimableBalance(this)">
                <i class="ti ti-eye"></i>
            </button>
        </div>
    </div>
</div>
    `;
}

function generateInput(fieldName = "amount", labelName = "Amount", validation, fieldValue = "", helperText = "") {
    var uid = get_uid();
    var fullId = `${fieldName}-${uid}`;
    return `
<div class="row mb-3">
    <div class="col-12">
        <label for="${fullId}" class="form-label">${labelName}</label>
        <input id="${fullId}" type="text" class="form-control" data-type="${fieldName}"
            data-validation="${validation}" value="${fieldValue}">
        ${helperText ? `<div class="form-text">${helperText}</div>` : ""}
    </div>
</div>
    `;
}

function fetchDataEntry(buttonElement) {
    var keyToUse = getSourceKey(buttonElement);
    if (!keyToUse) {
        return;
    }

    var $button = $(buttonElement);
    var $row = $button.closest('.row');
    var $input = $row.find('[data-type="data_name"]');

    fetchDataAndShowDropdown(`/lab/data/${keyToUse}`, 'data'+keyToUse, $row, $input);
}

function getBlockCounter() {
    return blockCounter++;
}

function generateCardHeader(title, id) {
    return `<div class="lab-head" id="block${id}">
        <button class="lab-toggle" type="button" aria-expanded="true">
            <span class="lab-number"></span>
            <span class="lab-caption"><strong>${title}</strong><span class="lab-summary"></span></span>
            <i class="ti ti-chevron-up"></i>
        </button>
        <div class="lab-tools">
            <button class="btn btn-icon" aria-label="Move up" title="Move up" data-move="-1"><i class="ti ti-arrow-up"></i></button>
            <button class="btn btn-icon" aria-label="Move down" title="Move down" data-move="1"><i class="ti ti-arrow-down"></i></button>
            <button class="btn btn-icon" aria-label="Clone" title="Clone" onclick="cloneBlock(this)"><i class="ti ti-copy"></i></button>
            <button class="btn btn-icon text-danger lab-delete" aria-label="Delete block" title="Delete block"><i class="ti ti-trash"></i></button>
        </div>
    </div>`;
}

function labSource(label = 'Source account') {
    return generateAccountSelector('sourceAccount', label, '', 'Leave empty to use the transaction source.');
}

function labPair(left, right) {
    return `<div class="row"><div class="col-md-6">${left}</div><div class="col-md-6">${right}</div></div>`;
}

function updateLabSource(block) {
    block.find('input[data-type="sourceAccount"]').attr('placeholder',
        $('[data-type="publicKey"]').val() || 'Transaction source');
}

function getCardByName(selectedOperation){
    var newCardHTML;

    switch (selectedOperation) {
        case 'payment':
            newCardHTML = LabPayments.card('payment');
            break;
        case 'trust_payment':
            newCardHTML = LabPayments.card('trust_payment');
            break;
        case 'change_trust':
        case 'changeTrust':
            newCardHTML = LabSettings.card('change_trust');
            break;
        case 'buy':
        case 'manageBuyOffer':
            newCardHTML = LabTrading.card('buy');
            break;
        case 'sell':
        case 'manageSellOffer':
            newCardHTML = LabTrading.card('sell');
            break;
        case 'sell_passive':
        case 'sellPassive':
        case 'createPassiveSellOffer':
            newCardHTML = LabTrading.card('sell_passive');
            break;
        case 'create_account':
        case 'createAccount':
            newCardHTML = LabPayments.card('create_account');
            break;
        case 'create_claimable_balance':
        case 'createClaimableBalance':
            newCardHTML = LabPayments.card('create_claimable_balance');
            break;
        case 'manage_data':
        case 'manageData':
            newCardHTML = LabSettings.card('manage_data');
            break;
        case 'options':
        case 'setOptions':
        case 'set_options':
            newCardHTML = LabSettings.card('set_options');
            break;
        case 'options_signer':
        case 'setOptionsSigner':
        case 'set_options_signer':
            newCardHTML = LabSettings.card('set_options_signer');
            break;
        case 'bump_sequence':
        case 'bumpSequence':
            newCardHTML = LabSettings.card('bump_sequence');
            break;
        case 'clawback':
            newCardHTML = LabOther.card('clawback');
            break;
        case 'claim_claimable_balance':
        case 'claimClaimableBalance':
            newCardHTML = LabPayments.card('claim_claimable_balance');
            break;
        case 'begin_sponsoring_future_reserves':
        case 'beginSponsoringFutureReserves':
            newCardHTML = LabOther.card('begin_sponsoring_future_reserves');
            break;
        case 'end_sponsoring_future_reserves':
        case 'endSponsoringFutureReserves':
            newCardHTML = LabOther.card('end_sponsoring_future_reserves');
            break;
        case 'revoke_sponsorship':
        case 'revokeSponsorship':
            newCardHTML = LabOther.card('revoke_sponsorship');
            break;
        case 'copy_multi_sign':
        case 'copyMultiSign':
            newCardHTML = LabOther.card('copy_multi_sign');
            break;
        case 'swap':
            newCardHTML = LabTrading.card('swap');
            break;
        case 'swap_strict_receive':
        case 'swapStrictReceive':
        case 'pathPaymentStrictReceive':
            newCardHTML = LabTrading.card('swap_strict_receive');
            break;
        case 'setTrustLineFlags':
        case 'set_trust_line_flags':
            newCardHTML = LabSettings.card('set_trust_line_flags');
            break;
        case 'pay_divs':
        case 'payDivs':
            newCardHTML = LabOther.card('pay_divs');
            break;
        case 'liquidity_pool_deposit':
        case 'liquidityPoolDeposit':
            newCardHTML = LabPools.card('liquidity_pool_deposit');
            break;
        case 'liquidity_pool_withdraw':
        case 'liquidityPoolWithdraw':
            newCardHTML = LabPools.card('liquidity_pool_withdraw');
            break;
        case 'liquidity_pool_trustline':
        case 'liquidityPoolTrustline':
            newCardHTML = LabPools.card('liquidity_pool_trustline');
            break;
        default:
            showToast(`Can't find selectedOperation ${selectedOperation} =(`, 'warning');
            return;
    }
    return newCardHTML;
}

function addOperation(selectedOperation) {
    const html = getCardByName(selectedOperation);
    if (!html) return;
    const card = $(html);
    if (card.find('.lab-pool').length) LabPools.restore(card);
    if (card.find('.lab-other').length) LabOther.restore(card);
    if (card.find('.lab-settings').length) LabSettings.restore(card);
    if (card.find('.lab-payment').length) LabPayments.restore(card);
    if (card.find('.lab-trade').length) LabTrading.restore(card);
    $('#lab-blocks').append(card);
    LabEditor.added(card);
}

function updateMemoField() {
    var $memoField = $('#memo');
    var selectedOperation = $('#memo_type').val();
    var maxLength = selectedOperation === 'memo_text' ? 28 : (selectedOperation === 'memo_hash' ? 64 : 0);

    if (selectedOperation === 'none') {
        $('#memo-input-field').hide();
    } else {
        $('#memo-input-field').show();
        $memoField.attr('data-length', maxLength);
        $memoField.attr('maxlength', maxLength);
    }
}

function handleXDR() {
    const data = gatherData();
    if (data) LabEditor.build(data);
}

function isIsoUtc(value) {
    return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(value);
}

function validateInput(value, validationType, dataType, type, index) {
    switch(validationType) {
        case 'account':
            if (value.trim().length !== 56) {
                throw new Error(`Неверная длина для ${dataType} в блоке ${type} #${index}`);
            }
            break;
        case 'account_null':
            if (value && value.trim().length !== 56) {
                throw new Error(`Неверная длина для ${dataType} в блоке ${type} #${index}`);
            }
            break;
        case 'asset':
            if (value !== "XLM" && !/^[A-Za-z0-9]+-[A-Za-z0-9]+$/.test(value)) {
                    throw new Error(`Неверный формат для ${dataType} в блоке ${type} #${index}`);
            }
            break;
        case 'int':
            if (!/^\d+$/.test(value)) {
                throw new Error(`Не целое число для ${dataType} в блоке ${type} #${index}`);
            }
            break;
        case 'int_null':
            if (value) {
                if (!/^\d+$/.test(value)) {
                    throw new Error(`Не целое число для ${dataType} в блоке ${type} #${index}`);
                }
            }
            break;
        case 'float':
        case 'float_trade':
            value = value.replace(',', '.');
            if (isNaN(parseFloat(value))) {
                throw new Error(`Не число с плавающей точкой для ${dataType} в блоке ${type} #${index}`);
            }
            break;
        case 'float_null':
            if (value) {
                value = value.replace(',', '.');
                if (isNaN(parseFloat(value))) {
                    throw new Error(`Не число с плавающей точкой для ${dataType} в блоке ${type} #${index}`);
                }
            }
            break;
        case 'claimable_balance_id': {
            const trimmedBalanceId = value.trim();
            if (!/^[A-Fa-f0-9]+$/.test(trimmedBalanceId) ||
                (trimmedBalanceId.length !== 64 && trimmedBalanceId.length !== 72)) {
                throw new Error(`Неверный Claimable Balance ID для ${dataType} в блоке ${type} #${index}. Должен быть 64 или 72 hex-символа`);
            }
            value = trimmedBalanceId;
            break;
        }
        case 'text':
            if (!value.trim()) {
                throw new Error(`Текст не может быть пустым для ${dataType} в блоке ${type} #${index}`);
            }
            break;
        case 'text_null':
            // Нет дополнительной проверки, так как может быть пустым
            break;
        case 'pool':
            if (value.trim().length !== 64 || !/^[a-f0-9]+$/i.test(value)) {
                throw new Error(`Неверный формат Pool ID для ${dataType} в блоке ${type} #${index}. Должен быть 64 hex-символа`);
            }
            break;
        default:
            throw new Error(`Неизвестный тип валидации: ${validationType}`);
    }
    return value;    
}

function gatherData() {
    let data = {};
    let operations = [];

    // Кэширование селекторов
    let publicKeyInput = $('[id^="publicKey-"]');
    data['publicKey'] = publicKeyInput.val();

    if (data['publicKey'].trim().length !== 56) {
        showToast(`Неверная длина для publicKey !`, 'warning');
        return;
    }

    data['memo_type'] = $('#memo_type').val();
    data['memo'] = $('#memo').val();
    
    // Validate sequence
    const sequence = $('#sequence').val() || '0';
    if (isNaN(sequence) || sequence < 0) {
        showToast('Sequence must be a positive number or zero', 'warning');
        return;
    }
    data['sequence'] = sequence;

    let currentBlock;
    try {
        $('.gather-block').each(function() {
            currentBlock = $(this);
            let block = $(this);
            let blockData = {};
            let type = block.data('type');
            let index = block.data('index');
            blockData['type'] = type;

            block.find('[data-validation]').not('.lab-settings :disabled, .lab-pool :disabled, .lab-other :disabled').each(function() {
                let input = $(this);
                let dataType = input.data('type');
                let value = input.val();
                let validation = input.data('validation');

                value = validateInput(value, validation, dataType, type, index);
                blockData[dataType] = value;
            });

            if (type === 'create_claimable_balance') {
                [1, 2].forEach((claimantIndex) => {
                    const destinationKey = `claimant_${claimantIndex}_destination`;
                    const typeKey = `claimant_${claimantIndex}_predicate_type`;
                    const valueKey = `claimant_${claimantIndex}_predicate_value`;
                    const destination = blockData[destinationKey];
                    const predicateType = blockData[typeKey];
                    const rawValue = blockData[valueKey] || '';
                    const trimmedValue = String(rawValue).trim();

                    if (claimantIndex === 2 && (!destination || !destination.trim())) {
                        blockData[typeKey] = '';
                        blockData[valueKey] = '';
                        return;
                    }

                    if (!predicateType) {
                        throw new Error(`Predicate type is required for claimant ${claimantIndex} in block ${type} #${index}`);
                    }

                    if (predicateType === 'unconditional') {
                        blockData[valueKey] = '';
                        return;
                    }

                    if (!trimmedValue) {
                        throw new Error(`Predicate value is required for claimant ${claimantIndex} in block ${type} #${index}`);
                    }

                    if (predicateType.includes('abs') && !isIsoUtc(trimmedValue)) {
                        throw new Error(`Predicate value must be ISO UTC for claimant ${claimantIndex} in block ${type} #${index}`);
                    }

                    if (predicateType.includes('rel') && !/^\d+$/.test(trimmedValue)) {
                        throw new Error(`Predicate value must be seconds for claimant ${claimantIndex} in block ${type} #${index}`);
                    }

                    blockData[valueKey] = trimmedValue;
                });
            }

            if (block.hasClass('lab-pool')) LabPools.collect(block, blockData);
            if (block.hasClass('lab-other')) LabOther.collect(block, blockData);
            if (block.hasClass('lab-settings')) LabSettings.collect(block, blockData);
            if (block.hasClass('lab-trade')) LabTrading.validate(block, blockData);
            operations.push(blockData);
        });
    } catch (error) {
        if (currentBlock) LabEditor.reveal(currentBlock);
        showToast(error.message, 'warning');
        return;
    }

    if (operations.length === 0) {
        return;
    }

    data['operations'] = operations;
    return data; // Возвращает собранные данные
}

function cloneBlock(element) {
    let originalBlock = $(element).closest('.card');
    let cardContent = originalBlock.find('.card-body');
    let dataType = cardContent.data('type'); // Получаем data-type из card-content

    if (!dataType) {
        console.error("Can't find selectedOperation: data-type is undefined");
        return;
    }

    let newBlockHTML = getCardByName(dataType); // Генерируем HTML нового блока

    if (!newBlockHTML) {
        console.error("Can't find HTML for selectedOperation: " + dataType);
        return; // Если нет соответствующего HTML, пропускаем итерацию
    }

    let newBlock = $(newBlockHTML);

    // Копируем значения всех input из оригинального блока в новый, используя data-type
    originalBlock.find('input').each(function() {
        let inputType = $(this).data('type');
        let value = $(this).val();
        newBlock.find(`input[data-type="${inputType}"]`).val(value);
    });

    // Копируем значения select полей из оригинального блока в новый
    originalBlock.find('select').each(function() {
        let selectType = $(this).data('type');
        let value = $(this).val();
        if (selectType) {
            newBlock.find(`select[data-type="${selectType}"]`).val(value);
        }
    });

    if (newBlock.find('.lab-pool').length) LabPools.restore(newBlock, cardContent);
    if (newBlock.find('.lab-other').length) LabOther.restore(newBlock, cardContent);
    if (newBlock.find('.lab-settings').length) LabSettings.restore(newBlock, cardContent);
    if (newBlock.find('.lab-payment').length) LabPayments.restore(newBlock, null, cardContent);
    if (newBlock.find('.lab-trade').length) LabTrading.restore(newBlock, cardContent);
    originalBlock.after(newBlock);
    LabEditor.added(newBlock);
}

function toCamelCase(str) {
    return str.replace(/(_\w)/g, function(m) {
        return m[1].toUpperCase();
    });
}

function processOperations(jsonData) {
    let count = 0; // Инициализация счетчика

    jsonData.operations.forEach((op) => {
        const isChangeTrust = op.name === 'changeTrust' || op.name === 'change_trust';
        const assetPayload = op.attributes ? op.attributes.asset : null;
        const isLpTrustline = isChangeTrust && assetPayload &&
            (assetPayload.liquidityPoolId || assetPayload.type === 'liquidity_pool_shares');
        var blockHTML = getCardByName(isLpTrustline ? 'liquidity_pool_trustline' : op.name);
        if (!blockHTML) {
            return; // Если нет соответствующего HTML, пропускаем итерацию
        }

        let $block = $(blockHTML);
        $block.find('input').each(function() {
            let dataType = $(this).data('type');
            let camelCaseDataType = toCamelCase(dataType);

            if (isLpTrustline) {
                if (dataType === 'liquidity_pool_id') {
                    $(this).val(assetPayload.liquidityPoolId || '');
                    return;
                }
                if (dataType === 'limit') {
                    $(this).val(op.attributes.limit || '');
                    return;
                }
            }

            // Обработка поля asset
            if (dataType.toLowerCase().includes('asset') ||
                dataType.toLowerCase().includes('buying') ||
                dataType.toLowerCase().includes('selling')) {
                    let asset = op.attributes[camelCaseDataType];
                    let value = '';

                    if (asset && asset.type === 'native') {
                        value = 'XLM';
                    } else if (asset && asset.liquidityPoolId) {
                        value = asset.liquidityPoolId;
                    } else if (asset) {
                        value = `${asset.code}-${asset.issuer}`;
                    }    

                $(this).val(value);
            } else if (op.attributes.hasOwnProperty(camelCaseDataType)) {
                let value = op.attributes[camelCaseDataType];
                $(this).val(value);
            }
        });

        if ($block.find('.lab-pool').length) LabPools.restore($block, null, op.attributes);
        if ($block.find('.lab-other').length) LabOther.restore($block, null, op.attributes);
        if ($block.find('.lab-settings').length) LabSettings.restore($block, null, op.attributes);
        if ($block.find('.lab-payment').length) LabPayments.restore($block, op.attributes.claimants);
        if ($block.find('.lab-trade').length) LabTrading.restore($block);
        $('#lab-blocks').append($block);
        if (jsonData.operations.length > 1) LabEditor.fold($block.find('.gather-block'), true);

        count++; // Увеличиваем счетчик при успешной обработке блока
    });

    LabEditor.imported();
    showToast(`Импорт завершен, импортировано ${count} операций`, 'success');
}

function importOperations() {
    // Получаем XDR из текстового поля
    var xdrText = $('#xdr-input').val();

    // Отправляем XDR на сервер и ожидаем JSON в ответ
    $.ajax({
        url: '/lab/xdr_to_json',
        type: 'POST',
        contentType: 'application/json',
        data: JSON.stringify({ xdr: xdrText }),
        dataType: 'json',
        success: function(jsonData) {
            // Обрабатываем заголовки транзакции и операции, используя полученный JSON
            processOperations(jsonData);
        },
        error: function(xhr, status, error) {
            // В случае ошибки, показываем сообщение пользователю
            var errorMessage = xhr.status + ': ' + xhr.statusText;
            showToast('Ошибка при импорте XDR: ' + errorMessage, 'warning');
        }
    });
}

function processHeaders(jsonData) {
    // Удаляем все существующие блоки gather-block
    $('.gather-block').each(function() {
        $(this).closest('.card').remove();
    });
    blockCounter = 0;

    // Извлекаем sourceAccount, memo и его тип из объекта jsonData
    var sourceAccount = jsonData.attributes.sourceAccount;
    var memoType = jsonData.attributes.memoType ? jsonData.attributes.memoType.toLowerCase() : ''; // Преобразование в нижний регистр
    var memoContent = jsonData.attributes.memoContent || '';

    // Устанавливаем значения в соответствующие поля
    $('[id^="publicKey-"]').val(sourceAccount);
    $('#memo_type').val(memoType ? memoType : "none");
    $('#memo').val(memoContent);
    $('#sequence').val(jsonData.attributes.sequence || '');

    // Обновляем поле мемо на основе его типа
    updateMemoField(); // Эта функция должна быть определена в вашем коде
}

function importTransaction() {
    // Получаем XDR из текстового поля
    var xdrText = $('#xdr-input').val();

    // Отправляем XDR на сервер и ожидаем JSON в ответ
    $.ajax({
        url: '/lab/xdr_to_json',
        type: 'POST',
        contentType: 'application/json',
        data: JSON.stringify({ xdr: xdrText }),
        dataType: 'json',
        success: function(jsonData) {
            // Обрабатываем заголовки транзакции и операции, используя полученный JSON
            processHeaders(jsonData);
            processOperations(jsonData);
        },
        error: function(xhr, status, error) {
            // В случае ошибки, показываем сообщение пользователю
            var errorMessage = xhr.status + ': ' + xhr.statusText;
            showToast('Ошибка при импорте XDR: ' + errorMessage, 'warning');
        }
    });
}

function fetchSequence(buttonElement) {
    const publicKey = $('[id^="publicKey-"]').val();
    if (!publicKey || publicKey.length !== 56) {
        showToast('Please enter a valid public key first', 'warning');
        return;
    }

    $.ajax({
        url: `https://horizon.stellar.org/accounts/${publicKey}`,
        type: 'GET',
        success: function(response) {
            // Handle sequence as string to avoid BigInt precision issues
            const currentSequence = String(BigInt(response.sequence) + BigInt(1));
            $('#sequence').val(currentSequence).trigger('input');
            showToast(`Sequence updated to ${currentSequence}`, 'success');
        },
        error: function(xhr, status, error) {
            showToast('Failed to fetch sequence from Horizon', 'danger');
            console.error('Error fetching sequence:', error);
        }
    });
}

function initLab() {
    $(document).on('input change', '[data-type="publicKey"]', function() {
        updateLabSource($('.lab-pool, .lab-other'));
    });
    $('#lab-source').html(generateAccountSelector('publicKey', 'Source account'));
    LabEditor.init();
    if ($('#xdr-input').val().trim()) importTransaction();
}
