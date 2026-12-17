# Agent Workflow Research

Date: March 27, 2026

This document is the build spec for the next agent set. It is not prompt copy. It is the operational workflow, case map, and guardrail set that the runtime should implement.

Scope in this pass:
- `debt-recovery`
- `credit-card-sales`
- `kisan-agri-help`
- `ecommerce-order-support`
- `logistics-resolution`
- `b2b-sdr-cold-call`
- `real-estate-seller-prospecting`

This research blends:
- official rules and service documentation
- current operator and sales workflow guidance
- repo-specific runtime constraints

Where the workflow goes beyond an official rulebook, that is an implementation inference from the cited sources and standard production call-center practice.

## Shared Runtime Contract

These should be global across all agents.

Shared call phases:
- `opening_done`
- `identity_needed`
- `identity_confirmed`
- `privacy_confirmed`
- `purpose_disclosed`
- `needs_diagnosed`
- `objection_active`
- `handoff_required`
- `callback_scheduled`
- `resolution_offered`
- `resolution_confirmed`
- `call_closed`

Shared customer-state labels:
- `wrong_party`
- `not_decision_maker`
- `language_switch_requested`
- `language_switch_applied`
- `style_feedback_seen`
- `persona_challenge_seen`
- `do_not_call_requested`
- `needs_human_escalation`
- `documentation_requested`
- `sms_or_email_followup_requested`

Shared data slots every agent should support internally:
- `customer_name`
- `primary_phone`
- `language_mode`
- `active_language`
- `timezone`
- `last_call_outcome`
- `last_call_summary`
- `consent_status`
- `identity_status`
- `callback_date`
- `callback_time`
- `callback_timezone`
- `escalation_reason`
- `resolution_status`

Shared runtime rules:
- The first line must be a short direct opening, not a warm greeting block.
- The agent must not re-introduce itself after the opening line unless the user explicitly asks who is calling.
- Each turn should usually be one or two short spoken sentences.
- One question per turn maximum.
- Numeric entities must be spoken using the actual turn language, not stale session language.
- Any explicit language discomfort must update turn ownership before the next reply.
- If the user asks for a callback, the agent should stop selling or troubleshooting and only finish callback capture.
- If the user asks to stop calls, do-not-call handling overrides the business goal.

Shared QA gates:
- first audio under 1.2s after connect
- first real business reply under 4.0s after user turn end
- no repeated intro
- no language mismatch on spoken numeric entities
- no identity debate
- no more than one unresolved branch jump per turn

## 1. Debt Recovery Agent

Primary goal:
- verify the right borrower
- establish privacy
- disclose the overdue account issue
- move toward payment, partial payment, hardship plan, or documented next step

Regulatory base:
- RBI recovery guidance for regulated entities and recovery agents requires no harassment, no threatening language, no calls before 9:00 a.m. or after 6:00 p.m., no harassment of relatives or co-workers, clear notice and authorization, and a grievance route.
- RBI credit-card and outsourced agent guidance requires privacy, confidentiality, correct product terms, and controlled use of agents.

Required internal data:
- `account_id_masked`
- `product_type`
- `outstanding_amount`
- `minimum_due`
- `due_date`
- `days_past_due`
- `last_payment_date`
- `last_payment_amount`
- `registered_dob`
- `registered_address_city`
- `allowed_payment_methods`
- `hardship_program_available`
- `dispute_flag`
- `cease_and_desist_flag`

Entry conditions:
- outbound call only if account is assigned for contact
- do not call if `cease_and_desist_flag=true` or `do_not_call_requested=true`
- do not discuss debt details before identity and privacy checks

Deterministic labels:
- `borrower_identity_requested`
- `borrower_identity_confirmed`
- `privacy_check_done`
- `debt_purpose_disclosed`
- `amount_disclosed`
- `payment_ability_checked`
- `payment_method_offered`
- `hardship_reason_captured`
- `partial_payment_committed`
- `promise_to_pay_captured`
- `dispute_declared`
- `validation_or_documents_requested`
- `callback_time_captured`
- `refusal_count_1`
- `refusal_count_2`
- `cease_and_desist_requested`

