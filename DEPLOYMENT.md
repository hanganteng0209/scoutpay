# ScoutPay escrow — testnet deployment

Deployed 2026-12-14 on Stellar testnet (protocol 30). Testnet XLM only.

- **Contract ID:** `CBOF27BPWRPWRJ7RTWFU5PRVXX2ZKWDNHROOPVU6JADLIQ42IXOQCRA4`
- **Wasm hash:** `108288a7f5593c8828f1e902d4bf2d92dd5c7cc04042142e2b321a9dd4a9b175` (9,570 bytes optimized)
- **Token (native XLM SAC, testnet):** `CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC`
- **Agent (vetter):** `GAJUD7PHGZPHHOM3QERDQVK6EN2GOHCQM2KEUUHMDF52RRLAB3HQZ672`
- **Demo payer:** `GAISTZP7EKCF7NZ5ILGR2HTUWX3K247MUOTY6EM6CRHKCZX2AV4ZLBIG`

Explorer: https://lab.stellar.org/r/testnet/contract/CBOF27BPWRPWRJ7RTWFU5PRVXX2ZKWDNHROOPVU6JADLIQ42IXOQCRA4

## Demo transactions (all successful on Horizon)

| Step | Tx hash | Ledger |
|---|---|---|
| Upload wasm | `1442484e39b0d1390ad51453d050957d3e2b229aced86f333065734dba2c42c3` | 6237312 |
| Deploy contract | `b677af42c711996f7799b83ccd570479676fc95c5480c20332ff7c3af204f9f7` | 6237313 |
| `initialize(agent, token)` | `e20ce0651195943cfdf8470b98a0d677ce7ec1509aeeb4f9e474d50442833c7a` | 6237317 |
| Job 1 `create_job` (5 XLM) | `5b32c0021cf48eba81dcaf3726f39608fed7a14c1d42949affc6438d80a7280d` | 6237320 |
| Job 1 `submit_verdict` Potential → release | `a5925998ed58bfb18230e77a64782620991963a799051b0e0e8c8ec48fa1f2b3` | 6237322 |
| Job 2 `create_job` (2 XLM, 3-ledger deadline) | `1890172b6a1a509697450f0ce6a97cad40b495654494b0d2d5887b8fbf1dbe13` | 6237324 |
| Job 2 `refund` after deadline | `a9310deaf6a17edad88fbfbbdfac19851201d01cd453f21bdef0e878671b205d` | 6237331 |
| Job 3 `create_job` (0.5 XLM) | `5bb984dd8998c49d51148a035b4815cab3b8b44bed8d3512ba99bd96b0126861` | 6237334 |
| Job 3 `submit_verdict` Skip → release | `173363573e63a77cafa94dd1d6bb4779341e1108cd905a7d6b77ec204332d7c0` | 6237335 |

Rejected live (simulation errors, no tx submitted): refund before deadline
→ contract error #9 `DeadlineNotReached`; second verdict on job 1 →
contract error #6 `JobNotOpen`; verdict signed by the payer instead of the
agent → missing agent signing key (auth enforced).

## Reproduce with the Stellar CLI

```sh
# identities (funded via Friendbot on testnet)
stellar keys generate scoutpay-payer --network testnet --fund
stellar keys generate scoutpay-agent --network testnet --fund

# build + deploy
stellar contract build
stellar contract deploy \
  --wasm target/wasm32v1-none/release/scoutpay_escrow.wasm \
  --source-account scoutpay-payer --network testnet --alias scoutpay-escrow

CID=<contract id printed by deploy>
AGENT=$(stellar keys address scoutpay-agent)
PAYER=$(stellar keys address scoutpay-payer)
TOKEN=CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC

# initialize (agent + native-asset SAC)
stellar contract invoke --id $CID --source-account scoutpay-payer --network testnet -- \
  initialize --agent $AGENT --token $TOKEN

# payer escrows 5 XLM (50,000,000 stroops); job_ref = sha256 of the request
JOB_REF=$(printf 'https://example.com/scoutpay-demo/opportunity-1' | sha256sum | cut -d' ' -f1)
stellar contract invoke --id $CID --source-account scoutpay-payer --network testnet -- \
  create_job --payer $PAYER --amount 50000000 --job_ref $JOB_REF --deadline_ledgers 1000

# agent anchors the verdict (1 = Potential, 2 = Skip) and gets paid
VERDICT_HASH=$(sha256sum verdict-report.txt | cut -d' ' -f1)
stellar contract invoke --id $CID --source-account scoutpay-agent --network testnet -- \
  submit_verdict --job_id 1 --verdict_hash $VERDICT_HASH --verdict_code 1

# views
stellar contract invoke --id $CID --source-account scoutpay-payer --network testnet -- get_job --job_id 1
stellar contract invoke --id $CID --source-account scoutpay-payer --network testnet -- get_verdict --job_id 1

# refund path: short deadline, wait past it, anyone can refund
stellar contract invoke --id $CID --source-account scoutpay-payer --network testnet -- \
  create_job --payer $PAYER --amount 20000000 --job_ref $JOB_REF --deadline_ledgers 3
sleep 30
stellar contract invoke --id $CID --source-account scoutpay-payer --network testnet -- refund --job_id 2
```

Notes:

- Amounts are stroops (1 XLM = 10,000,000 stroops).
- `deadline_ledger = created_ledger + deadline_ledgers`. A verdict is
  accepted up to and including the deadline ledger; `refund` works from
  the next ledger on.
- `job_ref` and `verdict_hash` are 32-byte hex strings (sha256 digests).
- Contract errors: 1 AlreadyInitialized, 2 NotInitialized, 3 InvalidAmount,
  4 InvalidDeadline, 5 JobNotFound, 6 JobNotOpen, 7 InvalidVerdictCode,
  8 DeadlinePassed, 9 DeadlineNotReached, 10 NoVerdict.
