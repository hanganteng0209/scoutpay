#!/usr/bin/env python3
"""
ScoutPay on-chain anchor — submits verdict hashes to the Soroban escrow
contract on Stellar testnet via the `stellar` CLI.

Contract interface (agreed with the parallel contract build; if
../contract-report.md exists it is read for the deployed contract ID and
any command overrides):

    create_job(payer: Address, amount: i128 stroops,
               job_ref: BytesN<32> = sha256(link), deadline_ledgers: u32)
    submit_verdict(job_id: u64, verdict_hash: BytesN<32> hex,
                   verdict_code: u32  # 1 = Potential, 2 = Skip)

Configuration (never printed, never committed):
    env SCOUTPAY_CONTRACT_ID   deployed contract ID (C...)
    env SCOUTPAY_AGENT_SECRET  agent secret key (S...)  — or —
    ~/workspace/tools/stellar-testnet/keys.txt   KEY=VALUE lines
    env SCOUTPAY_NETWORK       default "testnet"

Graceful degradation: when the contract ID, the secret, or the `stellar`
CLI is missing, every function runs in DRY-RUN mode and returns the exact
command that *would* be executed (secret redacted). No funds move, nothing
is submitted. Testnet only; this module never targets mainnet.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

KEYS_FILE = Path.home() / "workspace/tools/stellar-testnet/keys.txt"
CONTRACT_REPORT = Path(__file__).resolve().parent.parent.parent / "contract-report.md"
VERDICT_CODES = {"Potential": 1, "Skip": 2}


def _load_keys_file() -> dict:
    out: dict = {}
    try:
        if KEYS_FILE.exists():
            for line in KEYS_FILE.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
                elif line.startswith("S") and len(line) >= 50:
                    out.setdefault("SCOUTPAY_AGENT_SECRET", line)
                elif line.startswith("C") and len(line) >= 50:
                    out.setdefault("SCOUTPAY_CONTRACT_ID", line)
    except Exception:
        pass
    return out


def _contract_id_from_report() -> str | None:
    try:
        if CONTRACT_REPORT.exists():
            text = CONTRACT_REPORT.read_text()
            m = re.search(r"\bC[A-Z2-7]{55}\b", text)
            if m:
                return m.group(0)
    except Exception:
        pass
    return None


def config() -> dict:
    keys = _load_keys_file()
    contract_id = (os.environ.get("SCOUTPAY_CONTRACT_ID")
                   or keys.get("SCOUTPAY_CONTRACT_ID")
                   or _contract_id_from_report())
    secret = os.environ.get("SCOUTPAY_AGENT_SECRET") or keys.get("SCOUTPAY_AGENT_SECRET")
    return {
        "contract_id": contract_id,
        "secret_present": bool(secret),
        "_secret": secret,
        "network": os.environ.get("SCOUTPAY_NETWORK", "testnet"),
        "stellar_cli": shutil.which("stellar"),
        "contract_report_present": CONTRACT_REPORT.exists(),
    }


def job_ref_for(link: str) -> str:
    return hashlib.sha256(link.encode("utf-8")).hexdigest()


def _invoke_cmd(cfg: dict, fn: str, fn_args: list[str]) -> list[str]:
    return ["stellar", "contract", "invoke",
            "--id", cfg["contract_id"] or "<CONTRACT_ID>",
            "--source-account", cfg["_secret"] or "<AGENT_SECRET>",
            "--network", cfg["network"],
            "--", fn, *fn_args]


def _redact(cmd: list[str]) -> str:
    out = []
    for i, part in enumerate(cmd):
        if i > 0 and cmd[i - 1] == "--source-account":
            out.append("<AGENT_SECRET>")
        else:
            out.append(part)
    return " ".join(out)


def _run(cfg: dict, cmd: list[str], dry_run: bool) -> dict:
    printable = _redact(cmd)
    blockers = []
    if not cfg["contract_id"]:
        blockers.append("no contract ID (set SCOUTPAY_CONTRACT_ID or deploy + write contract-report.md)")
    if not cfg["secret_present"]:
        blockers.append("no agent secret (set SCOUTPAY_AGENT_SECRET or ~/workspace/tools/stellar-testnet/keys.txt)")
    if not cfg["stellar_cli"]:
        blockers.append("`stellar` CLI not installed on this machine")
    if dry_run or blockers:
        return {"mode": "dry-run", "submitted": False, "command": printable,
                "blockers": blockers, "network": cfg["network"]}
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return {"mode": "live", "submitted": proc.returncode == 0,
            "command": printable, "network": cfg["network"],
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip()[-2000:],
            "stderr": proc.stderr.strip()[-2000:]}


def create_job(payer: str, amount_stroops: int, link: str,
               deadline_ledgers: int = 17_280, dry_run: bool = False) -> dict:
    """deadline_ledgers default 17280 ≈ 24h at ~5s/ledger."""
    cfg = config()
    cmd = _invoke_cmd(cfg, "create_job", [
        "--payer", payer,
        "--amount", str(int(amount_stroops)),
        "--job_ref", job_ref_for(link),
        "--deadline_ledgers", str(int(deadline_ledgers)),
    ])
    res = _run(cfg, cmd, dry_run)
    res["job_ref"] = job_ref_for(link)
    return res


def submit_verdict(job_id: int, verdict_hash_hex: str, verdict: str,
                   dry_run: bool = False) -> dict:
    code = VERDICT_CODES.get(verdict)
    if code is None:
        raise ValueError(f"verdict must be one of {list(VERDICT_CODES)}, got {verdict!r}")
    h = verdict_hash_hex.lower().removeprefix("0x")
    if not re.fullmatch(r"[0-9a-f]{64}", h):
        raise ValueError("verdict_hash must be 32 bytes of hex (64 hex chars)")
    cfg = config()
    cmd = _invoke_cmd(cfg, "submit_verdict", [
        "--job_id", str(int(job_id)),
        "--verdict_hash", h,
        "--verdict_code", str(code),
    ])
    res = _run(cfg, cmd, dry_run)
    res.update({"job_id": int(job_id), "verdict": verdict, "verdict_code": code,
                "verdict_hash": h})
    return res


def anchor_report(report: dict, job_id: int, dry_run: bool = False) -> dict:
    return submit_verdict(job_id, report["report_hash"], report["verdict"],
                          dry_run=dry_run)


def status() -> dict:
    cfg = config()
    return {"contract_id": cfg["contract_id"],
            "secret_present": cfg["secret_present"],
            "network": cfg["network"],
            "stellar_cli": cfg["stellar_cli"],
            "contract_report_present": cfg["contract_report_present"],
            "mode": "live-ready" if (cfg["contract_id"] and cfg["secret_present"]
                                     and cfg["stellar_cli"]) else "dry-run"}


def main(argv: list[str]) -> int:
    if "--status" in argv:
        print(json.dumps(status(), indent=2))
        return 0
    # demo dry-run against a report file
    if len(argv) >= 3 and argv[1] == "submit":
        report = json.loads(Path(argv[2]).read_text())
        job_id = int(argv[3]) if len(argv) > 3 else 1
        print(json.dumps(anchor_report(report, job_id, dry_run=True), indent=2))
        return 0
    print("usage: anchor.py --status | anchor.py submit <report.json> [job_id]")
    print(json.dumps(status(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