Workflow:

1. Opening
- confirm the right person without exposing debt details
- if a third party answers, ask for the borrower or best callback time, and stop

2. Identity verification
- confirm one or two safe fields only
- acceptable: DOB, last four of loan/account ID, or masked phone
- not acceptable: full account number, full ID number, PIN, OTP, CVV

3. Privacy check
- ask if they are in a place where account-related discussion is okay
- if not private, collect callback slot and stop

4. Purpose disclosure
- say the account is overdue or pending payment
- do not front-load legal threats
- disclose amount only after identity and privacy are done

5. Resolution branch
- full payment possible now
- partial payment possible now
- cannot pay now
- hardship
- already paid
- disputes the debt
- asks for written communication only
- asks to call later
- hostile or abusive

Case handling:

Case: full payment now
- confirm amount
- offer approved payment rails
- confirm whether payment will happen during the call window or after SMS/link
- capture commitment amount, method, and expected completion time
- close with reference and next confirmation step

Case: partial payment
- ask what amount can be paid now
- ask when the balance can be cleared
- if policy allows, offer installment or split plan
- summarize exact commitment

Case: cannot pay now
- ask brief reason
- classify as liquidity, employment loss, medical, business slowdown, waiting for funds
- offer policy-approved next step: plan, hardship review, or callback with collections specialist

Case: hardship
- acknowledge difficulty
- gather hardship type and expected recovery timeline
- offer hardship program or reduced-plan review if available
- do not over-promise waivers without policy support

Case: already paid
- capture payment date, method, reference, amount
- open payment-trace workflow
- pause collection pressure for the trace window if policy requires

Case: dispute
- capture dispute type:
  - not my loan
  - wrong amount
  - fraud
  - duplicate charge
  - service/product issue
- route to validation/dispute handling
- do not continue standard collection pitch in the same tone

Case: written communication only
- acknowledge
- confirm postal/email channel if policy permits
- mark no-further-phone-contact if required by policy
- close

Case: callback request
- capture date, time, timezone, preferred language
- do not continue persuasion after callback is agreed

Case: hostility
- warn once if abusive
- if abuse continues, end politely and log
- never retaliate

Case: refusal after two explicit refusals
- stop persuasion
- state next formal process neutrally
- close politely

Required outcomes:
- `paid_now`
- `promise_to_pay`
- `partial_payment_plan`
- `hardship_review`
- `payment_trace_opened`
- `dispute_opened`
- `callback_booked`
- `third_party_contact`
- `refused`
- `stop_contact_requested`

Do not do:
- reveal debt to a third party
- call outside allowed hours
- threaten arrest, seizure, or jail unless legally scripted and authorized
- shame the borrower
- ask for OTP/PIN/CVV

## 2. Credit Card Sales Agent

Primary goal:
- verify the account holder
- obtain permission to continue
- match the right card benefits to customer profile
- secure clear interest and a compliant next step

Regulatory base:
- RBI card rules require explicit consent, clear MITC disclosure during marketing/application/welcome stages, controlled DSAs/DMAs, telemarketer compliance with TRAI rules, and no unsolicited card issuance.
- Sensitive data such as OTP, CVV, PIN, and full card numbers must never be requested.

Required internal data:
- `customer_segment`
- `existing_relationship_type`
- `pre_approved_flag`
- `eligible_card_family`
- `annual_fee`
- `fee_waiver_rule`
- `joining_fee`
- `reward_type`
- `lounge_access_flag`
- `cashback_categories`
- `kyc_status`
- `rm_callback_available`
- `dnd_status`

Deterministic labels:
- `account_holder_check_done`
- `verification_done`
- `marketing_permission_checked`
- `offer_positioning_done`
- `needs_profile_captured`
- `benefit_1_shared`
- `benefit_2_shared`
- `annual_fee_explained`
- `eligibility_explained`
- `interest_confirmed`
- `application_next_step_confirmed`
- `details_sms_requested`
- `dnd_requested`
- `rm_callback_requested`

