# ScoutPay UI

Single-page web UI for **ScoutPay** — micro-paid crypto-opportunity vetting on Stellar testnet (Stellar Hacks: Full Orbit hackathon build).

A user pastes a project/token link, pays **1 testnet XLM** into a Soroban escrow, and an agent returns an evidence-backed **Potential / Skip** verdict. The verdict's report hash is anchored on Stellar testnet, the escrow releases to the agent, and if the agent misses the deadline the escrow refunds the payer.

## What it does

- **Submit form** — link input + fixed demo price (1 XLM testnet) + "Pay & Vet" button.
- **5-step job flow** with live status:
  1. Create job + escrow deposit (tx hash + Stellar testnet explorer link)
  2. Agent vetting (progress indicator with checklist status lines)
  3. Verdict card — big Potential/Skip badge, score /100, top reasons, expandable evidence checklist table (check, result, evidence)
  4. On-chain proof — report hash, `submit_verdict` tx, escrow release tx, all linked to `https://stellar.expert/explorer/testnet/tx/<hash>`
  5. Refund path — explainer plus a live deadline countdown (10 minutes in this demo)
- **Demo mode** — "Load demo verdict" runs a bundled sample (a Skip verdict for a fictional pump token) so judges can see the full UI without running the agent. Demo data is labeled as demo in the UI; its hashes are illustrative and do not resolve on the explorer.
- **History** — past verdicts saved in `localStorage` (link, verdict, score, report hash, tx links); click an entry to reload it.
- **Agent-offline handling** — if the agent service is unreachable, the UI shows a clear error state with Retry and "Load demo verdict instead" actions. No transaction hashes are ever fabricated: they are only filled in from the agent's response.

The UI is one static file (`index.html`, inline CSS/JS, no build step, no external dependencies) so it works offline and from any static host.

## How to run

```bash
cd ui
python3 -m http.server 8000
```

Then open <http://localhost:8000> in a browser.

- For the full live flow, also start the ScoutPay agent service (see `../agent/README.md` in the repo root layout) so it listens on `http://localhost:8787`.
- Without the agent, click **Load demo verdict** to walk the complete UI.

## API contract (agent service)

The UI calls the agent with a single request:

```
POST http://localhost:8787/vet
Content-Type: application/json

{
  "url": "https://example.com/token/ABC",
  "link": "https://example.com/token/ABC",
  "amount_xlm": 1,
  "network": "testnet",
  "deadline_minutes": 10
}
```

(`url` and `link` carry the same value so either field name works on the agent side.)

Expected `200` JSON response:

```json
{
  "job_id": "job-abc123",
  "verdict": "Skip",
  "score": 18,
  "reasons": ["Top reason 1", "Top reason 2"],
  "checks": [
    { "name": "Contract verified", "result": "fail", "evidence": "What was found..." },
    { "name": "Liquidity depth / pool math", "result": "warn", "evidence": "..." }
  ],
  "report_hash": "<sha256 hex of the full report>",
  "tx_hashes": {
    "escrow_deposit": "<stellar testnet tx hash>",
    "submit_verdict": "<stellar testnet tx hash>",
    "release": "<stellar testnet tx hash>"
  }
}
```

Field notes:

| Field | Required | Notes |
|---|---|---|
| `verdict` | yes | `"Potential"` or `"Skip"` (case-insensitive; falls back to score ≥ 50 → Potential) |
| `score` | yes | 0–100, higher = safer / more worthwhile |
| `reasons` | yes | Array of strings shown as "Top reasons" (`top_reasons` also accepted) |
| `checks` | yes | Array of `{name, result, evidence}`; `result` ∈ `pass` / `fail` / `warn` / `info` (booleans also accepted) |
| `report_hash` | yes | SHA-256 hex of the verdict report (`verdict_hash` / `hash` also accepted) |
| `job_id` | no | Shown in the job header |
| `tx_hashes` | no | Object with `escrow_deposit`, `submit_verdict`, `release` (and optionally `refund`); an array `[deposit, submit, release, refund]` or top-level `*_tx_hash` fields are also accepted. Missing hashes render as "Not reported by agent" |

Errors: return a non-200 status or `{ "error": "..." }`; the UI surfaces the message and keeps the refund explainer visible. A network-level failure (agent down) shows the "Agent service unreachable" state. The UI waits up to 180 seconds for a response (`AGENT_TIMEOUT_MS`).

### Configuration

Edit the constants at the top of the `<script>` in `index.html`:

```js
const AGENT_API_URL = "http://localhost:8787/vet";
const AGENT_TIMEOUT_MS = 180000;
const DEMO_PRICE_XLM = 1;
const VET_DEADLINE_MINUTES = 10;
const EXPLORER_TX_BASE = "https://stellar.expert/explorer/testnet/tx/";
```

## Demo mode

Click **Load demo verdict**. The UI simulates the escrow deposit and vetting steps, then renders a bundled Skip verdict (score 18/100) for a fictional token, `MOONROCKET-X100`, with 9 evidence rows covering contract verification, liquidity, holder concentration, mint authority, free-path, hidden fees, social signals, urgency pressure, and domain age. Every demo surface is labeled "Demo data / Demo hashes" so it cannot be mistaken for a live on-chain result.

## Testnet disclaimer

Stellar testnet only. Testnet XLM has no monetary value, and no real funds move through this UI. Explorer links point to the testnet explorer.
