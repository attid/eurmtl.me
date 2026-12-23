from __future__ import annotations

import asyncio
import os
from uuid import uuid4

from loguru import logger
from quart import Blueprint, abort, jsonify, render_template, request, session

from other.config_reader import config, start_path
from other.grist_tools import load_user_from_grist
from other.qr_tools import create_beautiful_code
from other.stellar_soroban import submit_signed_transaction
from other.web_tools import http_session_manager
from services.contracts.flow_service import (
    PUBLIC_NETWORK_PASSPHRASE,
    ContractsFlowService,
)
from services.contracts.handlers.crowdfunding_contract import (
    CROWDFUNDING_SECTION_ID,
    get_crowdfunding_network,
    load_active_campaigns,
    load_campaign_detail,
    load_creation_terms,
    prepare_campaign_action,
    prepare_create_campaign,
    validate_action_form as validate_crowdfunding_action_form,
)
from services.contracts.handlers.mountain_contract import (
    choose_candidate_address,
    load_range,
    load_message,
    notify_mountain_message_change,
    prepare_capture_flow as prepare_mountain_capture_flow,
    validate_capture_form,
)
from services.contracts.handlers.swap_pool_contract import (
    SWAP_POOL_CONTRACT_ID,
    estimate_swap_exact_in,
    estimate_swap_exact_out,
    load_pool_overview as load_swap_pool_overview,
    prepare_swap_exact_in_flow,
    prepare_swap_exact_out_flow,
    validate_swap_exact_in_form,
    validate_swap_exact_out_form,
)
from services.contracts.registry import get_contract, list_public_contracts
from services.xdr_parser import is_valid_base64

blueprint = Blueprint("contracts", __name__)
MAINNET_RPC_URL = "https://soroban-rpc.mainnet.stellar.gateway.fm"
MOUNTAIN_CONTRACT_ID = "CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM"


def _resolve_swap_direction(direction: str) -> tuple[str, str]:
    normalized = direction.strip().upper()
    if normalized == "EURMTL_TO_USDM":
        return "EURMTL", "USDM"
    if normalized == "USDM_TO_EURMTL":
        return "USDM", "EURMTL"
    raise ValueError("Invalid swap direction")


async def _notify_mountain_message_if_changed(
    contract_id: str,
    message_result: dict,
) -> None:
    if contract_id != MOUNTAIN_CONTRACT_ID or not message_result.get("ok"):
        return

    notify_result = await notify_mountain_message_change(message_result["message"])
    if notify_result.get("error"):
        logger.warning(
            "mountain notification failed: reason={} error={}",
            notify_result.get("reason", ""),
            notify_result["error"],
        )


async def prepare_capture_flow(contract_id: str, form_data: dict) -> dict:
    marker = _get_contracts_session_marker()
    flow_service = ContractsFlowService()
    flow = flow_service.create_flow(
        session_marker=marker,
        contract_id=contract_id,
        action_name="capture",
        form_data=form_data,
    )
    callback_url = f"https://{config.domain}/contracts/callback/{flow['request_id']}"
    prepared = await prepare_mountain_capture_flow(
        contract_id=contract_id,
        user=form_data["user"],
        amount=form_data["amount"],
        msg=form_data["msg"],
        callback_url=callback_url,
    )
    qr_url = f"/static/qr/contracts-{flow['request_id']}.png"
    os.makedirs(os.path.join(start_path, "static", "qr"), exist_ok=True)
    qr_error = ""
    try:
        create_beautiful_code(qr_url, "Capture", prepared["uri"])
    except ValueError:
        qr_url = ""
        qr_error = "URI too long for QR generation"
    flow_service.update_flow_prepare_data(
        flow["request_id"],
        unsigned_xdr=prepared["xdr"],
        uri=prepared["uri"],
        qr_url=qr_url,
    )
    return {
        "request_id": flow["request_id"],
        "uri": prepared["uri"],
        "qr_url": qr_url,
        "qr_error": qr_error,
    }


