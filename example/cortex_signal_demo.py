"""Example: Cortex Signal Hive-Engine helpers (fee transfer builder, metadata, balances, tx verify)."""

from __future__ import annotations

import argparse
import json

from nectarengine.api import Api
from nectarengine.cortex_signal import (
    build_fee_transfer_payload,
    compute_proposal_id,
    get_token_balances_raw,
    get_token_metadata,
    verify_transfer,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Cortex Signal Hive-Engine helper demo.")
    parser.add_argument("--symbol", default="LEO", help="Hive-Engine token symbol")
    parser.add_argument(
        "--account", default="alice", help="Account for fee transfer / balance lookup"
    )
    parser.add_argument("--txid", default=None, help="Optional sidechain txid to verify")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Query live Hive-Engine RPC for token metadata, balances, and optional txid",
    )
    args = parser.parse_args()

    # 1. Offline proposal_id + fee transfer payload
    proposal_id = compute_proposal_id(
        author=args.account,
        symbol=args.symbol,
        title="Keep staking rewards unchanged?",
        summary="Should we keep staking rewards as they are?",
        options=["Yes", "No", "Abstain"],
        starts_at="2027-01-01T00:00:00Z",
        ends_at="2027-01-08T00:00:00Z",
    )
    fee_payload = build_fee_transfer_payload(
        symbol=args.symbol,
        quantity="1",
        precision=3,
        proposal_id=proposal_id,
    )
    print(f"proposal_id: {proposal_id}")
    print("fee_payload:", json.dumps(fee_payload, indent=2))

    if not args.live:
        print("\nPass --live to query Hive-Engine RPC for metadata/balances/tx verification.")
        return

    api = Api()
    meta = get_token_metadata(api, args.symbol)
    print("\nToken metadata:", meta.to_dict() if meta else None)

    if meta is not None:
        balances = get_token_balances_raw(
            api, args.symbol, [args.account], precision=meta.precision
        )
        print("Balances (base units):", balances)

    if args.txid:
        res = verify_transfer(api, args.txid)
        print("Transfer verification:", res)


if __name__ == "__main__":
    main()
