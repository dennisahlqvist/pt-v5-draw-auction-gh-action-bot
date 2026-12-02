---
name: recalculate-min-profit-threshold
description: >-
  Recalculates MIN_PROFIT_THRESHOLD_USD for the PoolTogether v5 draw-auction
  GitHub Actions bot on every configured chain. Use when setting, updating,
  justifying, or re-checking that profit floor, the Witnet RNG relay fee, or
  the start/finish draw gas cushion in .github/workflows/cron.*.yml.
---

# Recalculate the draw-auction profit threshold

Use this when the task is `MIN_PROFIT_THRESHOLD_USD` on this bot. Do the reads below and stop. Do not install ethers, do not clone the autotasks monorepo, and do not scan `eth_getLogs` on public dRPC (free tier allows 100 blocks and often 403s).

Change only the workflow env value. Leave `ERROR_STATE_MAX_GAS_COST_THRESHOLD_USD`, `runs-on`, secrets, and bot logic alone. One PR against `main`. No private keys.

## 1. Where the value lives

Each cron file under `.github/workflows/` sets a literal (not `vars.*` or `secrets.*`):

| File | Chain id |
| --- | --- |
| `cron.mainnet.yml` | 1 |
| `cron.optimism-mainnet.yml` | 10 |
| `cron.gnosis-mainnet.yml` | 100 |
| `cron.world-mainnet.yml` | 480 |
| `cron.base-mainnet.yml` | 8453 |
| `cron.arbitrum-mainnet.yml` | 42161 |
| `cron.scroll-mainnet.yml` | 534352 |

`index.ts` passes `Number(envVars.MIN_PROFIT_THRESHOLD_USD)` into `runDrawAuction` as `minProfitThresholdUsd`. `loadDrawAuctionEnvVars` reads that from `process.env` via `loadEnvVars`. The job sees the workflow `env` block.

## 2. Confirm the library comparison

Read `package.json` for `@generationsoftware/pt-v5-autotasks-library`. For that tag, fetch only these three files (do not walk the tree):

```bash
VER=1.9.0   # replace with package.json
BASE=https://raw.githubusercontent.com/GenerationSoftware/pt-v5-autotasks-monorepo/$VER
curl -fsSL "$BASE/packages/library/src/drawAuction.ts"
curl -fsSL "$BASE/packages/library/src/utils/getUsd.ts"
curl -fsSL "$BASE/packages/library/src/utils/getDrawAuctionContextMulticall.ts"
```

On **1.9.0** the send rule is a strict `>`:

- Start: `net = startDrawRewardUsd - gasCostUsd - rngFeeEstimateUsd`
- Finish: `net = finishDrawRewardUsd - gasCostUsd`
- Send when `net > minProfitThresholdUsd`

Gas ceilings in `drawAuction.ts` (Witnet path, which every pinned `contracts.json` here uses):

- `RNG_WITNET_START_DRAW_AUCTION_GAS_LIMIT` 1,200,000 + `DRAW_GAS_LIMIT_BUFFER` 100,000 = **1,300,000**
- `RNG_WITNET_FINISH_DRAW_AUCTION_GAS_LIMIT` 1,000,000 + 100,000 = **1,100,000**

`getFeesUsd` is `gasPrice * that limit * nativeTokenUsd * multiplier`. The multiplier map is 1.0 on all seven mainnets (only Arbitrum Sepolia is 0.15). If `gasCostUsd === 0` the bot returns without sending.

**Witnet / RNG relay fee.** `getDrawAuctionContextMulticall` calls `RngWitnet.estimateRandomizeFee(gasPrice)`. USD is `formatEther(fee) * nativeTokenUsd`. `startDraw` pays that fee as `msg.value`. It is subtracted on start only. There is no second bridge transaction in 1.9.0.

**L1 data fee.** `getL1GasFee` calls `GasPriceOracle.getL1Fee` at `0x4200…000F` only when `chainId` is 10 or Optimism Sepolia. Base and World have the same predeploy; the library does not add their fee. Scroll's receipt `l1Fee` is also omitted. Arbitrum's L1 component is inside the gas price the node returns, not a separate call.

If those constants differ from 1.9.0, edit `START_GAS` / `FINISH_GAS` at the top of `collect.py` before trusting its suggestion.

## 3. Pull data

From the repo root:

