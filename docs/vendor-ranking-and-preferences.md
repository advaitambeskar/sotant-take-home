# Vendor ranking and preference updates

As of 17 Dec 2026

## Overview

Vendors are ranked twice: once before RFQs go out, and again when quotes come back. Two mechanisms tune those rankings from buyer behaviour.

| Stage | What it ranks | Inputs | Effect of learned weights |
| --- | --- | --- | --- |
| Before RFQs (vendor matching) | Suppliers from the rolodex | Typical terms from vendor profiles, spec evidence | Tie-breaker only |
| After quotes (decision package) | Eligible quotes for one item | Terms captured from actual quotes | Direct |

The two learning mechanisms:

1. **Preference weights** shift automatically as buyers finalize vendor choices.
2. **Offline ML rankers** are trained on demand and run in shadow until a pilot is switched on per project.

The policy lives in `agents/vendor_preferences.json`; the scoring code is in `agents/vendor_preferences.py`, `agents/vendor_ranking.py` and `agents/vendor_learning.py`.

## Flow diagram

Buyer choices tune the weights that score the next quotes.

```mermaid
flowchart TB
    subgraph pre["Before RFQs · worker"]
        R["<b>Retrieve</b><br/>Top 60 by keyword<br/>and equipment match"]
        A["<b>Assess</b><br/>Strong or plausible;<br/>conflicts dropped"]
        S["<b>Sort</b><br/>Commercial score,<br/>then tie-breakers"]
        SL["<b>Shortlist</b><br/>Top 5 get<br/>RFQ drafts"]
        R --> A --> S --> SL
    end

    subgraph quotes["After quotes · API"]
        C["<b>Capture quote</b><br/>Terms and evidence<br/>from replies, PDFs"]
        E["<b>Check eligibility</b><br/>Stale, unmet, review<br/>offers are held back"]
        Q["<b>Score quotes</b><br/>Weighted percentile<br/>over 6 criteria"]
        B["<b>Buyer selects</b><br/>Accept the top pick<br/>or give a rationale"]
        C --> E --> Q --> B
    end

    subgraph learn["Learning from decisions"]
        D["<b>Decision snapshot</b><br/>Weights, scores,<br/>offer pairs"]
        QF{"<b>Qualifies?</b><br/>Gap ≤ 15 points<br/>and a trade-off"}
        W["<b>Update weights</b><br/>After 3 signals,<br/>max ±5 points each"]
        O["<b>Offline rankers</b><br/>Trained on demand;<br/>shadow until piloted"]
        D --> QF -->|"yes"| W
    end

    SL -->|"RFQs sent"| C
    B -->|"selection saved"| D
    D -.->|"every decision and RFQ outcome"| O
    W ==>|"learned weights (direct)"| Q
    W -.->|"tie-break only"| S
    O -.->|"if piloted"| S
    O -.->|"if piloted"| Q

    classDef learned fill:#e8f0fb,stroke:#2b6cb0,stroke-width:2px
    classDef offline stroke-dasharray:5 4
    class S,Q,W learned
    class O offline
```

Highlighted boxes use the learned company weights. Each finalized choice can become a signal that shifts those weights. The weights score the next set of quotes directly, but only break ties when shortlisting vendors before RFQs. When a project is piloted, an offline ranker replaces the preference score in either step.

## Ranking before RFQs

The worker shortlists the top 5 eligible suppliers per item, ordered mainly by a 0–100 commercial score of their typical terms against the item's targets.

1. **Retrieve.** Score each supplier on equipment-alias matches and keyword overlap with the item, then keep the top 60 (`backend/vendor_matching.py`).
2. **Assess.** The model places each vendor in a `strong` or `plausible` tier and checks the vendor's own records against each requirement, quoting the source text. A vendor whose records contradict a mandatory requirement is disqualified, with the excerpt as the reason.
3. **Commercial score.** `agents/vendor_ranking.py` scores each criterion from 0 to 1; a missing value scores 0.5 (neutral).
   - **Price:** 1 at or below the target price, falling linearly to 0 at the walk-away price.
   - **Delivery:** 1 if the lead time fits before the need-by date, falling to 0 at 1.5× the days available.
   - **Warranty:** months offered divided by the minimum required.
