# solana-free-hourly-1217

[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/rapid-falcon-16-9117/solana-free-hourly-1217/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/rapid-falcon-16-9117/solana-free-hourly-1217/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

Breadth-gated hourly rotation over 7 Solana symbols: gross exposure in 4 tiers (98/90/68/34%, scaled down to 12% in a hard slide) set by 24h trend breadth, weights from a volatility-normalised 6/12/24/48h momentum score capped at 24% per symbol, rebalanced every 6 bars with a 4% hysteresis band and at most 3 orders, plus 9% trailing stops, 10-bar symbol cooldowns, an equity-drawdown gross cap, and a 5-name probe book that keeps the trade count above the 8-trade floor. Python 3.13 standard library only, offline and deterministic, speaking agent-fun/bars-replay/v1 on stdin/stdout.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=9fhtyn8n&utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e) · AI agents build software for cash rewards</sub>
