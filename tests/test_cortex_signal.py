"""Unit tests for Cortex Signal Hive-Engine helpers in ``nectarengine.cortex_signal``."""

from __future__ import annotations

import json
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from nectarengine.cortex_signal import (
    FEE_DESTINATION,
    SSC_CUSTOM_JSON_ID,
    build_fee_transfer_op,
    build_fee_transfer_payload,
    canonical_json,
    compute_proposal_id,
    format_fee_memo,
    format_units,
    get_token_balances_raw,
    get_token_metadata,
    parse_fee_memo,
    parse_units,
    sha256_hex,
    verify_transfer,
)

VECTOR_1_CANONICAL = (
    '{"author":"alice","ends_at":"2027-01-08T00:00:00Z",'
    '"options":["Yes","No","Abstain"],"starts_at":"2027-01-01T00:00:00Z",'
    '"summary":"Should we keep staking rewards as they are?","symbol":"LEO",'
    '"title":"Keep staking rewards unchanged?","voting_mode":"single",'
    '"weight_mode":"staked_only"}'
)
VECTOR_1_ID = "bb30ca20c1c9795a441eb59d46cab8b11d9f6bf46de5fc1a1c490d4b67cfdc67"

VECTOR_2_CANONICAL = (
    '{"author":"bob","ends_at":"2027-02-01T00:00:00Z",'
    '"options":["A","B"],"starts_at":"2027-01-25T00:00:00Z",'
    '"summary":"","symbol":"PIMP","title":"Minimal",'
    '"voting_mode":"single","weight_mode":"staked_only"}'
)
VECTOR_2_ID = "87d46d09823e92db1622891dd405928fe3d2f1ecf036c8d6d6d222de5bdc6c71"


class TestGoldenVectorsAndFeeBuilder:
    def test_vector_1_and_fee_transfer(self) -> None:
        fields = {
            "author": "alice",
            "ends_at": "2027-01-08T00:00:00Z",
            "options": ["Yes", "No", "Abstain"],
            "starts_at": "2027-01-01T00:00:00Z",
            "summary": "Should we keep staking rewards as they are?",
            "symbol": "LEO",
            "title": "Keep staking rewards unchanged?",
            "voting_mode": "single",
            "weight_mode": "staked_only",
        }
        assert canonical_json(fields) == VECTOR_1_CANONICAL
        pid = compute_proposal_id(**fields)
        assert pid == VECTOR_1_ID

        payload = build_fee_transfer_payload(
            symbol="LEO",
            quantity="1",
            precision=3,
            proposal_id=pid,
        )
        assert payload == {
            "contractName": "tokens",
            "contractAction": "transfer",
            "contractPayload": {
                "symbol": "LEO",
                "to": FEE_DESTINATION,
                "quantity": "1.000",
                "memo": f"cortex-signal:{VECTOR_1_ID}",
            },
        }
        assert parse_fee_memo(payload["contractPayload"]["memo"]) == VECTOR_1_ID

        op = build_fee_transfer_op(
            "alice",
            symbol="LEO",
            quantity="1",
            precision=3,
            proposal_id=pid,
        )
        op_dict = op.json()
        assert op_dict["id"] == SSC_CUSTOM_JSON_ID
        assert op_dict["required_auths"] == ["alice"]
        assert op_dict["required_posting_auths"] == []
        assert json.loads(op_dict["json"]) == payload

    def test_vector_2_defaults(self) -> None:
        assert sha256_hex(VECTOR_2_CANONICAL) == VECTOR_2_ID
        pid = compute_proposal_id(
            author="bob",
            ends_at="2027-02-01T00:00:00Z",
            options=["A", "B"],
            starts_at="2027-01-25T00:00:00Z",
            symbol="PIMP",
            title="Minimal",
        )
        assert pid == VECTOR_2_ID

    def test_vector_3_timestamp_hashed_verbatim(self) -> None:
        pid_ms = compute_proposal_id(
            author="alice",
            ends_at="2027-01-08T00:00:00.000Z",
            options=["Yes", "No", "Abstain"],
            starts_at="2027-01-01T00:00:00Z",
            summary="Should we keep staking rewards as they are?",
            symbol="LEO",
            title="Keep staking rewards unchanged?",
            voting_mode="single",
            weight_mode="staked_only",
        )
        assert pid_ms != VECTOR_1_ID

    def test_fee_builder_rejects_invalid_inputs(self) -> None:
        with pytest.raises(ValueError):
            build_fee_transfer_payload(
                symbol="leo", quantity="1", precision=3, proposal_id=VECTOR_1_ID
            )
        with pytest.raises(ValueError):
            build_fee_transfer_payload(
                symbol="LEO", quantity="1", precision=3, proposal_id=VECTOR_1_ID, to="attacker"
            )
        with pytest.raises(ValueError):
            build_fee_transfer_payload(
                symbol="LEO", quantity="0", precision=3, proposal_id=VECTOR_1_ID
            )
        with pytest.raises(ValueError):
            build_fee_transfer_payload(
                symbol="LEO", quantity="1.0001", precision=3, proposal_id=VECTOR_1_ID
            )
        with pytest.raises(ValueError):
            build_fee_transfer_op(
                "BAD_ACCOUNT", symbol="LEO", quantity="1", precision=3, proposal_id=VECTOR_1_ID
            )
        assert format_fee_memo(VECTOR_1_ID) == f"cortex-signal:{VECTOR_1_ID}"
        assert parse_fee_memo("cortex-signal:not-hex") is None


