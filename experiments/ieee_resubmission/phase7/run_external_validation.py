"""UCI observed-retail functional portability audit (NOT intervention-outcome validation).

Run after obtaining the original UCI Online Retail XLSX/transaction CSV.
Source: https://archive.ics.uci.edu/dataset/352/online+retail
Requires the corrected Phase 6 ACOS research source, but never modifies source.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import os
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from uci_retail_adapter import (Assumptions,build_state,create_decision_rows,
                                hash_file,load_weekly,make_panel)


PROFILES = {
    'low_assumed_stock':Assumptions(inventory_weeks=0.5),
    'medium_assumed_stock':Assumptions(inventory_weeks=1.5),
    'high_assumed_stock':Assumptions(inventory_weeks=4.0),
    'medium_nominal_x100':Assumptions(inventory_weeks=1.5,nominal_currency_scale=100.0),
}
METHODS = ('ACOS','IndependentAgents','PluralityVoting','FixedWeightedSum','RuleBased','GreedyCompatible')


def run_one(row,profile,service,detector,baseline):
    from models.commerce_decision import CommerceDecision
    state=build_state(row,profile)
    result=service.run_safely(state)
    if not result.successful or len(result.proposals)!=3:
        raise ValueError('External input could not be processed: '+repr(result.errors))
    proposals=list(result.proposals)
    output=result.final_decision or {}
    actions=output.get('coordinated_actions',[])
    plan=[CommerceDecision(agent_id=item['agent_id'],goal=item['goal'],
                           business_action=item['business_action'],
                           confidence=item['confidence'],risk=item['risk']) for item in actions]
    greedy=baseline.greedy_compatible(proposals,detector)
    policy_plans={
        'ACOS':plan,
        'IndependentAgents':proposals,
        'PluralityVoting':[baseline.choose_plurality(proposals)],
        'FixedWeightedSum':[baseline.choose_fixed_weighted(proposals)],
        'RuleBased':[baseline.choose_rule_based(proposals,state)],
        'GreedyCompatible':greedy,
    }
    # full ACOS winner is computed before policy baseline evaluation
    selected=result.mocra_result.winning_decision if result.mocra_result else None
    infos=[]
    for policy,p in policy_plans.items():
        contradictions,duplicates,coverage=baseline.assess_plan(p,detector)
        infos.append({
            'record_id':row['record_id'],'decision_week':row['decision_week'],
            'stockcode':row['stockcode'],'split':row['split'],
            'profile':profile_name(profile), 'policy':policy,
            'successful':1,'plan_size':len(p),'represented_agents':coverage,
            'detector_conflicting_pairs':contradictions,'duplicate_action_domains':duplicates,
            'structural_issue':int(contradictions>0 or duplicates>0),
            'acos_raw_conflicts':int(any(c.conflict_type in {'SOFT_CONFLICT','HARD_CONFLICT'} for c in result.conflicts)),
            'acos_negotiated':int(result.negotiation_result is not None),
            'acos_primary_agent':selected.agent_id if selected else 'UNKNOWN',
            'plan_actions':'|'.join(f'{x.agent_id}:{x.business_action.action_type}:{x.business_action.operation}' for x in p),
            'observed_last_4wk_units':row['historical_4wk_units_observed'],
            'observed_next_week_units':row['future_week_units_observed'],
            'observed_next_week_revenue_gbp':row['future_week_revenue_gbp_observed'],
            'observed_reference_price_gbp':row['last_observed_unit_price_gbp'],
            'inventory_assumed':state.metrics['inventory'],
            'nominal_currency_scale_assumed':profile.nominal_currency_scale,
            'intervention_outcome_observed':0,
        })
    return infos


def profile_name(profile):
    for name,x in PROFILES.items():
        if x == profile:return name
    raise ValueError('Unknown profile')


def write_csv(path:Path, rows:list[dict]):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',newline='',encoding='utf-8') as stream:
        if rows:
            writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader();writer.writerows(rows)
        else:stream.write('record_id\n')


def summarize(rows, source, quality, panelmeta, n_decision_records, fixture_mode=False):
    grouped=defaultdict(list)
    for r in rows:grouped[(r['profile'],r['split'],r['policy'])].append(r)
    groups=[]
    for (profile,split,policy),part in sorted(grouped.items()):
        groups.append({'profile':profile,'split':split,'policy':policy,
                       'n':len(part),'success_count':sum(int(x['successful']) for x in part),
                       'structural_issue_plans':sum(int(x['structural_issue']) for x in part),
                       'structural_issue_rate':round(statistics.fmean(int(x['structural_issue']) for x in part),5),
                       'mean_actions':round(statistics.fmean(int(x['plan_size']) for x in part),5),
                       'mean_represented_agents':round(statistics.fmean(int(x['represented_agents']) for x in part),5),
                       'acos_conflict_detected':sum(int(x['acos_raw_conflicts']) for x in part) if policy=='ACOS' else None,
                       'acos_negotiation_cases':sum(int(x['acos_negotiated']) for x in part) if policy=='ACOS' else None})
    # Sensitivity compares the same observed record under different *assumed* inputs.
    acos={(r['record_id'],r['profile']):r for r in rows if r['policy']=='ACOS'}
    ids=sorted({r['record_id'] for r in rows if r['policy']=='ACOS'})
    ref='medium_assumed_stock'
    variation={}
    for alternate in PROFILES:
        if alternate==ref:continue
        matching=[(acos[(i,ref)],acos[(i,alternate)]) for i in ids
                  if (i,ref) in acos and (i,alternate) in acos]
        variation[alternate]={'compared_records':len(matching),
            'primary_agent_changed':sum(a['acos_primary_agent']!=b['acos_primary_agent'] for a,b in matching),
            'plan_changed':sum(a['plan_actions']!=b['plan_actions'] for a,b in matching),
            'plan_change_fraction':round(statistics.fmean(int(a['plan_actions']!=b['plan_actions']) for a,b in matching),5) if matching else None}
    return {
       'status':'EXTERNAL_OBSERVATIONAL_INPUT_PORTABILITY_ONLY_NO_CAUSAL_OUTCOME_VALIDATION' if not fixture_mode else 'SYNTHETIC_FIXTURE_SMOKE_TEST_ONLY',
       'source_dataset':'UCI Online Retail (dataset 352)' if not fixture_mode else 'SYNTHETIC_TEST_FIXTURE_NOT_UCI_DATA',
       'source_citation':'Chen, D. (2015). Online Retail. UCI Machine Learning Repository. DOI 10.24432/C5BW33',
       'source_url':'https://archive.ics.uci.edu/dataset/352/online+retail',
       'source_sha256':source,'source_quality':quality,'panel':panelmeta,
       'unique_record_ids':n_decision_records,'profiles':{key:asdict(s) for key,s in PROFILES.items()},
       'policy_result_rows':len(rows),'evaluation_tables':groups,
       'assumption_sensitivity_acos':variation,
       'observed_fields':['product_code','historical_transaction_dates','historical_units','historical_revenue_GBP','historical_unit_price_GBP','historical_invoice_counts','future_week_units_for_descriptive_checks_only'],
       'assumed_fields':['inventory_on_hand','unit_cost','marketing_spend','marketing_budget','visitors','conversion_rate','competitor_price_factor','demand_score_transformation','profit_margin','currency_normalization'],
       'actual_ACOS_intervention_outcomes_available':False,
       'prohibited_claims':['causal profit uplift','observed outcome of ACOS interventions','validated optimality of MOCRA','independently observed inventory optimization'],
    }


def build_report(summary):
    q=summary['source_quality'];p=summary['panel']
    lines=['# ACOS Phase 7 — Observed-Retail Input Portability Audit','',
      f"**Status:** {summary['status']}", '',
      '## Source and protocol',
      f"- Dataset: {summary['source_dataset']}; URL: {summary['source_url']}",
      f"- Raw SHA-256: `{summary['source_sha256']}`",
      f"- Input transaction rows: {q.get('raw_rows','?'):,}; accepted rows: {q.get('accepted','?'):,}",
      f"- Product-week aggregates: {q.get('unique_product_weeks','?'):,}; selected SKUs: {p['selected_products']}",
      f"- Train through {p['train_until']}; validation through {p['validation_until']}; test through {p['test_through']}",
      f"- Distinct product-week decision records: {summary['unique_record_ids']:,}",
      '', '## Critical interpretation',
      'This is **not independent evaluation of decision outcomes**. It uses real historical sales, dates and unit prices only. '
      'Inventory, acquisition traffic, conversion, advertising, costs and competitor conditions are absent from UCI; '
      'they are supplied as **explicit assumptions** in four sensitivity profiles. '
      'Real next-week sales are observed, but no ACOS action was deployed; those sales cannot score hypothetical interventions. '
      'No causal or commercial uplift is inferred.',
      '', '## External record completeness',
      '**Observed:** '+', '.join(summary['observed_fields'])+'.',
      '', '**Assumed:** '+', '.join(summary['assumed_fields'])+'.',
      '', '## Temporal holdout policy',
      'The product selection threshold is fitted using **training-period transaction data only**. '
      'Each decision uses eight preceding calendar weeks (not its own week and not future weeks). '
      'Validation/test weeks never enter the same decision features. '
      'The benchmark does not train a predictive model on these records.',
      '', '## Policy behavior on the test split',
      '| Profile | Policy | Records | Structural issue plans | Mean actions |',
      '|---|---|---:|---:|---:|']
    for item in summary['evaluation_tables']:
        if item['split']=='test':
            lines.append(f"| {item['profile']} | {item['policy']} | {item['n']} | {item['structural_issue_plans']} | {item['mean_actions']:.3f} |")
    lines+=['','## ACOS sensitivity to missing-field assumptions',
            '| Alternate profile vs medium stock | Comparable records | Different primary agents | Different complete action plans |',
            '|---|---:|---:|---:|']
    for profile,x in summary['assumption_sensitivity_acos'].items():
        lines.append(f"| {profile} | {x['compared_records']} | {x['primary_agent_changed']} | {x['plan_changed']} |")
    lines+=['','## Limitations and next empirical step',
          '1. Structural conflicts are assessed by the **current ACOS conflict detector**, not an external feasibility oracle. This is not independent truth.',
          '2. Historical retailer is a UK non-store gift-ware business, not a representative modern Indian retail business.',
          '3. UCI is transactional only: it has no advertising treatments, inventory snapshots, variable costs or randomized prices.',
          '4. Numerically scaling GBP-derived inputs is an **assumption stress test**, not a verified exchange rate.',
          '5. To measure realized decision value, seek intervention and observed-outcome logs from a consenting commerce platform, or properly randomized rollout.',
          '6. If the source is a synthetic fixture, every output is a **software smoke test** only, not external validation.',
          '', '## Reproduce',
          '`python code/run_external_validation.py --project /path/to/patched/ACOS --dataset "/path/to/Online Retail.xlsx" --out-dir ./results`',
          '', 'Dataset attribution: Chen, D. (2015). Online Retail. UCI Machine Learning Repository. DOI 10.24432/C5BW33.']
    return '\n'.join(lines)+'\n'


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--project',type=Path,required=True,help='Corrected Phase 6 ACOS project root')
    cli.add_argument('--dataset',type=Path,required=True,help='Original UCI .xlsx, source ZIP, or transaction CSV')
    cli.add_argument('--out-dir',type=Path,required=True)
    cli.add_argument('--country',default='United Kingdom')
    cli.add_argument('--max-products',type=int,default=120)
    cli.add_argument('--max-decisions',type=int,default=0,help='For smoke tests ONLY; truncates evaluation records')
    cli.add_argument('--fixture-mode',action='store_true',help='MANDATORY for generated test fixtures')
    args=cli.parse_args()
    if not args.dataset.is_file():raise FileNotFoundError(args.dataset)
    if not (args.project/'src').is_dir():raise FileNotFoundError('ACOS src missing')
    args.out_dir.mkdir(parents=True,exist_ok=True)
    src_hash=hash_file(args.dataset)
    weekly,quality=load_weekly(args.dataset,country=args.country)
    if not args.fixture_mode and quality.get('raw_rows') != 541909:
        raise ValueError('UCI Online Retail dataset 352 requires 541,909 original transaction rows; got '+str(quality.get('raw_rows'))+'. Supply the original source file, or use --fixture-mode for software tests.')
    panel,metadata=make_panel(weekly,max_products=args.max_products)
    decisions=create_decision_rows(panel)
    if args.max_decisions:decisions=decisions[:args.max_decisions]
    if not any(x['split']=='test' for x in decisions):
        raise ValueError('No test-period decisions; review source product/week coverage')
    importpath=str(args.project/'src')
    baselinespath=str(args.project/'experiments'/'ieee_resubmission')
    for p in (importpath,baselinespath):
        if p not in sys.path:sys.path.insert(0,p)
    import baseline_comparison as baseline
    from application.acos_application_service import ACOSApplicationService
    from negotiation.conflict_detector import ConflictDetector
    # Isolate knowledge: no previous synthetic-feedback entries used in real data audit.
    # Any application-relative data directory is created under output, never the user's app.
    prior=os.getcwd()
    scratch=args.out_dir/'isolated_no_feedback_knowledge'; (scratch/'data').mkdir(parents=True,exist_ok=True)
    (scratch/'data'/'knowledge_base.json').write_text(json.dumps({'version':'1.0','entry_count':0,'entries':[]}),encoding='utf-8')
    lines=[]
    try:
        os.chdir(scratch)
        service=ACOSApplicationService()
        detector=ConflictDetector()
        for i,row in enumerate(decisions,1):
            for profile in PROFILES.values():
                lines.extend(run_one(row,profile,service,detector,baseline))
            if i%500==0:print(f'evaluated {i}/{len(decisions)} product-weeks',flush=True)
    finally:
        os.chdir(prior)
    # Guard: every comparison policy must have same observed SKU/week under same profile.
    expected=len(decisions)*len(PROFILES)*len(METHODS)
    if len(lines)!=expected:raise RuntimeError(f'Incomplete policy results: {len(lines)} vs {expected}')
    summary=summarize(lines,src_hash,quality,metadata,len(decisions),args.fixture_mode)
    write_csv(args.out_dir/'row_level_policy_behavior.csv',lines)
    write_csv(args.out_dir/'product_week_observations.csv',decisions)
    write_csv(args.out_dir/'policy_summary.csv',summary['evaluation_tables'])
    (args.out_dir/'external_retail_summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    (args.out_dir/'EXTERNAL_VALIDATION_REPORT.md').write_text(build_report(summary),encoding='utf-8')
    print(json.dumps({'status':summary['status'],'records':len(decisions),'policy_rows':len(lines),
                      'test_policy_groups':sum(x['split']=='test' for x in summary['evaluation_tables'])},indent=2))

if __name__=='__main__':main()
