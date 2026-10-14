"""ACOS Phase 6 robustness/failure characterization; entirely local and non-production."""
from __future__ import annotations
import argparse, csv, hashlib, io, json, math, platform, statistics, sys, time, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE=Path(__file__).resolve();ROOT=HERE.parents[2]
sys.path[:0]=[str(ROOT/'src'),str(HERE.parent)]
from application.acos_application_service import ACOSApplicationService
from knowledge.knowledge_base import KnowledgeBase
from knowledge.knowledge_advisor import KnowledgeAdvisor
from baseline_comparison import state_for_row
from models.business_state import BusinessState
from models.acos_run_result import ACOSRunResult


def service_with_empty_knowledge(path:Path):
    svc=ACOSApplicationService()
    kb=KnowledgeBase(storage_path=str(path),auto_load=False,auto_save=False)
    svc.decision_manager._mocra.score_calculator.knowledge_advisor=KnowledgeAdvisor(kb)
    return svc

def load_records(path):
    with zipfile.ZipFile(path) as z:
        raw=z.read(next(k for k in z.namelist() if k.endswith('/acos_scdb_v1_1_1200.csv')))
        return list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))

def signature(result):
    assert result.successful
    return (result.mocra_result.winning_decision.agent_id,
            '|'.join(f"{x['agent_id']}:{x['business_action'].action_type}:{x['business_action'].operation}" for x in result.final_decision['coordinated_actions']))

def percentile(vals,p):
    a=sorted(vals)
    return a[round((len(a)-1)*p)]

def throughput(records,out):
    state_cache=[state_for_row(row) for row in records]
    times=[]
    results=[]
    for n in (100,500,1200):
        svc=service_with_empty_knowledge(out/f'profile_{n}.json')
        for st in state_cache[:10]:svc.run_safely(st)
        durations=[];start=time.perf_counter()
        for st in state_cache[:n]:
            s=time.perf_counter_ns();result=svc.run_safely(st)
            assert result.successful,(n,result.errors)
            durations.append((time.perf_counter_ns()-s)/1e6)
        wall=time.perf_counter()-start
        results.append(dict(requests=n,failures=0,wall_seconds=round(wall,6),
            throughput_per_second=round(n/wall,2),mean_milliseconds=round(statistics.fmean(durations),5),
            p50_milliseconds=round(statistics.median(durations),5),
            p95_milliseconds=round(percentile(durations,0.95),5),
            max_milliseconds=round(max(durations),5)))
    # A concurrency validation with separate instances per worker (shared
    # DecisionManager instances are NOT assumed thread-safe).
    expected={r['record_id']:signature(service_with_empty_knowledge(out/'expected.json').run_safely(state_cache[i]))
              for i,r in enumerate(records[:40])}
    def job(item):
        i,r=item
        svc=service_with_empty_knowledge(out/f'worker_{i}.json')
        return r['record_id'],signature(svc.run_safely(state_cache[i]))
    with ThreadPoolExecutor(max_workers=4) as pool:
        actual=dict(pool.map(job,list(enumerate(records[:40]))))
    return results,dict(workers=4,cases=40,identical_outputs=(expected==actual),
        note='One isolated service instance per task; NOT evidence shared-service thread safety')

class FailingAgent:
    name='InjectedFailingAgent'
    def observe(self,state):raise RuntimeError('injected failure for research test')
    def analyze(self):pass
    def generate_decision(self):return None


def test_faults(records,out):
    typical=state_for_row(records[0]);results=[]
    def inspect(name,thunk,expect='failed'):
        try:
            r=thunk()
            if not isinstance(r,ACOSRunResult):
                status='NON_RESULT';errors=[];success=False
            else:
                status=r.status;errors=r.errors;success=r.successful
            observed=dict(test=name,response='RESULT',status=status,successful=success,
                          error_types=';'.join(e[:80] for e in errors))
        except Exception as exc:
            observed=dict(test=name,response='RAISED',status=type(exc).__name__,successful=False,
                          error_types=str(exc)[:100])
        results.append(observed)
    svc=service_with_empty_knowledge(out/'fault.json')
    inspect('null_state',lambda:svc.run_safely(None))
    inspect('non_state_string',lambda:svc.run_safely('not a business state'))
    malformed=state_for_row(records[0]);del malformed.metrics['inventory']
    inspect('missing_required_inventory',lambda:svc.run_safely(malformed))
    negative=state_for_row(records[0]);negative.metrics['inventory']=-5
    inspect('negative_inventory_direct_state',lambda:svc.run_safely(negative))
    nan=state_for_row(records[0]);nan.market['demand']=float('nan')
    inspect('nonfinite_demand_direct_state',lambda:svc.run_safely(nan))
    partial=service_with_empty_knowledge(out/'fault_partial.json')
    partial.agents.append(FailingAgent())
    inspect('one_failing_agent',lambda:partial.run_safely(typical))
    allbad=service_with_empty_knowledge(out/'fault_all.json')
    allbad.agents=[FailingAgent()]
    inspect('all_agents_failing',lambda:allbad.run_safely(typical))
    allbad.agents=service_with_empty_knowledge(out/'fault_reset.json').agents
    inspect('recovery_after_failed_cycle',lambda:allbad.run_safely(typical))
    corrupt=out/'corrupted_knowledge.json';corrupt.write_text('{not-json')
    try:
        kb=KnowledgeBase(storage_path=str(corrupt),auto_load=True,auto_save=False)
        results.append(dict(test='corrupt_knowledge_load',response='RESULT',status='LOADED',
                            successful=False,error_types=f'entries={len(kb)}'))
    except Exception as exc:
        results.append(dict(test='corrupt_knowledge_load',response='RAISED',status=type(exc).__name__,
                            successful=False,error_types=str(exc)[:100]))
    return results

def main():
    p=argparse.ArgumentParser();p.add_argument('--dataset-zip',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    data=load_records(args.dataset_zip)
    faults=test_faults(data,args.output)
    with (args.output/'fault_injection.csv').open('w',newline='') as fp:
        writer=csv.DictWriter(fp,fieldnames=list(faults[0]));writer.writeheader();writer.writerows(faults)
    timings,concurrency=throughput(data,args.output)
    obj=dict(environment=dict(python=platform.python_version(),system=platform.platform(),processor=platform.processor()),
        methodology='Local single-process Python wall-clock timings; not cloud/network production performance',
        faults=faults,scalability=timings,isolated_concurrency=concurrency)
    (args.output/'robustness_summary.json').write_text(json.dumps(obj,indent=2))
    print(json.dumps(obj,indent=2))
if __name__=='__main__':main()
