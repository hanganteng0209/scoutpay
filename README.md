# ScoutPay — micro-paid crypto vetting with an auditable on-chain track record

**Stellar Hacks: Full Orbit submission.** Testnet only — no real funds anywhere.

ScoutPay is a pay-per-verdict vetting service for crypto opportunities
(airdrop claims, token launches, free mints). A user submits a link and pays
a micro-amount of testnet XLM into a Soroban escrow contract. The Scout
agent runs a transparent 10-point checklist and returns a **Potential / Skip**
verdict with evidence. The verdict report's SHA-256 hash is anchored on-chain
in the same transaction that releases the escrow — so the agent's track
record is publicly auditable, not a marketing claim. If the agent misses the
deadline, the escrow refunds the payer automatically.

## Live on Stellar testnet (verify it yourself)

- **Escrow contract:** `CBOF27BPWRPWRJ7RTWFU5PRVXX2ZKWDNHROOPVU6JADLIQ42IXOQCRA4`
- **Wasm hash:** `108288a7f5593c8828f1e902d4bf2d92dd5c7cc04042142e2b321a9dd4a9b175`
- **Agent (vetter):** `GAJUD7PHGZPHHOM3QERDQVK6EN2GOHCQM2KEUUHMDF52RRLAB3HQZ672`
- **Demo payer:** `GAISTZP7EKCF7NZ5ILGR2HTUWX3K247MUOTY6EM6CRHKCZX2AV4ZLBIG`

### End-to-end demo (real agent verdict, anchored on-chain)

Job 4 vetted a live Google-Form token claim (`forms.gle/t3RuBPkrtd5yc6EZ6`,
"FSTC") — the agent returned **Skip, score 38/100**:

| Step | Transaction |
|---|---|
| Escrow deposit (1 XLM, `create_job`) | [`9a738db8…7c77b`](https://stellar.expert/explorer/testnet/tx/9a738db8102347a6844754baec1d03ebfff9b868b05224e42e137449b6d7c77b) |
| Verdict anchored + escrow released (`submit_verdict`, code 2 = Skip) | [`1ac88cc6…07222`](https://stellar.expert/explorer/testnet/tx/1ac88cc639a18455098fece0ed6283cbd16f487bbb6f86bc16a85ae590307222) |
| Report hash anchored | `78d2b6a10cdb46c31a312824a2384a3ea22730973ebca14a31fd7b8ba0ecd3cd` |

More contract demos (all Horizon-verified): Potential verdict + release
[`a5925998…f2b3`](https://stellar.expert/explorer/testnet/tx/a5925998ed58bfb18230e77a64782620991963a799051b0e0e8c8ec48fa1f2b3),
refund after deadline
[`a9310dea…205d`](https://stellar.expert/explorer/testnet/tx/a9310deaf6a17edad88fbfbbdfac19851201d01cd453f21bdef0e878671b205d).
Full table in [DEPLOYMENT.md](DEPLOYMENT.md).

## Architecture

```
ui/index.html          static single-page UI (no build step)
      │  POST /vet
agent/server.py        stdlib HTTP API (Python)
agent/vetting.py       10-check evidence engine → Potential/Skip + report hash
agent/anchor.py        submits verdict hash via stellar CLI
      │
contracts/escrow/      Soroban escrow (Rust): create_job → submit_verdict → release | refund
```

### Escrow contract (`contracts/escrow`, soroban-sdk 30)

- `create_job(payer, amount, job_ref, deadline_ledgers)` — deposits native
  XLM (via the native SAC) into escrow; `job_ref = sha256(link)`.
- `submit_verdict(job_id, verdict_hash, verdict_code)` — agent-only;
  1 = Potential, 2 = Skip; anchors the hash + ledger, releases escrow.
- `refund(job_id)` — anyone, after the deadline while the job is open.
- Views: `get_job`, `get_verdict`, `job_count`. Events: `JobCreated`,
  `VerdictSubmitted`, `Released`, `Refunded`. 8/8 unit tests pass
  (`cargo test`), including deadline-boundary and non-agent rejection tests.

### Vetting agent (`agent/`)

Ten weighted checks, each returning pass/fail/unknown **with evidence and a
source**: source legitimacy, domain age (RDAP), contract existence, verified
source (Sourcify/Blockscout), holder concentration, liquidity & pool math
(DexScreener), free route, hidden costs, deadline, scam signals. Scoring is
fully deterministic; hard fails (scam signals, dead liquidity, missing
contract, no-free-route + hidden costs) force Skip. Unknowns never count as
passes. Full details: [agent/README.md](agent/README.md).

Sample live verdicts (14 Dec 2026): FSTC form claim → Skip 38; USDC
(Ethereum) → Potential 66; hellominds.ai → Potential 70; a $1.6k-mcap
pump.fun token → Skip 46.

### UI (`ui/`)

Single static page: submit a link, watch the 5-step flow (escrow deposit →
vetting → verdict card with evidence table → on-chain proof links → refund
path with countdown). Includes a clearly-labeled demo mode so the full UI
can be reviewed without running the agent. See [ui/README.md](ui/README.md).

## Run it (one command each)

```bash
# 1. Agent API (Python 3.10+, only dependency: requests)
cd agent && python3 server.py            # http://localhost:8787

# 2. UI
cd ui && python3 -m http.server 8000     # http://localhost:8000

# 3. Vet one link from the CLI
cd agent && python3 vetting.py "https://hellominds.ai"
```

Contract build/test/deploy: see [DEPLOYMENT.md](DEPLOYMENT.md)
(`stellar contract build`, `cargo test`, Friendbot-funded testnet deploy).

## Honest notes (what is real, what is not)

- **Real:** the escrow contract is deployed on testnet and every tx above is
  verifiable; the agent's checks run against live public data; the anchored
  hash is the actual SHA-256 of the actual report JSON (recomputable from
  `agent/reports/<hash>.json`).
- **Rule-based, not an oracle:** the vetting engine is transparent heuristics
  over public data — not financial advice, and a Potential verdict only means
  "no disqualifying evidence found by these rules".
- **UI signing:** the minimal UI does not yet sign the deposit with a user
  wallet (Freighter); in the demo flow the deposit is made with a testnet
  payer account via the agent/CLI. The step split already supports adding
  wallet signing. Demo mode uses clearly-labeled sample data and sample
  hashes that do not resolve on the explorer.
- **Known hardening item:** `initialize(agent, token)` has no auth check; we
  initialized immediately after deploy. A `__constructor` variant would make
  deployment atomic — noted for any production redeploy.

## License

MIT — see [LICENSE](LICENSE).
