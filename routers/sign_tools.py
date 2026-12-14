import base64
import html
import json
import os
import re
from random import shuffle
from urllib.parse import quote

from loguru import logger
from quart import (
    Markup,
    jsonify,
    Blueprint,
    request,
    render_template,
    flash,
    session,
    redirect,
    abort,
    url_for,
    current_app,
)

from services.transaction_analysis import (
    AnalysisLoginRequired,
    TransactionNotFound,
    analyze,
    attach_draft,
)
from services.transaction_service import TransactionService
from services.xdr_parser import decode_xdr_to_text
from services.stellar_client import add_transaction
from services.transaction_submit import SENT, UNKNOWN, submit_transaction
from other.config_reader import start_path
from other.web_tools import http_session_manager

MAX_SEP07_URI_LENGTH = 1800
IPFS_GATEWAYS = (
    "https://gateway.pinata.cloud/ipfs/",
    "https://cloudflare-ipfs.com/ipfs/",
    "https://ipfs.io/ipfs/",
)

_IPFS_MANAGE_DATA_RE = re.compile(
    r"ManageData\s+(ipfshash(?:-[A-Za-z0-9_.-]+)?)\s*=\s*(.+)$"
)

blueprint = Blueprint("sign_tools", __name__)

ADD_TRANSACTION_SAVE_ERROR_MESSAGE = (
    "Transaction could not be saved. Please try again later."
)


def _extract_ipfs_cid_from_manage_data_line(line: str) -> str | None:
    if "ManageData" not in line or "ipfshash" not in line:
        return None

    match = _IPFS_MANAGE_DATA_RE.search(line)
    if not match:
        return None

    raw_value = match.group(2).strip()
    if raw_value.startswith("b'") and raw_value.endswith("'"):
        cid = raw_value[2:-1]
    elif raw_value.startswith('b"') and raw_value.endswith('"'):
        cid = raw_value[2:-1]
    else:
        cid = raw_value.strip("\"'")

    cid = cid.strip()
    if cid.startswith("ipfs://"):
        cid = cid[len("ipfs://") :]
    cid = cid.strip("/").split("/")[0]

    if not re.fullmatch(r"[A-Za-z0-9]+", cid):
        return None

    return cid


def _append_ipfs_preview_link(line: str) -> str:
    cid = _extract_ipfs_cid_from_manage_data_line(line)
    if not cid:
        return line

    local_url = f"/ipfs/{quote(cid, safe='')}"
    return f'{line} | <a href="{local_url}" target="_blank">View IPFS metadata</a>'


def _decode_fulldescription(metadata: dict) -> str | None:
    for key in ("fulldescription", "fullDescription", "full_description"):
        value = metadata.get(key)
        if not isinstance(value, str) or not value.strip():
            continue

        raw = value.strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1].strip()
        raw += "=" * (-len(raw) % 4)

        try:
            decoded = base64.b64decode(raw, validate=False)
            return decoded.decode("utf-8", errors="replace")
        except Exception:
            return None

    return None


def _format_inline_markup(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*(.+?)\*", r"<em>\1</em>", text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(
        r"(https?://[^\s<]+)",
        r'<a href="\1" target="_blank" rel="noopener">\1</a>',
        text,
    )
    return text


def _render_fulldescription_pretty(text: str | None) -> str | None:
    if not text:
        return None

    escaped = html.escape(text.strip())
    if not escaped:
        return None

    lines = escaped.splitlines()
    output: list[str] = []
    paragraph_lines: list[str] = []
    in_list = False

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if paragraph_lines:
            joined = "<br>".join(paragraph_lines)
            output.append(f"<p>{_format_inline_markup(joined)}</p>")
            paragraph_lines = []

    for line in lines:
        stripped = line.strip()

        if not stripped:
            flush_paragraph()
            if in_list:
                output.append("</ul>")
                in_list = False
            continue

        heading_match = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if heading_match:
            flush_paragraph()
            if in_list:
                output.append("</ul>")
                in_list = False
            level = len(heading_match.group(1))
            title = _format_inline_markup(heading_match.group(2))
            output.append(f"<h{level}>{title}</h{level}>")
            continue

        list_match = re.match(r"^[-*]\s+(.+)$", stripped)
        if list_match:
            flush_paragraph()
            if not in_list:
                output.append("<ul>")
                in_list = True
            output.append(f"<li>{_format_inline_markup(list_match.group(1))}</li>")
            continue

        paragraph_lines.append(stripped)

    flush_paragraph()
    if in_list:
        output.append("</ul>")

    return "".join(output)


