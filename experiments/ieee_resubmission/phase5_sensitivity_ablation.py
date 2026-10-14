"""IEEE ACOS Phase 5: pre-specified MOCRA sensitivity and functional ablations.

Strictly simulation / behavior study: not a causal commercial-outcome study.
Uses the Phase 2/3 corrected kernel and the unchanged Phase 4 world simulator.
Every (configuration, record) executes the actual ACOS application service.
No API calls, business actions, or writes to the deployed ACOS app.

Example:
 python experiments/ieee_resubmission/phase5_sensitivity_ablation.py \
   --project . --dataset-zip ../ACOS-SCDB-v1.1-1200.zip \
   --phase3-csv ../ACOS_Phase3_Baseline_Results/row_level_policy_comparison.csv \
   --phase4-csv ../acos_phase4_independent_outcomes/results/row_level_counterfactual_outcomes.csv \
   --worlds phase4_reference/configs/worlds.json --out-dir ../ACOS_Phase5_Results
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import random
import statistics
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

PHASE5_VERSION = "ACOS-PH5-ABL-SENS-1.0"
DEFAULT_WEIGHTS = (0.4, 0.3, 0.3)


def weight_grid():
    # 21 simplex lattice points with spacing 0.20, plus one published
    # baseline, six single 0.10 transfers, and two finer perturbations between components.
    lattice = [(i / 5, j / 5, (5-i-j)/5) for i in range(6)
               for j in range(6-i)]
    local = [(0.4,0.3,0.3),(0.5,0.2,0.3),(0.3,0.4,0.3),
             (0.5,0.3,0.2),(0.3,0.3,0.4),(0.4,0.4,0.2),(0.4,0.2,0.4),
             (0.35,0.35,0.30),(0.45,0.25,0.30)]
    weights = list(dict.fromkeys(tuple(round(v,5) for v in w) for w in lattice+local))
    assert len(weights) == 28
    return weights


def configurations():
    out = [{"name":"FullACOS","category":"reference", "weights":DEFAULT_WEIGHTS,"disabled":None}]
    for name,flag in [
        ("NoNegotiation","enable_negotiation"),
        ("NoConflictDetection","enable_conflict_detection"),
        ("NoMOCRA","enable_mocra"),
        ("NoKnowledgeAdjustment","enable_knowledge_adjustment"),
        ("NoCompatiblePreservation","enable_compatible_action_preservation"),
    ]:
        out.append({"name":name,"category":"ablation","weights":DEFAULT_WEIGHTS,"disabled":flag})
    for i,w in enumerate(weight_grid(), 1):
        if w == DEFAULT_WEIGHTS: continue  # identical full configuration
        out.append({"name":f"W{i:02d}_{int(w[0]*100):02d}_{int(w[1]*100):02d}_{int(w[2]*100):02d}",
                    "category":"sensitivity","weights":w,"disabled":None})
    assert len(out) == 33, len(out)  # 1 + 5 + 27 weights
    return out


def load_dataset(dataset_zip):
    with zipfile.ZipFile(dataset_zip) as archive:
        def read(suffix):
            member = next(n for n in archive.namelist() if n.endswith(suffix))
            raw = archive.read(member)
            return list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))),raw
        records, raw = read('/acos_scdb_v1_1_1200.csv')
        split_by_id={}
        for split,expected in [('train',840),('validation',180),('test',180)]:
            part,_=read(f'/acos_scdb_v1_1_{split}.csv')
            assert len(part)==expected,(split,len(part))
            for row in part:
                assert row['record_id'] not in split_by_id
                split_by_id[row['record_id']]=split
    assert len(records)==len(split_by_id)==1200
    assert len(set(row['record_id'] for row in records))==1200
    assert all(row['record_id'] in split_by_id for row in records)
    return records,split_by_id,hashlib.sha256(raw).hexdigest()


def get_plan_items(result):
    return result.final_decision['coordinated_actions']


def serialized_plan(items):
    return '|'.join(f"{x['agent_id']}:{x['business_action'].action_type}:{x['business_action'].operation}" for x in items)


def plan_validation(items, detector, proposal_cls):
    plan = [proposal_cls(agent_id=x['agent_id'],goal=x['goal'],
                         business_action=x['business_action'],confidence=x['confidence'],risk=x['risk']) for x in items]
    conflicts = 0
    for i,a in enumerate(plan):
        for b in plan[i+1:]:
            if detector.compare(a,b).conflict_type in {'SOFT_CONFLICT','HARD_CONFLICT'}:
                conflicts+=1
    domains=[(p.business_action.target,p.business_action.action_type) for p in plan]
    duplicates=len(domains)-len(set(domains))
    return conflicts,duplicates


def mean(xs):
    return sum(xs)/len(xs) if xs else float('nan')


def bootstrap_mean_ci(diffs_by_scenario, seed=20261013, reps=1500):
    """Vectorized, fixed-seed scenario-stratified paired bootstrap.

    Confidence interval only addresses variation across the fixed synthetic
    states; not causal or response-model uncertainty.
    """
    import numpy as np
    rng = np.random.default_rng(seed)
    groups = [np.asarray(v,dtype=np.float64) for _,v in sorted(diffs_by_scenario.items())]
    if not groups or any(len(x)==0 for x in groups):
        return (None,None)
    total_n=sum(len(x) for x in groups)
    totals=np.zeros(reps,dtype=np.float64)
    for group in groups:
        take=rng.integers(0,len(group),size=(reps,len(group)))
        totals+=group[take].sum(axis=1)
    means=totals/total_n
    return (round(float(np.quantile(means,0.025)),4),
            round(float(np.quantile(means,0.975)),4))


def summarize(records, config, worlds, full_by_key, noaction, weights_sha):
    by_config=defaultdict(list)
    for row in records:by_config[row['configuration']].append(row)
    out={"methodology_version":PHASE5_VERSION,
         "evaluation_status":"STRUCTURAL_PLUS_ASSUMPTION_BASED_SIMULATION_NOT_CAUSAL",
         "design":"paired 1,200-record full-kernel one-factor-at-a-time ablations; weight simplex grid and local perturbations",
         "dataset_sha256":weights_sha,"worlds":[w.name for w in worlds],
         "configs":{},"interpretation_warnings":[
             "Full ACOS and variants share the same original synthetic states, agents, and deterministic outcome model; not independent empirical validation.",
             "Knowledge entries were created from three feedback cases, not longitudinal validation.",
             "No-learning ablation is not identifiable in a single-decision evaluation and is deferred to a true longitudinal protocol.",
             "One-action ablations are trivially free of within-plan pairwise conflicts; interpret jointly with action count.",
             "Weight variants are exploratory; selecting the best via this dataset and claiming out-of-sample superiority would leak test data.",
         ]}
    for cfg in config:
        name=cfg['name'];rows=by_config[name];assert len(rows)==1200,(name,len(rows))
        full=[full_by_key[x['record_id']] for x in rows]
        entry={"category":cfg['category'],"weights":cfg['weights'],"disabled":cfg['disabled'],
               "executed":len(rows),
               "failed":sum(x['failed'] for x in rows),
               "detected_conflict_cases":sum(x['has_conflict'] for x in rows),
               "negotiation_cases":sum(x['negotiated'] for x in rows),
               "mean_plan_size":round(mean([x['plan_size'] for x in rows]),4),
               "plans_with_detector_conflict":sum(x['plan_conflict_count']>0 for x in rows),
               "plans_with_duplicate_action_domains":sum(x['duplicate_domains']>0 for x in rows),
               "primary_agent_changed_vs_full":sum(x['winning_agent']!=f['winning_agent'] for x,f in zip(rows,full)),
               "plan_changed_vs_full":sum(x['plan']!=f['plan'] for x,f in zip(rows,full)),
               "mean_knowledge_modifier":round(mean([x['winning_knowledge_modifier'] for x in rows]),6),
               "agent_primary_count":dict(Counter(x['winning_agent'] for x in rows)),
               "mean_delta_vs_full_by_world_inr":{},
               "mean_delta_vs_noaction_by_world_inr":{},
               "paired_bootstrap95_delta_vs_full_by_world_inr":{},
               "by_split":{},"by_scenario":{}}
        for world in worlds:
            wn=world.name
            diffs=[x[f'{wn}_contribution_inr']-f[f'{wn}_contribution_inr'] for x,f in zip(rows,full)]
            group=defaultdict(list)
            for x,d in zip(rows,diffs):group[x['scenario_type']].append(d)
            entry['mean_delta_vs_full_by_world_inr'][wn]=round(mean(diffs),4)
            entry['mean_delta_vs_noaction_by_world_inr'][wn]=round(mean([
                x[f'{wn}_contribution_inr']-noaction[(x['record_id'],wn)] for x in rows]),4)
            entry['paired_bootstrap95_delta_vs_full_by_world_inr'][wn]=bootstrap_mean_ci(group, seed=23000+len(name)+len(wn))
        for split in ('train','validation','test'):
            part=[x for x in rows if x['split']==split]
            entry['by_split'][split]={"n":len(part),"plan_changed_vs_full":sum(x['plan']!=full_by_key[x['record_id']]['plan'] for x in part),
                 "central_delta_vs_full_inr":round(mean([x['central_contribution_inr']-full_by_key[x['record_id']]['central_contribution_inr'] for x in part]),4)}
        for scenario in sorted(set(x['scenario_type'] for x in rows)):
            part=[x for x in rows if x['scenario_type']==scenario]
            entry['by_scenario'][scenario]={"n":len(part),"primary_changed_vs_full":sum(x['winning_agent']!=full_by_key[x['record_id']]['winning_agent'] for x in part),
                 "central_delta_vs_full_inr":round(mean([x['central_contribution_inr']-full_by_key[x['record_id']]['central_contribution_inr'] for x in part]),4)}
        out['configs'][name]=entry
    return out


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--project',type=Path,required=True)
    p.add_argument('--dataset-zip',type=Path,required=True)
    p.add_argument('--phase3-csv',type=Path,required=True)
    p.add_argument('--phase4-csv',type=Path,required=True)
    p.add_argument('--worlds',type=Path,required=True)
    p.add_argument('--out-dir',type=Path,required=True)
    p.add_argument('--config-start',type=int,default=0)
    p.add_argument('--config-end',type=int,default=None)
    p.add_argument('--batch-only',action='store_true')
    p.add_argument('--record-limit',type=int,default=None,help='Debugging only; never use for manuscript full-run results')
    args=p.parse_args()
    project=args.project.resolve()
    sys.path[:0]=[str(project/'src'),str(project/'experiments'/'ieee_resubmission'),str(project/'phase4_reference'/'code')]
    from ablation_execution.feature_flags import ACOSFeatureFlags,use_feature_flags
    from application.acos_application_service import ACOSApplicationService
    from negotiation.score_calculator import ScoreCalculator
    from negotiation.conflict_detector import ConflictDetector
    from models.commerce_decision import CommerceDecision
    import baseline_comparison as baseline
    from outcome_model import load_worlds,simulate
    records,split_by_id,dataset_sha=load_dataset(args.dataset_zip)
    if args.record_limit is not None:
        assert 1 <= args.record_limit <= 1200
        records=records[:args.record_limit]
    worlds=load_worlds(json.loads(args.worlds.read_text()))
    frozen={x['record_id']:x for x in csv.DictReader(args.phase3_csv.open(encoding='utf-8-sig')) if x['policy']=='ACOS'}
    assert len(frozen)==1200
    phase4={}
    with args.phase4_csv.open(encoding='utf-8-sig') as fp:
        for x in csv.DictReader(fp):
            if x['policy'] in {'ACOS','NoAction'}:
                phase4[(x['record_id'],x['world'],x['policy'])]=float(x['contribution_inr'])
    assert len(phase4)==1200*len(worlds)*2
    noaction={(rid,wn):val for (rid,wn,pol),val in phase4.items() if pol=='NoAction'}
    all_configs=configurations()
    configs=all_configs[args.config_start:args.config_end]
    assert configs and 0 <= args.config_start < len(all_configs)
    output=[]
    detector=ConflictDetector()
    for idx,cfg in enumerate(configs,1):
        flags=ACOSFeatureFlags(**({cfg['disabled']:False} if cfg['disabled'] else {}))
        service=ACOSApplicationService()
        wrapper=service.decision_manager._mocra.score_calculator
        wrapper.base_score_calculator=ScoreCalculator(*cfg['weights'])
        with use_feature_flags(flags):
            for src in records:
                rid=src['record_id']
                result=service.run_safely(baseline.state_for_row(src))
                if not result.successful:
                    raise AssertionError(f"{cfg['name']} {rid}: {result.errors}")
                items=get_plan_items(result)
                conf,duplicates=plan_validation(items,detector,CommerceDecision)
                if conf or duplicates:raise AssertionError(f"Non-executable plan {cfg['name']} {rid}: {conf},{duplicates}")
                winner=(result.mocra_result.winning_decision if result.mocra_result else
                        service.decision_manager._latest_fallback_result.winning_decision)
                ranking=(result.mocra_result.ranking if result.mocra_result else [])
                winning_score_info=(ranking[0]['score_details'] if ranking else {})
                plan=serialized_plan(items)
                if cfg['name']=='FullACOS':
                    fr=frozen[rid]
                    if plan!=fr['plan_actions'] or winner.agent_id!=fr['selected_agent']:
                        raise AssertionError(f"Phase3 mismatch {rid}: {plan}, {winner.agent_id}")
                data={"configuration":cfg['name'],"category":cfg['category'],"record_id":rid,
                      "split":split_by_id[rid],"scenario_type":src['scenario_type'],
                      "weights":"/".join(str(x) for x in cfg['weights']),
                      "failed":0,"winning_agent":winner.agent_id,"winning_operation":winner.business_action.operation,
                      "winning_score":round(float(result.mocra_result.winning_score),6) if result.mocra_result else None,
                      "winning_knowledge_modifier":round(float(winning_score_info.get('knowledge_modifier',0)),6),
                      "has_conflict":int(any(x.conflict_type in {'SOFT_CONFLICT','HARD_CONFLICT'} for x in result.conflicts)),
                      "negotiated":int(result.negotiation_result is not None),
                      "plan_size":len(items),"plan_conflict_count":conf,"duplicate_domains":duplicates,
                      "plan":plan}
                for world in worlds:
                    val=simulate(src,[x['business_action'] for x in items],world)['contribution_inr']
                    data[f'{world.name}_contribution_inr']=round(val,6)
                    if cfg['name']=='FullACOS':
                        expected=phase4[(rid,world.name,'ACOS')]
                        if abs(val-expected)>1.1e-6:
                            raise AssertionError(f"Phase4 mismatch {rid}/{world.name}: {val} / {expected}")
                output.append(data)
        print(f"[{idx}/{len(configs)}] {cfg['name']} ({len(records)} records)",flush=True)
    args.out_dir.mkdir(parents=True,exist_ok=True)
    if args.batch_only:
        dest=args.out_dir/f'phase5_chunk_{args.config_start:02d}_{args.config_end if args.config_end is not None else len(all_configs):02d}.csv'
        with dest.open('w',newline='',encoding='utf-8') as fp:
            w=csv.DictWriter(fp,fieldnames=list(output[0]));w.writeheader();w.writerows(output)
        print(f'WROTE {dest} with {len(output)} records',flush=True)
        return
    full={x['record_id']:x for x in output if x['configuration']=='FullACOS'}
    report=summarize(output,configs,worlds,full,noaction,dataset_sha)
    with (args.out_dir/'phase5_record_level.csv').open('w',newline='',encoding='utf-8') as fp:
        w=csv.DictWriter(fp,fieldnames=list(output[0]));w.writeheader();w.writerows(output)
    (args.out_dir/'phase5_summary.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    manifest={"version":PHASE5_VERSION,"dataset_sha256":dataset_sha,
              "configurations":configs,"source_policy_frozen_phase3_sha256":hashlib.sha256(args.phase3_csv.read_bytes()).hexdigest(),
              "source_phase4_outputs_sha256":hashlib.sha256(args.phase4_csv.read_bytes()).hexdigest(),
              "source_world_assumptions_sha256":hashlib.sha256(args.worlds.read_bytes()).hexdigest(),
              "note":"This script and the run do not update or deploy any ACOS decision actions."}
    (args.out_dir/'phase5_manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(json.dumps({k:{"primary_changed":v['primary_agent_changed_vs_full'],
                        "plan_changed":v['plan_changed_vs_full'],
                        "central_delta_vs_full":v['mean_delta_vs_full_by_world_inr']['central']}
                      for k,v in report['configs'].items()},indent=2),flush=True)


if __name__=='__main__':main()