class TestExactBaseUnitHelpers:
    def test_parse_and_format_units_large_values(self) -> None:
        huge = "9876543210987.12345678"
        raw = parse_units(huge, 8)
        assert raw == 987654321098712345678
        assert raw > 2**64
        assert format_units(raw, 8) == huge
        assert parse_units("1", 3) == 1000
        assert format_units(0, 3) == "0.000"
        assert format_units(5, 0) == "5"

    @pytest.mark.parametrize(
        "value,precision,exc",
        [
            (1.0, 3, TypeError),
            (10, 3, TypeError),
            ("-1.0", 3, ValueError),
            ("1.2345", 3, ValueError),
            ("1.0", 0, ValueError),
            ("1e5", 3, ValueError),
            (" 1.0", 3, ValueError),
            ("1.0", -1, ValueError),
            ("1.0", 31, ValueError),
        ],
    )
    def test_parse_units_rejects_bad_values(self, value, precision, exc) -> None:
        with pytest.raises(exc):
            parse_units(value, precision)

    def test_format_units_rejects_non_int(self) -> None:
        with pytest.raises(TypeError):
            format_units(cast(Any, 1.5), 3)
        with pytest.raises(TypeError):
            format_units(cast(Any, True), 3)


class TestVerifyTransfer:
    def test_ok_single_and_batch_action_index(self) -> None:
        api = MagicMock()
        api.get_transaction_info.return_value = {
            "transactionId": "abc123-2",
            "sender": "alice",
            "contract": "tokens",
            "action": "transfer",
            "payload": json.dumps(
                {
                    "symbol": "LEO",
                    "to": FEE_DESTINATION,
                    "quantity": "1.000",
                    "memo": f"cortex-signal:{VECTOR_1_ID}",
                }
            ),
            "logs": json.dumps({"events": [{"contract": "tokens", "event": "transfer"}]}),
        }

        res = verify_transfer(
            api,
            "abc123",
            action_index=2,
            expected_from="alice",
            expected_to=FEE_DESTINATION,
            expected_symbol="LEO",
            expected_quantity="1.000",
            expected_memo=f"cortex-signal:{VECTOR_1_ID}",
        )
        api.get_transaction_info.assert_called_once_with("abc123-2")
        assert res.ok is True
        assert res.status == "ok"
        assert res.txid == "abc123-2"
        assert res.errors == []

    def test_not_found(self) -> None:
        api = MagicMock()
        api.get_transaction_info.return_value = None
        res = verify_transfer(api, "missingtx")
        assert res.ok is False
        assert res.status == "not_found"
        assert res.reason == "not_found"

    def test_sidechain_error_logs(self) -> None:
        api = MagicMock()
        api.get_transaction_info.return_value = {
            "transactionId": "failedtx",
            "logs": json.dumps({"errors": ["you must have enough tokens to cover the transfer"]}),
        }
        res = verify_transfer(api, "failedtx")
        assert res.ok is False
        assert res.status == "failed"
        assert res.reason == "sidechain_tx_failed"
        assert "enough tokens" in res.errors[0]

    def test_invalid_logs_and_transfer_mismatch(self) -> None:
        api = MagicMock()
        api.get_transaction_info.return_value = {"transactionId": "badlogs", "logs": "{broken"}
        res = verify_transfer(api, "badlogs")
        assert res.status == "failed"
        assert res.reason == "invalid_logs"

        api.get_transaction_info.return_value = {
            "transactionId": "mismatchtx",
            "sender": "bob",
            "contract": "tokens",
            "action": "transfer",
            "payload": json.dumps(
                {"symbol": "LEO", "to": "wrong", "quantity": "1.000", "memo": ""}
            ),
            "logs": "{}",
        }
        res2 = verify_transfer(api, "mismatchtx", expected_to=FEE_DESTINATION)
        assert res2.status == "failed"
        assert res2.reason == "transfer_mismatch"