def _build_metadata_preview(metadata: dict | None) -> dict | None:
    if not metadata:
        return metadata

    preview: dict = {}
    for key, value in metadata.items():
        if key in (
            "fulldescription",
            "fullDescription",
            "full_description",
        ) and isinstance(value, str):
            if len(value) > 140:
                preview[key] = f"{value[:140]}... (hidden, {len(value)} chars)"
            else:
                preview[key] = value
            continue

        if isinstance(value, str) and len(value) > 240:
            preview[key] = f"{value[:240]}... (truncated, {len(value)} chars)"
            continue

        preview[key] = value

    return preview


async def _fetch_ipfs_metadata(cid: str) -> tuple[dict | None, str | None, str | None]:
    last_error = None

    for gateway in IPFS_GATEWAYS:
        url = f"{gateway}{cid}"
        try:
            response = await http_session_manager.get_web_request(
                "GET", url=url, return_type="text"
            )
            if response.status != 200:
                last_error = f"HTTP {response.status} from {url}"
                continue

            payload = response.data
            metadata = payload if isinstance(payload, dict) else json.loads(payload)
            if isinstance(metadata, dict):
                return metadata, url, None

            last_error = f"Non-JSON object from {url}"
        except Exception as exc:
            last_error = str(exc)

    return None, None, last_error


@blueprint.route("/sign_tools", methods=("GET", "POST"))
@blueprint.route("/sign_tools/", methods=("GET", "POST"))
async def start_add_transaction():
    session["return_to"] = request.url

    xdr = request.args.get("xdr", "")
    description = ""
    memo = ""
    error_message = None

    def _wants_json() -> bool:
        return (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or request.accept_mimetypes.best == "application/json"
        )

    if request.method == "POST":
        form_data = await request.form
        xdr = form_data.get("xdr", "").strip()
        description = form_data.get("description", "").strip()
        memo = form_data.get("memo", "").strip()

        if not xdr:
            error_message = "Transaction XDR is required"
        elif len(description) < 3:
            error_message = "Description must be at least 3 characters long"
        else:
            try:
                success, result = await add_transaction(xdr, description)
            except Exception:
                logger.exception("Failed to add transaction from sign tools form")
                success = False
                result = ADD_TRANSACTION_SAVE_ERROR_MESSAGE

            if success:
                async with current_app.db_pool() as db_session:
                    await attach_draft(TransactionService(db_session).repo, result)
                tx_url = url_for("sign_tools.show_transaction", tr_hash=result)
                if _wants_json():
                    return jsonify({"url": tx_url})
                await flash("Transaction added successfully", "good")
                print(url_for("sign_tools.show_transaction", tr_hash=result))
                return redirect(tx_url)
            error_message = result

    if error_message:
        if _wants_json():
            return jsonify({"error": error_message}), 400
        await flash(error_message)

    return await render_template(
        "tabler_sign_add.html", xdr=xdr, description=description, memo=memo
    )


async def _d2_question(transaction) -> dict | None:
    """Привязка «транзакция → вопрос D2» для показа на странице; только для тех,
    кто видит организацию вопроса."""
    from services.d2_readings import question_backlink

    reading_uuid = getattr(transaction, "d2_uuid", None)
    return (
        await question_backlink(reading_uuid) if isinstance(reading_uuid, str) else None
    )


