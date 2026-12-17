#!/usr/bin/env python3
"""Divine02 First rankings with complete group and page validation."""
import argparse
import http.client
import concurrent.futures
import json
import logging
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

API = 'https://objekt.top/api/v1'
OUT = Path(__file__).resolve().parents[1] / 'public' / 'data' / 'rankings.json'
MEMBERS = ['SeoYeon','HyeRin','JiWoo','ChaeYeon','YooYeon','SooMin','NaKyoung','YuBin','Kaede','DaHyun','Kotone','YeonJi','Nien','SoHyun','Xinyu','Mayu','Lynn','JooBin','HaYeon','ShiOn','ChaeWon','Sullin','SeoAh','JiYeon']
RANGES = {'a':tuple(range(101,109)), 'b':tuple(range(109,117)), 'c':tuple(range(117,121))}
# 單一 GitHub 工作的請求速率限制；不同 Actions 工作不共享此限制。
_request_lock = threading.Lock()
_last_request = 0.0
MIN_REQUEST_INTERVAL = 0.2
MAX_CARD_WORKERS = 5
MAX_PAGE_WORKERS = 4
PAGE_SIZE = 50


class TemporaryAPIError(RuntimeError):
    pass


class SnapshotConflict(ValueError):
    pass


def get_json(path):
    global _last_request
    url = API + path
    for attempt in range(5):
        with _request_lock:
            wait = MIN_REQUEST_INTERVAL - (time.monotonic() - _last_request)
            if wait > 0:
                time.sleep(wait)
            _last_request = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={
                'Accept': 'application/json',
                'User-Agent': 'tripleS-divine02-ranking/1.0 (fan-made public data viewer)',
            })
            with urllib.request.urlopen(req, timeout=35) as response:
                value = json.load(response)
            if isinstance(value, dict) and isinstance(value.get('data'), dict):
                value = value['data']
            if isinstance(value, dict) and isinstance(value.get('body'), dict):
                value = value['body']
            return value
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError,
                http.client.HTTPException, ConnectionError) as ex:
            if isinstance(ex, urllib.error.HTTPError) and ex.code == 409:
                if '/holders?' in path:
                    raise SnapshotConflict(f'{url}: HTTP 409; restart card pagination') from ex
            retryable = (not isinstance(ex, urllib.error.HTTPError)
                         or ex.code in (408, 409, 429) or 500 <= ex.code <= 599)
            if not retryable:
                raise RuntimeError(f'讀取 {url} 失敗：{ex}') from ex
            if attempt == 4:
                raise TemporaryAPIError(f'讀取 {url} 重試耗盡：{ex}') from ex
            pause = min(3 * (2 ** attempt) + random.uniform(0, 2), 35)
            if isinstance(ex, urllib.error.HTTPError):
                retry_after = ex.headers.get('Retry-After', '') if ex.headers else ''
                if retry_after.isdigit():
                    pause = max(pause, int(retry_after))
            logging.warning('API 暫時失敗，%.1f 秒後重試 %d/5：%s',
                            pause, attempt + 2, ex)
            time.sleep(pause)
    raise AssertionError('unreachable')


def norm(value):
    return re.sub(r'[^a-z0-9]','',str(value).lower())


def collection_number(c):
    raw=str(c.get('collectionNo',''))
    found=re.fullmatch(r'(\d{3})[zZ]?',raw)
    if found:
        return int(found.group(1))
    slug=str(c.get('slug',''))
    found=re.search(r'-(\d{3})z$',slug,flags=re.IGNORECASE)
    return int(found.group(1)) if found else None


def index_collections(collections):
    indexed=defaultdict(dict)
    for c in collections:
        if norm(c.get('artist'))!='triples' or norm(c.get('season')) not in ('divine02','d2'):
            continue
        if norm(c.get('class'))!='first' or str(c.get('onOffline','')).lower()!='online':
            continue
        n=collection_number(c)
        if n is None or not 101<=n<=120:
            continue
        member=next((m for m in MEMBERS if norm(m)==norm(c.get('member'))),None)
        if not member:
            continue
        slug=c.get('slug')
        if not isinstance(slug,str) or not slug:
            raise ValueError(f'卡片 {member} {n} 缺少 slug')
        if n in indexed[member]:
            raise ValueError(f'{member} {n} 發現重複卡片，需人工檢查：{slug}')
        indexed[member][n]=slug
    return indexed


def fetch_page(slug, offset):
    path = f'/collections/{urllib.parse.quote(slug, safe="")}/holders?offset={offset}&limit={PAGE_SIZE}'
    payload = get_json(path)
    if not isinstance(payload, dict) or not isinstance(payload.get('rows'), list):
        raise ValueError(f'{slug}: invalid page {offset}')
    return payload


def holder_pages_once(slug):
    first = fetch_page(slug, 0)
    total = first.get('summary', {}).get('holders')
    if type(total) is not int or not 0 <= total <= 2_000_000:
        raise ValueError(f'{slug}: invalid holder count')
    offsets = list(range(0, total, PAGE_SIZE)) or [0]
    pages = {0: first}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PAGE_WORKERS) as pool:
        futures = {pool.submit(fetch_page, slug, offset): offset for offset in offsets[1:]}
        try:
            for future in concurrent.futures.as_completed(futures):
                pages[futures[future]] = future.result()
        except Exception:
            for future in futures:
                future.cancel()
            raise
    results = {}
    for offset in offsets:
        payload = pages[offset]
        rows = payload['rows']
        if len(rows) != min(PAGE_SIZE, total-offset):
            raise ValueError(f'{slug}: wrong page size at {offset}')
        expected_next = offset+PAGE_SIZE if offset+PAGE_SIZE < total else None
        if payload.get('nextOffset') != expected_next:
            raise ValueError(f'{slug}: wrong nextOffset at {offset}')
        summary = payload.get('summary')
        if isinstance(summary, dict) and 'holders' in summary and summary['holders'] != total:
            raise ValueError(f'{slug}: holder count changed')
        for item in rows:
            holder = item.get('holder', {})
            address = str(holder.get('address', '')).lower()
            copies = item.get('copies')
            if not re.fullmatch(r'0x[0-9a-f]{40}', address) or type(copies) is not int or copies <= 0 or address in results:
                raise ValueError(f'{slug}: invalid or duplicate holder {address}')
            results[address] = {'copies': copies, 'nickname': holder.get('nickname')}
    if len(results) != total:
        raise ValueError(f'{slug}: incomplete holders')
    return results


