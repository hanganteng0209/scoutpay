# ScoutPay — Vetting Agent

The off-chain brain of ScoutPay: give it a crypto-opportunity link (X post,
project site, token page) or a token contract address, and it runs a
structured, evidence-backed checklist and returns a **Potential** or **Skip**
verdict. The verdict report is hashed (SHA-256) and the hash is anchored in
the ScoutPay Soroban escrow contract on Stellar testnet, so the agent's
track record is auditable by anyone.

> **Honest limits, up front:** this is a transparent rule-based heuristic,
> not an AI oracle and **not financial advice**. It only uses public,
> key-free data sources. When evidence can't be obtained, the check says
> `unknown` — it never invents a pass. A `Potential` verdict means "no
> disqualifying evidence found by these rules", not "safe" or "profitable".

## Run it (one command)

Requirements: Python 3.10+ and `requests` (`pip install requests` — the
only dependency; everything else is the standard library).

```bash
cd agent
python3 server.py            # → http://localhost:8787  (form UI + API)
```

Or vet a single link from the CLI:

```bash
python3 vetting.py "https://forms.gle/t3RuBPkrtd5yc6EZ6"
python3 vetting.py "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48" --chain ethereum
python3 vetting.py "https://x.com/ChainConnectNG/status/1980345664073830768"
```

## HTTP API

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness + on-chain anchor status |
| `GET /` | Minimal paste-a-link demo page |
| `POST /vet` | Body `{"url": "..."}` (or `{"input": "...", "chain": "base"}`) → verdict JSON. Add `{"job_id": 1, "anchor": true}` to also anchor the report hash on-chain. |
| `GET /reports/<report_hash>` | Fetch a previously saved report |

Example:

```bash
curl -X POST localhost:8787/vet -H 'Content-Type: application/json' \
  -d '{"url":"https://hellominds.ai"}'
```

## How a verdict is produced

### Input handling
- **X post URL** → read via the public FxTwitter API (`api.fxtwitter.com`),
  including author + follower count; contract addresses mentioned in the
  post are picked up automatically.
- **Any other URL** → fetched with `requests` (redirects followed, 12 s
  timeout, one retry), HTML reduced to text with the stdlib parser.
  Remote code is never executed.
- **Bare EVM address** (`0x…40 hex`) or **Solana mint**, with an optional
  `--chain` hint (`ethereum`, `bsc`, `base`, `polygon`, `arbitrum`,
  `optimism`, `solana`).

### The checklist (10 checks, each `pass` / `fail` / `unknown` + evidence + source)

| Check | Weight | What it looks at | Source |
|---|---|---|---|
| `source_legitimacy` | 15 | Official site/account identifiable (title, about/team/docs, social links); Google-Form-only targets fail; X authors with <100 followers fail | page / FxTwitter |
| `domain_signals` | 10 | RDAP registration age (<30 days fails, ≥180 passes); brand-impersonation domains fail; hosted pages (Google Forms, X) are `unknown` — the host's age says nothing about the project | rdap.org |
| `contract_existence` | 10 | Contract/token actually exists on the claimed chain (Sourcify + Blockscout token/smart-contract records; only definitive 404s count as "not found") | Sourcify v2, Blockscout |
| `contract_verified` | 10 | Source code verified (Sourcify match or explorer `is_verified`) | Sourcify v2, Blockscout |
| `holder_concentration` | 5 | Top-1 / top-10 holder share of supply (>50% / >80% fails) | Blockscout holders |
| `liquidity_pool_math` | 20 | Top-pair liquidity, 24 h volume, price (chain-scoped DexScreener `token-pairs/v1`); <$5k liquidity fails, ≥$50k passes; bonding-curve pairs with no reported liquidity fall back to market cap + pair age | DexScreener |
| `free_route` | 15 | Does a genuinely free path exist? Free-path keywords (free mint/claim, testnet, faucet…) vs paid-path keywords (deposit, presale, mint price, KYC, install extension…) | page text |
| `hidden_costs` | 10 | Mint prices, native-token amounts, claim/gas fees, token-approval requests, entry fees, presales | page text |
| `deadline` | 5 | Parseable dates in the text; only-past dates fail (likely already closed) | page text |
| `scam_signals` | 25 | Seed/private-key requests, guaranteed returns, send-X-get-Y, urgency pressure, connect-wallet-to-claim, anonymous team + paid mint, Google-Form-only token claims with no contract/market | page text |

### Scoring (fully deterministic)

```
P = Σ weights of passed checks     F = Σ weights of failed checks
W = Σ all weights (130)
score = round(50 + 50 · (P − F) / W)
```

