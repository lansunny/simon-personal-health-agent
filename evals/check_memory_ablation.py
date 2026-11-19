"""只读检查冻结、时间隔离和同源数据库，不请求模型或外部API。"""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'data/evaluation/memory_ablation_v1'


def load(path):return json.loads(path.read_text(encoding='utf-8'))


def facts(path):
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        result={table:db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall()
                for table in ('profile','records','memories','memory_key_versions','plans','personal_journal','personal_policy')}
        result['messages']=db.execute("SELECT * FROM messages WHERE role='user' ORDER BY rowid").fetchall()
        result['objects']=db.execute("SELECT * FROM personal_objects WHERE kind IN ('task','meal_template') ORDER BY rowid").fetchall()
        return result


def main(directory):
    manifest=load(DATA/'manifest.json');tasks=load(DATA/'tasks.json');labels=load(DATA/'labels.json')
    assert len(tasks)==20 and len(labels)==20 and len({t['id'] for t in tasks})==20
    assert all(sum(t['category']==category for t in tasks)==4 for category in manifest['categories'])
    for name,sha in manifest['files'].items():assert hashlib.sha256((DATA/name).read_bytes()).hexdigest()==sha
    metadata=load(directory/'metadata.json')
    assert metadata['manifest']==manifest
    assert all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==sha for name,sha in metadata['app_hashes'].items())
    builds=load(directory/'builds.json');assert len(builds)==8
    for person in load(DATA/'personas.json'):
        uid=person['id']
        for phase in (1,2):
            raw=directory/'seeds'/str(phase)/'raw'/uid/'business.sqlite3'
            wiki=directory/'seeds'/str(phase)/'wiki'/uid/'business.sqlite3'
            assert facts(raw)==facts(wiki),(phase,uid,'source mismatch')
            with sqlite3.connect(raw.resolve().as_uri()+'?mode=ro',uri=True) as db:
                task_rows=[json.loads(row[0]) for row in db.execute("SELECT body FROM personal_objects WHERE kind='task'")]
                assert len(task_rows)==(10 if phase==1 else 11)
                assert all(t['date']<=('2026-11-18' if phase==1 else '2026-11-20') for t in task_rows)
                assert sum(t.get('logical_id')==uid+'-new' for t in task_rows)==(0 if phase==1 else 1)
                assert all(not any(task['request'] in row[0] for task in tasks) for row in db.execute('SELECT content FROM messages'))
    print(json.dumps({'frozen_tasks':20,'categories':5,'source_pairs_equal':8,'future_tasks_excluded':True,
                      'phase_isolation':True,'production_source_unchanged':True,'model_calls':0},ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path)
    main(parser.parse_args().directory.resolve())
