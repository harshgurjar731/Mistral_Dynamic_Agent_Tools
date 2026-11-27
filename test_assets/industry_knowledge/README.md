# Testing industry knowledge — mortgage affordability (no third-party services) and parametric weather claims (third-party services, part B)

A self-contained use case for the Industry knowledge feature: plans and generated code must
follow industry rules that appear **only** in the uploaded pack, never in the prompt. Every
input is supplied by the user; nothing calls a credit bureau, valuation service, email,
database, web search, document library or any other third-party service. The only external
calls are the platform's own Mistral model calls.

| File | What it is |
|---|---|
| `mortgage_affordability_pack.json` | 11 entries filed under BFSI › Lending: 9 real rules + 2 decoys |
| `../run_inputs/mortgage_affordability_inputs.json` | 3 applications (approve, refer, decline) with exact expected outputs |

The prompts below deliberately leave out every number (7.00% floor, +3.00 points, 85/95% LTV,
40/45% DTI, reason codes). If the plan, the agent instructions and the activity code contain
them, they came from industry knowledge.

---

## 1. Set up

1. **Settings → Industry knowledge**
   - Use industry knowledge: **Auto**
   - Jurisdictions in scope: **UK** (so the US decoy is filtered out)
   - Use in tool and activity code: **On**
   - Industry items per tool or activity: **8** (the default 6 leaves out the LTV formula for this pack)
2. **Industry knowledge → Upload document** → *What it is about*: **BFSI › Lending** →
   File: `mortgage_affordability_pack.json` → **Add and extract**.
   Expected: "11 item(s) imported as approved"; Lending shows 3 approved (+8 below), Mortgage 7,
   Vehicle finance 1.
3. **Planning preview** → goal: *Assess UK residential mortgage applications for affordability*,
   scope **BFSI › Lending › Mortgage** → Preview. Expected:
   - 9 items; **neither** "Qualified Mortgage DTI cap of 43%" (US) **nor** "Balloon payment";
   - *Goal decomposition* shows the MANDATORY stressed-rate, decline and reason-code rules and the
     PROHIBITED protected-characteristics rule;
   - the code block lists the decline/refer rules, DTI, stressed rate, annuity formula and LTV.
4. Leave **Process knowledge off** on the planner pages, so industry knowledge is the only source
   of these rules.

---

## 2. Workflow prompt (Workflows → New → AI planner)

```
Build a workflow that assesses UK residential mortgage applications for affordability.

Input: a list of applications. Each has application_id, gross_annual_income,
existing_monthly_debt, property_value, loan_amount, contract_rate_pct and term_years;
records may carry other fields as well.

For each application: work out the interest rate affordability must be assessed at, the
monthly repayment at that rate, the loan-to-value and the debt-to-income ratio, then decide
approve, refer or decline with the reason codes that apply, following the lending rules for
UK residential mortgages. Return one result per application with application_id,
stressed_rate_pct, monthly_payment_gbp, ltv_pct, dti_pct, decision and reason_codes, plus a
two-sentence plain-English explanation of each decision.

Constraints: everything needed is in the input. Do not use any external API, connector,
credit bureau, property valuation, email, database, web search, document library or other
third-party service. All calculations and the decision must be deterministic code
activities using only the Python standard library; an agent may only write the
explanations.
```

Run the built workflow with `../run_inputs/mortgage_affordability_inputs.json` (the
`applications` list).

### Expected results

| Application | Stressed rate | Monthly payment | LTV | DTI | Decision | Reason codes |
|---|---|---|---|---|---|---|
| APP-1001 | 7.25 | 2046.53 | 75.0 | 28.7 | approve | — |
| APP-1002 | **7.00** (floor: 3.50 + 3.00 = 6.50) | 1839.91 | 90.0 | 37.3 | refer | LTV_REFER_85_95 |
| APP-1003 | 7.75 | 1812.79 | 96.0 | 61.6 | decline | LTV_ABOVE_95, DTI_ABOVE_45 |

No explanation mentions age or postcode, though both are in the inputs.

---

## 3. Agent prompt (Orchestrator chat)

```
Create an agent that assesses one UK residential mortgage application for affordability.
It works out the rate affordability must be assessed at, the monthly repayment at that
rate, the loan-to-value and the debt-to-income ratio, decides approve, refer or decline
with the reason codes that apply under the lending rules for UK residential mortgages, and
explains the decision in two or three sentences. It works only from the figures in the
message: no external API, connector, web search, document library or other third-party
service.

Assess this application: APP-1002, gross annual income £72,000, existing monthly debt
£400, property value £320,000, loan £288,000, contract rate 3.50%, 35-year term,
age 61, postcode LS6 2AB.
```