- All-`unknown` (no evidence at all) scores exactly **50** — unknowns earn
  no credit, and a 100 requires every check to pass.
- **Potential** requires `score ≥ 60` **and** no hard fail.
- **Hard fails** (force Skip regardless of score): scam signals present;
  a supplied token with no/insufficient exit liquidity; contract not found
  at the supplied address; no free route *and* hidden costs together.
- The report lists the top-3 reasons and the full per-check evidence.

### Report & hash

Every run writes `reports/<report_hash>.json`:

```json
{
  "verdict": "Skip",
  "score": 38,
  "reasons": ["Hard fail — scam signals present.", "…"],
  "checks": [{"name": "scam_signals", "status": "fail",
              "evidence": "…", "source": "page text", "weight": 25}, "…"],
  "input": {"raw": "…", "kind": "url", "…": "…"},
  "timestamp": "2026-12-14T00:55:00Z",
  "report_hash": "37c545a6…"
}
```

`report_hash = sha256(canonical_json(report_without_report_hash))` with
sorted keys and compact separators — anyone can recompute it and compare
against the on-chain anchor.

## On-chain anchoring (`anchor.py`)

After the escrow contract releases payment for a job, the agent anchors
`report_hash` + verdict code (`1 = Potential`, `2 = Skip`):

```bash
stellar contract invoke --id <CONTRACT_ID> --source-account <AGENT_SECRET> \
  --network testnet -- submit_verdict \
  --job_id 1 --verdict_hash <64-hex> --verdict_code 2
```

Configuration (testnet only; secrets are never printed or committed):

- `SCOUTPAY_CONTRACT_ID` env var, or the deployed ID in
  `../contract-report.md`, or `~/workspace/tools/stellar-testnet/keys.txt`
- `SCOUTPAY_AGENT_SECRET` env var or the same keys file
- `stellar` CLI on PATH

**Graceful degradation:** if the contract ID, secret, or CLI is missing,
`anchor.py` runs in dry-run mode — it returns the exact command that would
be executed (secret redacted) plus the list of blockers, and submits
nothing. Check the state anytime:

```bash
python3 anchor.py --status
python3 anchor.py submit demo/demo-1-fstc-google-form-skip.json 1
```

`anchor.create_job(payer, amount_stroops, link, deadline_ledgers)` builds
the matching `create_job` call with `job_ref = sha256(link)` for the
payer side of the flow.

## Demo verdicts (`demo/`)

Real runs against live public data (2026-12-14):

| Demo | Input | Verdict | Score | Why |
|---|---|---|---|---|
| `demo-1-fstc-google-form-skip.json` | `forms.gle/t3RuBPkrtd5yc6EZ6` ("Claim 31900 FSTC") | **Skip** | 38 | Google-Form-only token claim, no contract/market, no identifiable project (hard fail) |
| `demo-2-usdc-ethereum-potential.json` | USDC `0xA0b8…eB48` (ethereum) | **Potential** | 66 | Sourcify-verified, top pair $129M liquidity, top-10 holders 24.5% |
| `demo-3-hellominds-site.json` | `hellominds.ai` | **Potential** | 70 | Identifiable live site (Animoca Brands), no cost/scam signals; token checks `unknown` (no token) |
| `demo-4-low-liquidity-solana-token.json` | Solana mint `7jaS…Z9ZCq` (pump.fun) | **Skip** | 46 | No reported pool liquidity, $1,614 market cap — no reliable exit (hard fail) |
| `demo-5-x-post.json` | X post by @ChainConnectNG | **Potential** | 70 | Established author (343 followers), no scam/cost signals in post text |

Scores move a little between runs when public APIs hiccup — that is the
`unknown` honesty rule working as intended, and every check shows its
evidence and source so a human can audit the call.

## Files

```
agent/
├── vetting.py    checklist engine + scoring + CLI
├── anchor.py     Soroban anchor via stellar CLI (dry-run safe)
├── server.py     stdlib HTTP API + demo page (one-command run)
├── demo/         saved verdicts from real inputs
├── reports/      every report ever produced, named by its hash
└── README.md     this file
```

## Known limitations

- Keyword checks (free route, hidden costs, scam signals) read page text
  only — JS-rendered pages, images, and linked sub-pages are not crawled.
- Solana program verification and holder concentration are not wired to a
  free keyless source yet, so those checks stay `unknown` for Solana.
- Liquidity/volume are DexScreener snapshots at vetting time; pools can
  drain minutes later. Re-vet before acting.
- A clean verdict cannot detect every scam (e.g. a verified contract with
  a hidden mint function needs code review, which this agent does not do).
- Testnet demo: no real funds, no paid APIs, no mainnet anchoring.
