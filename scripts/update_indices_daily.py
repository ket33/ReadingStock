"""
update_indices_daily.py — 시장지표 일별 갱신 (GitHub Actions 크론용)
=====================================================
워치리스트 성과 비교선용 4개 지수의 최근 종가를 FinanceDataReader로 받아
market_indices에 upsert한다(pk index_code,date).
  KS11=코스피  KQ11=코스닥  US500=S&P500  IXIC=나스닥

- 지수별 마지막 저장일 7일 전부터 다시 받아 휴일·크론 결손을 메운다.
- 저장 이력이 없으면 2010년부터 전체 적재 (루트 load_indices.py --full과 동일).

필요 환경변수: SUPABASE_URL, SUPABASE_SERVICE_KEY
로컬 실행:  python scripts/update_indices_daily.py
"""
import datetime as dt
import os
import sys

import FinanceDataReader as fdr
from supabase import create_client

# Windows 로컬 실행 시 cp949 콘솔에서도 ✓ 등 출력이 깨지지 않게
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8")

INDICES = [
    ("KS11", "코스피"),
    ("KQ11", "코스닥"),
    ("US500", "S&P500"),
    ("IXIC", "나스닥"),
]
FULL_START = "2010-01-01"
WINDOW_DAYS = 7
_BATCH = 1000

# ── 정체 감지 ───────────────────────────────────────────────
# 지수는 상류(FDR→GitHub 캐시)가 발행을 멈춰도 예외 없이 '옛날 값'만 조용히 돌려준다.
# 그대로 두면 워크플로는 성공으로 뜨는데 지수만 며칠씩 멈춘다(2026-09-08 실제 발생).
# 판정 기준은 '이번 실행에서 늘었나'가 아니라 '최신 거래일까지 왔나'다 —
# 하루 3회 도는 크론이라 2·3회차는 이미 최신이어서 안 늘어나는 게 정상이기 때문.
REF_CODE = "005930"       # 최신 거래일 판정 기준 종목 (삼성전자)
SESSION_LAG = {"US500": 1, "IXIC": 1}   # 미국장은 시차로 한국 기준 한 세션 늦게 마감


def get_client():
    url = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_KEY")
    if not url or not key:
        sys.exit("SUPABASE_URL / SUPABASE_SERVICE_KEY 환경변수가 필요합니다.")
    for suffix in ("/rest/v1", "/rest"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return create_client(url, key)


def krx_sessions():
    """최근 KRX 거래일 목록(오름차순 ISO 문자열). 실패하면 [] — 정체 판정만 생략한다."""
    try:
        df = fdr.DataReader(REF_CODE, dt.date.today() - dt.timedelta(days=21))
        return [d.strftime("%Y-%m-%d") for d in df.index]
    except Exception:  # noqa: BLE001 — 판정용 보조 조회라 실패해도 본 작업은 진행
        return []


def main():
    client = get_client()
    failed = 0
    stale = []
    sessions = krx_sessions()
    for code, name in INDICES:
        rows = (client.table("market_indices").select("date")
                .eq("index_code", code).order("date", desc=True).limit(1)
                .execute().data)
        latest_before = rows[0]["date"] if rows else None
        start = (
            (dt.date.fromisoformat(latest_before) - dt.timedelta(days=WINDOW_DAYS)).isoformat()
            if latest_before else FULL_START
        )
        try:
            df = fdr.DataReader(code, start)
        except Exception as e:  # noqa: BLE001 — 지수 하나 실패해도 나머지는 진행
            print(f"  ✗ {name}({code}) 수신 실패: {e}")
            failed += 1
            continue
        recs = [
            {"index_code": code, "date": d.strftime("%Y-%m-%d"), "close": float(c)}
            for d, c in df["Close"].items() if c == c  # NaN 제외
        ]
        for i in range(0, len(recs), _BATCH):
            client.table("market_indices").upsert(recs[i:i + _BATCH]).execute()
        print(f"  ✓ {name}({code}): {len(recs)}일 upsert ({start} ~)")
        # 상류가 멈췄는지 판정: 받아온 최신일이 '와야 할 거래일'에 못 미치면 정체다.
        # 주말·휴장이 있어 날짜 뺄셈은 오판하므로 거래일 목록에서 세어 기준일을 잡는다.
        newest = max((r["date"] for r in recs), default=None)
        lag = SESSION_LAG.get(code, 0)
        if sessions and len(sessions) > lag:
            due = sessions[-1 - lag]
            if not newest or newest < due:
                stale.append(f"{name}({code}) {newest or '없음'} < {due}")
    if stale:
        print("\n[경고] 최신일이 갱신되지 않은 지수 — 상류 데이터 확인 필요: "
              + ", ".join(stale))
    if failed == len(INDICES):
        sys.exit("모든 지수 갱신 실패")


if __name__ == "__main__":
    main()