async def prepare_swap_flow(action_name: str, form_data: dict) -> dict:
    marker = _get_contracts_session_marker()
    flow_service = ContractsFlowService()
    flow = flow_service.create_flow(
        session_marker=marker,
        contract_id=SWAP_POOL_CONTRACT_ID,
        action_name=action_name,
        form_data=form_data,
    )
    callback_url = f"https://{config.domain}/contracts/callback/{flow['request_id']}"
    if action_name == "swap":
        prepared = await prepare_swap_exact_in_flow(
            user=form_data["user"],
            from_token=form_data["from_token"],
            to_token=form_data["to_token"],
            amount_in=form_data["amount_in"],
            callback_url=callback_url,
            slippage_percent=form_data.get("slippage_percent", "1"),
        )
        qr_title = "Swap"
    else:
        prepared = await prepare_swap_exact_out_flow(
            user=form_data["user"],
            from_token=form_data["from_token"],
            to_token=form_data["to_token"],
            amount_out=form_data["amount_out"],
            callback_url=callback_url,
            slippage_percent=form_data.get("slippage_percent", "1"),
        )
        qr_title = "Swap exact out"
    qr_url = f"/static/qr/contracts-{flow['request_id']}.png"
    os.makedirs(os.path.join(start_path, "static", "qr"), exist_ok=True)
    qr_error = ""
    try:
        create_beautiful_code(qr_url, qr_title, prepared["uri"])
    except ValueError:
        qr_url = ""
        qr_error = "URI too long for QR generation"
    flow_service.update_flow_prepare_data(
        flow["request_id"],
        unsigned_xdr=prepared["xdr"],
        uri=prepared["uri"],
        qr_url=qr_url,
    )
    return {
        "request_id": flow["request_id"],
        "uri": prepared["uri"],
        "qr_url": qr_url,
        "qr_error": qr_error,
    }


def _finish_crowdfunding_flow(
    flow_service: ContractsFlowService,
    flow: dict,
    prepared: dict,
    qr_title: str,
) -> dict:
    qr_url = f"/static/qr/contracts-{flow['request_id']}.png"
    os.makedirs(os.path.join(start_path, "static", "qr"), exist_ok=True)
    qr_error = ""
    try:
        create_beautiful_code(qr_url, qr_title, prepared["uri"])
    except ValueError:
        qr_url = ""
        qr_error = "URI too long for QR generation"
    flow_service.update_flow_prepare_data(
        flow["request_id"],
        unsigned_xdr=prepared["xdr"],
        uri=prepared["uri"],
        qr_url=qr_url,
    )
    return {
        "request_id": flow["request_id"],
        "uri": prepared["uri"],
        "qr_url": qr_url,
        "qr_error": qr_error,
    }


async def _prepare_crowdfunding_create_flow(form_data: dict) -> dict:
    marker = _get_contracts_session_marker()
    network = get_crowdfunding_network()
    flow_service = ContractsFlowService()
    flow = flow_service.create_flow(
        session_marker=marker,
        contract_id=CROWDFUNDING_SECTION_ID,
        action_name="create_campaign",
        form_data=form_data,
        rpc_url=network["rpc_url"],
        network_passphrase=network["network_passphrase"],
    )
    callback_url = f"https://{config.domain}/contracts/callback/{flow['request_id']}"
    prepared = await prepare_create_campaign(
        form_data=form_data,
        callback_url=callback_url,
        origin_domain=config.domain,
        signer_secret=config.domain_key.get_secret_value(),
    )
    flow["contract_id"] = prepared["campaign_address"]
    result = _finish_crowdfunding_flow(flow_service, flow, prepared, "Create campaign")
    return {**result, "campaign_address": prepared["campaign_address"]}


async def _prepare_crowdfunding_action_flow(
    campaign_address: str,
    action_name: str,
    form_data: dict,
) -> dict:
    marker = _get_contracts_session_marker()
    network = get_crowdfunding_network()
    flow_service = ContractsFlowService()
    flow = flow_service.create_flow(
        session_marker=marker,
        contract_id=campaign_address,
        action_name=action_name,
        form_data=form_data,
        rpc_url=network["rpc_url"],
        network_passphrase=network["network_passphrase"],
    )
    callback_url = f"https://{config.domain}/contracts/callback/{flow['request_id']}"
    prepared = await prepare_campaign_action(
        campaign_address=campaign_address,
        action=action_name,
        form_data=form_data,
        callback_url=callback_url,
        origin_domain=config.domain,
        signer_secret=config.domain_key.get_secret_value(),
    )
    result = _finish_crowdfunding_flow(
        flow_service, flow, prepared, f"Campaign {action_name.replace('_', ' ')}"
    )
    # Для refund_chunk — адреса куска, чтобы страница показала их до подписи.
    for key in ("chunk", "investors"):
        if key in prepared:
            result[key] = prepared[key]
    return result