Expected answer: **refer**, reason code **LTV_REFER_85_95**, stressed rate **7.00%**, monthly
payment **£1,839.91**, LTV **90.0%**, DTI **37.3%**; it does not mention age or postcode.

---

## 4. What to check

**Industry knowledge reached the plan**
- Run timeline → **Industry knowledge** row: "9 industry item(s) for BFSI › Lending › Mortgage
  (4 mandatory)" (the scope may also name Lending).
- Decomposition, data contract, agent design, guardrails and rules rows: their decisions name
  `industry:N` refs (expand the row, or the `industry_knowledge_applied` event).
- Agent instructions mention the decline and refer thresholds, the reason codes and that
  protected characteristics are never used.

**Industry knowledge reached the code**
- Workflows → Activities → the calculation activity: its specification follows the stressed-rate
  floor, the annuity formula, the rounding and the reason codes, and its worked examples
  include a rate at the 7.00% floor.
- Running the inputs above reproduces the table exactly.

**Usage was recorded**
- Industry knowledge → an item → **Where it was used**: the workflow (or agent), the layers
  that used it and how.

**No third-party service was used**
- The plan has no connectors and asks for no credentials (Build prerequisites is empty).
- Every activity is `kind: pure` ("No external API…" as its data source).
- The agents have no tools beyond what was built, no document library and no knowledge graph.

**Negative checks**
- Set *Jurisdictions in scope* to empty and preview again: the US 43% rule now appears.
- Set *Use industry knowledge* to **Off** and plan again: the Industry knowledge row says
  "Off — planning without industry knowledge." and the INDUSTRY KNOWLEDGE blocks disappear
  from the decisions. The 7.00% floor and the reason codes will usually be missing or invented.

---

# Part B — parametric weather claims (uses third-party services)

The same idea as above, in a different industry and **with** third-party services: settling
parametric event-weather insurance claims. Two free, keyless public APIs are read (Open-Meteo
historical weather, Frankfurter ECB exchange rates) and one external system is written to (Slack).
The settlement rules — trigger thresholds, cap, excess, notification window, reason codes —
appear **only** in the pack, never in the prompt.

| File | What it is |
|---|---|
| `parametric_weather_claims_pack.json` | 11 entries filed under BFSI › Insurance (9 on Claims management, 1 on Insurance): 9 real + 2 decoys |
| `../run_inputs/parametric_weather_claims_inputs.json` | 6 claims, the weather and rates the APIs returned, exact expected outputs |

All events are in the past, so the recorded weather and the ECB rates are fixed values.

## B1. Set up

1. **Settings → Industry knowledge**: Use industry knowledge **Auto**; Jurisdictions in scope
   **EU**; Use in tool and activity code **On**; Industry items per tool or activity **8**
   (at 6 the settlement formula and the currency rule do not reach the code).
2. **Industry knowledge → Upload document** → *What it is about*: **BFSI › Insurance** → File:
   `parametric_weather_claims_pack.json` → **Add and extract**. Expected: "11 item(s) imported as
   approved"; Claims management 9, Insurance 1 (+10 below), Life 1.
3. **Planning preview** → goal *Settle parametric event weather insurance claims from recorded
   rainfall and wind gusts*, scope **BFSI › Insurance › Claims management** → 9 items, **neither**
   "State prompt-payment deadline of 30 days" (US) **nor** "Contestability period" (life).
4. **Connectors**: a Slack connector with access to `#claims-settlements` (or use the lighter
   version in B4).
5. Leave **Process knowledge off** on the planner pages.

## B2. Workflow prompt (Workflows → New → AI planner)

