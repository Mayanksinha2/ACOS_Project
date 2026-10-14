"""Phase 6: prospective-order simulated feedback -> existing SQLite store -> KnowledgeAdvisor.

This is NOT a field trial or causal evaluation. ACOS-SCDB and all intervention
outcomes are synthetic. Split IDs are never used to update knowledge on
validation/test; trained KB is frozen for held-out evaluation.
"""
from __future__ import annotations
import argparse, csv, hashlib, io, json, math, random, statistics, sys, tempfile, zipfile
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'phase4_reference'/'code'), str(HERE.parent)]

from application.acos_application_service import ACOSApplicationService
from knowledge.knowledge_base import KnowledgeBase
from knowledge.knowledge_advisor import KnowledgeAdvisor
from acos_ui.learning_store import PersistentLearningStore
from acos_ui.learning_knowledge_sync import LearningKnowledgeSynchronizer
from acos_ui.outcome_models import OutcomeEvaluation, OutcomeMetrics
from outcome_model import load_worlds, simulate
from baseline_comparison import state_for_row

TRAIN_WORLDS = ('central', 'responsive')
SEEDS = (11, 37, 79)
FEEDBACK_EVERY = 30


def load_split_data(path: Path):
    with zipfile.ZipFile(path) as z:
        raw = z.read(next(n for n in z.namelist() if n.endswith('/acos_scdb_v1_1_1200.csv')))
        records = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        splits = {}
        for name, expected in [('train',840),('validation',180),('test',180)]:
            rows=list(csv.DictReader(io.StringIO(z.read(next(n for n in z.namelist() if n.endswith(f'/acos_scdb_v1_1_{name}.csv'))).decode('utf-8-sig'))))
            assert len(rows)==expected
            for row in rows:
                assert row['record_id'] not in splits
                splits[row['record_id']]=name
    assert len(records)==1200 and len(splits)==1200
    return records, splits, hashlib.sha256(raw).hexdigest()


def make_service(storage_path: Path):
    kb=KnowledgeBase(storage_path=str(storage_path),auto_load=False,auto_save=True)
    service=ACOSApplicationService()
    # Replacement is deliberately explicit: no original project's historical
    # knowledge entries may influence either arm of this experiment.
    service.decision_manager._mocra.score_calculator.knowledge_advisor = KnowledgeAdvisor(
        knowledge_base=kb,minimum_confidence=0.40,maximum_adjustment=0.30)
    return service,kb


def evaluate(row,service,worlds):
    result=service.run_safely(state_for_row(row))
    assert result.successful and result.mocra_result is not None, (row['record_id'],result.errors)
    items=result.final_decision['coordinated_actions']
    actions=[x['business_action'] for x in items]
    scores=result.mocra_result.ranking[0]['score_details']
    outputs={world.name:simulate(row,actions,world) for world in worlds}
    return {
        'winner': result.mocra_result.winning_decision.agent_id,
        'winner_operation':result.mocra_result.winning_decision.business_action.operation,
        'executed_operation':items[0]['business_action'].operation,
        'primary_source':items[0]['source'],
        'plan':'|'.join(f"{x['agent_id']}:{x['business_action'].action_type}:{x['business_action'].operation}" for x in items),
        'plan_size':len(items),
        'modifier':float(scores.get('knowledge_modifier',1.0)),
        'knowledge_applied':bool(scores.get('knowledge_applied',False)),
        'outcomes':outputs,
        'negotiated':int(result.negotiation_result is not None),
    }


def feedback_reward(with_action,no_action):
    # Bounded, unitless reward derived ONLY from hypothetical contribution;
    # no access to MOCRA confidence, risk or agent-priority values.
    delta=with_action['contribution_inr']-no_action['contribution_inr']
    denom=max(1000.0,abs(no_action['contribution_inr']))
    return round(max(-1.0,min(1.0,delta/denom)),6)