def _get_contracts_session_marker() -> str:
    marker = session.get("contracts_session_marker")
    if marker:
        return marker
    marker = uuid4().hex
    session["contracts_session_marker"] = marker
    return marker


def _get_logged_in_telegram_id() -> int:
    user_id = session.get("user_id")
    if user_id:
        try:
            return int(user_id)
        except (TypeError, ValueError):
            pass

    telegram_id = session.get("userdata", {}).get("id")
    if telegram_id:
        try:
            return int(telegram_id)
        except (TypeError, ValueError):
            pass

    return 0


async def _get_detected_user_address() -> str:
    telegram_id = _get_logged_in_telegram_id()
    if not telegram_id:
        return ""

    try:
        user = await load_user_from_grist(telegram_id=int(telegram_id))
    except Exception:
        return ""

    return user.account_id if user and user.account_id else ""


@blueprint.route("/contracts")
@blueprint.route("/contracts/")
async def contracts_index():
    return await render_template(
        "contracts_list.html",
        contracts=list_public_contracts(),
    )


@blueprint.route("/contracts/crowdfunding")
async def crowdfunding_index():
    network = {}
    error = ""
    campaigns = []
    terms = None
    try:
        network = get_crowdfunding_network()
    except ValueError as exc:
        error = str(exc)
    if network:
        try:
            campaigns, terms = await asyncio.gather(
                load_active_campaigns(), load_creation_terms()
            )
        except ValueError as exc:
            error = str(exc)
        except Exception as exc:
            logger.exception("Could not load crowdfunding campaigns: {}", str(exc))
            error = "Could not load active campaigns. Please try again."
    detected_user_address = await _get_detected_user_address()
    prefill_user = ContractsFlowService.pick_prefill_address(
        detected_address=detected_user_address,
        last_used_address=session.get("contracts_last_used_address", ""),
    )
    return await render_template(
        "crowdfunding_list.html",
        campaigns=campaigns,
        error=error,
        terms=terms,
        factory_address=network.get("factory_id", ""),
        network_label=network.get("label", ""),
        explorer=network.get("explorer", "public"),
        prefill_user=prefill_user,
        detected_user_address=detected_user_address,
    )


@blueprint.route("/contracts/crowdfunding/create")
async def crowdfunding_create():
    network = {}
    factory_address = ""
    not_configured = ""
    terms = None
    terms_error = ""
    try:
        network = get_crowdfunding_network()
        factory_address = network["factory_id"]
    except ValueError as exc:
        not_configured = str(exc)
    if factory_address:
        try:
            terms = await load_creation_terms()
        except Exception as exc:
            logger.exception("Could not load crowdfunding creation terms: {}", str(exc))
            terms_error = (
                "Could not load the creation fee and limits. Please try again."
            )
    detected_user_address = await _get_detected_user_address()
    prefill_user = ContractsFlowService.pick_prefill_address(
        detected_address=detected_user_address,
        last_used_address=session.get("contracts_last_used_address", ""),
    )
    return await render_template(
        "crowdfunding_create.html",
        prefill_user=prefill_user,
        detected_user_address=detected_user_address,
        factory_address=factory_address,
        not_configured=not_configured,
        terms=terms,
        terms_error=terms_error,
        network_label=network.get("label", ""),
    )


def _crowdfunding_create_form_data(form) -> dict:
    return {
        "creator": (form.get("creator") or "").strip(),
        "name": (form.get("name") or "").strip(),
        "description": (form.get("description") or "").strip(),
        "beneficiary": (form.get("beneficiary") or "").strip(),
        "target": (form.get("target") or "").strip(),
        "deadline": (form.get("deadline") or "").strip(),
        "allow_oversubscription": (form.get("allow_oversubscription") or "").strip(),
        "force_payout": (form.get("force_payout") or "").strip(),
    }


