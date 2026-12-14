//! ScoutPay escrow contract (Soroban, Stellar testnet).
//!
//! Flow:
//! 1. A payer escrows native XLM (via the Stellar Asset Contract for the
//!    native asset) for one vetting job, identified by `job_ref` — the hash
//!    of the submitted link/request.
//! 2. The agent (vetter) submits a verdict: the hash of its full report plus
//!    a verdict code (`1` = Potential, `2` = Skip). The verdict hash and the
//!    ledger it was anchored at are stored on-chain, and the escrowed amount
//!    is released to the agent in the same call.
//! 3. If the agent misses the deadline, anyone can trigger `refund`, which
//!    returns the escrowed amount to the payer.
//!
//! The token contract address is set at `initialize` time so the same code
//! runs against the native-asset SAC on testnet/mainnet and against a mock
//! SAC in unit tests.

#![no_std]

use soroban_sdk::{
    contract, contracterror, contractevent, contractimpl, contracttype, token, Address, BytesN,
    Env, Event as _,
};

/// Verdict code: the opportunity looks worth pursuing.
pub const VERDICT_POTENTIAL: u32 = 1;
/// Verdict code: the opportunity should be skipped.
pub const VERDICT_SKIP: u32 = 2;

/// Extend storage TTLs when fewer than this many ledgers remain.
const TTL_THRESHOLD: u32 = 50_000;
/// Extend storage TTLs to this many ledgers (~11.5 days at ~5s/ledger).
const TTL_EXTEND_TO: u32 = 200_000;

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum Error {
    AlreadyInitialized = 1,
    NotInitialized = 2,
    InvalidAmount = 3,
    InvalidDeadline = 4,
    JobNotFound = 5,
    JobNotOpen = 6,
    InvalidVerdictCode = 7,
    DeadlinePassed = 8,
    DeadlineNotReached = 9,
    NoVerdict = 10,
}