def holder_pages(slug):
    attempts = 5
    api_failures = 0
    for attempt in range(attempts):
        try:
            return holder_pages_once(slug)
        except (ValueError, TemporaryAPIError) as exc:
            if isinstance(exc, TemporaryAPIError):
                api_failures += 1
                if api_failures >= 2:
                    raise
            if attempt == attempts - 1:
                raise
            delay = (min(4 * 2 ** attempt, 30) if isinstance(exc, SnapshotConflict)
                     else min(2 ** attempt, 8)) + random.uniform(0, 2)
            logging.warning('%s: %s; retry %d/%d in %.1fs',
                            slug, exc, attempt + 2, attempts, delay)
            time.sleep(delay)


def active_groups(index):
    groups = []
    for key, numbers in RANGES.items():
        complete = all(all(n in index.get(m, {}) for n in numbers) for m in MEMBERS)
        if not complete:
            break
        groups.append(key)
    if not groups:
        raise ValueError('Divine02 A group not complete for all 24 members')
    return groups


def score(accounts):
    scores=[]
    for address,info in accounts.items():
        holdings=info['holdings']
        groups={key:min(holdings.get(n,0) for n in nos) for key,nos in RANGES.items()}
        total=sum(groups.values())
        if total==0:
            continue
        name=info['nickname'] or (address[:9]+'…'+address[-6:])
        scores.append({'name':name,'address':address,'total':total,**groups})
    scores.sort(key=lambda r:(-r['total'],-r['a'],-r['b'],-r['c'],r['address']))
    return scores


def update_member(member,index,groups):
    slugs=index.get(member,{})
    numbers = [n for key in groups for n in RANGES[key]]
    missing=[n for n in numbers if n not in slugs]
    if missing:
        raise ValueError(f'{member} 缺少 {len(missing)} 張卡片：{missing}，不更新避免錯誤排行榜。')
    accounts=defaultdict(lambda:{'holdings':{},'nickname':None})
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CARD_WORKERS) as pool:
        futures={pool.submit(holder_pages,slugs[n]):n for n in numbers}
        completed=0
        for future in concurrent.futures.as_completed(futures):
            number=futures[future]
            people=future.result()  # 任一卡片失敗就不發布這位成員
            for address,detail in people.items():
                accounts[address]['holdings'][number]=detail['copies']
                if detail['nickname']:
                    accounts[address]['nickname']=detail['nickname']
            completed+=1
            logging.info('%s: %d/%d %s, %d holders',member,completed,len(numbers),slugs[number],len(people))
    return {'checkedAt':datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'rows':score(accounts),'walletsWithAnyFirst':len(accounts),'collectionsVerified':len(numbers),'season':'Divine02','activeGroups':groups}


def persist(database):
    database['updatedAt']=datetime.now(timezone.utc).isoformat(timespec='seconds')
    OUT.parent.mkdir(parents=True,exist_ok=True)
    tmp=OUT.with_suffix('.tmp')
    tmp.write_text(json.dumps(database,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    tmp.replace(OUT)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--member',default='all',help='all 或指定 Mayu、SeoYeon 等')
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    target=MEMBERS if args.member.lower()=='all' else [next((m for m in MEMBERS if m.lower()==args.member.lower()),None)]
    if None in target:
        parser.error('成員名稱不正確。請輸入 all 或 24 位英文成員名稱之一。')
    database=json.loads(OUT.read_text(encoding='utf-8')) if OUT.exists() else {
        'version':1,'source':'https://objekt.top/','updatedAt':None,'members':{}}
    logging.info('正在讀取 objekt.top Collection 清單')
    payload=get_json('/collections?originals=false&ids=false')
    if not isinstance(payload,dict) or not isinstance(payload.get('collections'),list):
        raise ValueError(f'Collection API 格式不符：{str(payload)[:300]}')
    index=index_collections(payload['collections'])
    groups = active_groups(index)
    if database.get('season') != 'Divine02':
        database = {'version':1,'season':'Divine02','source':'https://objekt.top/','members':{}}
    failed=[]
    for member in target:
        try:
            entry=update_member(member,index,groups)
            database['members'][member]=entry
            persist(database)
            logging.info('完成 %s：%d 筆持有至少一套的錢包',member,len(entry['rows']))
        except (ValueError,RuntimeError,urllib.error.URLError) as exc:
            logging.exception('更新 %s 失敗',member)
            failed.append(member)
            previous=database['members'].get(member)
            if isinstance(previous,dict) and 'rows' in previous:
                previous['error']=f'最近一次更新失敗（{datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}）'
                persist(database)
    if failed:
        logging.error('以下成員未成功更新：%s',', '.join(failed))
        return 1
    return 0

if __name__=='__main__':
    sys.exit(main())
