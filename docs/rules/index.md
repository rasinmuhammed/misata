---
title: "Rule Packs: Misata's Named, Versioned Domain Rules"
description: "Every domain rule Misata ships, by pack: accounting, banking, event labels, healthcare, insurance and physical, each with its statement, roles, params, enforcement and the SQL that checks it."
---

# Rule packs

Every rule Misata ships, by pack. A rule is named `<pack>.<name>` and
certified as `<pack>.<name>@<version>`; each page gives a rule's statement,
roles, params, the declarations it compiles into and the SQL that checks it.
How to bind, enforce and certify them: [Domain rules](../guides/domain-rules.md).

| Pack | Rules | What it covers |
|---|---|---|
| [accounting](accounting.md) | 5 | Double-entry ledgers and account statements: entries that balance, a trial balance that nets to zero, periods that chain, statement totals that match their postings and first statements that open at the account's opening balance. |
| [banking](banking.md) | 7 | Deposit accounts and their transactions, fees, balances and statements: signs that agree with the account side, overdraft fees charged only with the account holder's consent and only on a debit that overdraws, balances and statements that include every fee, and no activity after an account closes. |
| [event_labels](event_labels.md) | 1 | Labels that say whether an event of the same entity happens within a window ahead of each row: churn within 30 days, fraud within a week, failure within 24 cycles. |
| [healthcare](healthcare.md) | 3 | Encounters and the claims billed for them: a claim submitted once the patient is discharged, a payer decision dated no earlier than the claim, and no discharge date on a patient still admitted. |
| [insurance](insurance.md) | 3 | Claims paid, filed and resolved within the terms of their policy: never paid above the amount claimed, never resolved before they were filed, and filed while the policy was in force. |
| [physical](physical.md) | 4 | Physical bounds on sensor and process readings: quantities that cannot be negative, temperatures above absolute zero, machines that draw power while they run, and zeros written without a sign. |

| Rule | Title |
|---|---|
| [`accounting.journal_balanced@1`](accounting.md#accountingjournal_balanced1) | Every journal entry balances |
| [`accounting.trial_balance_zero@1`](accounting.md#accountingtrial_balance_zero1) | The trial balance nets to zero |
| [`accounting.opening_equals_prior_closing@1`](accounting.md#accountingopening_equals_prior_closing1) | A period opens at the previous period's closing balance |
| [`accounting.statement_totals_match@1`](accounting.md#accountingstatement_totals_match1) | A statement's totals equal its period's postings |
| [`accounting.first_statement_opening@1`](accounting.md#accountingfirst_statement_opening1) | An account's first statement opens at the account's opening balance |
| [`banking.sign_matches_side@1`](banking.md#bankingsign_matches_side1) | A transaction's direction and sign agree with its category and account side |
| [`banking.reg_e_overdraft_opt_in@1`](banking.md#bankingreg_e_overdraft_opt_in1) | No overdraft fee on a one-time card or ATM transaction without opt-in |
| [`banking.overdraft_fee_only_when_overdrawn@1`](banking.md#bankingoverdraft_fee_only_when_overdrawn1) | An overdraft fee follows a debit that takes the balance below the floor |
| [`banking.eod_includes_fees@1`](banking.md#bankingeod_includes_fees1) | An end-of-day balance includes the day's fees |
| [`banking.no_activity_after_close@1`](banking.md#bankingno_activity_after_close1) | No transaction falls after its account closed |
| [`banking.balance_equals_opening_plus_posted@1`](banking.md#bankingbalance_equals_opening_plus_posted1) | An account's balance is its opening balance plus everything posted |
| [`banking.statement_totals_include_fees@1`](banking.md#bankingstatement_totals_include_fees1) | A statement's totals equal its period's postings and fees |
| [`event_labels.window_label_agrees@1`](event_labels.md#event_labelswindow_label_agrees1) | A window label is 1 exactly when an event falls within the window |
| [`healthcare.claim_after_discharge@1`](healthcare.md#healthcareclaim_after_discharge1) | A claim for an inpatient stay is submitted at or after discharge |
| [`healthcare.outcome_after_submission@1`](healthcare.md#healthcareoutcome_after_submission1) | A payer decision is dated no earlier than the claim's submission |
| [`healthcare.admitted_has_no_discharge@1`](healthcare.md#healthcareadmitted_has_no_discharge1) | A patient still admitted has no discharge date |
| [`insurance.paid_le_claimed@1`](insurance.md#insurancepaid_le_claimed1) | A claim is never paid above the amount claimed |
| [`insurance.resolved_after_filed@1`](insurance.md#insuranceresolved_after_filed1) | A claim is resolved no earlier than it was filed |
| [`insurance.filed_within_policy@1`](insurance.md#insurancefiled_within_policy1) | A claim is filed within its policy's coverage window |
| [`physical.non_negative@1`](physical.md#physicalnon_negative1) | A non-negative quantity is never below zero |
| [`physical.kelvin_positive@1`](physical.md#physicalkelvin_positive1) | An absolute temperature is above absolute zero |
| [`physical.running_draws_power@1`](physical.md#physicalrunning_draws_power1) | A running machine draws current and turns |
| [`physical.no_negative_zero@1`](physical.md#physicalno_negative_zero1) | A zero is written without a sign |
