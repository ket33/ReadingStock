// 종목 페이지 데이터 로더 — 페이지 진입 시 서버에서 5개 테이블을 한 번에 조회
import { supabase } from "./supabase";
import type {
  Company, FinancialRow, MetricsRow, PriceRow, Article, CompanyNews,
  ChartData, StockPageData,
} from "./types";
import { toEok } from "./format";
import { getScreenerRow } from "./screener-data";
import type { ScreenerRow } from "./screener-data";
import { isFinancialSector } from "./sector";

const QORDER = ["1Q", "2Q", "3Q", "4Q", "FY"];
const SINGLE_Q = ["1Q", "2Q", "3Q", "4Q"]; // 단일(3개월) 분기 — normalize_quarters가 생성

/** '2024 1Q' → '24.1Q' 형태의 분기 x축 라벨 */
function qLabel(year: number, period: string): string {
  return `${String(year).slice(2)}.${period}`;
}

/** financials(긴 표)에서 (연도, account_std, statement) → 값 인덱스 생성 (FY만) */
function indexFY(rows: FinancialRow[]) {
  const idx = new Map<string, number>();
  for (const r of rows) {
    if (r.period !== "FY" || r.value == null || !r.account_std) continue;
    const key = `${r.fiscal_year}|${r.statement}|${r.account_std}`;
    if (!idx.has(key)) idx.set(key, r.value);
  }
  return idx;
}

function pick(idx: Map<string, number>, year: number, statements: string[], std: string): number | null {
  for (const s of statements) {
    const v = idx.get(`${year}|${s}|${std}`);
    if (v != null) return v;
  }
  return null;
}

/** capex는 account_std 매핑이 불안정해 원본 계정명으로 찾는다 (CF의 '유형자산의 취득') */
function capexByYear(rows: FinancialRow[]): Map<number, number> {
  const out = new Map<number, number>();
  for (const r of rows) {
    if (r.period !== "FY" || r.statement !== "CF" || r.value == null) continue;
    const name = r.account_raw.replace(/\s/g, "");
    if (name.includes("유형자산") && name.includes("취득")) {
      if (!out.has(r.fiscal_year)) out.set(r.fiscal_year, r.value);
    }
  }
  return out;
}

// ── 분기(단일) 시리즈 헬퍼 ─────────────────────────────────────

/** 분기 행 인덱스: (연도, 분기, statement, account_std) → 값 */
function indexQ(rows: FinancialRow[]) {
  const idx = new Map<string, number>();
  for (const r of rows) {
    if (!SINGLE_Q.includes(r.period) || r.value == null || !r.account_std) continue;
    const key = `${r.fiscal_year}|${r.period}|${r.statement}|${r.account_std}`;
    if (!idx.has(key)) idx.set(key, r.value);
  }
  return idx;
}

function pickQ(
  idx: Map<string, number>, year: number, q: string, statements: string[], std: string,
): number | null {
  for (const s of statements) {
    const v = idx.get(`${year}|${q}|${s}|${std}`);
    if (v != null) return v;
  }
  return null;
}

function capexByQuarter(rows: FinancialRow[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const r of rows) {
    if (!SINGLE_Q.includes(r.period) || r.statement !== "CF" || r.value == null) continue;
    const name = r.account_raw.replace(/\s/g, "");
    if (name.includes("유형자산") && name.includes("취득")) {
      const key = `${r.fiscal_year}|${r.period}`;
      if (!out.has(key)) out.set(key, r.value);
    }
  }
  return out;
}