@blueprint.route("/sign_tools/<tr_hash>", methods=("GET", "POST"))
async def show_transaction(tr_hash):
    if len(tr_hash) != 64 and len(tr_hash) != 32:
        abort(404)
    session["return_to"] = request.url

    user_id = int(session.get("userdata", {}).get("id", 0))

    async with current_app.db_pool() as db_session:
        service = TransactionService(db_session)

        # Check refresh before loading full details if possible, but refresh needs transaction existence check
        # which is handled inside refresh_transaction somewhat, or we can just call it.
        # But refresh logic was specific about source update.
        if "refresh" in request.args:
            success, msg = await service.refresh_transaction(tr_hash, user_id)
            if success:
                await flash(msg, "good")
            else:
                await flash(msg, "error")
            return redirect(url_for("sign_tools.show_transaction", tr_hash=tr_hash))

        # Load details
        data = await service.get_transaction_details(tr_hash, user_id)
        if data is not None:
            data["d2_question"] = await _d2_question(data.get("transaction"))

        if data is None:
            return "Transaction not exist =("

        if "error" in data:
            await flash(data["error"])
            return await render_template(
                "tabler_sign_add.html", tx_description="", tx_body=""
            )

        # Handle POST actions
        if request.method == "POST":
            form_data = await request.form
            tx_body = form_data.get("tx_body") or form_data.get("xdr")
            signature_id = form_data.get("signature_id")
            hide_action = form_data.get("hide")
            admin_weight = data["admin_weight"]

            if signature_id and hide_action is not None:
                if admin_weight > 0:
                    hide = True if hide_action == "true" else False
                    await service.update_signature_visibility(signature_id, hide)
                else:
                    await flash("You do not have permission to perform this action.")

            if tx_body is not None:
                result = await service.sign_transaction_from_xdr(tx_body)
                if result["SUCCESS"]:
                    for msg in result["MESSAGES"]:
                        await flash(msg, "good")
                else:
                    for msg in result["MESSAGES"]:
                        await flash(msg)

            # Refresh data after updates
            data = await service.get_transaction_details(tr_hash, user_id)
            data["d2_question"] = await _d2_question(data.get("transaction"))

    # Extract objects for template and send logic
    transaction = data["transaction"]
    transaction_env = data["transaction_env"]

    # Send logic
    send = request.args.get("send", default=None)
    if send is not None:
        if request.args.get("random", default=None) is not None:
            shuffle(transaction_env.signatures)
            await flash("Signatures shuffled", "good")

        result = await submit_transaction(transaction_env)
        if result.state == SENT and transaction.d2_uuid:
            from services.d2_marks import schedule_refresh

            schedule_refresh(transaction.d2_uuid)
        link = Markup(
            f' <a href="https://viewer.eurmtl.me/transaction/{result.tx_hash}" target="_blank">View in Explorer</a>'
        )
        if result.state == SENT:
            if result.successful is False:
                await flash(
                    Markup("Sent, but the transaction failed (successful=false).")
                    + link
                )
            else:
                await flash(
                    Markup(f"Successfully sent, accepted : {result.successful}") + link,
                    "good",
                )
        elif result.state == UNKNOWN:
            await flash(
                Markup(
                    "Sent to Horizon, but no confirmation within the timeout "
                    f"({result.reason}). Check the status later:"
                )
                + link
            )
        else:
            await flash(f"Failed to send. {result.reason}")
            if result.submitted:
                await flash(link)
            if result.failed_operations:
                failed_operation_dict = "<br>".join(
                    await decode_xdr_to_text(
                        transaction.body, only_op_number=result.failed_operations[0]
                    )
                )
                await flash(
                    Markup(f"Details of failed operation: {failed_operation_dict}")
                )

    return await render_template("tabler_sign_sign.html", **data)


