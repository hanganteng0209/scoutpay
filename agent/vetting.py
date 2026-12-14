#!/usr/bin/env python3
"""
ScoutPay vetting agent — rule-based crypto-opportunity checklist.

Input : a URL (X post, project site, token page, form) OR a token contract
        address (+ optional chain hint).
Output: verdict JSON {verdict, score, reasons[], checks[], input, timestamp,
        report_hash}.  report_hash = sha256 of the canonical JSON of the
        report body (everything except report_hash itself).

Honesty rules baked in:
- Every check returns pass / fail / unknown. "unknown" means the evidence
  could not be obtained (fetch blocked, API empty, no address supplied) —
  it is NEVER silently upgraded to a pass.
- Only public, key-free sources are used: the target page itself,
  FxTwitter (X posts), DexScreener, Sourcify, Blockscout public APIs, RDAP.
- Text only. Remote code is never executed; HTML is parsed with the stdlib
  HTMLParser and scripts/styles are discarded.
- This is a transparent heuristic, not financial advice.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests

BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
USER_AGENT = "ScoutPay-VettingAgent/0.1 (+https://stellar.org; testnet research)"
TIMEOUT = 12

EVM_RE = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
SOLANA_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")
X_STATUS_RE = re.compile(r"(?:x\.com|twitter\.com)/[^/]+/status/(\d+)")

OFFICIAL_BRAND_DOMAINS = {
    "binance": {"binance.com", "binance.org"},
    "coinbase": {"coinbase.com"},
    "metamask": {"metamask.io"},
    "uniswap": {"uniswap.org", "app.uniswap.org"},
    "pancakeswap": {"pancakeswap.finance"},
    "phantom": {"phantom.app"},
    "solana": {"solana.com"},
    "stellar": {"stellar.org"},
    "opensea": {"opensea.io"},
}

BLOCKSCOUT_HOSTS = {
    "ethereum": "eth.blockscout.com",
    "base": "base.blockscout.com",
    "bsc": "bsc.blockscout.com",
    "polygon": "polygon.blockscout.com",
    "arbitrum": "arbitrum.blockscout.com",
    "optimism": "optimism.blockscout.com",
}
SOURCIFY_CHAINS = {"ethereum": 1, "bsc": 56, "polygon": 137, "base": 8453,
                   "arbitrum": 42161, "optimism": 10}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check(name: str, status: str, evidence: str, source: str, weight: int) -> dict:
    assert status in ("pass", "fail", "unknown")
    return {"name": name, "status": status, "evidence": evidence,
            "source": source, "weight": weight}


def http_get(url: str, **kw) -> requests.Response:
    return requests.get(url, headers={"User-Agent": USER_AGENT},
                        timeout=TIMEOUT, allow_redirects=True, **kw)


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.links.append(v)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._skip:
            return
        t = data.strip()
        if not t:
            return
        if self._in_title:
            self.title += t + " "
        self.parts.append(t)


def html_to_text(html: str) -> tuple[str, str, list[str]]:
    p = _TextExtractor()
    try:
        p.feed(html[:600_000])
    except Exception:
        pass
    return " ".join(p.parts), p.title.strip(), p.links


# --------------------------------------------------------------------------
# input parsing + fetching
# --------------------------------------------------------------------------

def parse_input(raw: str, chain_hint: str | None = None) -> dict:
    raw = (raw or "").strip()
    info: dict = {"raw": raw, "kind": "unknown", "url": None,
                  "evm_address": None, "solana_address": None,
                  "chain": (chain_hint or "").lower() or None,
                  "x_status_id": None}
    m = X_STATUS_RE.search(raw)
    if m:
        info.update(kind="x_post", url=raw, x_status_id=m.group(1))
        return info
    if raw.startswith(("http://", "https://")):
        info.update(kind="url", url=raw)
        em = EVM_RE.search(raw)
        if em:
            info["evm_address"] = em.group(0)
        return info
    em = EVM_RE.fullmatch(raw)
    if em:
        info.update(kind="evm_address", evm_address=raw,
                    chain=info["chain"] or "ethereum")
        return info
    if SOLANA_RE.fullmatch(raw) and not raw.isdigit():
        info.update(kind="solana_address", solana_address=raw,
                    chain=info["chain"] or "solana")
        return info
    # bare domain like example.com
    if "." in raw and " " not in raw:
        info.update(kind="url", url="https://" + raw)
        return info
    return info


def fetch_target(info: dict) -> dict:
    """Return {text, title, links, final_url, http_status, fetch_error, x}."""
    out = {"text": "", "title": "", "links": [], "final_url": info.get("url"),
           "http_status": None, "fetch_error": None, "x": None}
    if info["kind"] == "x_post" and info["x_status_id"]:
        try:
            r = http_get(f"https://api.fxtwitter.com/status/{info['x_status_id']}")
            out["http_status"] = r.status_code
            data = r.json()
            tw = data.get("tweet") or {}
            author = tw.get("author") or {}
            out["x"] = {
                "author_handle": author.get("screen_name"),
                "author_name": author.get("name"),
                "author_followers": author.get("followers"),
                "text": tw.get("text") or "",
                "created_at": tw.get("created_at"),
                "likes": tw.get("likes"),
                "url": tw.get("url"),
            }
            out["text"] = tw.get("text") or ""
            out["title"] = f"X post by @{author.get('screen_name')}"
            # surface addresses mentioned in the post
            em = EVM_RE.search(out["text"])
            if em and not info.get("evm_address"):
                info["evm_address"] = em.group(0)
            return out
        except Exception as e:  # noqa: BLE001
            out["fetch_error"] = f"FxTwitter fetch failed: {type(e).__name__}: {e}"
            return out
    if info.get("url"):
        try:
            try:
                r = http_get(info["url"])
            except Exception:
                r = http_get(info["url"])  # one retry: transient timeouts are common
            out["http_status"] = r.status_code
            out["final_url"] = r.url
            ctype = r.headers.get("content-type", "")
            if "html" in ctype or r.text.lstrip().startswith("<"):
                text, title, links = html_to_text(r.text)
                out.update(text=text, title=title, links=links[:200])
            else:
                out["text"] = r.text[:200_000]
            em = EVM_RE.search(out["text"] or "")
            if em and not info.get("evm_address"):
                info["evm_address"] = em.group(0)
        except Exception as e:  # noqa: BLE001
            out["fetch_error"] = f"page fetch failed: {type(e).__name__}: {e}"
    return out


# --------------------------------------------------------------------------
# individual checks
# --------------------------------------------------------------------------

def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host or None


def check_source(info: dict, page: dict) -> dict:
    dom = domain_of(page.get("final_url") or info.get("url"))
    if info["kind"] in ("evm_address", "solana_address"):
        return check("source_legitimacy", "unknown",
                     "Bare contract address supplied; no project site/account to assess.",
                     "input", 15)
    if page.get("fetch_error"):
        return check("source_legitimacy", "unknown",
                     f"Could not fetch the target ({page['fetch_error']}); legitimacy not assessed.",
                     page.get("final_url") or info.get("url") or "input", 15)
    if dom and ("forms.gle" in dom or "docs.google.com" in dom or "forms.google" in dom):
        return check("source_legitimacy", "fail",
                     "Target is a Google Form only — no official project site or account is identifiable from it.",
                     page["final_url"], 15)
    if info["kind"] == "x_post" and page.get("x"):
        x = page["x"]
        foll = x.get("author_followers")
        if foll is not None and foll < 100:
            return check("source_legitimacy", "fail",
                         f"X author @{x.get('author_handle')} has only {foll} followers — weak/possibly throwaway source.",
                         "api.fxtwitter.com", 15)
        return check("source_legitimacy", "pass" if foll else "unknown",
                     f"X author @{x.get('author_handle')} ({x.get('author_name')}), followers={foll}.",
                     "api.fxtwitter.com", 15)
    text = (page.get("text") or "").lower()
    links = " ".join(page.get("links") or []).lower()
    signals = []
    if page.get("title"):
        signals.append(f"title='{page['title'][:80]}'")
    for kw in ("about", "team", "docs", "documentation", "whitepaper", "roadmap"):
        if kw in text or kw in links:
            signals.append(kw)
    for soc in ("github.com", "x.com", "twitter.com", "t.me", "discord"):
        if soc in links or soc in text:
            signals.append(soc)
    if page.get("http_status") == 200 and len(signals) >= 3:
        return check("source_legitimacy", "pass",
                     f"Live site at {dom}; identity signals: {', '.join(signals[:6])}.",
                     page["final_url"], 15)
    if page.get("http_status") == 200 and signals:
        return check("source_legitimacy", "unknown",
                     f"Site reachable at {dom} but few identity signals ({', '.join(signals)}).",
                     page["final_url"], 15)
    return check("source_legitimacy", "unknown",
                 f"HTTP {page.get('http_status')} from {dom}; insufficient identity evidence.",
                 page.get("final_url") or "input", 15)


def check_domain(info: dict, page: dict) -> dict:
    dom = domain_of(page.get("final_url") or info.get("url"))
    if not dom or info["kind"] in ("evm_address", "solana_address"):
        return check("domain_signals", "unknown",
                     "No domain to assess.", "input", 10)
    # impersonation: brand name inside a non-official domain
    for brand, officials in OFFICIAL_BRAND_DOMAINS.items():
        if brand in dom.replace("-", "").replace(".", "") and dom not in officials:
            return check("domain_signals", "fail",
                         f"Domain '{dom}' contains brand '{brand}' but is not an official {brand} domain — impersonation red flag.",
                         "domain heuristic", 10)
    if "forms.gle" in dom or "docs.google.com" in dom or "forms.google" in dom:
        return check("domain_signals", "unknown",
                     "Hosted on Google Forms — the domain's age reflects Google, not the project; no project domain to assess.",
                     "domain heuristic", 10)
    if dom in ("x.com", "twitter.com"):
        return check("domain_signals", "unknown",
                     "Hosted on X — the domain's age reflects X, not the project; the account itself is assessed under source_legitimacy.",
                     "domain heuristic", 10)
    root = ".".join(dom.split(".")[-2:]) if dom.count(".") >= 1 else dom
    try:
        r = http_get(f"https://rdap.org/domain/{root}")
        if r.status_code == 200:
            events = r.json().get("events") or []
            reg = next((e.get("eventDate") for e in events
                        if e.get("eventAction") == "registration"), None)
            if reg:
                dt = datetime.fromisoformat(reg.replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - dt).days
                if age < 30:
                    return check("domain_signals", "fail",
                                 f"Domain {root} registered {age} days ago ({reg[:10]}) — brand-new domain.",
                                 "rdap.org", 10)
                if age >= 180:
                    return check("domain_signals", "pass",
                                 f"Domain {root} registered {reg[:10]} ({age} days old).",
                                 "rdap.org", 10)
                return check("domain_signals", "unknown",
                             f"Domain {root} is {age} days old ({reg[:10]}) — young, inconclusive.",
                             "rdap.org", 10)
        return check("domain_signals", "unknown",
                     f"RDAP returned HTTP {r.status_code} for {root}; age not obtainable.",
                     "rdap.org", 10)
    except Exception as e:  # noqa: BLE001
        return check("domain_signals", "unknown",
                     f"RDAP lookup failed ({type(e).__name__}); age not obtainable.",
                     "rdap.org", 10)


DEX_CHAINS = {"ethereum": "ethereum", "bsc": "bsc", "base": "base",
              "polygon": "polygon", "arbitrum": "arbitrum",
              "optimism": "optimism", "solana": "solana"}


def api_get(url: str):
    """GET with one retry — public explorers hiccup (500s/timeouts) often."""
    try:
        return http_get(url)
    except Exception:
        return http_get(url)


def _dexscreener(addr: str, chain: str | None = None) -> dict | None:
    """Chain-scoped pairs when the chain is known (token-pairs/v1), else the
    legacy cross-chain endpoint. The legacy endpoint can return same-address
    impostor tokens from other chains, so chain scoping matters."""
    try:
        dex_chain = DEX_CHAINS.get((chain or "").lower())
        if dex_chain:
            r = api_get(f"https://api.dexscreener.com/token-pairs/v1/{dex_chain}/{addr}")
            if r.status_code != 200:
                return None
            pairs = r.json() if isinstance(r.json(), list) else []
        else:
            r = api_get(f"https://api.dexscreener.com/latest/dex/tokens/{addr}")
            if r.status_code != 200:
                return None
            pairs = r.json().get("pairs") or []
        pairs.sort(key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, reverse=True)
        return {"pairs": pairs}
    except Exception:
        return None


def check_liquidity(info: dict) -> dict:
    addr = info.get("evm_address") or info.get("solana_address")
    if not addr:
        return check("liquidity_pool_math", "unknown",
                     "No token address supplied or found on the page; pool math not applicable.",
                     "input", 20)
    dex = _dexscreener(addr, info.get("chain"))
    if dex is None:
        return check("liquidity_pool_math", "unknown",
                     "DexScreener API unreachable; liquidity not obtainable.",
                     "api.dexscreener.com", 20)
    pairs = dex["pairs"]
    if not pairs:
        scope = f" on {info['chain']}" if info.get("chain") else ""
        return check("liquidity_pool_math", "fail",
                     f"DexScreener lists no trading pairs for {addr}{scope} — no market / no exit liquidity.",
                     "api.dexscreener.com", 20)
    top = pairs[0]
    liq = (top.get("liquidity") or {}).get("usd")
    vol = (top.get("volume") or {}).get("h24")
    price = top.get("priceUsd")
    sym = ((top.get("baseToken") or {}).get("symbol") or "?")
    dex_id = top.get("dexId")
    ev = (f"Top pair {sym} on {dex_id} ({top.get('chainId')}): liquidity=${liq:,.0f}, 24h volume=${vol:,.0f}, "
          f"price=${price}, {len(pairs)} pair(s) total." if liq is not None and vol is not None
          else f"Top pair {sym} on {dex_id} ({top.get('chainId')}): liquidity={liq}, price={price}.")
    if liq is not None and liq < 5_000:
        return check("liquidity_pool_math", "fail",
                     ev + " Liquidity under $5k — exit is effectively impossible / rug-prone.",
                     "api.dexscreener.com", 20)
    if liq is not None and liq >= 50_000:
        return check("liquidity_pool_math", "pass", ev, "api.dexscreener.com", 20)
    if liq is not None:
        return check("liquidity_pool_math", "unknown",
                     ev + " Liquidity is thin ($5k–$50k) — tradeable but fragile.",
                     "api.dexscreener.com", 20)
    # DexScreener reports no pool liquidity (e.g. pump.fun bonding curves).
    # Fall back to market cap + pair age as the pool-math evidence.
    mcap = top.get("marketCap") or top.get("fdv")
    created = top.get("pairCreatedAt")
    age_h = None
    if created:
        age_h = max(0.0, (datetime.now(timezone.utc).timestamp() * 1000 - created) / 3_600_000)
    ev2 = (f"Top pair {sym} on {dex_id} ({top.get('chainId')}): DexScreener reports no pool liquidity; "
           f"marketCap=${mcap:,.0f}" if mcap is not None else
           f"Top pair {sym} on {dex_id} ({top.get('chainId')}): no pool liquidity or market cap reported")
    if age_h is not None:
        ev2 += f", pair age {age_h:.1f}h"
    ev2 += f", price=${price}."
    if mcap is not None and mcap < 10_000:
        return check("liquidity_pool_math", "fail",
                     ev2 + " Micro market cap with no reported pool liquidity — no reliable exit.",
                     "api.dexscreener.com", 20)
    return check("liquidity_pool_math", "unknown",
                 ev2 + " Pool liquidity not reported; exit depth cannot be confirmed.",
                 "api.dexscreener.com", 20)


def check_contract(info: dict) -> tuple[dict, dict]:
    """Returns (existence_check, verified_check)."""
    addr = info.get("evm_address")
    sol = info.get("solana_address")
    if sol and not addr:
        dex = _dexscreener(sol, "solana")
        if dex and dex.get("pairs"):
            return (check("contract_existence", "pass",
                          f"Solana mint {sol} has live DexScreener pairs — token exists.",
                          "api.dexscreener.com", 10),
                    check("contract_verified", "unknown",
                          "Solana program verification not checked by this agent (no free keyless source wired).",
                          "n/a", 10))
        return (check("contract_existence", "unknown",
                      f"Solana mint {sol} not confirmed via DexScreener.",
                      "api.dexscreener.com", 10),
                check("contract_verified", "unknown",
                      "Solana program verification not checked by this agent.",
                      "n/a", 10))
    if not addr:
        return (check("contract_existence", "unknown",
                      "No EVM contract address supplied or found on the page.",
                      "input", 10),
                check("contract_verified", "unknown",
                      "No contract to verify.", "input", 10))
    # Chains to probe: the hinted chain first; a bare address defaults to
    # ethereum. Only a definitive 404 on every source of the *hinted* chain
    # (or of all probed chains when unhinted) counts as "not found" —
    # explorer 500s/timeouts are "unknown", never a false fail.
    hinted = (info.get("chain") or "").lower() or None
    chains = [hinted] if hinted in SOURCIFY_CHAINS else list(SOURCIFY_CHAINS)
    existence = verified = None
    not_found: list[str] = []
    inconclusive: list[str] = []
    for ch in chains:
        host = BLOCKSCOUT_HOSTS.get(ch)
        chain_404 = 0
        # 1) Sourcify v2 (keyless): 200 = verified match
        try:
            r = api_get(f"https://sourcify.dev/server/v2/contract/{SOURCIFY_CHAINS[ch]}/{addr}")
            if r.status_code == 200:
                d = r.json()
                existence = check("contract_existence", "pass",
                                  f"Contract {addr} exists on {ch} (Sourcify chainId={SOURCIFY_CHAINS[ch]}).",
                                  "sourcify.dev", 10)
                verified = check("contract_verified", "pass",
                                 f"Source verified on Sourcify ({d.get('match')} match, verifiedAt={str(d.get('verifiedAt'))[:10]}).",
                                 "sourcify.dev", 10)
                return existence, verified
            if r.status_code == 404:
                chain_404 += 1
            else:
                inconclusive.append(f"sourcify/{ch} HTTP {r.status_code}")
        except Exception:
            inconclusive.append(f"sourcify/{ch} unreachable")
        if host is None:
            continue
        # 2) Blockscout token metadata: 200 = token contract exists
        token_name = None
        try:
            r = api_get(f"https://{host}/api/v2/tokens/{addr}")
            if r.status_code == 200:
                d = r.json()
                token_name = d.get("name") or d.get("symbol")
                existence = check("contract_existence", "pass",
                                  f"Token contract {addr} exists on {ch} ({host}: {token_name}, holders={d.get('holders_count')}).",
                                  host, 10)
            elif r.status_code == 404:
                chain_404 += 1
            else:
                inconclusive.append(f"{host} tokens HTTP {r.status_code}")
        except Exception:
            inconclusive.append(f"{host} tokens unreachable")
        # 3) Blockscout smart-contract record: is_verified is positive evidence
        try:
            r = api_get(f"https://{host}/api/v2/smart-contracts/{addr}")
            if r.status_code == 200:
                d = r.json()
                if existence is None:
                    existence = check("contract_existence", "pass",
                                      f"Contract {addr} exists on {ch} ({host}).",
                                      host, 10)
                if d.get("is_verified"):
                    verified = check("contract_verified", "pass",
                                     f"Source verified on {host} (name={d.get('name')}).",
                                     host, 10)
                else:
                    verified = check("contract_verified", "fail",
                                     f"Contract exists on {host} but source is NOT verified there (and no Sourcify match).",
                                     host, 10)
                return existence, verified
            if r.status_code == 404:
                chain_404 += 1
            else:
                inconclusive.append(f"{host} smart-contracts HTTP {r.status_code}")
        except Exception:
            inconclusive.append(f"{host} smart-contracts unreachable")
        if existence is not None:
            # exists (token record) but verification inconclusive on this chain
            verified = check("contract_verified", "unknown",
                             f"Token exists on {ch} but source verification could not be confirmed "
                             f"(no Sourcify match; explorer record inconclusive: {'; '.join(inconclusive[-2:]) or 'n/a'}).",
                             "sourcify/blockscout", 10)
            return existence, verified
        if chain_404 >= 2:
            not_found.append(ch)
    if not_found and len(not_found) == len(chains):
        existence = check("contract_existence", "fail",
                          f"No contract found at {addr} on {', '.join(not_found)} (Sourcify + Blockscout 404) — may be an EOA, wrong chain, or a fake address.",
                          "sourcify/blockscout", 10)
        verified = check("contract_verified", "unknown",
                         "Nothing to verify at this address on the checked chain(s).",
                         "sourcify/blockscout", 10)
        return existence, verified
    existence = check("contract_existence", "unknown",
                      f"Existence of {addr} not confirmed; sources inconclusive ({'; '.join(inconclusive[:3]) or 'no definitive answer'}).",
                      "sourcify/blockscout", 10)
    verified = check("contract_verified", "unknown",
                     f"Verification status not obtainable for {addr}.",
                     "sourcify/blockscout", 10)
    return existence, verified


def check_holders(info: dict) -> dict:
    addr = info.get("evm_address")
    if not addr:
        return check("holder_concentration", "unknown",
                     "No EVM token address; holder distribution not applicable.",
                     "input", 5)
    chain = info.get("chain") or "ethereum"
    host = BLOCKSCOUT_HOSTS.get(chain, "eth.blockscout.com")
    try:
        tr = api_get(f"https://{host}/api/v2/tokens/{addr}")
        if tr.status_code != 200:
            return check("holder_concentration", "unknown",
                         f"Token metadata unavailable on {host} (HTTP {tr.status_code}).",
                         host, 5)
        total = tr.json().get("total_supply")
        holders_count = tr.json().get("holders_count") or tr.json().get("holders")
        hr = api_get(f"https://{host}/api/v2/tokens/{addr}/holders")
        if hr.status_code != 200 or not total:
            return check("holder_concentration", "unknown",
                         f"Holders endpoint unavailable on {host}; concentration not obtainable.",
                         host, 5)
        items = (hr.json().get("items") or [])[:10]
        if not items:
            return check("holder_concentration", "unknown",
                         "Holders list empty on the explorer.", host, 5)
        total_i = int(total)
        top1 = int(items[0].get("value") or 0) / total_i * 100 if total_i else 0
        top10 = sum(int(i.get("value") or 0) for i in items) / total_i * 100 if total_i else 0
        ev = (f"Top holder {top1:.1f}% of supply, top-10 {top10:.1f}%"
              + (f", holders={holders_count}" if holders_count else "") + f" ({host}).")
        if top1 > 50 or top10 > 80:
            return check("holder_concentration", "fail",
                         ev + " Extreme concentration — a single wallet can dump the market.",
                         host, 5)
        return check("holder_concentration", "pass", ev, host, 5)
    except Exception as e:  # noqa: BLE001
        return check("holder_concentration", "unknown",
                     f"Holder lookup failed ({type(e).__name__}); not obtainable.", host, 5)


PAID_KEYWORDS = ["deposit", "presale", "pre-sale", "mint price", "paid mint",
                 "kyc", "install extension", "install our extension",
                 "buy now", "purchase required", "minimum deposit",
                 "send eth", "send bnb", "send sol", "entry fee"]
FREE_KEYWORDS = ["free mint", "free claim", "free airdrop", "no deposit",
                 "completely free", "free to join", "testnet", "faucet"]


def _hits(text: str, keywords: list[str]) -> list[str]:
    return [k for k in keywords if k in text]


def check_free_route(page: dict) -> dict:
    text = (page.get("text") or "").lower()
    if not text:
        return check("free_route", "unknown",
                     "No page text available; free-route existence not assessed.",
                     "page text", 15)
    paid = _hits(text, PAID_KEYWORDS)
    free = _hits(text, FREE_KEYWORDS)
    if paid and not free:
        return check("free_route", "fail",
                     f"Paid-path keywords found ({', '.join(paid[:4])}) and no free-path signal — no genuinely free route visible.",
                     "page text", 15)
    if paid and free:
        return check("free_route", "unknown",
                     f"Mixed signals: free ({', '.join(free[:3])}) vs paid ({', '.join(paid[:3])}) — free route unclear, verify manually.",
                     "page text", 15)
    if free:
        return check("free_route", "pass",
                     f"Free-path signals found ({', '.join(free[:4])}), no paid-path keywords.",
                     "page text", 15)
    return check("free_route", "unknown",
                 "Neither free-path nor paid-path keywords found in page text.",
                 "page text", 15)


COST_PATTERNS = [
    (r"mint price[^.]{0,40}", "mint price stated"),
    (r"\b0\.\d+\s*(eth|bnb|sol|matic)\b", "native-token amount (likely a price/fee)"),
    (r"claim fee|gas fee required|pay[^.]{0,20}gas", "claim/gas fee"),
    (r"approve[^.]{0,30}(token|spend|wallet)", "token approval requested"),
    (r"entry fee|\$\d+\s*(entry|fee|to join)", "entry fee"),
    (r"presale|pre-sale|ido\b|public sale", "presale/sale"),
]


def check_hidden_costs(page: dict) -> dict:
    text = (page.get("text") or "").lower()
    if not text:
        return check("hidden_costs", "unknown",
                     "No page text available; costs not assessed.", "page text", 10)
    found = []
    for pat, label in COST_PATTERNS:
        m = re.search(pat, text)
        if m:
            found.append(f"{label}: '…{m.group(0)[:60]}…'")
    if found:
        return check("hidden_costs", "fail",
                     "Cost signals in page text — " + "; ".join(found[:3]) + ".",
                     "page text", 10)
    return check("hidden_costs", "pass",
                 "No mint price, claim fee, approval request, entry fee or presale signal found in page text.",
                 "page text", 10)


MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
MONTHS.update({m[:3]: v for m, v in list(MONTHS.items())})


def check_deadline(page: dict) -> dict:
    text = page.get("text") or ""
    if not text:
        return check("deadline", "unknown",
                     "No page text available; deadline not assessed.", "page text", 5)
    found: list[str] = []
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        found.append(m.group(0))
    for m in re.finditer(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b", text):
        mon = MONTHS.get(m.group(2).lower())
        if mon:
            found.append(f"{m.group(3)}-{mon:02d}-{int(m.group(1)):02d}")
    for m in re.finditer(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b", text):
        mon = MONTHS.get(m.group(1).lower())
        if mon:
            found.append(f"{m.group(3)}-{mon:02d}-{int(m.group(2)):02d}")
    kw = [k for k in ("deadline", "ends on", "ends at", "until", "countdown",
                      "last chance", "closing") if k in text.lower()]
    uniq = sorted(set(found))
    today = datetime.now(timezone.utc).date().isoformat()
    if uniq:
        future = [d for d in uniq if d >= today]
        if future:
            return check("deadline", "pass",
                         f"Dates found in text: {', '.join(uniq[:4])} (upcoming: {future[0]}"
                         + (f"; deadline keywords: {', '.join(kw[:3])}" if kw else "") + ").",
                         "page text", 5)
        return check("deadline", "fail",
                     f"Only past dates found ({', '.join(uniq[:4])}); opportunity may already be closed.",
                     "page text", 5)
    if kw:
        return check("deadline", "unknown",
                     f"Deadline language present ({', '.join(kw[:3])}) but no parseable date.",
                     "page text", 5)
    return check("deadline", "unknown",
                 "No deadline or date found in page text.", "page text", 5)


SCAM_PATTERNS = [
    (r"seed phrase|recovery phrase|private key|secret phrase", "asks for seed/private key", True),
    (r"guaranteed (return|profit|income)|100% profit|risk[- ]free profit|double your (money|crypto|eth|btc)", "guaranteed-return promise", True),
    (r"send \d+(\.\d+)?\s*(eth|btc|bnb|sol)[^.]{0,40}(get|receive|double)", "send-X-get-Y scheme", True),
    (r"act now|hurry|only today|limited spots|last chance|don'?t miss|ends in \d+ (hours|minutes)", "urgency pressure", False),
    (r"connect (your )?wallet to claim", "connect-wallet-to-claim lure", False),
    (r"anonymous team|no team|doxxed\? no", "anonymous team stated", False),
]


def check_scam(info: dict, page: dict) -> dict:
    text = (page.get("text") or "").lower()
    signals: list[str] = []
    hard = False
    for pat, label, is_hard in SCAM_PATTERNS:
        if re.search(pat, text):
            signals.append(label)
            hard = hard or is_hard
    dom = domain_of(page.get("final_url") or info.get("url")) or ""
    is_form = "forms.gle" in dom or "docs.google.com" in dom or "forms.google" in dom
    addr = info.get("evm_address") or info.get("solana_address")
    if is_form and not addr:
        claimish = any(k in text for k in ("claim", "airdrop", "reward", "token", "giveaway"))
        if claimish:
            signals.append("Google-Form-only token claim with no contract address or token market")
            hard = True
        else:
            signals.append("Google-Form-only page with no token market/contract")
    # anonymous team + paid mint combo
    teamless = not any(k in text for k in ("team", "founder", "about us", "company"))
    paid_mint = any(k in text for k in ("mint price", "paid mint", "presale", "pre-sale"))
    if text and teamless and paid_mint:
        signals.append("no identifiable team + paid mint/presale")
    if not text and not is_form:
        return check("scam_signals", "unknown",
                     "No page text available; scam signals not assessed.", "page text", 25)
    if hard or len(signals) >= 2:
        return check("scam_signals", "fail",
                     "Scam signals: " + "; ".join(signals) + ".",
                     "page text", 25)
    if len(signals) == 1:
        return check("scam_signals", "unknown",
                     f"One caution signal: {signals[0]} — inconclusive alone.",
                     "page text", 25)
    return check("scam_signals", "pass",
                 "No seed-phrase requests, guaranteed-return promises, urgency pressure or form-only claim signals found.",
                 "page text", 25)


# --------------------------------------------------------------------------
# scoring + report
# --------------------------------------------------------------------------

def score_checks(checks: list[dict], info: dict) -> tuple[int, str, list[str]]:
    """Transparent rule-based scoring.

    Let P = sum of pass weights, F = sum of fail weights, W = total weight.
        score = round(50 + 50 * (P - F) / W)
    Properties: no evidence at all (all unknown) scores exactly 50; every
    net pass point moves the score up, every fail moves it down; a perfect
    100 requires every check to pass. Unknowns earn no credit.
    Potential requires score >= 60 AND no hard fail.
    Hard fails: scam_signals fail; liquidity fail when a token address was
    supplied; contract_existence fail; free_route fail + hidden_costs fail.
    """
    by = {c["name"]: c for c in checks}
    p = sum(c["weight"] for c in checks if c["status"] == "pass")
    f = sum(c["weight"] for c in checks if c["status"] == "fail")
    w = sum(c["weight"] for c in checks) or 1
    score = max(0, min(100, round(50 + 50 * (p - f) / w)))

    hard: list[str] = []
    if by.get("scam_signals", {}).get("status") == "fail":
        hard.append("scam signals present")
    if (info.get("evm_address") or info.get("solana_address")) and \
            by.get("liquidity_pool_math", {}).get("status") == "fail":
        hard.append("token has no/insufficient exit liquidity")
    if by.get("contract_existence", {}).get("status") == "fail":
        hard.append("contract not found at the supplied address")
    if by.get("free_route", {}).get("status") == "fail" and \
            by.get("hidden_costs", {}).get("status") == "fail":
        hard.append("no free route and hidden costs present")

    verdict = "Potential" if (score >= 60 and not hard) else "Skip"

    ranked = sorted(checks, key=lambda c: -c["weight"])
    reasons: list[str] = []
    if verdict == "Potential":
        for c in ranked:
            if c["status"] == "pass" and len(reasons) < 3:
                reasons.append(f"{c['name']}: {c['evidence']}")
    else:
        for h in hard:
            reasons.append(f"Hard fail — {h}.")
        for c in ranked:
            if c["status"] == "fail" and len(reasons) < 3:
                reasons.append(f"{c['name']}: {c['evidence']}")
        if len(reasons) < 3:
            for c in ranked:
                if c["status"] == "unknown" and len(reasons) < 3:
                    reasons.append(f"{c['name']} unknown: {c['evidence']}")
    return score, verdict, reasons[:3]


def canonical_hash(body: dict) -> str:
    blob = json.dumps(body, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def vet(raw_input: str, chain: str | None = None, save: bool = True) -> dict:
    info = parse_input(raw_input, chain)
    page = fetch_target(info)
    existence, verified = check_contract(info)
    checks = [
        check_source(info, page),
        check_domain(info, page),
        existence,
        verified,
        check_holders(info),
        check_liquidity(info),
        check_free_route(page),
        check_hidden_costs(page),
        check_deadline(page),
        check_scam(info, page),
    ]
    score, verdict, reasons = score_checks(checks, info)
    body = {
        "verdict": verdict,
        "score": score,
        "reasons": reasons,
        "checks": checks,
        "input": {"raw": raw_input, "kind": info["kind"],
                  "url": info.get("url"),
                  "evm_address": info.get("evm_address"),
                  "solana_address": info.get("solana_address"),
                  "chain": info.get("chain"),
                  "final_url": page.get("final_url"),
                  "page_title": page.get("title") or None,
                  "http_status": page.get("http_status")},
        "timestamp": now_iso(),
        "engine": "scoutpay-vetting/0.1 rule-based (not financial advice)",
    }
    body["report_hash"] = canonical_hash(
        {k: v for k, v in body.items() if k != "report_hash"})
    if save:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        (REPORTS_DIR / f"{body['report_hash']}.json").write_text(
            json.dumps(body, indent=2, ensure_ascii=False))
    return body


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    chain = None
    if "--chain" in argv:
        chain = argv[argv.index("--chain") + 1]
    if not args:
        print("usage: vetting.py <url|contract-address> [--chain ethereum|bsc|base|solana]")
        return 2
    report = vet(args[0], chain)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nVerdict: {report['verdict']} (score {report['score']}/100)  "
          f"hash={report['report_hash']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
