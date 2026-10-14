"""Aggregate resumable Phase 5 runs; verify complete, unique record coverage."""
from __future__ import annotations
import argparse,csv,hashlib,io,json,sys,zipfile
from pathlib import Path
from collections import Counter
from phase5_sensitivity_ablation import configurations,load_dataset,summarize

def main():
 p=argparse.ArgumentParser()
 p.add_argument('--out-dir',type=Path,required=True)
 p.add_argument('--project',type=Path,required=True)
 p.add_argument('--dataset-zip',type=Path,required=True)
 p.add_argument('--phase3-csv',type=Path,required=True)
 p.add_argument('--phase4-csv',type=Path,required=True)
 p.add_argument('--worlds',type=Path,required=True)
 args=p.parse_args()
 sys.path.insert(0,str(args.project/'phase4_reference'/'code'))
 from outcome_model import load_worlds
 worlds=load_worlds(json.loads(args.worlds.read_text()))
 src,split_by_id,dataset_sha=load_dataset(args.dataset_zip)
 configs=configurations()
 csvpaths=sorted(args.out_dir.glob('phase5_chunk_*.csv'))
 assert len(csvpaths)==3,csvpaths
 rows=[]
 conversions={'failed':int,'has_conflict':int,'negotiated':int,'plan_size':int,
              'plan_conflict_count':int,'duplicate_domains':int,'winning_knowledge_modifier':float}
 conversions.update({f'{w.name}_contribution_inr':float for w in worlds})
 for f in csvpaths:
  with f.open(encoding='utf-8-sig') as file:
   for x in csv.DictReader(file):
    for k,c in conversions.items():x[k]=c(x[k])
    assert x['split']==split_by_id[x['record_id']]
    rows.append(x)
 assert len(rows)==len(src)*len(configs),(len(rows),len(src),len(configs))
 counter=Counter((x['configuration'],x['record_id']) for x in rows)
 assert len(counter)==len(rows) and max(counter.values())==1
 assert {x['configuration'] for x in rows}=={c['name'] for c in configs}
 full={x['record_id']:x for x in rows if x['configuration']=='FullACOS'}
 assert len(full)==1200
 noaction={}
 with args.phase4_csv.open(encoding='utf-8-sig') as file:
  for x in csv.DictReader(file):
   if x['policy']=='NoAction':noaction[(x['record_id'],x['world'])]=float(x['contribution_inr'])
 assert len(noaction)==len(src)*len(worlds)
 summary=summarize(rows,configs,worlds,full,noaction,dataset_sha)
 target=args.out_dir/'phase5_record_level.csv'
 with target.open('w',newline='',encoding='utf-8') as fp:
  writer=csv.DictWriter(fp,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
 summfile=args.out_dir/'phase5_summary.json'
 summfile.write_text(json.dumps(summary,indent=2,allow_nan=False),encoding='utf-8')
 inputs={n:hashlib.sha256(path.read_bytes()).hexdigest() for n,path in {
   'phase3_row_results':args.phase3_csv,'phase4_row_results':args.phase4_csv,
   'world_assumptions':args.worlds}.items()}
 manifest={'version':summary['methodology_version'],'dataset_sha256':dataset_sha,
           'configurations':configs,'source_sha256':inputs,
           'source_runner_sha256':hashlib.sha256((args.project/'experiments'/'ieee_resubmission'/'phase5_sensitivity_ablation.py').read_bytes()).hexdigest(),
           'output_sha256':{n:hashlib.sha256((args.out_dir/n).read_bytes()).hexdigest() for n in ('phase5_record_level.csv','phase5_summary.json')},
           'batch_files':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in csvpaths},
           'advisory':'Simulation outputs are hypotheses under specified demand models, not observed performance.'}
 (args.out_dir/'phase5_manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
 print('Validated',len(rows),'config-record rows;',len(configs),'configs')
 print('Dataset',dataset_sha)
 for k,v in summary['configs'].items():
  if v['category']=='sensitivity':continue
  print(f"{k:27} n={v['executed']} primary_changed={v['primary_agent_changed_vs_full']:4} plan_changed={v['plan_changed_vs_full']:4} mean_actions={v['mean_plan_size']:.3f} central_delta={v['mean_delta_vs_full_by_world_inr']['central']:.2f}")
 sensitivity=[(k,v) for k,v in summary['configs'].items() if v['category']=='sensitivity']
 print('Sensitivity winner-changes range:',min(x['primary_agent_changed_vs_full'] for _,x in sensitivity),max(x['primary_agent_changed_vs_full'] for _,x in sensitivity))
 print('Sensitivity central delta range:',min(x['mean_delta_vs_full_by_world_inr']['central'] for _,x in sensitivity),max(x['mean_delta_vs_full_by_world_inr']['central'] for _,x in sensitivity))

if __name__=='__main__':main()