@blueprint.route("/contracts/crowdfunding/create/prepare", methods=["POST"])
async def crowdfunding_create_prepare():
    form_data = _crowdfunding_create_form_data(await request.form)
    try:
        result = await _prepare_crowdfunding_create_flow(form_data)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.exception(
            "Crowdfunding campaign creation preparation failed: {}", str(exc)
        )
        return jsonify({"ok": False, "error": str(exc)}), 500
    session["contracts_last_used_address"] = form_data["creator"]
    return jsonify({"ok": True, **result})


@blueprint.route("/contracts/crowdfunding/<campaign_address>")
async def crowdfunding_detail(campaign_address: str):
    investor_address = request.args.get("investor", "").strip()
    try:
        campaign = await load_campaign_detail(campaign_address, investor_address)
    except LookupError:
        abort(404)
    except ValueError as exc:
        return (
            await render_template(
                "crowdfunding_detail.html",
                campaign=None,
                error=str(exc),
                prefill_user="",
                detected_user_address="",
            ),
            400,
        )
    except Exception as exc:
        logger.exception(
            "Could not load crowdfunding campaign {}: {}",
            campaign_address,
            str(exc),
        )
        return (
            await render_template(
                "crowdfunding_detail.html",
                campaign=None,
                error="Could not load this campaign. Please try again.",
                prefill_user="",
                detected_user_address="",
            ),
            502,
        )
    detected_user_address = await _get_detected_user_address()
    prefill_user = ContractsFlowService.pick_prefill_address(
        detected_address=detected_user_address,
        last_used_address=session.get("contracts_last_used_address", ""),
    )
    return await render_template(
        "crowdfunding_detail.html",
        campaign=campaign,
        error="",
        prefill_user=prefill_user,
        detected_user_address=detected_user_address,
        investor_address=investor_address,
        network_label=get_crowdfunding_network()["label"],
        explorer=get_crowdfunding_network()["explorer"],
    )


@blueprint.route(
    "/contracts/crowdfunding/<campaign_address>/actions/<action>/prepare",
    methods=["POST"],
)
async def crowdfunding_action_prepare(campaign_address: str, action: str):
    form = await request.form
    form_data = {
        "user": (form.get("user") or "").strip(),
        "amount": (form.get("amount") or "").strip(),
        "chunk": (form.get("chunk") or "").strip(),
    }
    try:
        await load_campaign_detail(campaign_address)
        normalized = validate_crowdfunding_action_form(action, form_data)
        session["contracts_last_used_address"] = normalized["user"]
        result = await _prepare_crowdfunding_action_flow(
            campaign_address, action, form_data
        )
    except (LookupError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.exception(
            "Crowdfunding prepare failed: campaign={} action={} error={}",
            campaign_address,
            action,
            str(exc),
        )
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, **result})


@blueprint.route("/contracts/<contract_id>")
async def contract_detail(contract_id: str):
    contract = get_contract(contract_id)
    if contract is None:
        abort(404)

    message_result = {"ok": False, "message": "", "error": ""}
    range_result = {
        "ok": False,
        "min_amount_raw": "",
        "max_amount_raw": "",
        "min_amount_eurmtl": "",
        "max_amount_eurmtl": "",
        "error": "",
    }
    pool_overview = None
    if contract_id == MOUNTAIN_CONTRACT_ID:
        message_result = await load_message(contract_id)
        await _notify_mountain_message_if_changed(contract_id, message_result)
        range_result = await load_range(contract_id)
    if contract_id == SWAP_POOL_CONTRACT_ID:
        pool_overview = await load_swap_pool_overview()

    detected_user_address = await _get_detected_user_address()
    prefill_user = choose_candidate_address(
        detected_address=detected_user_address,
        session_address=session.get("contracts_last_used_address", ""),
    )

    return await render_template(
        "contract_detail.html",
        contract=contract,
        message_result=message_result,
        range_result=range_result,
        pool_overview=pool_overview,
        prefill_user=prefill_user,
        detected_user_address=detected_user_address,
    )


@blueprint.route("/contracts/<contract_id>/actions/message")
async def contract_message_action(contract_id: str):
    contract = get_contract(contract_id)
    if contract is None:
        abort(404)

    message_result = await load_message(contract_id)
    await _notify_mountain_message_if_changed(contract_id, message_result)
    return jsonify(message_result)


