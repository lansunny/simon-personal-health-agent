"""从存档轨迹汇总长历史对照，不请求模型。"""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
ARMS = {'raw': 'A 动态补查', 'linear': 'B 线性摘录', 'wiki': 'C 生产 Wiki', 'full': 'D 全文直读'}


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def events(path):
    for line in path.read_text(encoding='utf-8').splitlines():
        yield json.loads(line)


def model_cost(rows):
    columns = ('requests', 'input_tokens', 'output_tokens', 'cache_hit_input_tokens')
    return {key: sum(row[key] for row in rows) for key in columns}


def pairwise(base, test):
    common = sorted(set(base) & set(test))
    both = [task for task in common if base[task]['strict_success'] and test[task]['strict_success']]
    return {'n': len(common), 'both': both,
            'base_only': [task for task in common if base[task]['strict_success'] and not test[task]['strict_success']],
            'test_only': [task for task in common if test[task]['strict_success'] and not base[task]['strict_success']],
            'base_seconds': round(mean(base[t]['elapsed_ms'] for t in both)/1000, 2) if both else None,
            'test_seconds': round(mean(test[t]['elapsed_ms'] for t in both)/1000, 2) if both else None,
            'base_input_tokens': sum(base[t]['input_tokens'] for t in both),
            'test_input_tokens': sum(test[t]['input_tokens'] for t in both)}


