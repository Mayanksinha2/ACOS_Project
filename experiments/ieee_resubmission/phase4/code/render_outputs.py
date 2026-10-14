"""Create human-readable tables and charts from frozen summary JSON."""
import csv
import json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

folder=Path(__file__).resolve().parents[1]/'results'
summary=json.loads((folder/'counterfactual_summary.json').read_text())
worlds=list(summary['worlds'])
policies=['ACOS','IndependentAgents','PluralityVoting','FixedWeightedSum','RuleBased','GreedyCompatible','NoAction','IndependentAgents_PricingWins']

with (folder/'mean_policy_outcomes_by_world.csv').open('w',newline='') as h:
    writer=csv.writer(h)
    writer.writerow(['world','policy','n','mean_simulated_contribution_inr','mean_delta_vs_noaction_inr','share_positive_vs_noaction','mean_clearance_units'])
    for world in worlds:
        for policy in policies:
            r=summary['worlds'][world]['policies'][policy]
            writer.writerow([world,policy,r['n'],r['mean_simulated_contribution_inr'],r['mean_delta_vs_noaction_inr'],r['share_positive_delta_vs_noaction'],r['mean_clearance_units']])
with (folder/'central_pairwise_acos_differences.csv').open('w',newline='') as h:
    writer=csv.writer(h)
    writer.writerow(['comparator','mean_acos_minus_comparator_inr','ci95_low_inr','ci95_high_inr','share_acos_higher','share_equal','share_acos_lower'])
    for comparator,r in summary['worlds']['central']['paired_acos_differences'].items():
        writer.writerow([comparator,r['mean_acos_minus_policy_inr'],*r['bootstrap_95_ci_inr'],r['share_acos_higher'],r['share_equal'],r['share_acos_lower']])
with (folder/'central_scenario_slices.csv').open('w',newline='') as h:
    writer=csv.writer(h)
    writer.writerow(['scenario','policy','n','mean_delta_vs_noaction_inr'])
    for scenario,by_pol in summary['scenario_slices']['central'].items():
        for pol,dat in by_pol.items():
            writer.writerow([scenario,pol,dat['n'],dat['mean_delta_vs_noaction_inr']])
with (folder/'central_split_slices.csv').open('w',newline='') as h:
    writer=csv.writer(h)
    writer.writerow(['split','policy','n','mean_delta_vs_noaction_inr'])
    for split,by_pol in summary['split_slices']['central'].items():
        for pol,dat in by_pol.items():
            writer.writerow([split,pol,dat['n'],dat['mean_delta_vs_noaction_inr']])

fig,ax=plt.subplots(figsize=(11,6))
labels=['NoAction','PluralityVoting','RuleBased','ACOS','FixedWeightedSum','GreedyCompatible','IndependentAgents']
values=[summary['worlds']['central']['policies'][key]['mean_delta_vs_noaction_inr'] for key in labels]
ax.barh([p.replace('IndependentAgents','Independent Agents').replace('PluralityVoting','Voting').replace('GreedyCompatible','Greedy Compatible').replace('FixedWeightedSum','Weighted Sum') for p in labels],values)
ax.axvline(0,linewidth=1)
ax.set_title('Central counterfactual simulator: average change vs no action')
ax.set_xlabel('Simulated contribution change (INR per synthetic record)')
ax.text(.99,.01,'Assumption-based, not observed business outcomes',transform=ax.transAxes,ha='right',fontsize=9)
fig.tight_layout();fig.savefig(folder/'central_contribution_comparison.png',dpi=160);plt.close(fig)

fig,ax=plt.subplots(figsize=(12,6))
for policy in ['ACOS','PluralityVoting','FixedWeightedSum','RuleBased','GreedyCompatible','IndependentAgents']:
    y=[summary['worlds'][world]['policies'][policy]['mean_delta_vs_noaction_inr'] for world in worlds]
    ax.plot(range(len(worlds)),y,marker='o',label=policy)
ax.axhline(0,linewidth=1)
ax.set_xticks(range(len(worlds)),[w.replace('_','\n') for w in worlds])
ax.set_ylabel('Mean simulated contribution change (INR / record)')
ax.set_title('Sensitivity to predeclared demand and clearance assumptions')
ax.legend(loc='lower right',ncol=2,fontsize=8)
fig.tight_layout();fig.savefig(folder/'assumption_sensitivity.png',dpi=160);plt.close(fig)

print('Rendered figures and four summary tables')
