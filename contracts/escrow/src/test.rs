extern crate std;

use super::*;
use soroban_sdk::{
    testutils::{Address as _, Events as _, Ledger as _, MockAuth, MockAuthInvoke},
    token, vec, IntoVal,
};

const START_LEDGER: u32 = 1_000;
const PAYER_FUNDS: i128 = 1_000_000_000; // 100 XLM in stroops (mock SAC)
const JOB_AMOUNT: i128 = 10_000_000; // 1 XLM in stroops

struct Setup {
    env: Env,
    escrow_id: Address,
    token_id: Address,
    payer: Address,
    agent: Address,
}

fn setup() -> Setup {
    let env = Env::default();
    env.mock_all_auths();
    env.ledger().with_mut(|l| l.sequence_number = START_LEDGER);

    let token_admin = Address::generate(&env);
    let token_id = env
        .register_stellar_asset_contract_v2(token_admin)
        .address();

    let escrow_id = env.register(EscrowContract, ());
    let payer = Address::generate(&env);
    let agent = Address::generate(&env);

    EscrowContractClient::new(&env, &escrow_id).initialize(&agent, &token_id);
    token::StellarAssetClient::new(&env, &token_id).mint(&payer, &PAYER_FUNDS);

    Setup {
        env,
        escrow_id,
        token_id,
        payer,
        agent,
    }
}

impl Setup {
    fn escrow(&self) -> EscrowContractClient<'_> {
        EscrowContractClient::new(&self.env, &self.escrow_id)
    }

    fn token(&self) -> token::TokenClient<'_> {
        token::TokenClient::new(&self.env, &self.token_id)
    }

    fn create_job(&self, deadline_ledgers: u32) -> u64 {
        self.escrow().create_job(
            &self.payer,
            &JOB_AMOUNT,
            &BytesN::from_array(&self.env, &[7u8; 32]),
            &deadline_ledgers,
        )
    }

    fn advance_to(&self, ledger: u32) {
        self.env.ledger().with_mut(|l| l.sequence_number = ledger);
    }

    /// All events published in the last invocation (including SAC token
    /// events); callers check membership with `contains`.
    fn escrow_events(&self) -> std::vec::Vec<soroban_sdk::xdr::ContractEvent> {
        self.env.events().all().events().to_vec()
    }
}

#[test]
fn happy_path_pay_verdict_release() {
    let s = setup();
    let client = s.escrow();
    let token = s.token();

    assert_eq!(client.get_agent(), s.agent);
    assert_eq!(client.get_token(), s.token_id);
    assert_eq!(client.job_count(), 0);

    let job_id = s.create_job(100);
    let created_events = s.escrow_events();
    assert_eq!(job_id, 1);
    assert_eq!(client.job_count(), 1);
    assert_eq!(token.balance(&s.payer), PAYER_FUNDS - JOB_AMOUNT);
    assert_eq!(token.balance(&s.escrow_id), JOB_AMOUNT);
    assert_eq!(token.balance(&s.agent), 0);

    let job = client.get_job(&job_id);
    assert_eq!(job.payer, s.payer);
    assert_eq!(job.amount, JOB_AMOUNT);
    assert_eq!(job.created_ledger, START_LEDGER);
    assert_eq!(job.deadline_ledger, START_LEDGER + 100);
    assert_eq!(job.status, JobStatus::Open);
    assert_eq!(job.verdict_hash, None);
    assert_eq!(job.verdict_code, 0);

    // No verdict anchored yet.
    assert_eq!(client.try_get_verdict(&job_id), Err(Ok(Error::NoVerdict)));

    // JobCreated event was published.
    let created = JobCreated {
        job_id,
        payer: s.payer.clone(),
        amount: JOB_AMOUNT,
        job_ref: BytesN::from_array(&s.env, &[7u8; 32]),
        deadline_ledger: START_LEDGER + 100,
    }
    .to_xdr(&s.env, &s.escrow_id);
    assert!(created_events.contains(&created));

    // Agent submits a Potential verdict 10 ledgers later.
    s.advance_to(START_LEDGER + 10);
    let verdict_hash = BytesN::from_array(&s.env, &[9u8; 32]);
    client.submit_verdict(&job_id, &verdict_hash, &VERDICT_POTENTIAL);
    let verdict_events = s.escrow_events();

    // Escrow released to the agent.
    assert_eq!(token.balance(&s.agent), JOB_AMOUNT);
    assert_eq!(token.balance(&s.escrow_id), 0);
    assert_eq!(token.balance(&s.payer), PAYER_FUNDS - JOB_AMOUNT);

    let job = client.get_job(&job_id);
    assert_eq!(job.status, JobStatus::VerdictSubmitted);
    assert_eq!(job.verdict_hash, Some(verdict_hash.clone()));
    assert_eq!(job.verdict_code, VERDICT_POTENTIAL);
    assert_eq!(job.verdict_ledger, START_LEDGER + 10);

    let verdict = client.get_verdict(&job_id);
    assert_eq!(verdict.verdict_hash, verdict_hash);
    assert_eq!(verdict.verdict_code, VERDICT_POTENTIAL);
    assert_eq!(verdict.verdict_ledger, START_LEDGER + 10);

    // VerdictSubmitted + Released events were published.
    let events = verdict_events;
    let submitted = VerdictSubmitted {
        job_id,
        verdict_hash: verdict_hash.clone(),
        verdict_code: VERDICT_POTENTIAL,
        verdict_ledger: START_LEDGER + 10,
    }
    .to_xdr(&s.env, &s.escrow_id);
    let released = Released {
        job_id,
        agent: s.agent.clone(),
        amount: JOB_AMOUNT,
    }
    .to_xdr(&s.env, &s.escrow_id);
    assert!(events.contains(&submitted));
    assert!(events.contains(&released));
}

