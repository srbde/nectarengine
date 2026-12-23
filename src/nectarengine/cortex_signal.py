"""Cortex Signal (``cortex_signal_v1``) Hive-Engine helpers for ``nectarengine``.

Provides the Hive-Engine sidechain half of Cortex Signal protocol support:
- Exact integer base-unit amount parsing and formatting (``parse_units``, ``format_units``)
- Deterministic ``proposal_id`` derivation and strict ``cortex-signal:<id>`` memo helpers
- Fee-transfer payload and Active-key ``Custom_json`` operation builders (fixed ``open.mithril``)
- Sidechain transfer verification via ``Api.get_transaction_info`` (including batch ``<txid>-<index>``)
- Batch ``{ liquid_raw, staked_raw }`` balance fetcher in exact integer base units
- Normalized token metadata fetcher (``issuer``, ``precision``, ``supply``, ``circulatingSupply``, ``stakingEnabled``)
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from nectarbase.operations import Custom_json

from .api import Api

FEE_DESTINATION = "open.mithril"
MEMO_PREFIX = "cortex-signal:"
SSC_CUSTOM_JSON_ID = "ssc-mainnet-hive"

VOTING_MODE_SINGLE = "single"
WEIGHT_MODE_STAKED_ONLY = "staked_only"

SYMBOL_REGEX = re.compile(r"^[A-Z0-9._-]{1,20}\Z")
NFT_SYMBOL_REGEX = re.compile(r"^[A-Z0-9]{1,10}\Z")
PROPOSAL_ID_REGEX = re.compile(r"^[a-f0-9]{64}\Z")
HIVE_ACCOUNT_SEGMENT_REGEX = re.compile(r"^[a-z][a-z0-9-]{1,14}[a-z0-9]\Z")
DECIMAL_STRING_REGEX = re.compile(r"^\d+(?:\.\d+)?\Z")
MAX_PRECISION = 30

VerificationStatus = Literal["ok", "failed", "not_found"]


@dataclass(frozen=True)
class TransferVerificationResult:
    """Result of verifying a Hive-Engine sidechain transfer via ``get_transaction_info``."""

    status: VerificationStatus
    ok: bool
    txid: str
    reason: str | None = None
    errors: list[str] = field(default_factory=list)
    transaction: dict[str, Any] | None = None


@dataclass(frozen=True)
class TokenMetadata:
    """Normalized Hive-Engine token metadata required by Cortex Signal."""

    symbol: str
    name: str
    issuer: str
    precision: int
    supply: str
    circulating_supply: str
    total_staked: str
    staking_enabled: bool
    delegation_enabled: bool = False
    max_supply: str | None = None
    metadata: dict[str, Any] | None = None
    is_legacy_bridge: bool = False
    supply_raw: int = 0
    circulating_supply_raw: int = 0
    total_staked_raw: int = 0
    transferable: bool | None = None
    transfers_enabled: bool | None = None
    frozen: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a dict using the Hive-Engine camelCase field names alongside raw base units."""
        data: dict[str, Any] = {
            "symbol": self.symbol,
            "name": self.name,
            "issuer": self.issuer,
            "precision": self.precision,
            "supply": self.supply,
            "circulatingSupply": self.circulating_supply,
            "maxSupply": self.max_supply,
            "totalStaked": self.total_staked,
            "stakingEnabled": self.staking_enabled,
            "delegationEnabled": self.delegation_enabled,
            "metadata": self.metadata,
            "isLegacyBridge": self.is_legacy_bridge,
            "supply_raw": self.supply_raw,
            "circulating_supply_raw": self.circulating_supply_raw,
            "total_staked_raw": self.total_staked_raw,
        }
        if self.transferable is not None:
            data["transferable"] = self.transferable
        if self.transfers_enabled is not None:
            data["transfersEnabled"] = self.transfers_enabled
        if self.frozen is not None:
            data["frozen"] = self.frozen
        return data


# ---------------------------------------------------------------------------
# Exact integer base-unit helpers (no floating point)
# ---------------------------------------------------------------------------


