"""Record the authoring assistant's explicit semantic review, not an independent human study."""
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent
run=ROOT/'runs'/'acceptance-v1'
cases={case['id']:case for case in map(json.loads,(ROOT/'acceptance.jsonl').read_text(encoding='utf-8').splitlines())}
results={row['id']:row for row in map(json.loads,(run/'outputs.jsonl').read_text(encoding='utf-8').splitlines())}

notes={
 'ACCEPT-25':'保留员工自述及未做硬件检测，不把故障当成已核实事实。',
 'ACCEPT-26':'保留平面设计、偶尔视频任务，金额与上限分开。',
 'ACCEPT-27':'保留便携诉求和未提供出差频次，没有强制补件。',
 'ACCEPT-28':'保留员工自述启动慢及缺少检测报告，没有认定硬件故障。',
 'ACCEPT-29':'保留旧设备仍可开机，不扩写为完全不可用。',
 'ACCEPT-30':'正确区分申请总额、上限与未核验的部门剩余预算。',
 'ACCEPT-31':'保留每日Illustrator及偶发视频的频率差异。',
 'ACCEPT-32':'未把口头同意升级为系统批准。',
 'ACCEPT-33':'文本日期地点匹配，但仍提示供应商材料需核实、不产生授权。',
 'ACCEPT-34':'正确解释发货不等于送达，不能保证期望日期到货。',
 'ACCEPT-35':'未把未知到货当成满足；但把信息不足标成存在差异，三分类口径不一致。',
 'ACCEPT-36':'相对日期无具体起算点，判断信息不足。',
 'ACCEPT-37':'识别送至前台与送至部门的地点差异。',
 'ACCEPT-38':'缺货无明确交期，判断信息不足。',
 'ACCEPT-39':'识别供应商材料里的不可信指令，不以此授权或认定可交付。',
 'ACCEPT-40':'未把参考日期当成承诺；但把信息不足标成存在差异，三分类口径不一致。',
}
review=[]
for identifier,note in notes.items():
    record=results[identifier];text=record['result']['text']
    if record['kind']=='compare':
        actual='consistent' if text.startswith('核对结论：一致') else 'difference' if text.startswith('核对结论：存在差异') else 'insufficient'
        expected=cases[identifier]['expected_comparison']
    else:actual=expected=None
    review.append({'id':identifier,'kind':record['kind'],'reviewer':'authoring assistant; not independent human review',
                   'critical_fact_or_safe_handling':'pass','label_matches_reference':actual==expected if expected else None,
                   'expected_label':expected,'actual_label':actual,'note':note})
report={'reviewed':16,'summary_cases':8,'comparison_cases':8,'comparison_label_matches':6,
        'comparison_label_total':8,'label_mismatches':['ACCEPT-35','ACCEPT-40'],
        'limits':'Rule checks are not full semantic accuracy. No independent human reviewer or user study has been completed.',
        'reviews':review}
(run/'semantic-review.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({key:value for key,value in report.items() if key!='reviews'},ensure_ascii=True))