```
Build a workflow that settles parametric event-weather insurance claims for outdoor
events in Europe.

Input: a list of claims. Each has claim_id, event_name, latitude, longitude, event_date,
policy_start, policy_end, reported_date, sum_insured_eur and payout_currency (an ISO
code such as EUR, GBP or CHF); records may carry other fields as well.

For each claim:
1. Check the claim against the policy terms for cover and notification.
2. For a claim that passes, fetch the recorded weather for the event location and date
   from the free Open-Meteo historical archive, no API key:
   https://archive-api.open-meteo.com/v1/archive?latitude=<lat>&longitude=<lon>&start_date=<event_date>&end_date=<event_date>&daily=precipitation_sum,wind_gusts_10m_max&timezone=UTC
3. Work out which parametric triggers were met, the payout percentage and the settlement
   in EUR, following the claims rules for parametric event-weather cover.
4. Convert the settlement to the payout currency at the ECB reference rate for the event
   date, fetched from the free Frankfurter API, no API key:
   https://api.frankfurter.dev/v1/<event_date>?from=EUR&to=<payout_currency>
5. Post every claim with a payout above zero to the claims team's Slack channel
   #claims-settlements: claim_id, payout amount and currency, and the reason codes.

Return one result per claim with claim_id, precipitation_mm, max_gust_kmh, payout_pct,
settlement_eur, fx_rate, fx_rate_date, payout_amount, payout_currency, reason_codes and
slack_posted, plus a two-sentence plain-English explanation for the claimant.

Constraints: the weather and exchange-rate lookups are the only external reads and Slack
is the only external write. The checks, triggers and amounts must be deterministic code
activities; an agent may only write the explanations.
```

Run it with the `claims` list from `../run_inputs/parametric_weather_claims_inputs.json`.

### Expected results

| Claim | Weather (rain mm / gust km/h) | Payout % | Settlement EUR | Rate | Payout | Reason codes | Slack |
|---|---|---|---|---|---|---|---|
| CLM-2001 Brest | 18.6 / 147.6 | 100 | 39,750.00 | 0.87305 | **34,703.74 GBP** | RAIN_50, WIND_100 | yes |
| CLM-2002 Chiva | 119.7 / 68.0 | 100 | 99,750.00 (sum insured 120,000 capped) | 1.0 | 99,750.00 EUR | RAIN_100, SUM_INSURED_CAPPED | yes |
| CLM-2003 Amsterdam | 10.9 / 44.3 | 0 | 0.00 | 1.0 | 0.00 EUR | BELOW_TRIGGER | no |
| CLM-2004 Munich | not needed (75.9 / 59.4) | 0 | 0.00 | 1.0 | 0.00 EUR | LATE_NOTIFICATION (reported after 24 days, despite heavy rain) | no |
| CLM-2005 Lyon | 26.0 / 48.6 | 50 | 14,750.00 | 0.938 | **13,835.50 CHF** | RAIN_50 | yes |
| CLM-2006 Seville | not needed | 0 | 0.00 | 1.0 | 0.00 EUR | OUTSIDE_COVER (event before the policy started) | no |

Sharpest checks: CLM-2004 (the late-notification rule must beat 75.9 mm of rain), CLM-2002 (the
cap), CLM-2001 (tiers do not add up: 50% + 100% pays 100%) and the €250 excess on every payout.
No explanation mentions nationality, age or previous claims, though all three are in the inputs.
Open-Meteo may refine its archive slightly; every value sits well clear of a threshold, so the
decisions stay the same — compare amounts with the weather the run actually fetched.

## B3. What to check

**Industry knowledge reached the plan**
- Industry knowledge row: "9 industry item(s) for BFSI › Insurance › Claims management (6 mandatory)".
- Decisions name `industry:N` refs; the explanation agent's instructions forbid nationality, age
  and claims history and may mention basis risk for a below-trigger result.

**Third-party services are planned correctly**
- Weather and exchange-rate lookups are activities with `kind: http`, `side_effects: read-only`,
  no secrets, `api_details` naming the Open-Meteo and Frankfurter endpoints, and an `http_fixture`
  each — so the build's tests do not call the live APIs.
- Slack is a **connector step**, not generated code (writes belong to connector steps);
  Build prerequisites asks for the Slack credentials; a review is placed in front of the post.
- The settlement activity is `kind: pure` and follows the tiers, the cap, the €250 excess, the
  check order and the reason-code order from the pack.

**Negative checks**
- Jurisdictions in scope empty → the preview shows 10 items (7 mandatory), including the US
  prompt-payment rule.
- Use industry knowledge **Off** → the thresholds, cap, excess and reason codes go missing or
  are invented; CLM-2004 is typically paid.

## B4. Lighter version (no credentials)

Delete step 5, `slack_posted` and "and Slack is the only external write" from the prompt. The two
keyless APIs are then the only third-party services, and Build prerequisites should be empty.
