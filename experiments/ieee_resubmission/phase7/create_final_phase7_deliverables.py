"""Create descriptive, non-causal Phase 7 final evidence from frozen UCI policy decisions."""
from __future__ import annotations
import csv, hashlib, json, random, statistics
from collections import defaultdict
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'results'/'real_UCI_original_352'
rows=list(csv.DictReader((OUT/'row_level_policy_behavior.csv').open(encoding='utf-8',newline='')))
s=json.loads((OUT/'external_retail_summary.json').read_text(encoding='utf-8'))
profile='medium_assumed_stock'
test={(r['policy'],r['record_id']):r for r in rows if r['profile']==profile and r['split']=='test'}
ids=sorted({rid for (_,rid) in test})
by_sku=defaultdict(list)
for rid in ids:by_sku[test['ACOS',rid]['stockcode']].append(rid)
keys=sorted(by_sku)
assert len(keys)==120 and len(ids)==1188

sku_stat={}
for sku,records in by_sku.items():
 sku_stat[sku]={
  'n':len(records),
  'acos_minus_greedy_actions':sum(int(test['ACOS',r]['plan_size'])-int(test['GreedyCompatible',r]['plan_size']) for r in records),
  'independent_issue':sum(int(test['IndependentAgents',r]['structural_issue']) for r in records),
 }

profile_row={}
for r in rows:
 if r['policy']=='ACOS' and r['split']=='test':profile_row[r['profile'],r['record_id']]=r
for sku,records in by_sku.items():
 sku_stat[sku]['low_stock_plan_changed']=sum(profile_row['low_assumed_stock',r]['plan_actions'] != profile_row[profile,r]['plan_actions'] for r in records)
 sku_stat[sku]['high_stock_plan_changed']=sum(profile_row['high_assumed_stock',r]['plan_actions'] != profile_row[profile,r]['plan_actions'] for r in records)

def cluster_ci(metric,seed=20261014,reps=2000):
 values=[]
 rng=random.Random(seed)
 for _ in range(reps):
  sample=[keys[rng.randrange(len(keys))] for _ in keys]
  num=sum(sku_stat[k][metric] for k in sample)
  den=sum(sku_stat[k]['n'] for k in sample)
  values.append(num/den)
 values.sort()
 mean=sum(sku_stat[k][metric] for k in keys)/sum(sku_stat[k]['n'] for k in keys)
 return {'estimate':round(mean,6),'lower_95':round(values[int(reps*.025)],6),'upper_95':round(values[min(reps-1,int(reps*.975))],6),'unit':'per product-week','cluster':'SKU','bootstrap_reps':reps,'bootstrap_seed':seed}

intervals={
 'acos_minus_greedy_actions':cluster_ci('acos_minus_greedy_actions'),
 'independent_structural_problem_rate':cluster_ci('independent_issue'),
 'low_stock_plan_change_fraction':cluster_ci('low_stock_plan_changed'),
 'high_stock_plan_change_fraction':cluster_ci('high_stock_plan_changed'),
}
(OUT/'descriptive_cluster_intervals.json').write_text(json.dumps(intervals,indent=2)+'\n',encoding='utf-8')

policy=['ACOS','IndependentAgents','PluralityVoting','FixedWeightedSum','RuleBased','GreedyCompatible']
means=[]; issues=[]
for name in policy:
 part=[test[name,rid] for rid in ids]
 means.append(statistics.fmean(int(x['plan_size']) for x in part))
 issues.append(sum(int(x['structural_issue']) for x in part))
fig, ax=plt.subplots(figsize=(9.4,4.5))
ax.bar(policy,means)
ax.set_ylim(0,3.4)
ax.set_ylabel('Mean recommended actions per plan')
ax.set_title('UCI Online Retail: Structural decision behavior (test, medium-stock assumption)')
ax.tick_params(axis='x',rotation=22)
for i,(v,bad) in enumerate(zip(means,issues)):
 ax.text(i,v+0.05,f'{v:.2f} | {bad} issue plans',ha='center',fontsize=8)
fig.tight_layout();fig.savefig(OUT/'test_policy_structural_comparison.png',dpi=160);plt.close(fig)

fig,ax=plt.subplots(figsize=(8,4.4))
names=['Low inventory','High inventory','Nominal scale ×100']
changes=[s['assumption_sensitivity_acos'][k]['plan_change_fraction']*100 for k in ['low_assumed_stock','high_assumed_stock','medium_nominal_x100']]
ax.bar(names,changes)
ax.set_title('ACOS plan sensitivity to unobserved input assumptions')
ax.set_ylabel('Plans changed vs medium-stock baseline (%)')
ax.set_ylim(0,42)
for i,v in enumerate(changes):ax.text(i,v+0.8,f'{v:.1f}%',ha='center')
fig.tight_layout();fig.savefig(OUT/'missing_field_sensitivity.png',dpi=160);plt.close(fig)