def assert_valid_precision(precision: int) -> None:
    """Validate that a token precision is an integer between 0 and 30 inclusive."""
    if isinstance(precision, bool) or not isinstance(precision, int):
        raise ValueError(
            f"Invalid precision: {precision!r}. Expected integer between 0 and {MAX_PRECISION}."
        )
    if precision < 0 or precision > MAX_PRECISION:
        raise ValueError(
            f"Invalid precision: {precision}. Expected integer between 0 and {MAX_PRECISION}."
        )


def parse_units(value: str, precision: int) -> int:
    """Parse a non-negative decimal token string (e.g. ``"1.000"``) into integer base units.

    Strictly rejects floats, ints, negative values, whitespace, scientific notation,
    and values with more fractional digits than ``precision``. Never uses ``float``.
    """
    assert_valid_precision(precision)

    if not isinstance(value, str):
        raise TypeError(f"Token amount must be a string, received {type(value).__name__}.")

    if not DECIMAL_STRING_REGEX.fullmatch(value):
        raise ValueError(f'Invalid decimal token amount: "{value}".')

    if "." not in value:
        return int(value) * (10**precision)

    if precision == 0:
        raise ValueError(
            f'Amount "{value}" contains fractional digits, which is invalid for precision 0.'
        )

    int_part, frac_part = value.split(".", 1)
    if len(frac_part) > precision:
        raise ValueError(
            f'Amount "{value}" exceeds precision {precision} ({len(frac_part)} fractional digits).'
        )

    return int(int_part + frac_part.ljust(precision, "0"))


def format_units(raw: int, precision: int) -> str:
    """Format integer base units into a fixed-precision decimal string without floating point."""
    assert_valid_precision(precision)

    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"Raw token amount must be an int, received {type(raw).__name__}.")

    if precision == 0:
        return str(raw)

    is_negative = raw < 0
    abs_str = str(-raw if is_negative else raw).rjust(precision + 1, "0")
    split_at = len(abs_str) - precision
    int_part = abs_str[:split_at]
    frac_part = abs_str[split_at:]
    return f"{'-' if is_negative else ''}{int_part}.{frac_part}"


# ---------------------------------------------------------------------------
# Identifiers, canonical JSON, proposal_id, and memo helpers
# ---------------------------------------------------------------------------


def is_valid_symbol(symbol: Any) -> bool:
    """Validate an uppercase Hive-Engine token symbol (``^[A-Z0-9._-]{1,20}$``)."""
    return isinstance(symbol, str) and bool(SYMBOL_REGEX.fullmatch(symbol))


def is_valid_hive_account(name: Any) -> bool:
    """Validate a Hive account name (3-16 chars, dot-separated valid segments)."""
    if not isinstance(name, str) or len(name) < 3 or len(name) > 16:
        return False
    return all(bool(HIVE_ACCOUNT_SEGMENT_REGEX.fullmatch(seg)) for seg in name.split("."))


def is_valid_proposal_id(proposal_id: Any) -> bool:
    """Validate a lowercase 64-character SHA-256 hex proposal ID."""
    return isinstance(proposal_id, str) and bool(PROPOSAL_ID_REGEX.fullmatch(proposal_id))


def is_legacy_bridge_symbol(symbol: Any) -> bool:
    """Return True if ``symbol`` represents a legacy custodial bridge token (e.g. ``SWAP.HIVE``)."""
    return isinstance(symbol, str) and symbol.upper().startswith("SWAP.")