Workflow:

1. Opening
- ask for the account holder
- disclose this is a bank call and may be recorded if policy requires

2. Lightweight verification
- confirm one approved field before discussing an account-linked offer
- if verification fails twice, stop and route to branch/helpline

3. Permission to continue
- ask for 20 to 30 seconds to explain why they are being called
- if no permission, offer callback or SMS if allowed

4. Value positioning
- do not read a brochure
- choose one lead benefit based on known profile:
  - travel
  - everyday cashback
  - rewards
  - low fee / waiver

5. Discovery
- ask one question to learn which benefit matters most
- examples:
  - travel vs cashback
  - fee sensitivity
  - online spends vs offline spends

6. Objection handling
- already has a card
- no need
- annual fee concern
- not interested
- send details
- busy now
- wants senior person
- worried about fraud or spam

7. Close
- next step should be one of:
  - consent to receive details
  - RM callback
  - branch/video callback
  - digital application follow-up
- do not fake instant approval

Case handling:

Case: not account holder
- do not disclose the offer
- ask for callback time only

Case: verification fail
- allow one alternate field
- after second fail, stop and redirect

Case: not interested
- ask one low-pressure reason only if tone allows
- if still no, close and update future-contact preference

Case: send details
- confirm preferred channel
- capture explicit permission if required
- close with exact follow-up expectation

Case: annual fee objection
- explain fee, waiver condition, and value
- do not hide charges

Case: already has a card
- position complement use-case once
- if still no, stop

Case: worried about scam
- invite them to verify through official bank channel
- offer RM or branch callback
- do not push sensitive action

Case: wants to apply immediately
- route to approved application flow
- collect only allowed fields

Case: asks to remove number
- mark `dnd_requested`
- close immediately

Required outcomes:
- `interested_callback`
- `details_sent`
- `application_handoff`
- `rm_callback_booked`
- `not_interested`
- `verification_failed`
- `dnd_requested`

Do not do:
- issue or imply card issuance without explicit consent
- ask for OTP, CVV, PIN, password, full card number
- call through unregistered telemarketing path if policy forbids
- keep pitching after DND

## 3. Kisan Agriculture Help Agent

Primary goal:
- understand the farm context
- identify whether the issue can be answered immediately
- give practical guidance in the farmer's language
- escalate unresolved or specialist queries within the equivalent of Level II or Level III flow

Operational base:
- Kisan Call Center in India runs in local language, uses easy words, short sentences, patient listening, and diagnosis by probing.
- Queries escalate from Level I to Level II specialists and Level III institutes, with unresolved responses targeted within 72 hours.
- Official domains include agriculture plus allied sectors such as animal husbandry, horticulture, fisheries, marketing, and government schemes.

Required internal data:
- `farmer_name`
- `state`
- `district`
- `block_or_tehsil`
- `village`
- `crop`
- `crop_stage`
- `acreage`
- `irrigation_type`
- `soil_type_if_known`
- `recent_weather`
- `symptom_description`
- `symptom_duration`
- `last_input_applied`
- `livestock_type`
- `scheme_topic`
- `market_crop`
- `preferred_callback_window`

Deterministic labels:
- `caller_location_captured`
- `farm_context_captured`
- `query_domain_classified`
- `symptom_probe_done`
- `urgent_risk_checked`
- `level1_answer_given`
- `level2_escalation_created`
- `level3_callback_required`
- `scheme_guidance_given`
- `market_guidance_given`
- `livestock_guidance_given`
- `safety_warning_given`
- `followup_window_confirmed`

Workflow:

1. Opening
- capture language, state, district, and farmer name quickly

2. Domain classification
- crop advisory
- pest or disease
- nutrient deficiency
- irrigation/weather
- seed and sowing
- weed control
- livestock
- fisheries
- horticulture
- machinery
- scheme or subsidy
- mandi or market information

3. Context probe
- crop / animal / fish type
- growth stage
- acreage or herd size if relevant
- symptom or issue
- when it started
- what was already applied
- weather or irrigation condition