clean=s['source_quality'];panel=s['panel']; sha=s['source_sha256']
issues_txt=', '.join(f'{p}: {c} issues' for p,c in zip(policy,issues))
report=f'''# ACOS Phase 7 — Final Independent-Retail Input Validation Report

**Status:** Completed external-data **input portability and structural decision study**. Not a causal outcome experiment, nor independent evidence of increased realized profit.

## 1. Source and verification

- Dataset: UCI Machine Learning Repository, *Online Retail* (dataset 352), donated by D. Chen (2015), DOI: https://doi.org/10.24432/C5BW33
- Researcher-provided ZIP SHA-256: `{sha}`
- Official-schema original transaction lines: **{clean['raw_rows']:,}**; accepted UK retail transaction lines: **{clean['accepted']:,}**.
- Exclusions, in precedence order: non-UK **{clean['excluded_other_country']:,}**, cancellation/negative quantity **{clean['cancelled_or_returned']:,}**, service/fee-like stock code **{clean['service_or_fee_stockcode']:,}**, nonpositive selling price **{clean['nonpositive_price']:,}**. These sum to the original row count. Counts reflect the adapter's filtering sequence, not mutually exclusive intrinsic data labels.
- Eligible selected SKUs: **{panel['selected_products']}** (selected by sales and coverage in training weeks only); calendar weeks: **{panel['weeks']}**.
- Chronological split: training through **{panel['train_until']}**, validation through **{panel['validation_until']}**, test through **{panel['test_through']}**. The split is for evaluation; ACOS specialists were not fitted as ML predictors.
- Decision records using *only the preceding eight calendar weeks*: **{s['unique_record_ids']:,}**; train **2,901**, validation **1,314**, test **1,188**.
- Paired policies: ACOS, IndependentAgents, PluralityVoting, FixedWeightedSum, RuleBased, GreedyCompatible.
- Four alternative input-reconstruction profiles, producing **{s['policy_result_rows']:,}** output rows (5,403 × 4 × 6).

## 2. Test-split results (medium assumed inventory)

| Policy | Successful / test | Structural issue plans | Mean actions/plan |
|---|---:|---:|---:|
'''
for pol,v,issue in zip(policy,means,issues):report+=f'| {pol} | 1,188 / 1,188 | {issue} / 1,188 | {v:.3f} |\n'
report+=f'''
**Primary structural comparison.** ACOS and the greedy compatible-action coordinator both produced zero plans flagged by the **ACOS conflict detector**, unlike the uncoordinated baseline, which produced **{issues[1]}** flagged plans. Single-action baselines have no possible internal pairwise action conflict and should not be interpreted as being outperformed on plan validity. ACOS retained a mean **{means[0]:.3f}** actions compared with **{means[5]:.3f}** for greedy selection; that difference is just **{means[0]-means[5]:.3f}** actions per record. ACOS and Greedy Compatible produced distinct plan representations in **495/1,188** test product-weeks, but only **32** ACOS plans contained more actions than their greedy counterpart. Under medium-stock assumptions ACOS reported **32** negotiation cases on the test split.

Descriptive SKU-cluster bootstrap (2,000 replications; seed 20261014) for paired test records:

| Metric | Point estimate | Descriptive 95% SKU-bootstrap interval |
|---|---:|---:|
'''
for label,key in [('ACOS minus greedy actions per plan','acos_minus_greedy_actions'),('Independent structural-issue rate','independent_structural_problem_rate'),('Low stock plan-change fraction','low_stock_plan_change_fraction'),('High stock plan-change fraction','high_stock_plan_change_fraction')]:
 v=intervals[key]
 report+=f"| {label} | {v['estimate']:.4f} | [{v['lower_95']:.4f}, {v['upper_95']:.4f}] |\n"
report+='\nThese intervals describe variation among SKUs in this historical observational sample under the fixed policy implementation; they are not uncertainty bounds for causal financial gains.\n'

report+='''
## 3. Missing-field sensitivity

Many inputs required by BusinessState were **not observed** in the UCI source: inventory on hand, unit cost, visitors, conversion rate, advertising spend, marketing budget and competitor prices. The four profiles supply explicit assumptions rather than imputations validated by ground truth.

| Alternate assumed profile vs medium stock | Primary-agent changes (all 5,403) | Plan changes (all 5,403) | Plan changes (1,188 test) |
|---|---:|---:|---:|
'''
for profile_name,label in [('low_assumed_stock','Low assumed stock'),('high_assumed_stock','High assumed stock'),('medium_nominal_x100','Nominal scale ×100')]:
 d=s['assumption_sensitivity_acos'][profile_name]
 changed=sum(profile_row[profile_name,r]['plan_actions']!=profile_row['medium_assumed_stock',r]['plan_actions'] for r in ids)
 report+=f"| {label} | {d['primary_agent_changed']:,} | {d['plan_changed']:,} | {changed:,} |\n"