```bash
python3 .cursor/skills/recalculate-min-profit-threshold/collect.py
python3 .cursor/skills/recalculate-min-profit-threshold/collect.py --history
```

The first command is the required pass (two JSON-RPC batches per chain, one DefiLlama request). Run `--history` as well before changing a floor: one explorer page, not a full backfill.

What the script reads, per workflow `CONTRACT_JSON_URL`:

- PrizePool `drawManager()` must match the pinned DrawManager (`drawManagerMatches`). If it does not, stop and say the blob is stale.
- `reserve`, `pendingReserveContributions`, `maxRewards`, `auctionDuration`, `auctionTargetTime`, `drawPeriodSeconds`
- `lastStartDrawFraction` and `lastFinishDrawFraction` as UD2x18 (`/ 1e18`). A value like `11 / 1e18` is ~0, so the parabolic auction pays ~0 until after `auctionTargetTime`, then ramps toward 100% of the remainder by `auctionDuration`.
- `estimateRandomizeFee(eth_gasPrice)`
- Prize token `symbol` / `decimals`
- On 10, 8453, and 480, `getL1Fee` of a ~100-byte dummy. Only chain 10 is added into `modeledStartUsd`.

Pot the contract will actually pay:

```text
available = min(reserve + pendingReserveContributions, maxRewards)
potUsd    = available / 10**decimals * rewardTokenUsd
```

Native gas price is ETH on every chain here except Gnosis (XDAI ≈ $1). World gas is ETH; the reward token is WLD. Prices are one DefiLlama call: `coingecko:ethereum`, `coingecko:xdai`, `coingecko:worldcoin-wld`, plus `{slug}:{prizeToken}`.

`--history` (do not widen this):

| Chain | Source | What to keep |
| --- | --- | --- |
| Ethereum | RouteScan `txlist` of RngWitnet, input prefix `0xe401f1d5` (`startDraw(uint256,address,address)`), newest 20 | `gasUsed * gasPrice + value` in USD. This list has no reward. |
| Optimism | `https://optimism.blockscout.com/api/v2/addresses/{drawManager}/logs` first page | `DrawStarted` / `DrawFinished` reward, elapsed, tx |
| Scroll | `https://scroll.blockscout.com/api/v2/addresses/{drawManager}/logs` first page | same, and receipt `l1Fee` |
| World | `https://worldchain-mainnet.explorer.alchemy.com/api?module=logs&action=getLogs` in 200k blocks, last ~400k only | topic0 start `0x431e3d54…` finish `0x6140d4d8…`; reward is data word 1 |
| Base, Arbitrum, Gnosis | no free log API that stayed up | decide from state. Empty `publicnode` `eth_getLogs` is not evidence of zero events. |

Receipts (at most four per chain) come from the same dRPC: `eth_getTransactionReceipt` + `eth_getTransactionByHash`. Use `gasUsed`, `effectiveGasPrice`, `l1Fee`, `value`.

dRPC hosts are in `collect.py`. Send `User-Agent: Mozilla/5.0` or many of them return 403. Their free tier allows JSON-RPC batches of at most 3, which `collect.py` already chunks. Do not `eth_getLogs` there.

Actions logs, only if they exist:

```bash
gh api repos/{owner}/{repo}/actions/runs?per_page=1 --jq .total_count
```

This fork has been at 0 runs with the workflows disabled. Upstream Generation Software run logs often return HTTP 410. If a log is actually available, grep `Net profit`, `Gas Cost (USD)`, `RNG Fee`, and `MIN_PROFIT_THRESHOLD_USD`. Do not block the recalculation on missing logs.

## 4. Decision rule

`suggested` in the JSON is the default. Override it only when fresh receipts contradict it. The threshold is **extra profit after** the library estimate. Do not add gas into it a second time.