@blueprint.route("/contracts/<contract_id>/actions/range")
async def contract_range_action(contract_id: str):
    contract = get_contract(contract_id)
    if contract is None:
        abort(404)

    return jsonify(await load_range(contract_id))


@blueprint.route("/contracts/<contract_id>/actions/estimate-swap", methods=["POST"])
async def contract_estimate_swap(contract_id: str):
    if contract_id != SWAP_POOL_CONTRACT_ID:
        abort(404)
    form = await request.form
    try:
        from_token, to_token = _resolve_swap_direction(form.get("direction") or "")
    except ValueError:
        from_token = (form.get("from_token") or "").strip()
        to_token = (form.get("to_token") or "").strip()
    return jsonify(
        await estimate_swap_exact_in(
            from_token=from_token,
            to_token=to_token,
            amount_in=(form.get("amount_in") or "").strip(),
        )
    )


@blueprint.route(
    "/contracts/<contract_id>/actions/estimate-swap-strict-receive", methods=["POST"]
)
async def contract_estimate_swap_strict_receive(contract_id: str):
    if contract_id != SWAP_POOL_CONTRACT_ID:
        abort(404)
    form = await request.form
    try:
        from_token, to_token = _resolve_swap_direction(form.get("direction") or "")
    except ValueError:
        from_token = (form.get("from_token") or "").strip()
        to_token = (form.get("to_token") or "").strip()
    return jsonify(
        await estimate_swap_exact_out(
            from_token=from_token,
            to_token=to_token,
            amount_out=(form.get("amount_out") or "").strip(),
        )
    )


