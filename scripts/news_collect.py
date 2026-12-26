"""Collect only public filing references. No model, news writes, or email permissions needed."""
import datetime as dt
import os
import re
import sys
import time
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'pipeline'))
from news.whitelist import match

KST = dt.timezone(dt.timedelta(hours=9))
FIRST = dt.date(2026, 12, 26)
BUCKET = 'readingstock-news-queue'
DART = 'https://opendart.fss.or.kr/api/list.json'


def storage(key, data=None):
    url = os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1')
    secret = os.environ['SUPABASE_SERVICE_KEY']
    headers = {'apikey': secret, 'Authorization': 'Bearer ' + secret, 'x-upsert': 'true'}
    endpoint = url + '/storage/v1/object/' + BUCKET + '/' + key + '.json'
    if data is None:
        r = requests.get(endpoint, headers=headers, timeout=30, allow_redirects=False)
        if r.status_code in (400, 404) and str(r.json().get('statusCode')) == '404':
            return None
    else:
        r = requests.post(endpoint, headers=headers, json=data, timeout=30, allow_redirects=False)
    if not r.ok:
        raise RuntimeError('private queue HTTP '+str(r.status_code))
    return r.json()


def filings(day):
    daykey = day.strftime('%Y%m%d')
    result = {}
    for page in range(1, 251):
        params = dict(crtfc_key=os.environ['DART_API_KEY'], bgn_de=daykey, end_de=daykey,
                      page_no=page, page_count=100, last_reprt_at='Y')
        res = requests.get(DART, params=params, timeout=40, allow_redirects=False)
        if not res.ok:
            raise RuntimeError('DART HTTP ' + str(res.status_code))
        data = res.json()
        if data.get('status')=='013' and page==1:
            return []
        if data.get('status')!='000':
            raise RuntimeError('DART status '+str(data.get('status')))
        for f in data['list']:
            if not match(f['report_nm']) or not f.get('stock_code') or re.search('[정철]',f.get('rm') or ''):
                continue
            if f['rcept_dt']!=daykey or not re.fullmatch('[0-9]{14}', f['rcept_no']):
                raise ValueError('inconsistent filing')
            result[f['rcept_no']] = {k:f[k] for k in ('stock_code','corp_code','rcept_dt','rcept_no','report_nm')}
        if page >= int(data['total_page']):
            return list(result.values())
        time.sleep(.32)
    raise RuntimeError('DART pagination incomplete')


def main():
    today = dt.datetime.now(KST).date()
    previous = storage('cursor')
    start = dt.date.fromisoformat(previous['through']) if previous else FIRST
    day = max(FIRST, start - dt.timedelta(days=1))
    if day > today:
        raise RuntimeError('future cursor')
    while day <= today:
        key = day.isoformat()
        rows = filings(day)
        data = {'day': key, 'filings': rows}
        storage(key, data)
        if storage(key)!=data:
            raise RuntimeError('queue verification failed')
        print('Verified', key, len(rows), flush=True)
        day += dt.timedelta(days=1)
    stamp = {'through':today.isoformat(),'at':dt.datetime.now(KST).isoformat()}
    storage('cursor',stamp)
    if storage('cursor')!=stamp:
        raise RuntimeError('cursor verification failed')


if __name__=='__main__':
    try:
        main()
    except requests.RequestException as e:
        sys.exit('Collection network failure '+type(e).__name__)