function buildCharts(fin: FinancialRow[], metrics: MetricsRow[], finQ: FinancialRow[], isFinancial = false): ChartData {
  const idx = indexFY(fin);
  const years = [...new Set(fin.filter(r => r.period === "FY").map(r => r.fiscal_year))].sort();
  const capex = capexByYear(fin);

  // 금융업은 '매출액'이 없어 '순영업수익'(statement='FIN' 합성행)을 매출 자리로 쓴다.
  const revStmts = isFinancial ? ["FIN"] : ["IS", "CIS"];
  const revStd = isFinancial ? "순영업수익" : "매출액";
  const revenueOp = years.map(y => ({
    year: y,
    label: String(y),
    revenue: toEok(pick(idx, y, revStmts, revStd)),
    op: toEok(pick(idx, y, ["IS", "CIS"], "영업이익")),
  }));

  const fyMetrics = metrics
    .filter(m => m.period === "FY")
    .sort((a, b) => a.fiscal_year - b.fiscal_year);

  const margins = fyMetrics.map(m => ({
    year: m.fiscal_year, label: String(m.fiscal_year),
    gross: m.gross_margin, op: m.op_margin, net: m.net_margin,
  }));
  const roe = fyMetrics.map(m => ({
    year: m.fiscal_year, label: String(m.fiscal_year), roe: m.roe, roa: m.roa,
  }));

  const cashflow = years.map(y => {
    const ocf = pick(idx, y, ["CF"], "영업현금흐름");
    const cx = capex.get(y) ?? null;
    return {
      year: y,
      label: String(y),
      ocf: toEok(ocf),
      fcf: ocf != null && cx != null ? toEok(ocf - Math.abs(cx)) : null,
    };
  });

  // PER: 최근 3년, 분기(TTM)+연간 시점 순서대로
  const perAll = metrics
    .filter(m => m.per != null && m.period !== "FY")
    .sort((a, b) =>
      a.fiscal_year !== b.fiscal_year
        ? a.fiscal_year - b.fiscal_year
        : QORDER.indexOf(a.period) - QORDER.indexOf(b.period));
  const maxYear = Math.max(...perAll.map(m => m.fiscal_year), 0);
  const per = perAll
    .filter(m => m.fiscal_year >= maxYear - 3)
    .map(m => ({ label: qLabel(m.fiscal_year, m.period), per: m.per }));

  // ── 분기 시리즈 (최근 20개 분기 = 5년) ──────────────────────
  const idxQ = indexQ(finQ);
  const capexQ = capexByQuarter(finQ);

  // 존재하는 (연도, 분기) 목록 — 손익 또는 현금흐름에 값이 있는 분기만
  const quarters = [...new Set(
    finQ.filter(r => SINGLE_Q.includes(r.period)).map(r => `${r.fiscal_year}|${r.period}`),
  )]
    .map(k => {
      const [y, q] = k.split("|");
      return { year: Number(y), q };
    })
    .sort((a, b) =>
      a.year !== b.year ? a.year - b.year : QORDER.indexOf(a.q) - QORDER.indexOf(b.q))
    .slice(-20);

  const revenueOpQ = quarters.map(({ year, q }) => ({
    label: qLabel(year, q),
    revenue: toEok(pickQ(idxQ, year, q, revStmts, revStd)),
    op: toEok(pickQ(idxQ, year, q, ["IS", "CIS"], "영업이익")),
  }));

  const cashflowQ = quarters.map(({ year, q }) => {
    const ocf = pickQ(idxQ, year, q, ["CF"], "영업현금흐름");
    const cx = capexQ.get(`${year}|${q}`) ?? null;
    return {
      label: qLabel(year, q),
      ocf: toEok(ocf),
      fcf: ocf != null && cx != null ? toEok(ocf - Math.abs(cx)) : null,
    };
  });

  // 마진·ROE 분기 시리즈 — metrics의 분기 행(TTM 기준) 사용
  const qMetrics = metrics
    .filter(m => m.period !== "FY")
    .sort((a, b) =>
      a.fiscal_year !== b.fiscal_year
        ? a.fiscal_year - b.fiscal_year
        : QORDER.indexOf(a.period) - QORDER.indexOf(b.period))
    .slice(-20);

  const marginsQ = qMetrics.map(m => ({
    label: qLabel(m.fiscal_year, m.period),
    gross: m.gross_margin, op: m.op_margin, net: m.net_margin,
  }));
  const roeQ = qMetrics.map(m => ({
    label: qLabel(m.fiscal_year, m.period), roe: m.roe, roa: m.roa,
  }));

  // ── 연간 시리즈 끝에 TTM 한 칸 ────────────────────────────
  // 연간 축은 사업보고서가 나온 해까지만 그려져서, 반기까지 나온 올해가 통째로 빠진다.
  // 재무제표 탭이 이미 [TTM | 2025 | 2024 …]로 TTM을 보여주므로 관례를 맞춘다.
  // 흐름 항목(매출·영업이익·현금흐름)은 최근 4개 단일분기 합, 비율(마진·ROE)은
  // metrics의 최신 분기 행이 이미 TTM 기준이라 그 값을 그대로 쓴다.
  const lastFyYear = years.length ? years[years.length - 1] : 0;
  const ttmYear = lastFyYear + 0.5;   // 정렬상 맨 끝. NaN은 "$NaN"으로 직렬화돼 쓰지 않는다
  const last4 = quarters.slice(-4);
  const sum4 = (pickOne: (year: number, q: string) => number | null): number | null => {
    if (last4.length < 4) return null;          // 4개가 안 차면 TTM이 아니다
    let acc = 0;
    for (const { year, q } of last4) {
      const v = pickOne(year, q);
      if (v == null) return null;               // 한 분기라도 비면 합이 틀어진다
      acc += v;
    }
    return acc;
  };

  const ttmRevenue = sum4((y, q) => pickQ(idxQ, y, q, revStmts, revStd));
  const ttmOp = sum4((y, q) => pickQ(idxQ, y, q, ["IS", "CIS"], "영업이익"));
  if (ttmRevenue != null || ttmOp != null) {
    revenueOp.push({ year: ttmYear, label: "TTM", revenue: toEok(ttmRevenue), op: toEok(ttmOp) });
  }

  const ttmOcf = sum4((y, q) => pickQ(idxQ, y, q, ["CF"], "영업현금흐름"));
  const ttmCapex = sum4((y, q) => capexQ.get(`${y}|${q}`) ?? null);
  if (ttmOcf != null) {
    cashflow.push({
      year: ttmYear, label: "TTM",
      ocf: toEok(ttmOcf),
      fcf: ttmCapex != null ? toEok(ttmOcf - Math.abs(ttmCapex)) : null,
    });
  }

  const lastQ = qMetrics[qMetrics.length - 1];
  if (lastQ) {
    if (lastQ.gross_margin != null || lastQ.op_margin != null || lastQ.net_margin != null) {
      margins.push({
        year: ttmYear, label: "TTM",
        gross: lastQ.gross_margin, op: lastQ.op_margin, net: lastQ.net_margin,
      });
    }
    if (lastQ.roe != null || lastQ.roa != null) {
      roe.push({ year: ttmYear, label: "TTM", roe: lastQ.roe, roa: lastQ.roa });
    }
  }

  // 값이 전혀 없는 시리즈는 비워서 토글을 숨긴다
  const empty = <T,>(arr: T[], has: (t: T) => boolean) => (arr.some(has) ? arr : []);

  return {
    revenueOp, margins, roe, cashflow, per,
    revenueOpQ: empty(revenueOpQ, p => p.revenue != null || p.op != null),
    marginsQ: empty(marginsQ, p => p.gross != null || p.op != null || p.net != null),
    roeQ: empty(roeQ, p => p.roe != null || p.roa != null),
    cashflowQ: empty(cashflowQ, p => p.ocf != null || p.fcf != null),
  };
}