def record_feedback(store,row,decision,noaction,world,ordinal,training_arm):
    output=decision['outcomes'][world.name]
    reward=feedback_reward(output,noaction)
    before=OutcomeMetrics(revenue=noaction['revenue_inr'],profit=noaction['contribution_inr'],
        conversion_rate=0.0,inventory_health=0.5,customer_satisfaction=0.5)
    after=OutcomeMetrics(revenue=output['revenue_inr'],profit=output['contribution_inr'],
        conversion_rate=0.0,inventory_health=0.5,customer_satisfaction=0.5)
    ev=OutcomeEvaluation(
        evaluation_id=f'{training_arm}-{ordinal:04d}',run_id=f'SIM-{training_arm}-{ordinal:04d}',
        experiment_id='PHASE6_SIMULATED_FEEDBACK',product_id=row['product_id'],
        winning_agent=decision['winner'],decision_type=('NEGOTIATED' if decision['negotiated'] else 'MOCRA'),
        primary_operation=decision['executed_operation'],primary_value=0.0,primary_unit='PERCENT',
        reward=reward,classification=('SUCCESS' if reward >=0.05 else 'FAILURE' if reward <=-0.05 else 'NEUTRAL'),
        successful=reward>=0.05,before=before,after=after,metric_changes=(),
        notes='HYPOTHETICAL ON-POLICY SIMULATOR FEEDBACK; NOT OBSERVED OUTCOME',
        evaluated_at=f'2026-01-01T00:{(ordinal//60)%60:02d}:{ordinal%60:02d}+00:00',
        run_snapshot={'record_id':row['record_id'],'simulator_world':world.name,'source':'ACOS-SCDB v1.1 synthetic'},
    )
    store.save(ev)
    return reward


def frozen_baseline(records,worlds,root):
    service,_=make_service(root/'frozen_knowledge.json')
    return {r['record_id']:evaluate(r,service,worlds) for r in records}


def run_arm(records,splits,worlds,baseline,noaction,out_dir,train_world_name,seed,repeat=False):
    world=next(x for x in worlds if x.name==train_world_name)
    arm=f'{train_world_name}_seed{seed}'
    arm_dir=out_dir/('repeat_'+arm if repeat else arm)
    arm_dir.mkdir(parents=True,exist_ok=True)
    service,kb=make_service(arm_dir/'learned_knowledge.json')
    store=PersistentLearningStore(arm_dir/'simulated_feedback.sqlite')
    sync=LearningKnowledgeSynchronizer(store,kb)
    training=[r for r in records if splits[r['record_id']]=='train']
    random.Random(seed).shuffle(training)
    test=[r for r in records if splits[r['record_id']] in {'validation','test'}]
    output=[]
    steps=[]
    for ordinal,row in enumerate(training,1):
        decision=evaluate(row,service,worlds)
        base=baseline[row['record_id']]
        rid=row['record_id']
        own=decision['outcomes'][train_world_name]
        prev=noaction[(rid,train_world_name)]
        reward=record_feedback(store,row,decision,prev,world,ordinal,arm)
        output.append(dict(arm=arm,ordinal=ordinal,split='train',record_id=rid,scenario=row['scenario_type'],
            winner=decision['winner'],winner_control=base['winner'],
            plan_changed=int(decision['plan']!=base['plan']),
            winning_score_modifier=decision['modifier'],knowledge_applied=int(decision['knowledge_applied']),
            reward=reward,delta_vs_noaction=own['contribution_inr']-prev['contribution_inr'],
            delta_vs_control=own['contribution_inr']-base['outcomes'][train_world_name]['contribution_inr'],
            trained_world=train_world_name,evaluation_world=train_world_name))
        if ordinal%FEEDBACK_EVERY==0 or ordinal==len(training):
            n=sync.synchronize()
            steps.append(dict(arm=arm,seen_train=ordinal,cumulative_knowledge_entries=len(kb.get_all(active_only=True)),
                synced_candidates=len(n),feedback_records=store.summary()['total'],
                last_training_reward=reward))
    assert store.summary()['total']==840
    # Evaluation after training is frozen: NO save/synchronize called on val/test.
    for row in test:
        rid=row['record_id']
        decision=evaluate(row,service,worlds)
        base=baseline[rid]
        for test_world in worlds:
            name=test_world.name
            old=noaction[(rid,name)]
            output.append(dict(arm=arm,ordinal=0,split=splits[rid],record_id=rid,scenario=row['scenario_type'],
                winner=decision['winner'],winner_control=base['winner'],
                plan_changed=int(decision['plan']!=base['plan']),
                winning_score_modifier=decision['modifier'],knowledge_applied=int(decision['knowledge_applied']),
                reward='',delta_vs_noaction=decision['outcomes'][name]['contribution_inr']-old['contribution_inr'],
                delta_vs_control=decision['outcomes'][name]['contribution_inr']-base['outcomes'][name]['contribution_inr'],
                trained_world=train_world_name,evaluation_world=name))
    assert store.summary()['total']==840
    # Do not expose random/timestamped KB bytes as deterministic experiment output.
    entries=Counter((e.knowledge_type,e.target) for e in kb.get_all(active_only=True))
    diag=dict(arm=arm,train_records=840,validation_records=180,test_records=180,
        feedback_records=store.summary()['total'],knowledge_entries=len(kb.get_all(active_only=True)),
        knowledge_types={f'{k}:{v}':n for (k,v),n in sorted(entries.items())},
        train_changes=sum(r['plan_changed'] for r in output if r['split']=='train'),
        heldout_changes=sum(r['plan_changed'] for r in output if r['split'] in {'validation','test'} and r['evaluation_world']=='central'),
        train_feedback_reward_mean=statistics.fmean(r['reward'] for r in output if r['split']=='train'),
        phases='chronological simulated TRAIN feedback only; then frozen validation/test',
        sync_intervals=len(steps))
    return output,steps,diag