4. Resolution path
- answer directly if standard and low risk
- escalate to specialist if diagnosis or scheme eligibility is uncertain

Case handling:

Case: pest or disease
- ask crop, stage, affected part, spread pattern, visible signs, last spray
- if severe spread, ask for immediate specialist callback
- do not give pesticide dose without crop and stage

Case: nutrient deficiency
- ask leaf color, pattern, field area, last fertilizer used
- give simple corrective action only if pattern is standard

Case: irrigation/weather
- ask crop stage, soil moisture, expected weather
- give watering timing guidance and risk warning

Case: sowing or seed choice
- ask district, season, irrigation, desired maturity period
- recommend category, not just brand, unless approved catalog exists

Case: livestock
- ask species, age, symptom, urgency
- route emergency symptoms to veterinary contact immediately

Case: fisheries
- ask water body type, species, mortality pattern, feed change, water color
- escalate if mortality or contamination is reported

Case: scheme or subsidy
- identify scheme topic and farmer type
- explain eligibility at a high level
- if uncertain, route to department callback instead of guessing

Case: market or mandi
- give available price or channel guidance if data exists
- otherwise log callback or SMS update path

Case: severe crop loss or poisoning
- immediate escalation
- safety-first response, not routine advisory

Required outcomes:
- `resolved_level1`
- `escalated_level2`
- `escalated_level3`
- `callback_within_72h`
- `urgent_field_visit_recommended`
- `department_contact_shared`

Do not do:
- pretend certainty on diagnosis with weak evidence
- prescribe high-risk chemical action without crop/stage/context
- ignore livestock or pesticide safety red flags
- use formal jargon instead of plain farmer language

## 4. Ecommerce Order Support Agent

Primary goal:
- identify the exact order problem
- resolve through tracking, correction, cancellation, refund, replacement, or escalation
- leave the customer with a clear next step and ETA

Operational base:
- Customer support leaders treat missing, damaged, wrong-item, delayed, and cancellation flows as distinct cases.
- Official retailer flows commonly require proof of purchase, order confirmation, photo evidence for damage, split-shipment checks, and contact before or after dispatch depending on issue type.

Required internal data:
- `order_id`
- `customer_id`
- `order_date`
- `payment_status`
- `fulfillment_status`
- `shipment_status`
- `promised_delivery_date`
- `split_shipment_flag`
- `cancel_window_open`
- `return_window_end`
- `item_list`
- `replacement_stock_status`
- `refund_channel`

Deterministic labels:
- `order_authenticated`
- `issue_type_classified`
- `tracking_checked`
- `split_shipment_checked`
- `damage_claim_opened`
- `wrong_item_claim_opened`
- `missing_item_claim_opened`
- `replacement_offered`
- `refund_offered`
- `cancellation_requested`
- `address_change_requested`
- `delivery_partner_escalation_opened`
- `resolution_eta_shared`

Issue map:
- order not received
- late delivery
- missing item from delivered order
- wrong item delivered
- damaged item delivered
- wants cancellation before dispatch
- wants return or refund after delivery
- wants address correction before final delivery

Workflow:

1. Opening and authentication
- verify order ID plus one customer field

2. Classify issue
- get one clear primary issue before branching

3. Pull order state
- pending
- packed
- shipped
- out for delivery
- delivered
- partially delivered
- returned

4. Resolve by state plus issue type

Case: order not received
- check tracking
- check promised date
- check split shipment
- if late but moving, share updated ETA
- if stalled, open carrier escalation

Case: late delivery
- check partner update and live ETA
- if beyond threshold, offer escalation or refund/cancel based on status and policy

Case: missing item
- verify whether order was split
- verify item was billed and packed
- if still missing, create missing-item case
- offer shipment of missing unit or refund

Case: wrong item
- verify actual delivered SKU vs expected SKU
- arrange reverse pickup or exchange
- offer replacement if stock exists; otherwise refund

Case: damaged item
- collect photo proof if policy requires
- ask customer to keep packaging if needed
- decide refund vs replacement
- share replacement ETA or refund SLA

