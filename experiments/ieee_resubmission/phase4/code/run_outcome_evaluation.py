"""Reproducible paired *hypothetical* outcome comparison; never deploys actions.

Uses Phase-3's exact specialist proposals, baseline selection functions, and
patched ACOS negotiated action plan, then scores those complete plans under an
externally specified, assumption-based response model. Checks per-policy plan
identities against frozen Phase-3 outputs before reporting any outcome.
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

from outcome_model import simulate, load_worlds

REQUIRED = ("ACOS", "IndependentAgents", "PluralityVoting", "FixedWeightedSum",
            "RuleBased", "GreedyCompatible")
EXTRA = ("NoAction", "IndependentAgents_PricingWins")
POLICIES = REQUIRED + EXTRA


def get_policies(row, service, detector, baseline):
    from models.commerce_decision import CommerceDecision

    state = baseline.state_for_row(row)
    result = service.run_safely(state)
    if not result.successful or len(result.proposals) != 3:
        raise ValueError(f"ACOS kernel failed: {result.errors}")
    proposals = list(result.proposals)
    primary = result.mocra_result.winning_decision
    plan = [CommerceDecision(
        agent_id=item["agent_id"], goal=item["goal"],
        business_action=item["business_action"], confidence=item["confidence"],
        risk=item["risk"]
    ) for item in result.final_decision["coordinated_actions"]]
    greedy = baseline.greedy_compatible(proposals, detector)
    # Distinct *deployment assumptions* for the structurally inconsistent
    # IndependentAgents output. Neither is an actual ACOS mechanism.
    # PricingWins moves price proposals from PricingAgent after MarketingAgent.
    pricing_wins_order = ([p for p in proposals if p.agent_id != "PricingAgent"]
                          + [p for p in proposals if p.agent_id == "PricingAgent"])
    return {
        "ACOS": plan,
        "IndependentAgents": proposals,
        "PluralityVoting": [baseline.choose_plurality(proposals)],
        "FixedWeightedSum": [baseline.choose_fixed_weighted(proposals)],
        "RuleBased": [baseline.choose_rule_based(proposals, state)],
        "GreedyCompatible": greedy,
        "NoAction": [],
        "IndependentAgents_PricingWins": pricing_wins_order,
    }, result


def verify_phase3(record, policy, plan, detector, phase3):
    conflict_count, dup, cover = phase3.assess_plan(plan, detector)
    saved = record
    checks = {
        "plan_size": len(plan),
        "represented_agents": cover,
        "conflicting_pairs": conflict_count,
        "duplicate_target_action_domains": dup,
        "plan_actions": "|".join(f"{p.agent_id}:{p.business_action.action_type}:{p.business_action.operation}" for p in plan),
    }
    for key, current in checks.items():
        expected = int(saved[key]) if key != "plan_actions" else saved[key]
        if current != expected:
            raise ValueError(f"Phase-3 policy mismatch {saved['record_id']}/{policy}/{key}: {current!r} != {expected!r}")


def pctile(data, p):
    sorted_values = sorted(data)
    index = p*(len(sorted_values)-1)
    low = math.floor(index)
    high = math.ceil(index)
    return sorted_values[low]*(high-index)+sorted_values[high]*(index-low) if high != low else sorted_values[low]


def paired_bootstrap(scenario_diffs, *, seed, reps):
    """Within-scenario paired resampling retains 150/150 regime balance."""
    rng = random.Random(seed)
    blocks = defaultdict(list)
    for scenario, diff in scenario_diffs:
        blocks[scenario].append(diff)
    expected = sum(map(len,blocks.values()))
    resampled_means = []
    for _ in range(reps):
        total = 0.0
        for block in blocks.values():
            total += sum(block[rng.randrange(len(block))] for _ in block)
        resampled_means.append(total/expected)
    return [round(pctile(resampled_means, .025), 4), round(pctile(resampled_means,.975), 4)]


def summary(rows, config, *, dataset_sha, code_sha, phase3_sha):
    by_world = defaultdict(lambda: defaultdict(list))
    by_scenario = defaultdict(lambda: defaultdict(list))
    by_record = defaultdict(dict)
    for item in rows:
        world, policy = item["world"], item["policy"]
        by_world[world][policy].append(item)
        by_scenario[(world,item["scenario_type"])][policy].append(item)
        by_record[(world,item["record_id"])][policy] = item

    report = {
        "classification":"COUNTERFACTUAL_SIMULATION_ONLY_NOT_OBSERVED_NOT_CAUSAL",
        "dataset_sha256":dataset_sha,
        "phase3_output_sha256":phase3_sha,
        "simulator_code_sha256":code_sha,
        "config_sha256": hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest(),
        "n_source_records":1200,
        "worlds":{},
        "scenario_slices":{},
        "split_slices":{},
        "warnings": [
            "Profit/revenue results derive entirely from chosen response equations and elasticities, not observed downstream interventions.",
            "No causal claim, promotion lift claim, or validated inventory-operation benefit is justified.",
            "Paired bootstrap CIs condition on the synthetic dataset and fixed world; structural model uncertainty is not captured by these CIs.",
            "Selected actions are dependent on ACOS-generated proposals across all policies; validation is not independent of the policy construction.",
            "In the original uncoordinated policy, duplicate price actions make execution ambiguous; its economic score is conditional on last-writer-wins.",
            "The source generator is synthetic; even stable rankings across these assumptions do not prove external validity."
        ],
    }
    for world in [x["name"] for x in config["worlds"]]:
        report["worlds"][world] = {"policies":{},"paired_acos_differences":{}}
        data = by_world[world]
        baseline_no = {x["record_id"]:x for x in data["NoAction"]}
        for policy in POLICIES:
            part = data[policy]
            assert len(part)==1200, (world,policy,len(part))
            profit = [float(x["contribution_inr"]) for x in part]
            delta = [float(x["contribution_inr"])-float(baseline_no[x["record_id"]]["contribution_inr"]) for x in part]
            report["worlds"][world]["policies"][policy] = {
                "n":len(part),
                "mean_simulated_contribution_inr":round(statistics.fmean(profit),4),
                "median_simulated_contribution_inr":round(statistics.median(profit),4),
                "mean_delta_vs_noaction_inr":round(statistics.fmean(delta),4),
                "share_positive_delta_vs_noaction":round(sum(x>0 for x in delta)/len(delta),4),
                "mean_retail_units":round(statistics.fmean(float(x["retail_units"]) for x in part),4),
                "mean_unmet_units":round(statistics.fmean(float(x["unmet_units"]) for x in part),4),
                "mean_ending_inventory":round(statistics.fmean(float(x["ending_inventory"]) for x in part),4),
                "mean_clearance_units":round(statistics.fmean(float(x["clearance_units"]) for x in part),4),
                "mean_incremental_ad_spend":round(statistics.fmean(float(x["incremental_ad_cost_inr"]) for x in part),4),
                "negative_unit_margin_share":round(sum(float(x["effective_price_inr"])<float(x["unit_cost_inr"]) for x in part)/len(part),4),
            }
        for policy in POLICIES:
            if policy=="ACOS":continue
            scenario_pairs = [(by_record[(world,rid)]["ACOS"]["scenario_type"],
                               float(by_record[(world,rid)]["ACOS"]["contribution_inr"])-float(by_record[(world,rid)][policy]["contribution_inr"]))
                      for rid in sorted({item["record_id"] for item in data["ACOS"]})]
            paired = [diff for _,diff in scenario_pairs]
            report["worlds"][world]["paired_acos_differences"][policy] = {
                "mean_acos_minus_policy_inr":round(statistics.fmean(paired),4),
                "bootstrap_95_ci_inr":paired_bootstrap(scenario_pairs,seed=config["statistical_intervals"]["seed"],
                                                       reps=config["statistical_intervals"]["replicates"]),
                "share_acos_higher":round(sum(x>1e-6 for x in paired)/len(paired),4),
                "share_equal":round(sum(abs(x)<=1e-6 for x in paired)/len(paired),4),
                "share_acos_lower":round(sum(x < -1e-6 for x in paired)/len(paired),4),
            }
        report["scenario_slices"][world] = {}
        report["split_slices"][world] = {}
        for split in ("train", "validation", "test"):
            split_parts = {policy:[item for item in data[policy] if item["split"]==split] for policy in POLICIES}
            baselines = {item["record_id"]:item for item in split_parts["NoAction"]}
            report["split_slices"][world][split] = {
                policy:{"n":len(part),"mean_delta_vs_noaction_inr":round(statistics.fmean(
                    float(item["contribution_inr"])-float(baselines[item["record_id"]]["contribution_inr"]) for item in part),4)}
                for policy,part in split_parts.items()
            }
        for (w,scenario), by_pol in by_scenario.items():
            if w != world:continue
            base = {x["record_id"]:x for x in by_pol["NoAction"]}
            report["scenario_slices"][world][scenario] = {
                pol: {
                    "n":len(part),
                    "mean_delta_vs_noaction_inr":round(statistics.fmean(
                        float(x["contribution_inr"])-float(base[x["record_id"]]["contribution_inr"]) for x in part),4)
                } for pol,part in by_pol.items()
            }
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project",type=Path,required=True)
    p.add_argument("--dataset-zip",type=Path,required=True)
    p.add_argument("--phase3-csv",type=Path,required=True)
    p.add_argument("--worlds",type=Path,default=Path(__file__).resolve().parents[1]/"configs"/"worlds.json")
    p.add_argument("--out-dir",type=Path,required=True)
    args=p.parse_args()
    cfg=json.loads(args.worlds.read_text())
    worlds=load_worlds(cfg)
    sys.path.insert(0,str(args.project/"src"))
    sys.path.insert(0,str(args.project/"experiments"/"ieee_resubmission"))
    import baseline_comparison as old
    from application.acos_application_service import ACOSApplicationService
    from negotiation.conflict_detector import ConflictDetector

    with zipfile.ZipFile(args.dataset_zip) as archive:
        member = next(n for n in archive.namelist() if n.endswith("/acos_scdb_v1_1_1200.csv"))
        raw=archive.read(member)
    source=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    if len(source)!=1200 or len(set(x["record_id"] for x in source))!=1200:
        raise ValueError("Full 1,200 record dataset required")
    split_by_id={}
    with zipfile.ZipFile(args.dataset_zip) as archive:
        for label, expected in (("train",840),("validation",180),("test",180)):
            member=next(n for n in archive.namelist() if n.endswith(f"/acos_scdb_v1_1_{label}.csv"))
            part=list(csv.DictReader(io.StringIO(archive.read(member).decode("utf-8-sig"))))
            if len(part)!=expected:
                raise ValueError(f"Unexpected {label} split size {len(part)}")
            for item in part:
                rid=item["record_id"]
                if rid in split_by_id:raise ValueError(f"Overlapping split: {rid}")
                split_by_id[rid]=label
    if set(split_by_id) != {x["record_id"] for x in source}:
        raise ValueError("Dataset split not complete")
    # Guard against accidently evaluating a different code snapshot or Phase-3
    # policy implementations. Every original policy's actions must match.
    raw_phase3=args.phase3_csv.read_bytes()
    frozen={(x["record_id"],x["policy"]):x for x in csv.DictReader(io.StringIO(raw_phase3.decode("utf-8-sig")))}
    if len(frozen)!=7200:raise ValueError("Frozen Phase-3 output must include all 7,200 rows")
    service=ACOSApplicationService()
    detector=ConflictDetector()
    data=[]
    for idx,row in enumerate(source,1):
        plans,result=get_policies(row,service,detector,old)
        for policy in REQUIRED:
            verify_phase3(frozen[(row["record_id"],policy)],policy,plans[policy],detector,old)
        for world in worlds:
            for policy in POLICIES:
                outcome=simulate(row,plans[policy],world)
                if any(not math.isfinite(v) for v in outcome.values()):
                    raise RuntimeError("Non-finite simulated result")
                data.append({
                    "record_id":row["record_id"],
                    "scenario_type":row["scenario_type"],
                    "world":world.name,
                    "policy":policy,
                    "split":split_by_id[row["record_id"]],
                    "unit_cost_inr":row["unit_cost_inr"],
                    "source_record_sales":row["sales"],
                    "source_inventory_units":row["inventory_units"],
                    "source_realized_price_inr":row["realized_selling_price_inr"],
                    "original_structural_problem": frozen[(row["record_id"],policy)]["unresolved_problem"] if policy in REQUIRED else "",
                    **{k:round(v,6) if isinstance(v,float) else v for k,v in outcome.items()},
                })
        if idx%300==0:print(f"Evaluated {idx}/1200 source business states",flush=True)
    summary_data=summary(data,cfg,dataset_sha=hashlib.sha256(raw).hexdigest(),
                         code_sha=hashlib.sha256((Path(__file__).parent/"outcome_model.py").read_bytes()).hexdigest(),
                         phase3_sha=hashlib.sha256(raw_phase3).hexdigest())
    args.out_dir.mkdir(parents=True,exist_ok=True)
    with (args.out_dir/"row_level_counterfactual_outcomes.csv").open("w",newline="",encoding="utf-8") as fp:
        writer=csv.DictWriter(fp,fieldnames=list(data[0]))
        writer.writeheader();writer.writerows(data)
    (args.out_dir/"counterfactual_summary.json").write_text(json.dumps(summary_data,indent=2),encoding="utf-8")
    print(json.dumps({w:{p:d["mean_delta_vs_noaction_inr"] for p,d in group["policies"].items()}
                      for w,group in summary_data["worlds"].items()},indent=2))

if __name__=="__main__":
    main()
