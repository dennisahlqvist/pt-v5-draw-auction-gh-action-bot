#!/usr/bin/env python3
"""Cheap MIN_PROFIT_THRESHOLD_USD inputs for the PoolTogether v5 draw-auction bot.

Stdlib only. No API keys. Reads each workflow's MIN_PROFIT_THRESHOLD_USD and
CONTRACT_JSON_URL, then reads the pinned DrawManager / RngWitnet / PrizePool.

Gas ceilings match @generationsoftware/pt-v5-autotasks-library 1.9.0
drawAuction.ts (confirm before trusting if package.json changes):

  start  = 1_200_000 + 100_000
  finish = 1_000_000 + 100_000

The library adds an L1 data fee only for chain id 10. This script still
quotes the OP-stack GasPriceOracle on Base and World so you can see the fee
it does not subtract.

Usage (from the repo root):
  python3 .cursor/skills/recalculate-min-profit-threshold/collect.py
  python3 .cursor/skills/recalculate-min-profit-threshold/collect.py --history
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.request
from pathlib import Path

HEADERS = {
    "user-agent": "Mozilla/5.0",
    "accept": "application/json",
    "content-type": "application/json",
}

# Library 1.9.0. Re-read drawAuction.ts before changing these.
START_GAS = 1_300_000
FINISH_GAS = 1_100_000
OPTIMISM = 10

# Public RPCs that answered eth_call. dRPC returns 403 without a browser
# User-Agent, and its free eth_getLogs cap is 100 blocks — do not scan logs there.
# First host is preferred. The second is only for a 429 or a temporary JSON-RPC error.
RPC = {
    1: ["https://eth.drpc.org", "https://ethereum.publicnode.com"],
    10: ["https://optimism.drpc.org"],
    100: ["https://gnosis.drpc.org", "https://gnosis.publicnode.com"],
    480: ["https://worldchain.drpc.org", "https://worldchain-mainnet.g.alchemy.com/public"],
    8453: ["https://base.drpc.org", "https://base.publicnode.com"],
    42161: ["https://arbitrum.drpc.org", "https://arbitrum-one.publicnode.com"],
    534352: ["https://scroll.drpc.org", "https://scroll.publicnode.com"],
}

# DefiLlama coin slugs for the prize token when it is not WETH/WXDAI.
LLAMA_SLUG = {
    1: "ethereum",
    10: "optimism",
    100: "xdai",
    480: "worldchain",
    8453: "base",
    42161: "arbitrum",
    534352: "scroll",
}

SEL = {
    "auctionDuration": "0x0cbf54c8",
    "auctionTargetTime": "0x08877ac4",
    "maxRewards": "0xd619658b",
    "lastStartDrawFraction": "0x49090b8a",
    "lastFinishDrawFraction": "0x9f8cedf7",
    "reserve": "0xcd3293de",
    "pending": "0x790e3d47",
    "prizeToken": "0xd0ef024a",
    "decimals": "0x313ce567",
    "symbol": "0x95d89b41",
    "drawPeriod": "0xed88b77f",
    "drawManager": "0x948231fb",
    "estimateRandomizeFee": "0xa60ee268",
    "getL1Fee": "0x49948e0e",
}

TOPIC_START = "0x431e3d548b99621a613028c4e20c49b907e78631a353ff914b21419c97cdd6f7"
TOPIC_FINISH = "0x6140d4d84fe51b8f1ba6273cb3da2eb482e068e6eea15a8e83c446eb7779c517"
START_DRAW_SELECTOR = "0xe401f1d5"  # RngWitnet.startDraw(uint256,address,address)
ORACLE = "0x420000000000000000000000000000000000000F"
# ~100-byte stand-in for startDraw calldata. Enough to see whether L1 fee is dust.
DUMMY_CALLDATA = "11" * 4 + "22" * 96


def http_json(url: str, payload: dict | list | None = None, timeout: int = 40):
    data = None if payload is None else json.dumps(payload).encode()
    last = None
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:240].decode(errors="replace")
            last = urllib.error.HTTPError(exc.url, exc.code, f"{exc.reason}: {detail}", exc.headers, None)
            if exc.code == 400:
                raise last
            time.sleep(1.5 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001 — one retry path for resets
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise last


def rpc(url: str, method: str, params: list):
    body = http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(body["error"])
    return body["result"]


def rpc_batch(url: str, calls: list[tuple[str, list]]) -> list:
    # dRPC's free tier rejects batches larger than 3.
    out: list = []
    for offset in range(0, len(calls), 3):
        chunk = calls[offset : offset + 3]
        payload = [
            {"jsonrpc": "2.0", "id": index, "method": method, "params": params}
            for index, (method, params) in enumerate(chunk)
        ]
        body = http_json(url, payload)
        if isinstance(body, dict):
            raise RuntimeError(body.get("error") or body)
        by_id = {item["id"]: item for item in body}
        for index in range(len(chunk)):
            item = by_id[index]
            if item.get("error"):
                raise RuntimeError(item["error"])
            out.append(item["result"])
    return out


def workflows(root: Path) -> list[dict]:
    found = []
    for path in sorted((root / ".github/workflows").glob("cron*.yml")):
        text = path.read_text()
        chain = re.search(r"^  CHAIN_ID:\s*(\d+)\s*$", text, re.M)
        threshold = re.search(r"^  MIN_PROFIT_THRESHOLD_USD:\s*([0-9.]+)\s*$", text, re.M)
        blob = re.search(r"^  CONTRACT_JSON_URL:\s*'([^']+)'\s*$", text, re.M)
        if not (chain and threshold and blob):
            continue
        found.append(
            {
                "file": str(path.relative_to(root)),
                "chainId": int(chain.group(1)),
                "current": float(threshold.group(1)),
                "contractsUrl": blob.group(1),
            }
        )
    return found


def contract_addrs(url: str) -> dict[str, str]:
    blob = http_json(url)
    wanted = {"DrawManager": None, "RngWitnet": None, "PrizePool": None}
    for item in blob["contracts"]:
        if item.get("type") in wanted and wanted[item["type"]] is None:
            wanted[item["type"]] = item["address"]
    missing = [name for name, addr in wanted.items() if not addr]
    if missing:
        raise RuntimeError(f"contracts blob missing {missing}")
    return wanted


def prices(tokens: list[tuple[int, str, str]]) -> dict:
    ids = ["coingecko:ethereum", "coingecko:xdai", "coingecko:worldcoin-wld"]
    for chain_id, _symbol, token in tokens:
        slug = LLAMA_SLUG.get(chain_id)
        if slug and token:
            ids.append(f"{slug}:{token}")
    body = http_json("https://coins.llama.fi/prices/current/" + ",".join(ids))
    return body.get("coins") or {}


def usd_of(coins: dict, *keys: str) -> float | None:
    for key in keys:
        row = coins.get(key)
        if row and row.get("price"):
            return float(row["price"])
    return None


def reward_usd(chain_id: int, symbol: str, token: str, coins: dict) -> float | None:
    upper = symbol.upper()
    if upper in {"WETH", "ETH"}:
        return usd_of(coins, "coingecko:ethereum")
    if upper in {"WXDAI", "XDAI", "DAI"}:
        return usd_of(coins, "coingecko:xdai")
    if upper == "WLD":
        return usd_of(coins, f"{LLAMA_SLUG[chain_id]}:{token}", "coingecko:worldcoin-wld")
    return usd_of(coins, f"{LLAMA_SLUG[chain_id]}:{token}")


def native_usd(chain_id: int, coins: dict) -> float | None:
    if chain_id == 100:
        return usd_of(coins, "coingecko:xdai")
    return usd_of(coins, "coingecko:ethereum")


def round_clean(value: float) -> float:
    if value >= 1:
        return float(round(value))
    if value >= 0.1:
        return round(value, 1)
    if value >= 0.01:
        return round(value + 1e-12, 2)
    return round(value + 1e-12, 3)


def suggest(
    chain_id: int,
    modeled_start: float,
    pot_usd: float,
    max_rewards_usd: float,
    worst_unmodeled: float,
) -> float:
    """Default floor. See SKILL.md for when to override it with receipt samples.

    Reproduces the 2026-12-02 choices when fed that day's state:
    Ethereum $1, Optimism/Base/Scroll $0.05, Arbitrum $0.10, Gnosis $0.005, World $0.001.
    """
    if chain_id == 1:
        # Extra dollar on top of a padded mainnet estimate. Keep it while the
        # pot is large and recent all-in cost is a few dollars, not tens.
        if pot_usd > 50 and worst_unmodeled < 5 and modeled_start < 5:
            return 1.0
        return max(1.0, round_clean(max(modeled_start, worst_unmodeled)))

    # Receipt L1/data fee the library does not subtract (Scroll).
    if worst_unmodeled >= 0.004 and max_rewards_usd > worst_unmodeled:
        if worst_unmodeled <= 0.03:
            return 0.05
        return round_clean(worst_unmodeled * 1.5)

    # maxRewards itself is cents (Gnosis WXDAI, World WLD).
    if max_rewards_usd < 1:
        target = max_rewards_usd * 0.15
        headroom = pot_usd - modeled_start
        if 0 < headroom < target:
            target = headroom * 0.5
        return max(0.001, round_clean(target))

    # WETH L2, library estimate already pads gas, L1 is included or dust.
    # A few cents, or 2x modeled start when that is the larger number.
    if modeled_start < 0.02:
        return 0.05
    return round_clean(max(0.05, modeled_start * 2))


def as_int(raw: str) -> int:
    if raw in ("0x", None, "0x0"):
        return 0
    return int(raw, 16)


def read_state(chain: dict) -> dict:
    errors = []
    for url in RPC[chain["chainId"]]:
        try:
            return _read_state(chain, url)
        except Exception as exc:  # noqa: BLE001 — try the fallback host
            errors.append(f"{url}: {exc}")
            time.sleep(0.5)
    raise RuntimeError(" | ".join(str(item)[:180] for item in errors))


def _read_state(chain: dict, url: str) -> dict:
    addrs = contract_addrs(chain["contractsUrl"])
    dm = addrs["DrawManager"]
    pool = addrs["PrizePool"]
    rng = addrs["RngWitnet"]
    first = rpc_batch(
        url,
        [
            ("eth_gasPrice", []),
            ("eth_call", [{"to": pool, "data": SEL["drawManager"]}, "latest"]),
            ("eth_call", [{"to": pool, "data": SEL["prizeToken"]}, "latest"]),
            ("eth_call", [{"to": pool, "data": SEL["reserve"]}, "latest"]),
            ("eth_call", [{"to": pool, "data": SEL["pending"]}, "latest"]),
            ("eth_call", [{"to": pool, "data": SEL["drawPeriod"]}, "latest"]),
            ("eth_call", [{"to": dm, "data": SEL["maxRewards"]}, "latest"]),
            ("eth_call", [{"to": dm, "data": SEL["auctionDuration"]}, "latest"]),
            ("eth_call", [{"to": dm, "data": SEL["auctionTargetTime"]}, "latest"]),
            ("eth_call", [{"to": dm, "data": SEL["lastStartDrawFraction"]}, "latest"]),
            ("eth_call", [{"to": dm, "data": SEL["lastFinishDrawFraction"]}, "latest"]),
        ],
    )
    gas_price = as_int(first[0])
    live_dm = "0x" + first[1][-40:]
    token = "0x" + first[2][-40:]
    second_calls = [
        ("eth_call", [{"to": token, "data": SEL["decimals"]}, "latest"]),
        ("eth_call", [{"to": token, "data": SEL["symbol"]}, "latest"]),
        (
            "eth_call",
            [
                {
                    "to": rng,
                    "data": SEL["estimateRandomizeFee"] + hex(gas_price)[2:].zfill(64),
                },
                "latest",
            ],
        ),
    ]
    if chain["chainId"] in {10, 8453, 480}:
        payload = DUMMY_CALLDATA
        pad = (64 - (len(payload) % 64)) % 64
        encoded = (
            SEL["getL1Fee"]
            + hex(32)[2:].zfill(64)
            + hex(len(payload) // 2)[2:].zfill(64)
            + payload
            + ("0" * pad)
        )
        second_calls.append(("eth_call", [{"to": ORACLE, "data": encoded}, "latest"]))
    second = rpc_batch(url, second_calls)
    decimals = as_int(second[0])
    symbol_raw = second[1]
    if symbol_raw and symbol_raw != "0x" and len(symbol_raw) >= 130:
        length = int(symbol_raw[66:130], 16)
        symbol = bytes.fromhex(symbol_raw[130 : 130 + length * 2]).decode(errors="replace")
    else:
        symbol = "?"
    rng_fee = as_int(second[2])
    oracle = as_int(second[3]) if len(second) > 3 else None
    reserve = as_int(first[3])
    pending = as_int(first[4])
    max_rewards = as_int(first[6])
    return {
        **chain,
        "rpc": url,
        "drawManager": dm,
        "rng": rng,
        "prizePool": pool,
        "liveDrawManager": live_dm,
        "drawManagerMatches": live_dm.lower() == dm.lower(),
        "gasPriceWei": gas_price,
        "gasPriceGwei": gas_price / 1e9,
        "auctionDuration": as_int(first[7]),
        "auctionTargetTime": as_int(first[8]),
        "drawPeriod": as_int(first[5]),
        "lastStartFraction": as_int(first[9]) / 1e18,
        "lastFinishFraction": as_int(first[10]) / 1e18,
        "maxRewards": max_rewards,
        "reserve": reserve,
        "pending": pending,
        "prizeToken": token,
        "symbol": symbol,
        "decimals": decimals,
        "rngFeeWei": rng_fee,
        "oracleL1Wei": oracle,
    }


def attach_usd(row: dict, coins: dict) -> dict:
    native = native_usd(row["chainId"], coins)
    reward = reward_usd(row["chainId"], row["symbol"], row["prizeToken"], coins)
    scale = 10 ** row["decimals"]
    available = min(row["reserve"] + row["pending"], row["maxRewards"])
    start_gas_eth = row["gasPriceWei"] * START_GAS / 1e18
    finish_gas_eth = row["gasPriceWei"] * FINISH_GAS / 1e18
    rng_eth = row["rngFeeWei"] / 1e18
    l1_eth = (row["oracleL1Wei"] or 0) / 1e18
    library_adds_l1 = row["chainId"] == OPTIMISM
    modeled_start = (start_gas_eth + rng_eth + (l1_eth if library_adds_l1 else 0)) * (native or 0)
    modeled_finish = (finish_gas_eth + (l1_eth if library_adds_l1 else 0)) * (native or 0)
    pot = available / scale * (reward or 0)
    cap = row["maxRewards"] / scale * (reward or 0)
    row.update(
        {
            "nativeUsd": native,
            "rewardUsd": reward,
            "availableTokens": available / scale,
            "potUsd": pot,
            "maxRewardsUsd": cap,
            "modeledStartUsd": modeled_start,
            "modeledFinishUsd": modeled_finish,
            "oracleL1Usd": l1_eth * (native or 0),
            "libraryAddsL1": library_adds_l1,
            "maxNetUsd": pot - modeled_start,
        }
    )
    return row


def blockscout_page(base: str, address: str) -> list[dict]:
    body = http_json(f"{base}/api/v2/addresses/{address}/logs")
    events = []
    for item in body.get("items") or []:
        decoded = item.get("decoded") or {}
        method = decoded.get("method_call") or ""
        if not (method.startswith("DrawStarted") or method.startswith("DrawFinished")):
            continue
        params = {p["name"]: p["value"] for p in decoded.get("parameters") or []}
        events.append(
            {
                "kind": "start" if method.startswith("DrawStarted") else "finish",
                "tx": item.get("transaction_hash"),
                "elapsed": int(params.get("elapsedTime") or 0),
                "reward": int(params.get("reward") or 0),
            }
        )
    return events


def world_logs(address: str, rpc_url: str) -> list[dict]:
    # Alchemy's public World endpoint rejects eth_blockNumber. Ask dRPC.
    latest = None
    for host in [RPC[480][0], rpc_url, *RPC[480][1:]]:
        try:
            latest = int(rpc(host, "eth_blockNumber", []), 16)
            break
        except Exception:
            continue
    if latest is None:
        raise RuntimeError("world eth_blockNumber failed on every host")
    events = []
    start = max(0, latest - 400_000)
    step = 200_000
    block = start
    while block <= latest:
        end = min(block + step - 1, latest)
        for topic, kind in ((TOPIC_START, "start"), (TOPIC_FINISH, "finish")):
            url = (
                "https://worldchain-mainnet.explorer.alchemy.com/api?module=logs&action=getLogs"
                f"&fromBlock={block}&toBlock={end}&address={address}&topic0={topic}"
            )
            body = http_json(url)
            result = body.get("result") or []
            if isinstance(result, str):
                continue
            for log in result:
                data = log["data"][2:]
                events.append(
                    {
                        "kind": kind,
                        "tx": log["transactionHash"],
                        "elapsed": int(data[0:64], 16),
                        "reward": int(data[64:128], 16),
                    }
                )
        block = end + 1
    return events


def ethereum_starts(rng: str) -> list[dict]:
    url = (
        "https://api.routescan.io/v2/network/mainnet/evm/1/etherscan/api"
        f"?module=account&action=txlist&address={rng}&page=1&offset=20&sort=desc"
    )
    body = http_json(url)
    rows = body.get("result") or []
    if isinstance(rows, str):
        return []
    out = []
    for tx in rows:
        if not str(tx.get("input", "")).startswith(START_DRAW_SELECTOR):
            continue
        out.append(
            {
                "kind": "start",
                "tx": tx["hash"],
                "value": int(tx["value"]),
                "gasUsed": int(tx["gasUsed"]),
                "gasPrice": int(tx["gasPrice"]),
                "reward": None,
            }
        )
    return out


def receipt_cost(rpc_url: str, txhash: str) -> dict:
    rec = rpc(rpc_url, "eth_getTransactionReceipt", [txhash])
    tx = rpc(rpc_url, "eth_getTransactionByHash", [txhash])
    gas_used = int(rec["gasUsed"], 16)
    price = int(rec.get("effectiveGasPrice") or "0x0", 16)
    l1 = int(rec["l1Fee"], 16) if rec.get("l1Fee") not in (None, "0x") else 0
    value = int(tx["value"], 16)
    return {
        "gasUsed": gas_used,
        "effectiveGasPrice": price,
        "l1FeeWei": l1,
        "valueWei": value,
        "allInWei": gas_used * price + l1 + value,
        "execAndL1Wei": gas_used * price + l1,
    }


def history(row: dict) -> dict:
    chain_id = row["chainId"]
    events: list[dict] = []
    note = ""
    try:
        if chain_id == 1:
            events = ethereum_starts(row["rng"])
            note = "routescan RngWitnet.startDraw txs (reward is not on this list)"
        elif chain_id == 10:
            events = blockscout_page("https://optimism.blockscout.com", row["drawManager"])
            note = "optimism blockscout first log page"
        elif chain_id == 534352:
            events = blockscout_page("https://scroll.blockscout.com", row["drawManager"])
            note = "scroll blockscout first log page"
        elif chain_id == 480:
            events = world_logs(row["drawManager"], row["rpc"])
            note = "world explorer logs, last 400k blocks"
        else:
            note = "no reliable free log API from this environment (blockscout 403). Use state only."
    except Exception as exc:  # noqa: BLE001
        note = f"history failed: {exc}"
    paid = [e for e in events if e.get("reward")]
    zeros = [e for e in events if e.get("reward") == 0]
    samples = []
    worst_unmodeled = 0.0
    native = row["nativeUsd"] or 0
    reward_px = row["rewardUsd"] or 0
    scale = 10 ** row["decimals"]
    # Ethereum txlist already has gasUsed, gasPrice, and value. Receipts just
    # trip the public rate limit and are not required for the all-in range.
    if chain_id == 1:
        for event in events[:8]:
            all_in = (event["gasUsed"] * event["gasPrice"] + event["value"]) / 1e18 * native
            worst_unmodeled = max(worst_unmodeled, all_in)
            samples.append(
                {
                    "kind": "start",
                    "allInUsd": all_in,
                    "valueUsd": event["value"] / 1e18 * native,
                    "tx": event["tx"],
                }
            )
        return {
            "note": note,
            "events": len(events),
            "zeroRewards": 0,
            "paid": 0,
            "medianPaidRewardUsd": None,
            "maxPaidRewardUsd": None,
            "worstUnmodeledUsd": worst_unmodeled,
            "samples": samples,
        }
    # Library modeled cost at the receipt's gas price, so the gap is the fee it missed.
    for event in (paid or events)[:4]:
        if not event.get("tx"):
            continue
        try:
            cost = receipt_cost(row["rpc"], event["tx"])
        except Exception as exc:  # noqa: BLE001
            samples.append({"tx": event["tx"], "error": str(exc)[:160]})
            continue
        limit = START_GAS if event["kind"] == "start" else FINISH_GAS
        modeled_wei = cost["effectiveGasPrice"] * limit
        if event["kind"] == "start":
            modeled_wei += cost["valueWei"]
        if row["libraryAddsL1"]:
            modeled_wei += cost["l1FeeWei"]
        gap_wei = cost["execAndL1Wei"] + (cost["valueWei"] if event["kind"] == "start" else 0) - modeled_wei
        # value is a Witnet fee the library does subtract on start. Gap is L1/execution miss.
        if event["kind"] == "start":
            gap_wei = (cost["gasUsed"] * cost["effectiveGasPrice"] + cost["l1FeeWei"]) - (
                cost["effectiveGasPrice"] * limit + (cost["l1FeeWei"] if row["libraryAddsL1"] else 0)
            )
        gap_usd = max(0, gap_wei) / 1e18 * native
        worst_unmodeled = max(worst_unmodeled, gap_usd)
        reward_usd_value = None if event.get("reward") is None else event["reward"] / scale * reward_px
        all_in_usd = cost["allInWei"] / 1e18 * native
        samples.append(
            {
                "kind": event["kind"],
                "elapsed": event.get("elapsed"),
                "rewardUsd": reward_usd_value,
                "allInUsd": all_in_usd,
                "l1Usd": cost["l1FeeWei"] / 1e18 * native,
                "unmodeledUsd": gap_usd,
                "tx": event["tx"],
            }
        )
    paid_rewards = [e["reward"] / scale * reward_px for e in paid]
    return {
        "note": note,
        "events": len(events),
        "zeroRewards": len(zeros),
        "paid": len(paid),
        "medianPaidRewardUsd": (sorted(paid_rewards)[len(paid_rewards) // 2] if paid_rewards else None),
        "maxPaidRewardUsd": (max(paid_rewards) if paid_rewards else None),
        "worstUnmodeledUsd": worst_unmodeled,
        "samples": samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--history",
        action="store_true",
        help="one page of start/finish events or recent Ethereum startDraw txs, plus up to 4 receipts",
    )
    parser.add_argument("--repo", default=".", help="repo root (default: cwd)")
    args = parser.parse_args()
    root = Path(args.repo).resolve()
    rows = []
    for item in workflows(root):
        try:
            rows.append(read_state(item))
        except Exception as exc:  # noqa: BLE001 — report the chain and keep going
            rows.append({**item, "error": str(exc)})
        time.sleep(0.3)
    coins = prices(
        [
            (row["chainId"], row["symbol"], row["prizeToken"])
            for row in rows
            if not row.get("error")
        ]
    )
    report = []
    for row in rows:
        if row.get("error"):
            report.append({"chainId": row["chainId"], "file": row["file"], "current": row["current"], "error": row["error"]})
            continue
        attach_usd(row, coins)
        worst = 0.0
        hist = None
        if args.history:
            hist = history(row)
            worst = hist["worstUnmodeledUsd"]
            # Ethereum tx list has no event reward. Treat the dearest all-in as the
            # cost-variance input; suggest() keeps $1 while that stays under $5.
            if row["chainId"] == 1 and hist["samples"]:
                worst = max(sample.get("allInUsd") or 0 for sample in hist["samples"])
        suggestion = suggest(
            row["chainId"],
            row["modeledStartUsd"],
            row["potUsd"],
            row["maxRewardsUsd"],
            worst,
        )
        report.append(
            {
                "chainId": row["chainId"],
                "file": row["file"],
                "current": row["current"],
                "suggested": suggestion,
                "symbol": row["symbol"],
                "drawManagerMatches": row["drawManagerMatches"],
                "gasPriceGwei": row["gasPriceGwei"],
                "auctionDuration": row["auctionDuration"],
                "auctionTargetTime": row["auctionTargetTime"],
                "drawPeriod": row["drawPeriod"],
                "lastStartFraction": row["lastStartFraction"],
                "lastFinishFraction": row["lastFinishFraction"],
                "nativeUsd": row["nativeUsd"],
                "rewardUsd": row["rewardUsd"],
                "modeledStartUsd": row["modeledStartUsd"],
                "modeledFinishUsd": row["modeledFinishUsd"],
                "oracleL1Usd": row["oracleL1Usd"],
                "libraryAddsL1": row["libraryAddsL1"],
                "potUsd": row["potUsd"],
                "maxRewardsUsd": row["maxRewardsUsd"],
                "maxNetUsd": row["maxNetUsd"],
                "history": hist,
            }
        )
    json.dump({"library": "compare net USD with strict >", "chains": report}, indent=2, fp=__import__("sys").stdout)
    print()


if __name__ == "__main__":
    main()