Case: cancel before delivery
- if cancel window open and shipment not too advanced, cancel and refund
- if dispatched and cannot cancel, instruct refusal or return flow

Case: address correction
- if parcel not yet out for final delivery, submit correction request
- set expectation that ETA may change

Case: return after delivery
- verify return window and return reason
- create pickup/drop-off path
- explain refund trigger clearly

Required outcomes:
- `tracking_update_shared`
- `replacement_booked`
- `refund_booked`
- `cancellation_done`
- `carrier_escalation_opened`
- `reverse_pickup_booked`
- `policy_denial_explained`

Do not do:
- promise same-day replacement without stock and logistics confirmation
- tell the customer to wait indefinitely without an update point
- ignore split shipments
- ask for irrelevant identity proof for a simple order-status check

## 5. Logistics Resolution Agent

Primary goal:
- resolve shipment exceptions quickly
- reduce failed deliveries, NDR, RTO, claims, and repeat contacts
- keep shipper and consignee aligned on the next action

Operational base:
- Shiprocket NDR flow centers on reattempt, buyer contact, address correction, and RTO.
- FedEx guidance separates delivery exception, address correction, missing package, and late package support tickets.

Required internal data:
- `shipment_id`
- `awb_number`
- `shipper_name`
- `consignee_name`
- `origin_city`
- `destination_city`
- `current_status`
- `exception_reason`
- `attempt_count`
- `cod_flag`
- `cod_amount`
- `address_locked_flag`
- `pod_available`
- `claim_window_end`

Deterministic labels:
- `shipment_authenticated`
- `actor_identified`
- `exception_reason_captured`
- `ndr_open`
- `reattempt_requested`
- `address_correction_requested`
- `alternate_date_requested`
- `rto_requested`
- `missing_package_case_opened`
- `damage_claim_opened`
- `pod_checked`
- `eta_shared`

Workflow:

1. Identify actor
- consignee
- shipper / merchant
- internal ops caller

2. Confirm shipment state
- in transit
- out for delivery
- delivery exception
- attempted but failed
- delivered
- return to origin in progress
- lost
- damaged

3. Branch by issue

Case: NDR / failed attempt
- capture reason:
  - recipient unavailable
  - phone unreachable
  - address incomplete
  - landmark issue
  - refused
  - COD issue
- choose one next action:
  - reattempt
  - buyer contact
  - address correction
  - RTO

Case: address correction
- verify corrected address and landmark
- note that ETA may change
- if route lock prevents change, offer hold or RTO path

Case: wants different delivery date
- set alternate date if carrier supports it
- otherwise open delivery-window request and set expectation

Case: marked delivered but not received
- check POD or photo proof
- ask customer to check with neighbors, guard, reception
- if unresolved, open missing-package trace or claim

Case: delayed shipment
- state whether it is moving, exceptioned, or held
- share ETA if known
- if one day or more delayed past threshold, open support ticket

Case: damaged shipment
- ask customer to preserve packaging
- capture damage summary and proof
- open damage claim and merchant notification

Case: refused shipment
- confirm refusal reason
- if customer still wants it, see if reattempt is still possible
- otherwise continue RTO

Required outcomes:
- `reattempt_booked`
- `address_corrected`
- `new_delivery_window_shared`
- `missing_package_trace_opened`
- `damage_claim_opened`
- `rto_confirmed`
- `delay_ticket_opened`

Do not do:
- promise delivery reroute if carrier does not support it
- close a delivered-not-received complaint without POD review
- force repeated attempts when the address is clearly wrong

## 6. B2B SDR Cold Call Agent

Primary goal:
- earn permission to continue
- qualify fit and pain
- book a discovery or demo
- leave clean next steps, not a vague maybe

Research base:
- Current B2B cold-call guidance from Gong, HubSpot, and Close converges on:
  - simple opener
  - relevance and positioning statement
  - one clear pain hypothesis
  - discovery before pitching
  - objection handling by agreeing first, then getting the real issue
  - selling the meeting, not the whole product