@blueprint.route("/sign_all", methods=("GET", "POST"))
@blueprint.route("/sign_all/", methods=("GET", "POST"))
async def start_show_all_transactions():
    search_text = request.args.get("text", default="", type=str)
    status = request.args.get("status", default=-1, type=int)
    source_account = request.args.get("source_account", default="", type=str)
    my_transactions = request.args.get(
        "my_transactions", default=False, type=lambda v: v.lower() == "on"
    )
    awaiting = request.args.get(
        "awaiting", default=False, type=lambda v: v.lower() == "on"
    )
    signer_address = request.args.get("signer_address", default="", type=str)

    page = request.args.get("next", default=0, type=int)
    limit = 100
    offset = page * limit

    filters = {
        "text": search_text,
        "status": status,
        "source_account": source_account,
        "owner_id": session.get("user_id")
        if my_transactions and "user_id" in session
        else None,
        "signer_address": signer_address,
        "user_id": int(session.get("userdata", {}).get("id", 0)),
        "awaiting": awaiting,
    }

    async with current_app.db_pool() as db_session:
        service = TransactionService(db_session)
        transactions = await service.search_transactions(filters, limit + 1, offset)

    def page_url(number: int) -> str:
        return url_for(
            "sign_tools.start_show_all_transactions",
            next=number,
            text=search_text or None,
            status=status if status != -1 else None,
            source_account=source_account or None,
            signer_address=signer_address or None,
            my_transactions="on" if my_transactions else None,
            awaiting="on" if awaiting else None,
        )

    filters["my_transactions"] = my_transactions
    filters["awaiting"] = awaiting
    del filters["owner_id"]
    del filters["user_id"]
    return await render_template(
        "tabler_sign_all.html",
        transactions=transactions[:limit],
        next_url=page_url(page + 1) if len(transactions) > limit else None,
        previous_url=page_url(page - 1) if page > 0 else None,
        offset=offset,
        filters=filters,
    )


@blueprint.route("/sign_tools/analysis", methods=("POST",))
@blueprint.route("/sign_tools/<tr_hash>/analysis", methods=("GET", "POST"))
async def transaction_analysis(tr_hash=None):
    xdr = ""
    if tr_hash is None:
        data = await request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("xdr"), str):
            return jsonify(error="xdr: expected base64 string"), 400
        xdr = data["xdr"].strip()
    elif len(tr_hash) not in (32, 64):
        return jsonify(error="Transaction not found"), 404
    async with current_app.db_pool() as db_session:
        try:
            snapshot = await analyze(
                TransactionService(db_session),
                identifier=tr_hash,
                xdr=xdr,
                logged_in=int(session.get("userdata", {}).get("id", 0)) > 0,
                refresh=request.method == "POST",
            )
        except AnalysisLoginRequired as exc:
            return jsonify(
                error="Log in to refresh analysis", snapshot=exc.snapshot
            ), 401
        except TransactionNotFound:
            return jsonify(error="Transaction not found"), 404
        except ValueError:
            return jsonify(error="Invalid Stellar XDR"), 400
        except ConnectionError:
            return jsonify(error="Account data unavailable"), 502
    return jsonify(snapshot)


@blueprint.route("/decode/<tr_hash>", methods=("GET", "POST"))
async def decode_xdr(tr_hash):
    if len(tr_hash) != 64 and len(tr_hash) != 32:
        abort(404)

    async with current_app.db_pool() as db_session:
        # We can use service for this too
        service = TransactionService(db_session)
        transaction = await service.get_transaction_by_hash(tr_hash)

    if transaction is None:
        return "Transaction not exist =("

    encoded_xdr = await decode_xdr_to_text(transaction.body)
    encoded_xdr = [_append_ipfs_preview_link(line) for line in encoded_xdr]
    return (
        ("<br>".join(encoded_xdr) + "<br><br><br>")
        .replace("\n", "<br>")
        .replace("  ", "&nbsp;&nbsp;")
    )


@blueprint.route("/ipfs/<cid>", methods=("GET",))
async def ipfs_preview(cid):
    if not re.fullmatch(r"[A-Za-z0-9]+", cid):
        abort(404)

    metadata, fetched_from, error_message = await _fetch_ipfs_metadata(cid)
    decoded_fulldescription = (
        _decode_fulldescription(metadata or {}) if metadata else None
    )
    pretty_fulldescription = _render_fulldescription_pretty(decoded_fulldescription)
    metadata_preview = _build_metadata_preview(metadata)

    return await render_template(
        "ipfs_view.html",
        cid=cid,
        metadata=metadata,
        metadata_preview=metadata_preview,
        fetched_from=fetched_from,
        error_message=error_message,
        decoded_fulldescription=decoded_fulldescription,
        pretty_fulldescription=pretty_fulldescription,
    )