4. **Sort.** Order by commercial score, then requirements confirmed as met, then capability tier, then the company-preference score (or a piloted ranker's score), then retrieval rank.
5. **Shortlist.** The top 5 get RFQ drafts (`backend/project_rankings.py`). A manual Shortlist or Remove persists through later re-ranks of the same revision; unsent drafts for vendors who drop off are withdrawn.

| Criterion | Weight | Learned? |
| --- | --- | --- |
| Price | 0.40 | No |
| Delivery | 0.35 | No |
| Warranty | 0.25 | No |

These `commercial_weights` are fixed in the policy file; learning never changes them.

## Ranking quotes

Only eligible quotes are scored, on a 0–100 weighted percentile across six criteria: price, delivery, warranty, proximity, relationship and spec fit.

Each offer first gets one status (`compare_quotes` in `backend/project_preferences.py`):

| Status | Meaning |
| --- | --- |
| `stale` | Covers an older spec revision |
| `superseded` | The supplier has a newer offer |
| `reply_review` | Later replies need review |
| `unmet` | Deviates from a mandatory requirement |
| `awaiting_evidence` | A mandatory requirement lacks evidence |
| `eligible` | None of the above |

Scoring (`rank_features` in `agents/vendor_preferences.py`):

- A criterion is used only if every offer has a value on the same basis (same currency and price basis, same warranty coverage label) and the values differ.
- Each offer gets a percentile per criterion used; ties share the midpoint.
- Percentiles are weighted by the company weights and renormalized over the criteria used.

The recommendation goes to the top score if it is strictly ahead of the next offer, or to the only eligible offer when no other supplier is unresolved (`backend/project_evidence.py`).

## Preference weight updates

Weights start equal at 1/6 (about 16.7%) each and move only after 3 qualifying decisions, by at most 5 percentage points per criterion.

### Recording a decision

`select_offer` in `backend/project_quotes.py` saves a decision snapshot to `project_selections.preference_decision`. It holds the weights in force, the baseline scores, a feature snapshot per pair of offers, and possibly a **signal**. The buyer either accepts the recommendation (a decision token) or writes a rationale and may name a deciding criterion.

### When a decision is a signal

`learning_signal` compares the winner with the runner-up, or with each tied runner-up. All of these must hold:

- The baseline score gap is 15 points or less (`maximum_score_gap`).
- The winner is worse on at least one comparable criterion.
- Either the buyer named a criterion and the winner is better on it, or no criterion was named, every criterion is comparable, and it is a clean trade of one win for one loss.
- Tied runners-up must all produce the same signal.

The signal is recorded as `{preferred: X, sacrificed: [criteria the winner lost on]}`.

### Turning signals into weights

`effective_weights` reads the latest selection per item, keeping only signals from the current policy `version`.

- Fewer than 3 signals (`minimum_decisions`): weights stay at baseline.
- Each signal adds +1 to the preferred criterion and splits −1 across the sacrificed ones, so the total stays the same.
- Each net vote moves a weight 1 percentage point (`step_percentage_points`).
- The step shrinks so no weight moves more than 5 points (`maximum_shift_percentage_points`) and none goes negative.
- Raising `version` restarts learning from baseline; earlier decisions stay in the history.

| Signals of "delivery over price" | Delivery weight | Price weight |
| --- | --- | --- |
| 0–2 | 16.7% | 16.7% |
| 3 | 19.7% | 13.7% |
| 5 or more | 21.7% | 11.7% |

Once the 5-point cap is reached, the weights reflect the proportion of signals, not their count.

### Relationship and proximity facts

A supplier chosen for another item becomes a "previous supplier" automatically. Otherwise relationship and proximity come only from `vendor_facts` and `project_distances_km` in the policy file.

## Offline ML rankers

Two logistic rankers are trained on demand and only affect live ordering for projects listed in a pilot environment variable.

| Model | Predicts | Features | Training data | Replaces |
| --- | --- | --- | --- | --- |
| Outreach | A usable quote by the RFQ deadline (14 days if none) | 12: keyword and equipment overlap, tier, confirmed mandatories, preferred fit, proximity, relationship, prior response rate, plus "known" flags | First RFQ issued per item, revision and supplier | Preference score in the pre-RFQ sort |
| Quotes | Which of two offers the buyer picks | tanh-scaled differences on the six criteria, no intercept | Finalized choices vs. each other eligible offer; mirrored pairs | Baseline quote score |

Quote training weights pairs where the buyer named a winning criterion at 2, accepted recommendations at 0.5, and others at 1. Accepted recommendations are excluded from holdout evaluation.

### Evaluation and rollout

1. Run `python -m backend.train_vendor_rankings` (in Compose: `docker compose exec backend python -m backend.train_vendor_rankings`).
2. The newest 20% of projects are held out, with a time cutoff so no training row is newer than the holdout start.
3. A model is `pilot_ready` with at least 20 training items, at least 5 held-out items, and agreement above the baseline's.
4. `--publish` stores it in `vendor_ranking_models`, where it runs in shadow and logs its order and scores.
5. Listing a project in `VENDOR_OUTREACH_PILOT_PROJECTS` (worker) or `VENDOR_QUOTES_PILOT_PROJECTS` (API) makes a pilot-ready model live for that project. Clearing the list restores baseline ordering.

## Design notes and open questions

The most consequential gap is that accepted recommendations feed back into the weights that produced them.

- **Accepted recommendations reinforce the current weights.** With equal weights, a clean one-for-one trade between two offers is a tie, so there is no recommendation. Once weights tilt, that trade resolves toward the favoured criterion; accepting it adds another signal the same way. The 5-point cap prevents a runaway, but it fixes the direction and outvotes contrary manual decisions. The offline trainer discounts these acceptances; `effective_weights` does not.
- **Learned weights barely affect vendor matching.** Before RFQs they are the fourth sort key, below a continuous commercial score. They mainly matter when commercial scores tie, for example vendors with no profile data, who all score 50.
- **Tier ranks below commercial score.** A `plausible` vendor with better typical terms outranks a `strong` one. Preference percentiles are computed within each tier but used to sort across tiers.
- **"Three independent decisions" means three qualifying signals,** at most one per item. Accepted recommendations count toward the three.

Open questions:

- [ ] Should accepted recommendations be excluded from `effective_weights`, or down-weighted as in training?
- [ ] Should learned weights carry more influence in pre-RFQ matching, or is tie-breaking the intended role?
- [ ] Should capability tier rank above commercial score?