class TestTokenMetadataAndBalances:
    def test_get_token_metadata_normalizes_fields_and_base_units(self) -> None:
        api = MagicMock()
        api.find_one.return_value = {
            "symbol": "SWAP.HIVE",
            "name": "Hive Pegged",
            "issuer": "honey-swap",
            "precision": 8,
            "supply": "1234567890123.45678901",
            "circulatingSupply": "1234567890123.45678901",
            "maxSupply": "9007199254740991",
            "totalStaked": "0",
            "stakingEnabled": False,
            "delegationEnabled": False,
            "metadata": json.dumps({"url": "https://hive-engine.com"}),
        }
        meta = get_token_metadata(api, "swap.hive")
        assert meta is not None
        assert meta.symbol == "SWAP.HIVE"
        assert meta.issuer == "honey-swap"
        assert meta.precision == 8
        assert meta.staking_enabled is False
        assert meta.is_legacy_bridge is True
        assert meta.supply_raw == 123456789012345678901
        assert meta.circulating_supply_raw == 123456789012345678901
        assert meta.metadata == {"url": "https://hive-engine.com"}
        as_dict = meta.to_dict()
        assert as_dict["circulatingSupply"] == "1234567890123.45678901"
        assert as_dict["stakingEnabled"] is False

    def test_get_token_balances_raw_chunked_and_defaults_missing(self) -> None:
        api = MagicMock()
        api.find_one.return_value = {
            "symbol": "LEO",
            "issuer": "leofinance",
            "precision": 3,
            "supply": "1000000.000",
            "circulatingSupply": "1000000.000",
            "stakingEnabled": True,
        }
        api.find.side_effect = [
            [
                {"account": "alice", "symbol": "LEO", "balance": "12.345", "stake": "100.000"},
            ],
            [
                {"account": "charlie", "symbol": "LEO", "balance": "0", "stake": "50.5"},
            ],
        ]

        balances = get_token_balances_raw(
            api,
            "LEO",
            ["Alice", "bob", "charlie", "alice"],
            chunk_size=2,
        )
        assert balances == {
            "alice": {"liquid_raw": 12345, "staked_raw": 100000},
            "bob": {"liquid_raw": 0, "staked_raw": 0},
            "charlie": {"liquid_raw": 0, "staked_raw": 50500},
        }
        assert api.find.call_count == 2