1. `T > 0`. Elapsed ~63s and reward 0 is a sniper, not a trade. Any positive `T` skips it. Do not set 0 to win those.
2. The bot can fire on the **current** auction only when `T < potUsd - modeledStartUsd`. If that headroom is ≤ 0, say so. A full `maxRewards` cap can still make a higher `T` reachable later.
3. **Ethereum.** While `potUsd > 50` and the dearest recent start all-in is under about $5, keep **$1**. That matches Witnet-fee plus gas swings of roughly $0.09–$1.55, on a padded 1.3M estimate, against a pot of hundreds of dollars. On this chain `history.worstUnmodeledUsd` is that dearest all-in (gas × price + `msg.value`), not a missed L1 fee. Move $1 only when that all-in range itself moves by dollars.
4. **WETH L2s whose library estimate already includes L1 or whose oracle L1 is dust** (Optimism includes it; Base's oracle fee has been ~$0 and is not even added). Use **$0.05** when `modeledStartUsd < $0.02`, else **2× modeled start** rounded to a clean tenth (Arbitrum's ~$0.05 estimate → **$0.10**). The cap is ~0.033 WETH (tens of dollars), so these floors clear soon after the auction leaves zero.
5. **Cap is under $1** (Gnosis 0.033 WXDAI, World 0.033 WLD). `T` ≈ 15% of `maxRewardsUsd`, and if current headroom is tighter, half of that headroom. Round to a clean thousandth (**$0.005** Gnosis, **$0.001** World at $1 WXDAI and ~$0.24 WLD). A $0.10 or $0.50 floor can never succeed on those caps.
6. **Unmodeled data fee ≥ $0.004** (Scroll receipts). Set `T` to **$0.05** when the worst gap is ≤ $0.03, otherwise 1.5× that gap. Scroll's modeled gas is a fraction of a cent; the receipt `l1Fee` has been about $0.004–$0.017, and the live pot has been under a cent, so $0.05 correctly waits until a reward can still be positive after that fee. Do not leave $0.50 there: observed paid starts reached ~$0.13.
7. Round to a clean 1, 0.1, 0.05, 0.005, or 0.001. If `current` already equals that number, leave the line unchanged and say so.
8. A near-zero fraction means rewards stay ~0 until after `auctionTargetTime` (1h on the L2s, 12h on Ethereum's 24h auction). `T` only has to be reachable before `auctionDuration`, not at second 63.

## 5. Chain caveats

- **Ethereum** draw period is 2,419,200s (28 days), auction 86,400s, target 43,200s, `maxRewards` 1 WETH. The other six are 86,400s draws, 10,800s auctions, 3,600s target, `maxRewards` 0.033 prize tokens.
- **Gnosis** `eth_gasPrice` can be tens of wei while older receipts paid ~0.1 gwei. Either way the USD cost is dust next to a $0.033 cap. Gas cost must stay a non-zero float or the bot bails (`gasCostUsd === 0`).
- **World** reward is WLD; gas and the Witnet fee are ETH. Pending reserve can be hundreds of WLD and still be capped at 0.033. An empty last-400k-block log window is not a reason to scan further; the cap sets `T`. Starts seen in a wider window were zero-reward at elapsed 63s.
- **Scroll** pending reserve can be far below `maxRewards`. Use the live pot, not the cap, when saying whether the bot can fire today.
- **Optimism** is the only chain whose L1 oracle fee is inside the library estimate.
- **Base / Arbitrum / Gnosis** block explorers returned 403 from a datacenter. Do not invent reward samples.
- `CLAIM_REWARDS` is not a draw-auction setting. It is parsed for the liquidator only. Do not add it.

## 6. PR

Branch off current `main`. Edit only `MIN_PROFIT_THRESHOLD_USD` lines that actually change. PR body, with the numbers from **this** run (do not paste an old table forward):

```markdown
## Summary

`MIN_PROFIT_THRESHOLD_USD` is the workflow `env` literal read by `loadDrawAuctionEnvVars`. Library <version> sends only when net USD is strictly greater:

- Start: reward − (gasPrice × 1.3e6 × nativeUsd [+ Optimism L1 fee]) − Witnet `estimateRandomizeFee`
- Finish: reward − (gasPrice × 1.1e6 × nativeUsd [+ Optimism L1 fee])

Prices: <source, date, ETH, WXDAI, WLD>. Actions logs: <run count or "none / 410">.

| Chain | Old | New | Modeled start cost | Pot now (cap) | Why |
| --- | ---: | ---: | --- | --- | --- |
| Ethereum | $1 | $1 | ... | ... | ... |
| ... | | | | | |

`ERROR_STATE_MAX_GAS_COST_THRESHOLD_USD` is unchanged. No secrets.
```

State the comparison, the price source, whether logs existed, and one reason per chain tied to `modeledStartUsd`, `potUsd` / `maxRewardsUsd`, and any `history.worstUnmodeledUsd` or paid-reward sample.