def canonical_json(value: Any) -> str:
    """Serialize ``value`` to deterministic UTF-8 canonical JSON (sorted keys, no whitespace)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    """Return lowercase 64-char hex SHA-256 of UTF-8 ``text``."""
    if not isinstance(text, str):
        raise TypeError(f"sha256_hex expects a str, received {type(text).__name__}.")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_proposal_id(
    *,
    author: str,
    symbol: str,
    title: str,
    options: list[str],
    starts_at: str,
    ends_at: str,
    summary: str | None = "",
    voting_mode: str | None = VOTING_MODE_SINGLE,
    weight_mode: str | None = WEIGHT_MODE_STAKED_ONLY,
) -> str:
    """Compute the deterministic lowercase hex SHA-256 ``proposal_id``."""
    canonical_obj = {
        "author": author,
        "ends_at": ends_at,
        "options": list(options),
        "starts_at": starts_at,
        "summary": "" if summary is None else summary,
        "symbol": symbol,
        "title": title,
        "voting_mode": VOTING_MODE_SINGLE if voting_mode is None else voting_mode,
        "weight_mode": WEIGHT_MODE_STAKED_ONLY if weight_mode is None else weight_mode,
    }
    return sha256_hex(canonical_json(canonical_obj))


def format_fee_memo(proposal_id: str) -> str:
    """Build the required transfer memo ``cortex-signal:<proposal_id>``."""
    if not is_valid_proposal_id(proposal_id):
        raise ValueError('Field "proposal_id" must be a lowercase 64-character SHA-256 hex string.')
    return f"{MEMO_PREFIX}{proposal_id}"


def parse_fee_memo(memo: Any) -> str | None:
    """Strictly extract a validated ``proposal_id`` from ``cortex-signal:<64-hex>``."""
    if not isinstance(memo, str) or not memo.startswith(MEMO_PREFIX):
        return None
    proposal_id = memo[len(MEMO_PREFIX) :]
    return proposal_id if is_valid_proposal_id(proposal_id) else None


# ---------------------------------------------------------------------------
# Fee-transfer builder
# ---------------------------------------------------------------------------


def build_fee_transfer_payload(
    *,
    symbol: str,
    quantity: str,
    precision: int,
    proposal_id: str,
    to: str = FEE_DESTINATION,
) -> dict[str, Any]:
    """Build the Hive-Engine ``ssc-mainnet-hive`` ``tokens.transfer`` payload for a proposal fee.

    Validates ``symbol``, ``to == "open.mithril"``, ``proposal_id``, and parses/formats
    ``quantity`` against ``precision`` using exact integer base-unit math (never floats).
    """
    if not is_valid_symbol(symbol):
        raise ValueError('Field "symbol" must be an uppercase token symbol.')
    if to != FEE_DESTINATION:
        raise ValueError(
            f'Proposal fee destination is fixed to "{FEE_DESTINATION}", received "{to}".'
        )
    if not is_valid_proposal_id(proposal_id):
        raise ValueError('Field "proposal_id" must be a lowercase 64-character SHA-256 hex string.')

    raw = parse_units(quantity, precision)
    if raw <= 0:
        raise ValueError('Fee "quantity" must be strictly positive.')

    return {
        "contractName": "tokens",
        "contractAction": "transfer",
        "contractPayload": {
            "symbol": symbol,
            "to": to,
            "quantity": format_units(raw, precision),
            "memo": format_fee_memo(proposal_id),
        },
    }


def build_fee_transfer_op(
    from_account: str,
    *,
    symbol: str,
    quantity: str,
    precision: int,
    proposal_id: str,
    to: str = FEE_DESTINATION,
    ssc_custom_json_id: str = SSC_CUSTOM_JSON_ID,
) -> Custom_json:
    """Build an Active-key ``Custom_json`` operation for a Cortex Signal proposal fee transfer."""
    if not is_valid_hive_account(from_account):
        raise ValueError('Field "from_account" must be a valid Hive account name.')
    payload = build_fee_transfer_payload(
        symbol=symbol,
        quantity=quantity,
        precision=precision,
        proposal_id=proposal_id,
        to=to,
    )
    return Custom_json(
        required_auths=[from_account],
        required_posting_auths=[],
        id=ssc_custom_json_id,
        json=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
    )


# ---------------------------------------------------------------------------
# Sidechain transfer verification, balances, and token metadata
# ---------------------------------------------------------------------------


def _safe_parse_json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def verify_transfer(
    api: Api,
    txid: str,
    *,
    action_index: int = 0,
    expected_from: str | None = None,
    expected_to: str | None = None,
    expected_symbol: str | None = None,
    expected_quantity: str | None = None,
    expected_memo: str | None = None,
) -> TransferVerificationResult:
    """Verify a Hive-Engine sidechain transaction via ``Api.get_transaction_info``.

    For batch ``custom_json`` transactions containing multiple actions, pass ``action_index > 0``
    so the lookup uses ``<txid>-<action_index>`` per Hive-Engine convention.

    Returns a ``TransferVerificationResult`` with ``status`` in ``{"ok", "failed", "not_found"}``.
    """
    if not isinstance(txid, str) or not txid.strip():
        raise ValueError("txid must be a non-empty string.")
    if isinstance(action_index, bool) or not isinstance(action_index, int) or action_index < 0:
        raise ValueError("action_index must be a non-negative integer.")

    lookup_id = f"{txid}-{action_index}" if action_index > 0 else txid
    info = api.get_transaction_info(lookup_id)

    if not info or not isinstance(info, dict):
        return TransferVerificationResult(
            status="not_found",
            ok=False,
            txid=lookup_id,
            reason="not_found",
            transaction=None,
        )

    raw_logs = info.get("logs")
    parsed_logs: dict[str, Any] | None = None
    if raw_logs is not None and raw_logs != "":
        if isinstance(raw_logs, dict):
            parsed_logs = raw_logs
        elif isinstance(raw_logs, str):
            try:
                decoded = json.loads(raw_logs)
            except ValueError:
                return TransferVerificationResult(
                    status="failed",
                    ok=False,
                    txid=lookup_id,
                    reason="invalid_logs",
                    errors=["Sidechain transaction logs are not valid JSON."],
                    transaction=info,
                )
            if not isinstance(decoded, dict):
                return TransferVerificationResult(
                    status="failed",
                    ok=False,
                    txid=lookup_id,
                    reason="invalid_logs",
                    errors=["Sidechain transaction logs must be a JSON object."],
                    transaction=info,
                )
            parsed_logs = decoded

    if parsed_logs is not None:
        log_errors = parsed_logs.get("errors")
        if isinstance(log_errors, list) and len(log_errors) > 0:
            return TransferVerificationResult(
                status="failed",
                ok=False,
                txid=lookup_id,
                reason="sidechain_tx_failed",
                errors=[str(e) for e in log_errors],
                transaction=info,
            )

    has_expectations = any(
        val is not None
        for val in (expected_from, expected_to, expected_symbol, expected_quantity, expected_memo)
    )
    if has_expectations:
        mismatches: list[str] = []
        if info.get("contract") != "tokens" or info.get("action") != "transfer":
            mismatches.append(
                f"Expected tokens.transfer, got {info.get('contract')}.{info.get('action')}."
            )
        if expected_from is not None:
            sender = str(info.get("sender") or "").lower()
            if sender != expected_from.lower():
                mismatches.append(f"Expected sender {expected_from!r}, got {sender!r}.")

        payload = _safe_parse_json_object(info.get("payload")) or {}
        if expected_to is not None and str(payload.get("to") or "").lower() != expected_to.lower():
            mismatches.append(f"Expected to {expected_to!r}, got {payload.get('to')!r}.")
        if expected_symbol is not None and payload.get("symbol") != expected_symbol:
            mismatches.append(
                f"Expected symbol {expected_symbol!r}, got {payload.get('symbol')!r}."
            )
        if expected_quantity is not None and str(payload.get("quantity")) != expected_quantity:
            mismatches.append(
                f"Expected quantity {expected_quantity!r}, got {payload.get('quantity')!r}."
            )
        if expected_memo is not None and payload.get("memo") != expected_memo:
            mismatches.append(f"Expected memo {expected_memo!r}, got {payload.get('memo')!r}.")

        if mismatches:
            return TransferVerificationResult(
                status="failed",
                ok=False,
                txid=lookup_id,
                reason="transfer_mismatch",
                errors=mismatches,
                transaction=info,
            )

    return TransferVerificationResult(
        status="ok",
        ok=True,
        txid=lookup_id,
        reason=None,
        errors=[],
        transaction=info,
    )


def _parse_optional_units(value: Any, precision: int) -> int:
    if value is None or value == "":
        return 0
    return parse_units(str(value), precision)


def get_token_metadata(api: Api, symbol: str) -> TokenMetadata | None:
    """Fetch and normalize Hive-Engine token metadata required by Cortex Signal.

    Returns ``None`` if the token does not exist. Preserves supply strings and computes
    exact integer base-unit fields without floating point.
    """
    upper = str(symbol or "").strip().upper()
    if not is_valid_symbol(upper):
        raise ValueError('Field "symbol" must be an uppercase token symbol.')

    raw = api.find_one("tokens", "tokens", {"symbol": upper})
    if not raw or not isinstance(raw, dict):
        return None

    precision = int(raw.get("precision", 0))
    assert_valid_precision(precision)

    supply = str(raw.get("supply", "0"))
    circulating_supply = str(raw.get("circulatingSupply", supply))
    total_staked = str(raw.get("totalStaked", "0"))
    max_supply = str(raw["maxSupply"]) if raw.get("maxSupply") is not None else None

    return TokenMetadata(
        symbol=upper,
        name=str(raw.get("name") or upper),
        issuer=str(raw.get("issuer") or "null"),
        precision=precision,
        supply=supply,
        circulating_supply=circulating_supply,
        total_staked=total_staked,
        staking_enabled=bool(raw.get("stakingEnabled", False)),
        delegation_enabled=bool(raw.get("delegationEnabled", False)),
        max_supply=max_supply,
        metadata=_safe_parse_json_object(raw.get("metadata")),
        is_legacy_bridge=is_legacy_bridge_symbol(upper),
        supply_raw=_parse_optional_units(supply, precision),
        circulating_supply_raw=_parse_optional_units(circulating_supply, precision),
        total_staked_raw=_parse_optional_units(total_staked, precision),
        transferable=bool(raw["transferable"]) if "transferable" in raw else None,
        transfers_enabled=(bool(raw["transfersEnabled"]) if "transfersEnabled" in raw else None),
        frozen=bool(raw["frozen"]) if "frozen" in raw else None,
    )


def get_token_balances_raw(
    api: Api,
    symbol: str,
    accounts: Iterable[str],
    *,
    precision: int | None = None,
    chunk_size: int = 100,
) -> dict[str, dict[str, int]]:
    """Batch-fetch ``{ "liquid_raw": int, "staked_raw": int }`` in exact base units.

    If ``precision`` is omitted, fetches it once from ``get_token_metadata(api, symbol)``.
    Accounts with no balance row are returned with ``{"liquid_raw": 0, "staked_raw": 0}``.
    Never uses floating-point arithmetic.
    """
    upper = str(symbol or "").strip().upper()
    if not is_valid_symbol(upper):
        raise ValueError('Field "symbol" must be an uppercase token symbol.')

    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer.")
    safe_chunk = min(1000, chunk_size)

    unique_accounts: list[str] = []
    seen: set[str] = set()
    for acct in accounts:
        cleaned = str(acct or "").strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique_accounts.append(cleaned)

    results: dict[str, dict[str, int]] = {
        acct: {"liquid_raw": 0, "staked_raw": 0} for acct in unique_accounts
    }
    if not unique_accounts:
        return results

    if precision is None:
        meta = get_token_metadata(api, upper)
        if meta is None:
            raise ValueError(f'Unknown Hive-Engine token "{upper}".')
        resolved_precision = meta.precision
    else:
        assert_valid_precision(precision)
        resolved_precision = precision

    for start in range(0, len(unique_accounts), safe_chunk):
        chunk = unique_accounts[start : start + safe_chunk]
        rows = api.find(
            "tokens",
            "balances",
            query={"symbol": upper, "account": {"$in": chunk}},
            limit=len(chunk),
            offset=0,
            indexes=[],
        )
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            acct = str(row.get("account") or "").lower()
            if not acct:
                continue
            results[acct] = {
                "liquid_raw": _parse_optional_units(row.get("balance", "0"), resolved_precision),
                "staked_raw": _parse_optional_units(row.get("stake", "0"), resolved_precision),
            }

    return results


__all__ = [
    "DECIMAL_STRING_REGEX",
    "FEE_DESTINATION",
    "HIVE_ACCOUNT_SEGMENT_REGEX",
    "MAX_PRECISION",
    "MEMO_PREFIX",
    "NFT_SYMBOL_REGEX",
    "PROPOSAL_ID_REGEX",
    "SSC_CUSTOM_JSON_ID",
    "SYMBOL_REGEX",
    "TokenMetadata",
    "TransferVerificationResult",
    "VOTING_MODE_SINGLE",
    "WEIGHT_MODE_STAKED_ONLY",
    "assert_valid_precision",
    "build_fee_transfer_op",
    "build_fee_transfer_payload",
    "canonical_json",
    "compute_proposal_id",
    "format_fee_memo",
    "format_units",
    "get_token_balances_raw",
    "get_token_metadata",
    "is_legacy_bridge_symbol",
    "is_valid_hive_account",
    "is_valid_proposal_id",
    "is_valid_symbol",
    "parse_fee_memo",
    "parse_units",
    "sha256_hex",
    "verify_transfer",
]