def save_csv(path,rows):
    assert rows
    with path.open('w',newline='',encoding='utf-8') as fp:
        writer=csv.DictWriter(fp,fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)


def summarize(rows,diagnostics,dataset_sha,worlds):
    report=dict(protocol='SIMULATED_CHRONOLOGICAL_FEEDBACK_NOT_OBSERVED',dataset_sha256=dataset_sha,
        training_worlds=list(TRAIN_WORLDS),seeds=list(SEEDS),train_records=840,validation_records=180,test_records=180,
        learning_only_on_train=True,eval_worlds=[w.name for w in worlds],
        diagnostics=diagnostics,paired_comparisons={},
        caveats=['No genuine intervention outcomes; results depend on the same hypothetical response models as Phase 4.',
        'Train/validation/test splits are synthetically sampled, not actual temporal business periods.',
        'Existing synchronizer repeatedly reinforces aggregate evidence; confidence may overstate independent support.',
        'Feedback is on-policy only; selection bias and lack of exploration limit learning claims.',
        'This study does not retrain Pricing/Inventory/Marketing specialists, only knowledge-guided MOCRA rankings.'])
    keyed=defaultdict(list)
    for r in rows:
        if r['split']!='train':keyed[(r['arm'],r['split'],r['evaluation_world'])].append(r)
    for (arm,split,world),g in sorted(keyed.items()):
        diffs=[float(x['delta_vs_control']) for x in g]
        report['paired_comparisons'][f'{arm}|{split}|{world}']={
            'n':len(g),'plan_changed':sum(x['plan_changed'] for x in g),
            'mean_delta_learned_minus_frozen_inr':round(statistics.fmean(diffs),4),
            'median_delta_inr':round(statistics.median(diffs),4),
            'positive_cases':sum(d>1e-6 for d in diffs),
            'negative_cases':sum(d< -1e-6 for d in diffs)}
    return report


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--dataset-zip',type=Path,required=True)
    parser.add_argument('--worlds',type=Path,default=ROOT/'phase4_reference/configs/worlds.json')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--quick',action='store_true',help='One arm only; smoke test; not manuscript result')
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    records,splits,dsha=load_split_data(args.dataset_zip)
    worlds=load_worlds(json.loads(args.worlds.read_text()))
    frozen=frozen_baseline(records,worlds,args.output)
    noaction={(r['record_id'],w.name):simulate(r,[],w) for r in records for w in worlds}
    allrows=[];allsteps=[];diags=[]
    arms=[('central',11)] if args.quick else [(world,seed) for world in TRAIN_WORLDS for seed in SEEDS]
    for w,seed in arms:
        rows,steps,diag=run_arm(records,splits,worlds,frozen,noaction,args.output,w,seed)
        allrows.extend(rows);allsteps.extend(steps);diags.append(diag)
        print('ARM',w,seed,'heldout_plan_changes',diag['heldout_changes'],'entries',diag['knowledge_entries'],flush=True)
    save_csv(args.output/'learning_record_level.csv',allrows)
    save_csv(args.output/'learning_checkpoints.csv',allsteps)
    report=summarize(allrows,diags,dsha,worlds)
    (args.output/'learning_summary.json').write_text(json.dumps(report,indent=2,sort_keys=True),encoding='utf-8')
    print(json.dumps({'arms':len(diags),'comparisons':{k:v['mean_delta_learned_minus_frozen_inr'] for k,v in report['paired_comparisons'].items() if '|test|central' in k}},indent=2))


if __name__=='__main__':main()