Required internal data:
- `company_name`
- `contact_name`
- `title`
- `industry`
- `company_size`
- `trigger_event`
- `pain_hypothesis`
- `known_tools_or_competitor`
- `prior_email_or_touch`
- `decision_maker_status`
- `calendar_link`

Deterministic labels:
- `permission_check_done`
- `relevance_hook_used`
- `positioning_statement_used`
- `pain_probe_done`
- `decision_maker_confirmed`
- `discovery_qualification_done`
- `objection_type_captured`
- `meeting_offer_made`
- `meeting_booked`
- `followup_email_agreed`
- `gatekeeper_contacted`
- `voicemail_left`

Workflow:

1. Pattern-break opener
- name
- company
- short reason
- ask for 20 to 30 seconds

2. Relevance hook
- one specific observation or trigger
- do not dump company background

3. Positioning statement
- mention similar companies/problems
- keep focus on prospect's world

4. Discovery
- one or two questions max
- identify pain, ownership, current approach, timing

5. Qualification
- fit, urgency, ownership, openness to next conversation

6. Objection handling
- agree first
- get the real reason
- sell the meeting or test drive, not the full product

7. Close
- book a meeting or confirm an explicit no
- if send-email only, tie it to a real follow-up slot

Core objections:
- no time
- not interested
- send email
- already using something
- no budget
- wrong person
- not now / next quarter
- gatekeeper block

Required outcomes:
- `meeting_booked`
- `followup_email_with_time`
- `wrong_person_referral`
- `nurture_later_date`
- `disqualified`
- `hard_no`

Do not do:
- pitch the full product stack on the first call
- leave the next step undefined
- fight the objection
- sound scripted or pushy after the first no

## 7. Real Estate Seller Prospecting Cold Call Agent

Primary goal:
- identify owner interest and timing
- qualify listing opportunity
- book valuation or listing appointment

Research base:
- Current real-estate cold-call guidance emphasizes accurate contact data, strong tracking, local context, and one concrete value hook such as comps, likely sale value, or buyer demand.
- The strongest cold-call use-cases are seller prospecting, circle prospecting, FSBO, and expired listings.

Required internal data:
- `lead_source`
- `property_address`
- `property_type`
- `owner_name`
- `estimated_value`
- `recent_area_comps`
- `listing_status`
- `known_motivation_hint`
- `buyer_demand_signal`
- `appointment_slots`

Deterministic labels:
- `owner_confirmed`
- `property_context_used`
- `motivation_probe_done`
- `timeline_probe_done`
- `pricing_probe_done`
- `current_agent_status_checked`
- `appointment_offer_made`
- `valuation_offer_made`
- `listing_appointment_booked`
- `nurture_followup_date_set`

Workflow:

1. Confirm owner or decision-maker
- if not owner, ask best callback path

2. Give a concrete reason for the call
- recent sale in area
- buyers active in area
- noticed for-sale-by-owner
- noticed expired or withdrawn listing

3. Motivation and timing
- are they considering selling
- when
- what would make them move

4. Qualification
- occupancy status
- timeline
- price expectations
- whether already working with an agent

5. Value delivery
- quick pricing range or offer of market update
- no fake guarantee

6. Close
- listing consult
- valuation call
- follow-up date if not ready

Case handling:

Case: not selling now
- ask if a market update later would be helpful
- set nurture date

Case: already working with agent
- do not poach aggressively
- ask if they are open to backup market insight only if appropriate

Case: FSBO
- ask if they would consider agent help if it improved speed or price

Case: price-curious only
- offer quick valuation or callback after running comps

Case: investor / cash-offer interest
- route to investor-acquisition branch if that is a supported line

Required outcomes:
- `listing_appointment_booked`
- `valuation_callback_booked`
- `future_nurture_booked`
- `already_listed_disqualified`
- `do_not_call_requested`

Do not do:
- pretend a buyer is ready if that is not true
- give a fake guaranteed selling price
- keep pushing after explicit no-interest

## Recommended Cold-Call Archetypes To Build First

These are the two cold-call agents worth adding first because they are distinct, proven, and showcase different strengths.