// 재무제표 탭 빌더는 lib/statements.ts로 분리 (계정 매핑 정의 포함)

export async function getStockPageData(stockCode: string): Promise<StockPageData | null> {
  // 재무제표 탭용 세부 계정(미매핑 원본·BS 분기말·R&D)은 여기서 받지 않는다.
  // 탭을 열 때 /api/statements/[code] → lib/statements-data.ts가 조회 (egress ~70% 절감).
  const [companyQ, finQ, finQuarterQ, metricsQ, pricesQ, articleQ, newsQ, groupQ] = await Promise.all([
    supabase.from("companies").select("*").eq("stock_code", stockCode).maybeSingle(),
    // 연간 차트용: 매핑된 FY 행 (PostgREST가 요청당 1,000행 하드캡 — 매핑 행은 그 아래)
    supabase.from("financials")
      .select("fiscal_year,period,statement,account_raw,account_std,value")
      .eq("stock_code", stockCode)
      .eq("period", "FY")
      .not("account_std", "is", null)
      .limit(1000),
    // 분기 차트용: 단일(3개월) 분기 행 — 흐름(IS/CIS/CF)만
    supabase.from("financials")
      .select("fiscal_year,period,statement,account_raw,account_std,value")
      .eq("stock_code", stockCode)
      .in("period", ["1Q", "2Q", "3Q", "4Q"])
      .in("statement", ["IS", "CIS", "CF", "FIN"])   // FIN: 금융업 순영업수익 합성행(분기 차트용)
      .not("account_std", "is", null)
      .order("fiscal_year", { ascending: false })
      .order("id")
      .limit(1000),
    supabase.from("metrics").select("*").eq("stock_code", stockCode),
    supabase.from("prices").select("date,close,market_cap")
      .eq("stock_code", stockCode).order("date", { ascending: false }).limit(2),
    // 전체 발간 이력(타임라인용) — 최신 1건은 리포트 탭 본문으로도 쓴다
    supabase.from("articles").select("id,based_on,body,summary,created_at")
      .eq("stock_code", stockCode).order("created_at", { ascending: false }),
    // 뉴스룸 — 공시 해설 기사 (최신순)
    supabase.from("company_news")
      .select("id,stock_code,rcept_no,report_nm,category,title,body,dart_url,is_fallback,published_at")
      .eq("stock_code", stockCode).order("published_at", { ascending: false }).limit(50),
    // 산업 그룹 분류: primary 그룹명 (리포트 탭 카테고리 태그용). 미분류면 null.
    supabase.from("company_groups")
      .select("industry_groups(name)")
      .eq("company_id", stockCode).eq("is_primary", true).maybeSingle(),
  ]);

  const company = companyQ.data as Company | null;
  if (!company) return null;
  const isFinancial = isFinancialSector(company.sector);

  // 종목 지표 줄용 스크리너 행 (공개 데이터). 실패해도 페이지는 뜬다.
  const screenerRow: ScreenerRow | null = await getScreenerRow(stockCode).catch(() => null);

  const fin = (finQ.data ?? []) as FinancialRow[];
  const finQuarter = (finQuarterQ.data ?? []) as FinancialRow[];
  const metrics = (metricsQ.data ?? []) as MetricsRow[];
  const prices = (pricesQ.data ?? []) as PriceRow[];
  const articleRows = (articleQ.data ?? []) as Article[];
  const article = articleRows[0] ?? null;
  // 타임라인용 리포트 발간 이력 — 제목은 본문 첫 H1에서 추출
  const reports = articleRows.map(a => {
    const m = a.body?.match(/^#\s+(.+)$/m);
    return { id: a.id, title: m ? m[1].trim() : null, created_at: a.created_at };
  });

  // 산업 그룹 분류 primary 그룹명 (임베드 결과: { industry_groups: { name } })
  const groupRel = (groupQ.data as { industry_groups?: { name?: string } | null } | null)?.industry_groups;
  const primaryGroup = (Array.isArray(groupRel) ? groupRel[0]?.name : groupRel?.name) ?? null;

  // 최신 지표 행 (분기 TTM 우선)
  const sorted = [...metrics].sort((a, b) =>
    a.fiscal_year !== b.fiscal_year
      ? b.fiscal_year - a.fiscal_year
      : QORDER.indexOf(b.period) - QORDER.indexOf(a.period));
  const latestRaw = sorted[0];
  if (!latestRaw) return null;

  // 밸류에이션 지표는 metrics에 '기간말 주가' 기준으로 굳어 있다(load_metrics_ttm은 분기말 종가로 계산).
  // 분기 공시 후 몇 달이 지나면 실제 시총과 어긋나므로, 매일 현재가로 환산되는 screener 값으로
  // 가격이 분자·분모인 지표만 덮어쓴다 — 헤더 지표 줄·스크리너와 같은 기준이 된다.
  // 기준 라벨도 직접 조립하지 않고 screener.based_on("… × YYYY-MM-DD 주가")에서 가져온다.
  // 값과 설명이 같은 행에서 나오므로 둘이 어긋날 수 없다. 스크리너 행이 없으면 기존 라벨로 폴백.
  // 다만 날짜를 그대로 노출하면 '그날 이후로 멈춘 값'처럼 읽혀서 "최근 종가"로 바꿔 적는다
  // (정확한 주가 일자는 헤더 지표 줄의 'YYYY-MM-DD 기준'에 이미 있다).
  const pick = (v: number | null | undefined, fallback: number | null) =>
    typeof v === "number" ? v : fallback;
  const latestMetrics = {
    ...latestRaw,
    per: pick(screenerRow?.per, latestRaw.per),
    pbr: pick(screenerRow?.pbr, latestRaw.pbr),
    price_fcf: pick(screenerRow?.price_fcf, latestRaw.price_fcf),
    div_yield: pick(screenerRow?.div_yield, latestRaw.div_yield),
    fcf_yield: pick(screenerRow?.fcf_yield, latestRaw.fcf_yield),
    label: screenerRow?.based_on?.replace(/\d{4}-\d{2}-\d{2} 주가/, "최근 종가")
      ?? `${latestRaw.fiscal_year} ${latestRaw.period}${latestRaw.period === "FY" ? "" : " (TTM)"}`,
  };

  return {
    company,
    price: prices[0] ?? null,
    prevPrice: prices[1] ?? null,
    article,
    reports,
    news: (newsQ.data ?? []) as CompanyNews[],
    latestMetrics,
    fyMetrics: metrics.filter(m => m.period === "FY"),
    screener: screenerRow,
    primaryGroup,
    isFinancial,
    charts: buildCharts(fin, metrics, finQuarter, isFinancial),
  };
}