#[contracttype]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum JobStatus {
    Open = 0,
    VerdictSubmitted = 1,
    Refunded = 2,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Job {
    pub payer: Address,
    pub amount: i128,
    /// Hash of the submitted link/request this job pays to vet.
    pub job_ref: BytesN<32>,
    pub created_ledger: u32,
    /// Last ledger at which the agent may still submit a verdict.
    pub deadline_ledger: u32,
    pub status: JobStatus,
    /// Hash of the agent's full verdict report; `None` until submitted.
    pub verdict_hash: Option<BytesN<32>>,
    /// 0 = none yet, 1 = Potential, 2 = Skip.
    pub verdict_code: u32,
    /// Ledger at which the verdict was anchored; 0 until submitted.
    pub verdict_ledger: u32,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Verdict {
    pub verdict_hash: BytesN<32>,
    pub verdict_code: u32,
    pub verdict_ledger: u32,
}

#[contracttype]
pub enum DataKey {
    Agent,
    Token,
    NextJobId,
    Job(u64),
}

#[contractevent]
pub struct JobCreated {
    #[topic]
    pub job_id: u64,
    pub payer: Address,
    pub amount: i128,
    pub job_ref: BytesN<32>,
    pub deadline_ledger: u32,
}

#[contractevent]
pub struct VerdictSubmitted {
    #[topic]
    pub job_id: u64,
    pub verdict_hash: BytesN<32>,
    pub verdict_code: u32,
    pub verdict_ledger: u32,
}

#[contractevent]
pub struct Released {
    #[topic]
    pub job_id: u64,
    pub agent: Address,
    pub amount: i128,
}

#[contractevent]
pub struct Refunded {
    #[topic]
    pub job_id: u64,
    pub payer: Address,
    pub amount: i128,
}

#[contract]
pub struct EscrowContract;

#[contractimpl]
impl EscrowContract {
    /// Set the agent (vetter) address and the token contract used for
    /// escrow payments (the native-asset SAC on testnet). Callable once,
    /// immediately after deploy.
    pub fn initialize(env: Env, agent: Address, token: Address) -> Result<(), Error> {
        if env.storage().instance().has(&DataKey::Agent) {
            return Err(Error::AlreadyInitialized);
        }
        env.storage().instance().set(&DataKey::Agent, &agent);
        env.storage().instance().set(&DataKey::Token, &token);
        env.storage().instance().set(&DataKey::NextJobId, &1u64);
        env.storage()
            .instance()
            .extend_ttl(TTL_THRESHOLD, TTL_EXTEND_TO);
        Ok(())
    }

    /// Escrow `amount` of the token for a new vetting job. `job_ref` is the
    /// hash of the submitted link/request. The agent must submit a verdict
    /// within `deadline_ledgers` ledgers. Returns the new job id.
    pub fn create_job(
        env: Env,
        payer: Address,
        amount: i128,
        job_ref: BytesN<32>,
        deadline_ledgers: u32,
    ) -> Result<u64, Error> {
        payer.require_auth();
        if amount <= 0 {
            return Err(Error::InvalidAmount);
        }
        if deadline_ledgers == 0 {
            return Err(Error::InvalidDeadline);
        }
        let token = Self::token_address(&env)?;

        // Pull the payment into escrow first; the whole call is atomic, so
        // a failed transfer leaves no job behind.
        token::TokenClient::new(&env, &token).transfer(
            &payer,
            &env.current_contract_address(),
            &amount,
        );

        let job_id: u64 = env
            .storage()
            .instance()
            .get(&DataKey::NextJobId)
            .unwrap_or(1);
        let now = env.ledger().sequence();
        let job = Job {
            payer: payer.clone(),
            amount,
            job_ref: job_ref.clone(),
            created_ledger: now,
            deadline_ledger: now + deadline_ledgers,
            status: JobStatus::Open,
            verdict_hash: None,
            verdict_code: 0,
            verdict_ledger: 0,
        };
        Self::store_job(&env, job_id, &job);
        env.storage()
            .instance()
            .set(&DataKey::NextJobId, &(job_id + 1));
        env.storage()
            .instance()
            .extend_ttl(TTL_THRESHOLD, TTL_EXTEND_TO);

        JobCreated {
            job_id,
            payer,
            amount,
            job_ref,
            deadline_ledger: job.deadline_ledger,
        }
        .publish(&env);
        Ok(job_id)
    }

    /// Submit the agent's verdict for an open job: anchor `verdict_hash`
    /// (hash of the full report) and `verdict_code` (1 = Potential,
    /// 2 = Skip) on-chain, then release the escrowed amount to the agent.
    /// Only the agent set at `initialize` may call this, and only up to and
    /// including the job's deadline ledger.
    pub fn submit_verdict(
        env: Env,
        job_id: u64,
        verdict_hash: BytesN<32>,
        verdict_code: u32,
    ) -> Result<(), Error> {
        let agent = Self::agent_address(&env)?;
        agent.require_auth();
        if verdict_code != VERDICT_POTENTIAL && verdict_code != VERDICT_SKIP {
            return Err(Error::InvalidVerdictCode);
        }
        let mut job = Self::load_job(&env, job_id)?;
        if job.status != JobStatus::Open {
            return Err(Error::JobNotOpen);
        }
        let now = env.ledger().sequence();
        if now > job.deadline_ledger {
            return Err(Error::DeadlinePassed);
        }

        job.verdict_hash = Some(verdict_hash.clone());
        job.verdict_code = verdict_code;
        job.verdict_ledger = now;
        job.status = JobStatus::VerdictSubmitted;
        Self::store_job(&env, job_id, &job);

        let token = Self::token_address(&env)?;
        token::TokenClient::new(&env, &token).transfer(
            &env.current_contract_address(),
            &agent,
            &job.amount,
        );

        VerdictSubmitted {
            job_id,
            verdict_hash,
            verdict_code,
            verdict_ledger: now,
        }
        .publish(&env);
        Released {
            job_id,
            agent,
            amount: job.amount,
        }
        .publish(&env);
        Ok(())
    }

    /// Refund an open job whose deadline has passed. Callable by anyone —
    /// the funds always go back to the job's payer.
    pub fn refund(env: Env, job_id: u64) -> Result<(), Error> {
        let mut job = Self::load_job(&env, job_id)?;
        if job.status != JobStatus::Open {
            return Err(Error::JobNotOpen);
        }
        if env.ledger().sequence() <= job.deadline_ledger {
            return Err(Error::DeadlineNotReached);
        }

        job.status = JobStatus::Refunded;
        Self::store_job(&env, job_id, &job);

        let token = Self::token_address(&env)?;
        token::TokenClient::new(&env, &token).transfer(
            &env.current_contract_address(),
            &job.payer,
            &job.amount,
        );

        Refunded {
            job_id,
            payer: job.payer.clone(),
            amount: job.amount,
        }
        .publish(&env);
        Ok(())
    }

    /// Full job record.
    pub fn get_job(env: Env, job_id: u64) -> Result<Job, Error> {
        Self::load_job(&env, job_id)
    }

    /// The anchored verdict for a job; `NoVerdict` while still open or
    /// after a refund.
    pub fn get_verdict(env: Env, job_id: u64) -> Result<Verdict, Error> {
        let job = Self::load_job(&env, job_id)?;
        match job.verdict_hash {
            Some(verdict_hash) => Ok(Verdict {
                verdict_hash,
                verdict_code: job.verdict_code,
                verdict_ledger: job.verdict_ledger,
            }),
            None => Err(Error::NoVerdict),
        }
    }

    /// The agent (vetter) address set at `initialize`.
    pub fn get_agent(env: Env) -> Result<Address, Error> {
        Self::agent_address(&env)
    }

    /// The token contract used for escrow payments.
    pub fn get_token(env: Env) -> Result<Address, Error> {
        Self::token_address(&env)
    }

    /// Number of jobs created so far (job ids run 1..=job_count).
    pub fn job_count(env: Env) -> u64 {
        let next: u64 = env
            .storage()
            .instance()
            .get(&DataKey::NextJobId)
            .unwrap_or(1);
        next - 1
    }

    fn agent_address(env: &Env) -> Result<Address, Error> {
        env.storage()
            .instance()
            .get(&DataKey::Agent)
            .ok_or(Error::NotInitialized)
    }

    fn token_address(env: &Env) -> Result<Address, Error> {
        env.storage()
            .instance()
            .get(&DataKey::Token)
            .ok_or(Error::NotInitialized)
    }

    fn load_job(env: &Env, job_id: u64) -> Result<Job, Error> {
        env.storage()
            .persistent()
            .get(&DataKey::Job(job_id))
            .ok_or(Error::JobNotFound)
    }

    fn store_job(env: &Env, job_id: u64, job: &Job) {
        let key = DataKey::Job(job_id);
        env.storage().persistent().set(&key, job);
        env.storage()
            .persistent()
            .extend_ttl(&key, TTL_THRESHOLD, TTL_EXTEND_TO);
    }
}

#[cfg(test)]
mod test;