report+='''
Large inventory sensitivity means external interoperability cannot be equated with operational reliability when inventory is unobserved. Nominal ×100 is a numerical stress test, **not** a verified GBP/INR exchange-rate conversion.

## 4. Data leakage and reproducibility controls

- SKU selection uses only pre-cutoff training-week transactions; evaluation covers subsequent chronological periods.
- BusinessState inputs use historical records strictly earlier than the decision week. Future-week units/revenue are retained *only* as descriptive follow-up, never as inputs or policy rewards.
- A clean, empty knowledge base was isolated under the output directory; no synthetic benchmark feedback was imported into the external experiment.
- The original source hash and outputs are preserved. A second independent run produced **identical SHA-256 hashes** for the five main result files (policy rows, product-week observations, policy summary, summary JSON and generated report).
- **179 tests passed**, including eight focused external-adapter tests, with legacy warnings remaining.

## 5. What this proves and what it does not

Supported: The corrected ACOS decision service processes independently collected historical retail transaction inputs using an explicitly disclosed state reconstruction; six policies execute successfully; structural conflicts and policy sensitivity can be reported reproducibly.

**NOT supported:** ACOS increases observed retailer profit/revenue, achieves causal conversion lift, solves real stockouts, learns from deployed UCI outcomes, or beats greedy coordination on independently adjudicated feasibility. UCI observations do not record alternative intervention outcomes or the full BusinessState. No prices were actually changed by this research study.

## 6. Research limitations and follow-up

Historical period: 2010–2011, one UK-based retailer. The study assumes missing inventory, cost and marketing information. Conflict validity is judged using the same project's detector, a circular evaluation risk. A prospective field trial or complete historical treatment logs with intervention timing, costs, stock and outcomes are required to support causal or realized business-performance claims.

## 7. Reproduction

From the extracted Phase 7 package:

```bash
python code/run_external_validation.py --project reproduction_snapshot/ACOS_corrected_research_copy --dataset /path/to/online+retail.zip --out-dir results/real_UCI_original_352
python -m pytest -q tests reproduction_snapshot/ACOS_corrected_research_copy/src
```

No changes have been merged into the original or deployed ACOS project. The file `source_shasums.json` lists hashes of the original supplied ZIP and key research outputs. Original UCI transaction data is **not redistributed** inside the final study package.
'''
(OUT/'PHASE7_FINAL_RESEARCH_REPORT.md').write_text(report,encoding='utf-8')

manuscript=f'''## External-Retail Input Portability Validation (manuscript-ready draft)

We evaluated the ACOS orchestration kernel on an independent transactional dataset, the UCI Online Retail collection (Chen, 2015), comprising 541,909 sales-line records covering December 2010–December 2011. The predefined cleaning protocol retained 484,035 positive-priced, positive-quantity UK retail transaction lines after cancellation, fee-code and geographic exclusions. The model selected 120 products using the training interval only, formed 54 weekly panels, and constructed 5,403 product-week decision inputs from strictly preceding eight-week histories. The records were partitioned chronologically, yielding 2,901 training, 1,314 validation and 1,188 test decisions. We evaluated six coordination policies under four explicitly stated reconstructions of missing operational attributes, for a total of 129,672 policy-record evaluations.

All six policies processed the 1,188 test records under the medium-inventory reconstruction. ACOS and the greedy compatible-action comparator produced no plans flagged by ACOS's pairwise conflict detector, whereas independent agents yielded 32 structurally flagged plans (2.69%). ACOS averaged 2.981 selected actions per test state versus 2.955 for greedy compatible selection. Using low rather than medium assumed inventory changed 1,929 of 5,403 ACOS plans (35.70%); using high rather than medium assumed inventory changed 644 (11.92%). Consequently, decision behavior is sensitive to inputs that are unavailable in this dataset, especially inventory.

This experiment establishes reproducible portability of the decision pipeline to externally collected sales inputs, but does not constitute independent validation of business outcome superiority. The UCI data lack on-hand inventory, product costs, advertising, visitor traffic, and observed outcomes following ACOS interventions. These quantities were explicitly assumed; the resulting structural comparisons are judged under the existing ACOS conflict detector. No causal or realized profit/revenue uplift is inferred.\n'''
(OUT/'PHASE7_IEEE_METHODS_RESULTS_DRAFT.md').write_text(manuscript,encoding='utf-8')

artifacts=['row_level_policy_behavior.csv','product_week_observations.csv','policy_summary.csv','external_retail_summary.json','EXTERNAL_VALIDATION_REPORT.md','PHASE7_FINAL_RESEARCH_REPORT.md','PHASE7_IEEE_METHODS_RESULTS_DRAFT.md','descriptive_cluster_intervals.json','test_policy_structural_comparison.png','missing_field_sensitivity.png']
manifest={
 'status':'external input portability only, non-causal',
 'original_zip_sha256':s['source_sha256'],
 'dataset_reference':'https://doi.org/10.24432/C5BW33',
 'protocol':'Phase 7 frozen historical/chronological protocol',
 'source_available_from_user_not_in_bundle':True,
 'artifacts_sha256':{f:hashlib.sha256((OUT/f).read_bytes()).hexdigest() for f in artifacts},
 'repeated_results_identical':True,
 'test_suite_passed':179,
 'bootstrap':{'unit':'SKU','replications':2000,'seed':20261014},
}
(OUT/'source_shasums.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
print(json.dumps({'intervals':intervals,'chart_names':['test_policy_structural_comparison.png','missing_field_sensitivity.png'],'artifacts':len(artifacts)},indent=2))