#[test]
fn refund_after_deadline() {
    let s = setup();
    let client = s.escrow();
    let token = s.token();

    let job_id = s.create_job(50);
    assert_eq!(token.balance(&s.escrow_id), JOB_AMOUNT);

    // One ledger past the deadline: refundable.
    s.advance_to(START_LEDGER + 51);
    client.refund(&job_id);
    let refund_events = s.escrow_events();

    assert_eq!(token.balance(&s.payer), PAYER_FUNDS);
    assert_eq!(token.balance(&s.escrow_id), 0);
    assert_eq!(token.balance(&s.agent), 0);

    let job = client.get_job(&job_id);
    assert_eq!(job.status, JobStatus::Refunded);
    assert_eq!(client.try_get_verdict(&job_id), Err(Ok(Error::NoVerdict)));

    let refunded = Refunded {
        job_id,
        payer: s.payer.clone(),
        amount: JOB_AMOUNT,
    }
    .to_xdr(&s.env, &s.escrow_id);
    assert!(refund_events.contains(&refunded));
}

#[test]
fn refund_before_deadline_rejected() {
    let s = setup();
    let client = s.escrow();

    let job_id = s.create_job(50);

    // Immediately: too early.
    assert_eq!(
        client.try_refund(&job_id),
        Err(Ok(Error::DeadlineNotReached))
    );

    // Exactly at the deadline ledger the agent may still deliver.
    s.advance_to(START_LEDGER + 50);
    assert_eq!(
        client.try_refund(&job_id),
        Err(Ok(Error::DeadlineNotReached))
    );

    // Job untouched.
    assert_eq!(client.get_job(&job_id).status, JobStatus::Open);
    assert_eq!(s.token().balance(&s.escrow_id), JOB_AMOUNT);
}

#[test]
fn verdict_at_deadline_ok_after_deadline_rejected() {
    let s = setup();
    let client = s.escrow();
    let hash = BytesN::from_array(&s.env, &[3u8; 32]);

    let job_a = s.create_job(10);
    let job_b = s.create_job(10);

    // At the deadline ledger: still accepted.
    s.advance_to(START_LEDGER + 10);
    client.submit_verdict(&job_a, &hash, &VERDICT_SKIP);
    assert_eq!(client.get_job(&job_a).verdict_code, VERDICT_SKIP);

    // One ledger later: too late, and the payer can refund instead.
    s.advance_to(START_LEDGER + 11);
    assert_eq!(
        client.try_submit_verdict(&job_b, &hash, &VERDICT_SKIP),
        Err(Ok(Error::DeadlinePassed))
    );
    client.refund(&job_b);
    assert_eq!(client.get_job(&job_b).status, JobStatus::Refunded);
}

