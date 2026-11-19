"""下载并锁定公开评测数据；原始数据保存在被Git忽略的data目录。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
from urllib.request import Request, ProxyHandler, build_opener
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / 'data/evaluation/raw'


def download(proxy=None):
    opener = build_opener(ProxyHandler({'https': proxy, 'http': proxy})) if proxy else build_opener()
    RAW.mkdir(parents=True, exist_ok=True)
    def fetch(url):
        with opener.open(Request(url, headers={'User-Agent': 'Simon-Evaluation/1.0'}), timeout=45) as response:
            return response.read()
    repositories = {'clinc': ('clinc/oos-eval', 'master'), 'bfcl': ('ShishirPatil/gorilla', 'main')}
    revisions = {}
    for name, (repo, branch) in repositories.items():
        revisions[name] = json.loads(fetch(f'https://api.github.com/repos/{repo}/commits/{branch}'))['sha']
    files = [
        ('clinc', 'data/data_full.json'), ('clinc', 'data/domains.json'), ('clinc', 'LICENSE'), ('clinc', 'README.md'),
        ('bfcl', 'LICENSE'), ('bfcl', 'berkeley-function-call-leaderboard/bfcl_eval/data/README.md'),
    ]
    for category in ('simple_python', 'multiple', 'parallel', 'irrelevance'):
        for directory in (('',) if category == 'irrelevance' else ('', 'possible_answer/')):
            files.append(('bfcl', f'berkeley-function-call-leaderboard/bfcl_eval/data/{directory}BFCL_v4_{category}.json'))
    def save(item):
        name, path = item
        repo = repositories[name][0]
        url = f'https://raw.githubusercontent.com/{repo}/{revisions[name]}/{path}'
        body = fetch(url)
        relative = Path(name) / Path(path).name
        if '/possible_answer/' in path:
            relative = Path(name) / 'answers' / Path(path).name
        target = RAW / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        return {'dataset': name, 'url': url, 'revision': revisions[name], 'path': relative.as_posix(),
                'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
    manifest = list(ThreadPoolExecutor(max_workers=4).map(save, files))
    # 只读取ZIP中明确列出的JSON/许可文件，不向磁盘解压任意路径。
    url = 'https://nlp.stanford.edu/projects/kvret/kvret_dataset_public.zip'
    try:
        body = fetch(url)
        archive = zipfile.ZipFile(io.BytesIO(body))
        members = []
        for name in archive.namelist():
            base = Path(name).name
            if base in {'kvret_train_public.json', 'kvret_dev_public.json', 'kvret_test_public.json', 'LICENSE', 'README', 'README.md'}:
                target = RAW / 'kvret' / base
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name)); members.append(base)
        manifest.append({'dataset': 'kvret', 'url': url, 'sha256': hashlib.sha256(body).hexdigest(),
                         'bytes': len(body), 'members': members})
    except Exception as exc:
        manifest.append({'dataset': 'kvret', 'url': url, 'download_error': type(exc).__name__})
        # Stanford站点不可达时，使用Mem2Seq作者仓库保留的原始格式，并明确记录镜像。
        repo = 'HLTCHKUST/Mem2Seq'
        revision = json.loads(fetch(f'https://api.github.com/repos/{repo}/commits/master'))['sha']
        for base in ('kvret_train_public.json', 'kvret_dev_public.json', 'kvret_test_public.json'):
            mirror = f'https://raw.githubusercontent.com/{repo}/{revision}/data/KVR/{base}'
            content = fetch(mirror)
            target = RAW / 'kvret' / base
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
            manifest.append({'dataset': 'kvret', 'original_url': url, 'mirror': True, 'url': mirror,
                             'revision': revision, 'path': f'kvret/{base}', 'bytes': len(content),
                             'sha256': hashlib.sha256(content).hexdigest()})
    record = {'downloaded_at': datetime.now(timezone.utc).isoformat(), 'files': manifest}
    (RAW / 'manifest.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--proxy')
    args = parser.parse_args()
    result = download(args.proxy)
    print(json.dumps({'files': len(result['files']), 'location': str(RAW), 'kvret': result['files'][-1]}, ensure_ascii=False))