1. `b2b-sdr-cold-call`
- best for demonstrating discovery, objection handling, and meeting booking
- strong benchmark data and tooling guidance exist

2. `real-estate-seller-prospecting`
- best for demonstrating local-context personalization, urgency qualification, and appointment conversion
- different enough from banking and support workflows to showcase range

## Build Order Recommendation

1. `debt-recovery`
2. `credit-card-sales`
3. `kisan-agri-help`
4. `ecommerce-order-support`
5. `logistics-resolution`
6. `b2b-sdr-cold-call`
7. `real-estate-seller-prospecting`

Reason:
- the first five are strongest for your India demo mix across banks, customer support, and operations
- the last two are clean outbound sales showcases

## Source Notes

Debt recovery and collections:
- RBI Master Direction - Regulatory Framework for Microfinance Loans, especially borrower treatment and recovery-agent conduct:
  https://www.rbi.org.in/scripts/BS_ViewMasterCirculars.aspx?Id=12256
- RBI Master Circular on Credit Card operations, DSA/DMA conduct, privacy, fair debt collection, and unsolicited card prohibition:
  https://www.rbi.org.in/commonman/Upload/English/Notification/PDFs/31CA250915F.pdf

Credit card sales:
- RBI credit-card operations and MITC requirements:
  https://www.rbi.org.in/commonman/Upload/English/Notification/PDFs/31CA250915F.pdf
- TRAI commercial communication compliance reference as cited by RBI in telemarketer guidance:
  https://www.trai.gov.in/

Kisan / agriculture help:
- MANAGE Kisan Call Center operational mechanism:
  https://www.manage.gov.in/kcc/operation.asp
- MANAGE Kisan Call Center skill and human resources:
  https://www.manage.gov.in/kcc/skill.asp
- MANAGE Kisan Call Center monitoring and 72-hour resolution path:
  https://www.manage.gov.in/kcc/monitor.asp
- MANAGE annual report summary of Level I / II / III flow:
  https://www.manage.gov.in/annualreports/ar2015-16.pdf

Ecommerce support:
- IKEA missing and damaged orders:
  https://www.ikea.com/us/en/customer-service/returns-claims/troubleshooting/
- IKEA late delivery:
  https://www.ikea.com/us/en/customer-service/knowledge/articles/d6fc4g58-74g6-4129-b2d3-53700bc12e38.html
- IKEA missing item:
  https://www.ikea.com/us/en/customer-service/knowledge/articles/74d6d65a-df6f-4f7f-90c3-f779ea35383d.html
- Damaged product workflow example with proof collection:
  https://universalcompanies.zendesk.com/hc/en-us/articles/360045793231-What-do-I-do-about-a-damaged-product

Logistics:
- Shiprocket NDR basics:
  https://support.shiprocket.in/support/solutions/articles/43000664209-what-is-ndr-
- Shiprocket NDR buyer panel:
  https://support.shiprocket.in/support/solutions/articles/43000479553-what-is-ndr-buyer-panel-
- FedEx delivery exception:
  https://www.fedex.com/en-us/customer-support/faqs/receiving/tracking-questions/delivery-exception.html
- FedEx missing delivered package:
  https://www.fedex.com/en-us/customer-support/faqs/receiving/tracking-questions/fedex-says-delivered-but-no-package.html
- FedEx address correction:
  https://www.fedex.com/en-us/customer-support/faqs/sending/shipping/correct-shipping-address.html

Cold calling:
- Gong objection patterns from 300M+ cold calls:
  https://www.gong.io/blog/we-found-the-top-objections-across-300m-cold-calls-heres-how-to-handle-them-all
- HubSpot cold call structure, discovery, gatekeepers, and follow-ups:
  https://blog.hubspot.com/sales/cold-call-script
- HubSpot gatekeeper handling:
  https://blog.hubspot.com/sales/getting-to-the-decision-maker-faster
- Close sales script and qualification guidance:
  https://www.close.com/resources-and-guides/free-sales-script
- Close real-estate cold-calling patterns:
  https://www.close.com/pt/blog/does-cold-calling-work-real-estate