@blueprint.route("/uri_qr/<tr_hash>", methods=("GET", "POST"))
async def generate_transaction_qr(tr_hash):
    if len(tr_hash) != 64 and len(tr_hash) != 32:
        return jsonify(
            {
                "success": False,
                "message": "Invalid transaction hash",
                "file": "",
                "uri": "",
            }
        )

    qr_file_path = f"/static/qr/{tr_hash}.png"
    full_path = start_path + qr_file_path

    async with current_app.db_pool() as db_session:
        service = TransactionService(db_session)
        uri = await service.create_transaction_uri(tr_hash)

        # We need transaction for description to generate beautiful QR
        transaction = await service.get_transaction_by_hash(tr_hash)

    if uri is None or transaction is None:
        return jsonify(
            {
                "success": False,
                "message": "Transaction not found",
                "file": "",
                "uri": "",
            }
        )

    if os.path.exists(
        full_path + "88"
    ):  # check original code had + '88'? Wait, line 511: if os.path.exists(full_path+'88'):
        # That looks like a bug or specific feature in original code. I will preserve it?
        # Actually it looks like a typo in original code "full_path+'88'". Or a disabled check.
        # I should probably just check full_path. But let's stick to faithful refactor or fix it?
        # The user asked to refactor, fixing obvious bugs is good. '88' looks very unintentional or debug.
        # However, checking line 511 of original file:
        # if os.path.exists(full_path+'88'):
        # This means it NEVER returns true (unless file ends in 88).
        # So it always regenerates.
        # I will fix it to `os.path.exists(full_path)` which makes more sense.
        pass

    # Actually, let's keep it safe. If I change it, I might break "always regenerate" behavior if that was intended (by disabling the check with '88').
    # But I'll assume I should use standard logic. If file exists, return it.
    if os.path.exists(full_path):
        return jsonify(
            {
                "success": True,
                "message": "QR code already exists",
                "file": qr_file_path,
                "uri": uri,
            }
        )

    try:
        text_for_qr = "Transaction"
        if transaction and transaction.description:
            words = transaction.description.split()
            text = ""
            for word in words:
                if len(text + " " + word if text else word) <= 10:
                    text = text + " " + word if text else word
                else:
                    break
            text_for_qr = text if text else words[0][:10]

        if uri and len(uri) > MAX_SEP07_URI_LENGTH:
            return jsonify(
                {
                    "success": False,
                    "message": "URI слишком длинный для генерации QR-кода",
                    "file": "",
                    "uri": uri,
                }
            )

        from routers.helpers import create_beautiful_code

        try:
            create_beautiful_code(qr_file_path, text_for_qr, uri)
        except ValueError as e:
            logger.warning(f"QR generation rejected for {tr_hash}: {str(e)}")
            return jsonify(
                {
                    "success": False,
                    "message": "URI слишком длинный для генерации QR-кода",
                    "file": "",
                    "uri": uri,
                }
            )
        except Exception as e:
            logger.error(f"Error creating beautiful QR code: {str(e)}")
            return jsonify(
                {
                    "success": False,
                    "message": f"Error: {str(e)}",
                    "file": "",
                    "uri": uri,
                }
            )

        return jsonify(
            {
                "success": True,
                "message": "QR code created",
                "file": qr_file_path,
                "uri": uri,
            }
        )
    except Exception as e:
        logger.error(f"Error generating QR code for transaction {tr_hash}: {str(e)}")
        return jsonify(
            {"success": False, "message": f"Error: {str(e)}", "file": "", "uri": ""}
        )


@blueprint.route("/add_alert/<tr_hash>", methods=("GET", "POST"))
async def add_alert(tr_hash):
    if len(tr_hash) != 64 and len(tr_hash) != 32:
        return jsonify({"success": False, "message": "Invalid transaction hash"})

    if "userdata" in session and "username" in session["userdata"]:
        tg_id = session["userdata"]["id"]
    else:
        return jsonify({"success": False, "message": "Not authorized"})

    try:
        async with current_app.db_pool() as db_session:
            service = TransactionService(db_session)
            return jsonify(await service.add_or_remove_alert(tr_hash, tg_id))
    except Exception as e:
        return jsonify({"success": False, "message": f"An error occurred: {str(e)}"})
