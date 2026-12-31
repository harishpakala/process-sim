"""Time the original integrated TEP NEXUS workload in memory.

Run from selira_artifact with the existing experiment dependencies installed:
    python evaluation/timed_workload.py

Writes evaluation/timed_workload_results.json. Measures one sequential replay,
not an FR-versus-DSR runtime comparison. The comparison interval includes both
full and selective logical reference computations, as well as dependency work.
Manager timings exclude HTTP, native AAS lifting, and live GraphDB operations.
The original workload assertions remain active; run without Python -O.
"""
import json, os, time, platform, statistics
from datetime import datetime, timezone
from pathlib import Path
from importlib.metadata import version
import multi_contract_lifecycle as workload
import selira.runtime.automation_manager as am

original_submit=am.MultiContractAutomationManager.submit
original_validate=am.validate
original_compare=am.compare
active=None
rows=[]
def timed_validate(*args,**kwargs):
    start=time.perf_counter()
    try: return original_validate(*args,**kwargs)
    finally:
        if active is not None:
            active['shacl_s']+=time.perf_counter()-start
            active['shacl_calls']+=1

def timed_compare(*args,**kwargs):
    start=time.perf_counter()
    try: return original_compare(*args,**kwargs)
    finally:
        if active is not None:
            active['compare_s']+=time.perf_counter()-start
            active['compare_calls']+=1

def timed_submit(self,*args,**kwargs):
    global active
    active={'shacl_s':0.0,'shacl_calls':0,'compare_s':0.0,'compare_calls':0}
    start=time.perf_counter()
    result=original_submit(self,*args,**kwargs)
    active['manager_s']=time.perf_counter()-start
    active['other_s']=active['manager_s']-active['shacl_s']-active['compare_s']
    active['verdict']=result['verdict']
    active['logical_counts']=result['reassessment'] and {x:result['reassessment'][x] for x in ('full_evaluations','selective_evaluations','equivalent','full_fallback')}
    rows.append(active); active=None
    print('scenario',len(rows),json.dumps(rows[-1]),flush=True)
    return result

am.validate=timed_validate; am.compare=timed_compare; am.MultiContractAutomationManager.submit=timed_submit
start=time.perf_counter(); result=workload.run(); total=time.perf_counter()-start
assert result['summary']['full_evaluations']==2444 and result['summary']['selective_evaluations']==203 and result['summary']['equivalent_comparisons']==13 and result['baseline_union_triples']==30611
for row,event in zip(rows,[{'event':'original_dataset'}]+result['events'],strict=True):row['event']=event['event']
comparison=[r for r in rows if r['logical_counts'] is not None]
def summarize(rows):
    stats={}
    for key in ('manager_s','shacl_s','compare_s','other_s'):
        vals=[r[key] for r in rows]; stats[key]={'mean':statistics.mean(vals),'median':statistics.median(vals),'min':min(vals),'max':max(vals),'total':sum(vals)}
    stats['shacl_calls']=sum(r['shacl_calls'] for r in rows); stats['compare_calls']=sum(r['compare_calls'] for r in rows)
    return stats
report={'scope':'one instrumented sequential run, native RDF data, in-memory repository, manager call timings include full SHACL plus experimental cross-check, exclude HTTP and native lifting and GraphDB','execution_utc':datetime.now(timezone.utc).isoformat(),'platform':platform.platform(),'machine':platform.machine(),'processor':platform.processor(),'logical_cpus':os.cpu_count(),'python':platform.python_version(),'packages':{p:version(p) for p in ['rdflib','pyshacl','lark']},'full_run_s':total,'workload_summary':result['summary'],'baseline_union_triples':result['baseline_union_triples'],'comparison_scenarios':summarize(comparison),'all_scenarios':summarize(rows),'events':rows,'input_sha256':result['input_sha256']}
Path(__file__).with_name('timed_workload_results.json').write_text(json.dumps(report,indent=2))
print('FINAL',json.dumps(report,indent=2),flush=True)