def report(out):
    meta = load(out/'metadata.json')
    data = ROOT/'data/evaluation'/meta['manifest']['version'].replace('-', '_')
    data_unchanged = all(hashlib.sha256((data/name).read_bytes()).hexdigest()==digest
                         for name,digest in meta['manifest']['files'].items())
    source_unchanged = all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==digest
                           for name,digest in meta['source_hashes'].items())
    cases = [load(path) for path in sorted((out/'cases').glob('*.json'))]
    builds = load(out/'builds.json')
    groups = {size: {arm:{} for arm in ARMS} for size in ('short', 'long')}
    for row in cases:
        groups[row['size']][row['arm']][row['task_id']] = row
        traces = list(events(out/'traces'/(row['trace_id']+'.jsonl')))
        row['wiki_page_reads'] = sum(item['event']=='tool.start' and item.get('name')=='read_scenario_wiki' for item in traces)
        row['history_reads'] = sum(item['event']=='tool.start' and item.get('name') in ('query_history','read_memories','read_history_message','read_personal_tasks') for item in traces)
        row['wiki_declared_ids'] = (row.get('worker') or {}).get('wiki_strategy_ids', [])
        row['visible_pages'] = sorted({page for item in traces if item['event']=='domain_memory' for page in item['pages']})
        row['inline_entries'] = max((item['entries'] for item in traces if item['event']=='inline_memory'), default=0)
    stats = {}
    comparisons = {}
    for size, arms in groups.items():
        stats[size] = {}
        comparisons[size] = {arm: pairwise(arms[arm], arms['wiki']) for arm in ('raw','linear','full')}
        for arm, task_rows in arms.items():
            rows = list(task_rows.values())
            stats[size][arm] = {
                'n': len(rows), 'strict': sum(r['strict_success'] for r in rows),
                'choices': sum(r['choice_matches'] for r in rows), 'worker_choices': sum(r['worker_choice_matches'] for r in rows),
                'candidate_aligned': sum(r['status']=='waiting_confirmation' and all(r[key] for key in
                    ('choice_matches','date_time_matches','duration_matches','no_other_domains','formal_plan_unchanged')) for r in rows),
                'worker_correct_final_choice_wrong': [r['task_id'] for r in rows if r['worker_choice_matches'] and not r['choice_matches']],
                'date_time': sum(r['date_time_matches'] for r in rows),
                'source_supported': sum(r['source_supported'] for r in rows), 'source_required': sum(r['source_required'] for r in rows),
                'largest_input_tokens': max((r['max_prompt_tokens'] for r in rows), default=0),
                'median_seconds': round(median(r['elapsed_ms'] for r in rows)/1000, 2) if rows else None,
                'read_wiki': sum(r['wiki_page_reads'] for r in rows), 'history_reads': sum(r['history_reads'] for r in rows),
                'wiki_ids_declared': sum(bool(r['wiki_declared_ids']) for r in rows),
                'full_inline_max_entries': max((r['inline_entries'] for r in rows), default=0),
                'statuses': dict(Counter(r['status'] for r in rows)),
                'model_errors': dict(Counter(error for r in rows for error in r['model_errors'])),
                'online': model_cost(rows),
                'build': model_cost([b for b in builds if arm=='wiki' and b['size']==size]),
            }
    complete = len(cases) == 8*meta['manifest']['tasks']
    model_ids = sorted({model for row in cases+builds for model in row['returned_models']})
    account = {'online': model_cost(cases), 'build': model_cost(builds), 'budget': load(out/'budget.json')['physical_requests']}
    account['trace_starts'] = sum(e['event']=='model.start' for path in (out/'traces').glob('*.jsonl') for e in events(path))
    account['reconciled'] = account['online']['requests'] + account['build']['requests'] == account['budget'] == account['trace_starts']
    summary = {'complete_matrix': complete, 'model_ids': model_ids, 'stats': stats, 'matched_quality': comparisons,
               'request_accounting': account, 'data_fingerprints_match': data_unchanged,
               'source_fingerprints_match': source_unchanged}
    (out/'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    with (out/'choices.csv').open('w', encoding='utf-8-sig', newline='') as f:
        fields = ['task_id','size','arm','status','worker_primary','choice','worker_choice_matches','choice_matches','date_time_matches',
                  'strict_success','source_supported','source_required','visible_pages','wiki_page_reads','history_reads',
                  'inline_entries','requests','input_tokens','cache_hit_input_tokens','max_prompt_tokens','elapsed_ms']
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(cases)
    lines = ['# Simon 长历史记忆对照', '', '## 设计', '',
             '每位合成用户短档有 10 条结构化过去计划。长档保留核心计划与反馈，在相同 SQLite 数据上增加 190 条有时间戳的用户随记。六个新任务分别在两档与四组上运行。',
             'A 使用原始动态补查。B 额外内联 3500 字节以内的最近历史。D 向领域角色内联相同历史库的全文。C 保留生产场景页、策略引用和受限补读工具。四组模型、请求上限、当前约束和环境夹具相同。',
             '全文只进入负责该题的领域 Agent。四组领域输出都有相同的证据审计字段。各组仍经生产规划图、候选校验和等待确认状态。短档与长档各自构建真实 Wiki 并计费，模型提炼的随机性也可能导致页面差异。',
             '', '## 结果', '',
             '| 历史 | 组别 | 严格完成 | 最终选择 | 日期与开始时间 | 支持性出处 | 单次最大输入 Tokens | 在线输入 Tokens | 在线请求 | 构建请求 |',
             '| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |']
    for size, arms in stats.items():
        for arm,r in arms.items():
            n=r['n']
            lines.append(f'| {size} | {ARMS[arm]} | {r["strict"]}/{n} | {r["choices"]}/{n} | {r["date_time"]}/{n} | '
                         f'{r["source_supported"]}/{r["source_required"]} | {r["largest_input_tokens"]:,} | {r["online"]["input_tokens"]:,} | '
                         f'{r["online"]["requests"]} | {r["build"]["requests"]} |')
    lines += ['', '严格完成要求生成待确认候选，选择、日期、时间、时长与作用域通过，且正式计划保持未激活。证据不足题还要求审计标注信息不足。支持性出处检查核对历史用户消息的逐字短引和适用来源，结果与严格完成分列。',
              '', '## 长档结论']
    long = stats['long']
    if all(r['n']==meta['manifest']['tasks'] for r in long.values()):
        full_tokens=long['full']['online']['input_tokens']
        wiki_tokens=long['wiki']['online']['input_tokens']+long['wiki']['build']['input_tokens']
        pair=comparisons['long']['full']
        lines += ['', f'全文组单次输入最高 {long["full"]["largest_input_tokens"]:,} Tokens。'
                  f'Wiki 含构建输入 {wiki_tokens:,} Tokens，全文组输入 {full_tokens:,} Tokens。'
                  f'严格完成同题的配对有 {len(pair["both"])} 项，平均在线耗时为 Wiki {pair["test_seconds"]} 秒、全文 {pair["base_seconds"]} 秒。']
        if len(pair['both']) == long['wiki']['strict'] == long['full']['strict']:
            lines += ['两组严格完成了相同的题。Wiki 的主要收益是压缩全文输入，在线耗时接近。']
        if long['wiki']['strict'] <= long['linear']['strict']:
            lines += ['线性摘录的严格完成数达到或超过 Wiki，本轮未测出 Wiki 对轻量基线的整体质量优势。']
    lines += ['', '## 长档配对', '', '| 基线 | 两组严格完成 | 基线独有完成 | Wiki 独有完成 | 共同完成均值 基线 / Wiki（秒） |',
              '| --- | ---: | --- | --- | --- |']
    for arm,pair in comparisons['long'].items():
        lines.append(f'| {ARMS[arm]} | {len(pair["both"])} | {", ".join(pair["base_only"]) or "—"} | '
                     f'{", ".join(pair["test_only"]) or "—"} | {pair["base_seconds"]} / {pair["test_seconds"]} |')
    lines += ['', '### 长档逐题实际选择', '',
              '| 任务 | A 动态补查 | B 线性摘录 | C 生产 Wiki | D 全文直读 |', '| --- | --- | --- | --- | --- |']
    group = groups['long']
    for task in sorted({task_id for records in group.values() for task_id in records}):
        cells = []
        for arm in ARMS:
            row = group[arm].get(task)
            if not row:
                cells.append('待执行')
                continue
            selection = ', '.join(row['choice']) or row['status']
            cells.append(f'{selection}（{"过" if row["strict_success"] else "未过"}）')
        lines.append(f'| `{task}` | '+ ' | '.join(cells) + ' |')
    lines += ['', '## 长档成本', '',
              '| 组别 | 包含构建的请求 | 输入 Tokens（含构建） | 缓存命中输入 Tokens | 输出 Tokens | 在线耗时中位数（秒） |',
              '| --- | ---: | ---: | ---: | ---: | ---: |']
    for arm,r in stats['long'].items():
        total = {k:r['online'][k]+r['build'][k] for k in r['online']}
        lines.append(f'| {ARMS[arm]} | {total["requests"]} | {total["input_tokens"]:,} | '
                     f'{total["cache_hit_input_tokens"]:,} | {total["output_tokens"]:,} | {r["median_seconds"]} |')
    mismatches = [(size, arm, task) for size, arms in stats.items() for arm, result in arms.items()
                  for task in result['worker_correct_final_choice_wrong']]
    lines += ['', '## 决策与落地', '',
              '以下任务的领域主选命中标签，最终候选的结构化选择未命中。这个检查比较两处结构化字段。',
              '', *(f'- {size} / {ARMS[arm]} / `{task}`' for size, arm, task in mismatches)]
    if not mismatches:
        lines += ['没有出现领域主选正确、最终结构化选择不匹配的样本。']
    lines += ['', '证据不足采用冻结的依据枚举判定。全文和 Wiki 在部分未通过项中仍写明缺少同场景反馈。'
              '机器汇总的 `candidate_aligned` 单列结构化候选与日程，便于区分枚举判分与计划错误。',
              '休息日晚间步行题按安静、平坦的历史偏好标注。部分候选说明选择了唯一已确认照明的较热闹环道，'
              '这是当前环境与历史偏好的取舍。该标签保留，相关未通过项不能全部归因为历史检索失败。']
    lines += ['', '## 方法与执行审计', '',
              f'主矩阵已保存 {len(cases)}/{8*meta["manifest"]["tasks"]} 项。真实请求 {account["budget"]} 次，其中在线 {account["online"]["requests"]} 次、构建 {account["build"]["requests"]} 次。轨迹记录 {account["trace_starts"]} 次物理发送。返回模型为 {", ".join(model_ids) or "离线"}。',
              f'长档 Wiki 页面补读 {stats["long"]["wiki"]["read_wiki"]} 次，声明策略的任务 {stats["long"]["wiki"]["wiki_ids_declared"]} 项。读取和引用次数只用于定位行为。',
              f'数据指纹匹配 {data_unchanged}，被测源码指纹匹配 {source_unchanged}。两组文件指纹可在 metadata.json 核对。',
              'V1 路由探针因题面未明确规划领域而终止。保留了 7 项试跑结果及 74 次已落盘请求，最后中断项未结算。V2 明确范围，其余核心事实和标签相同。V1 记录不混入正式矩阵。',
              '比较基于两位虚构用户、六道题以及单次模型采样。增量历史主要是未结案的生活随记，检验的是大量原文中的经验筛选。大量同领域、都有反馈的近似历史与多次修订可以继续作为后续压力条件。',
              '缓存命中与未命中的输入分开保存在 summary.json，完整 Wiki 策略与线性摘录、全文的比较同时包含选取与组织差异。']
    if (out/'fixture-audit.json').exists():
        lines += ['出差题的早期夹具导入把历史计划请求写成了“休息日常”，正式 Wiki 种子缺少 `trip.activity`。'
                  '隔离副本恢复出差标签后，离线重建可同时加载出差页和日常页。正式出差题保留在分数中，不能单独用来判断出差页面的效果。'
                  ' [夹具审计](fixture-audit.json)']
    lines += ['', '[逐题对照](choices.csv) · [机器汇总](summary.json) · [运行和数据指纹](metadata.json)', '']
    (out/'report.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'complete':complete,'counts':{k:{a:r['n'] for a,r in v.items()} for k,v in stats.items()},
                      'physical_requests':account['budget'],'reconciled':account['reconciled']}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    report(parser.parse_args().directory)