#[test]
fn double_verdict_rejected() {
    let s = setup();
    let client = s.escrow();
    let hash = BytesN::from_array(&s.env, &[5u8; 32]);

    let job_id = s.create_job(100);
    client.submit_verdict(&job_id, &hash, &VERDICT_POTENTIAL);

    assert_eq!(
        client.try_submit_verdict(&job_id, &hash, &VERDICT_SKIP),
        Err(Ok(Error::JobNotOpen))
    );
    // Refund after a verdict is also rejected; the agent keeps the payment.
    assert_eq!(client.try_refund(&job_id), Err(Ok(Error::JobNotOpen)));
    assert_eq!(s.token().balance(&s.agent), JOB_AMOUNT);
    assert_eq!(client.get_verdict(&job_id).verdict_code, VERDICT_POTENTIAL);
}

#[test]
fn non_agent_verdict_rejected() {
    let s = setup();
    let client = s.escrow();
    let hash = BytesN::from_array(&s.env, &[4u8; 32]);
    let job_id = s.create_job(100);

    // Only an attacker authorizes this call — the stored agent does not.
    let attacker = Address::generate(&s.env);
    s.env.mock_auths(&[MockAuth {
        address: &attacker,
        invoke: &MockAuthInvoke {
            contract: &s.escrow_id,
            fn_name: "submit_verdict",
            args: vec![
                &s.env,
                job_id.into_val(&s.env),
                hash.clone().into_val(&s.env),
                VERDICT_POTENTIAL.into_val(&s.env),
            ],
            sub_invokes: &[],
        },
    }]);

    let result = client.try_submit_verdict(&job_id, &hash, &VERDICT_POTENTIAL);
    assert!(result.is_err(), "non-agent verdict must be rejected");

    // State and balances are untouched.
    s.env.mock_all_auths();
    assert_eq!(client.get_job(&job_id).status, JobStatus::Open);
    assert_eq!(s.token().balance(&s.escrow_id), JOB_AMOUNT);
    assert_eq!(s.token().balance(&s.agent), 0);

    // The real agent can still deliver afterwards.
    client.submit_verdict(&job_id, &hash, &VERDICT_POTENTIAL);
    assert_eq!(s.token().balance(&s.agent), JOB_AMOUNT);
}

#[test]
fn invalid_inputs_rejected() {
    let s = setup();
    let client = s.escrow();
    let job_ref = BytesN::from_array(&s.env, &[7u8; 32]);

    assert_eq!(
        client.try_create_job(&s.payer, &0, &job_ref, &100),
        Err(Ok(Error::InvalidAmount))
    );
    assert_eq!(
        client.try_create_job(&s.payer, &-5, &job_ref, &100),
        Err(Ok(Error::InvalidAmount))
    );
    assert_eq!(
        client.try_create_job(&s.payer, &JOB_AMOUNT, &job_ref, &0),
        Err(Ok(Error::InvalidDeadline))
    );
    assert_eq!(client.job_count(), 0);
    assert_eq!(s.token().balance(&s.payer), PAYER_FUNDS);

    let job_id = s.create_job(100);
    let hash = BytesN::from_array(&s.env, &[6u8; 32]);
    assert_eq!(
        client.try_submit_verdict(&job_id, &hash, &0),
        Err(Ok(Error::InvalidVerdictCode))
    );
    assert_eq!(
        client.try_submit_verdict(&job_id, &hash, &3),
        Err(Ok(Error::InvalidVerdictCode))
    );
    assert_eq!(client.get_job(&job_id).status, JobStatus::Open);

    assert_eq!(client.try_get_job(&999), Err(Ok(Error::JobNotFound)));
    assert_eq!(client.try_refund(&999), Err(Ok(Error::JobNotFound)));
}

#[test]
fn initialize_only_once_and_required() {
    let env = Env::default();
    env.mock_all_auths();
    let token_admin = Address::generate(&env);
    let token_id = env
        .register_stellar_asset_contract_v2(token_admin)
        .address();
    let escrow_id = env.register(EscrowContract, ());
    let client = EscrowContractClient::new(&env, &escrow_id);
    let payer = Address::generate(&env);
    let agent = Address::generate(&env);
    let job_ref = BytesN::from_array(&env, &[1u8; 32]);

    // Not initialized yet.
    assert_eq!(client.try_get_agent(), Err(Ok(Error::NotInitialized)));
    assert_eq!(
        client.try_create_job(&payer, &JOB_AMOUNT, &job_ref, &100),
        Err(Ok(Error::NotInitialized))
    );

    client.initialize(&agent, &token_id);
    assert_eq!(client.get_agent(), agent);
    assert_eq!(
        client.try_initialize(&agent, &token_id),
        Err(Ok(Error::AlreadyInitialized))
    );
}