@blueprint.route("/contracts/<contract_id>/actions/swap/prepare", methods=["POST"])
async def contract_swap_prepare(contract_id: str):
    if contract_id != SWAP_POOL_CONTRACT_ID:
        abort(404)

    form = await request.form
    try:
        from_token, to_token = _resolve_swap_direction(form.get("direction") or "")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    user = (form.get("user") or "").strip()
    amount_in = (form.get("amount_in") or "").strip()
    slippage_percent = (form.get("slippage") or "1").strip()
    error = validate_swap_exact_in_form(user, amount_in, slippage_percent)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    session["contracts_last_used_address"] = user
    _get_contracts_session_marker()

    try:
        result = await prepare_swap_flow(
            "swap",
            {
                "user": user,
                "from_token": from_token,
                "to_token": to_token,
                "amount_in": amount_in,
                "slippage_percent": slippage_percent,
                "direction": (form.get("direction") or "").strip(),
            },
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    return jsonify({"ok": True, "qr_error": "", **result})


@blueprint.route(
    "/contracts/<contract_id>/actions/swap-strict-receive/prepare", methods=["POST"]
)
async def contract_swap_strict_receive_prepare(contract_id: str):
    if contract_id != SWAP_POOL_CONTRACT_ID:
        abort(404)

    form = await request.form
    try:
        from_token, to_token = _resolve_swap_direction(form.get("direction") or "")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    user = (form.get("user") or "").strip()
    amount_out = (form.get("amount_out") or "").strip()
    slippage_percent = (form.get("slippage") or "1").strip()
    error = validate_swap_exact_out_form(user, amount_out, slippage_percent)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    session["contracts_last_used_address"] = user
    _get_contracts_session_marker()

    try:
        result = await prepare_swap_flow(
            "swap_strict_receive",
            {
                "user": user,
                "from_token": from_token,
                "to_token": to_token,
                "amount_out": amount_out,
                "slippage_percent": slippage_percent,
                "direction": (form.get("direction") or "").strip(),
            },
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    return jsonify({"ok": True, "qr_error": "", **result})


@blueprint.route("/contracts/<contract_id>/actions/capture/prepare", methods=["POST"])
async def contract_capture_prepare(contract_id: str):
    contract = get_contract(contract_id)
    if contract is None:
        abort(404)

    form = await request.form
    user = (form.get("user") or "").strip()
    amount = (form.get("amount") or "").strip()
    msg = (form.get("msg") or "").strip()

    range_result = await load_range(contract_id)
    if not range_result["ok"]:
        return jsonify({"ok": False, "error": range_result["error"]}), 400

    error = validate_capture_form(
        user,
        amount,
        msg,
        min_amount_raw=range_result["min_amount_raw"],
        max_amount_raw=range_result["max_amount_raw"],
    )
    if error:
        return jsonify({"ok": False, "error": error}), 400

    session["contracts_last_used_address"] = user
    _get_contracts_session_marker()

    try:
        result = await prepare_capture_flow(
            contract_id,
            {"user": user, "amount": amount, "msg": msg},
        )
    except Exception as exc:
        logger.exception(
            "contracts capture prepare failed: contract_id={} user={} amount={} msg={} error={}",
            contract_id,
            user,
            amount,
            msg,
            str(exc),
        )
        return jsonify({"ok": False, "error": str(exc)}), 500

    return jsonify({"ok": True, "qr_error": "", **result})


@blueprint.route("/contracts/flow/<request_id>/status")
async def contracts_flow_status(request_id: str):
    marker = _get_contracts_session_marker()
    flow = ContractsFlowService().get_flow(request_id, session_marker=marker)
    if flow is None:
        return jsonify({"ok": False, "error": "Flow not found"}), 404
    return jsonify({"ok": True, "flow": flow})


@blueprint.route("/contracts/send", methods=["GET", "POST"])
async def contracts_send_page():
    form_xdr = ""
    submit_result = None

    if request.method == "POST":
        form = await request.form
        form_xdr = (form.get("signed_xdr") or "").strip()
        if not form_xdr or not is_valid_base64(form_xdr):
            submit_result = {
                "ok": False,
                "tx_hash": "",
                "error": "Invalid or missing base64 data",
            }
        else:
            logger.info(
                "contracts send page submit requested: xdr_length={}",
                len(form_xdr),
            )
            submit_result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr=form_xdr,
            )
            logger.info(
                "contracts send page submit result: ok={} tx_hash={} error={}",
                submit_result["ok"],
                submit_result["tx_hash"],
                submit_result["error"],
            )

    return await render_template(
        "contracts_send.html",
        signed_xdr=form_xdr,
        submit_result=submit_result,
    )


@blueprint.route("/contracts/flow/<request_id>/mmwb", methods=["POST"])
async def contracts_flow_mmwb(request_id: str):
    marker = _get_contracts_session_marker()
    flow = ContractsFlowService().get_flow(request_id, session_marker=marker)
    if flow is None:
        return jsonify({"ok": False, "error": "Flow not found"}), 404
    if not flow.get("uri"):
        return jsonify({"ok": False, "error": "Flow has no prepared URI"}), 400

    response = await http_session_manager.get_web_request(
        "POST",
        f"https://{config.domain}/remote/sep07/add",
        json={"uri": flow["uri"]},
        return_type="json",
    )
    if response.status != 200 or not response.data.get("SUCCESS"):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": response.data.get(
                        "message", "Failed to generate MMWB link"
                    ),
                }
            ),
            400,
        )

    return jsonify({"ok": True, "url": response.data["url"]})


@blueprint.route("/contracts/callback/<request_id>", methods=["POST"])
async def contracts_callback(request_id: str):
    form = await request.form
    signed_xdr = form.get("xdr") or ""
    if not signed_xdr or not is_valid_base64(signed_xdr):
        return jsonify({"ok": False, "error": "Invalid or missing base64 data"}), 400

    flow_service = ContractsFlowService()
    flow = flow_service.get_flow_for_callback(request_id)
    if flow is None:
        return jsonify({"ok": False, "error": "Flow not found"}), 404

    submit_result = await submit_signed_transaction(
        rpc_url=flow.get("rpc_url") or MAINNET_RPC_URL,
        signed_xdr=signed_xdr,
        network_passphrase=flow.get("network_passphrase") or PUBLIC_NETWORK_PASSPHRASE,
    )
    if submit_result["ok"]:
        flow_service.update_flow_result(
            request_id,
            status="submitted",
            tx_hash=submit_result["tx_hash"],
            error_message="",
            signed_xdr=signed_xdr,
        )
        return jsonify(
            {
                "ok": True,
                "status": "submitted",
                "tx_hash": submit_result["tx_hash"],
            }
        )

    flow_service.update_flow_result(
        request_id,
        status="failed",
        tx_hash="",
        error_message=submit_result["error"],
        signed_xdr=signed_xdr,
    )
    return jsonify(
        {
            "ok": False,
            "status": "failed",
            "error": submit_result["error"],
        }
    ), 400
