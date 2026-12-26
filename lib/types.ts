// DB 행 타입 (schema.sql 기준)

export interface Company {
  stock_code: string;
  corp_code: string;
  name: string;
  market: string | null;
  sector: string | null;
  shares: number | null;
}

export interface FinancialRow {
  fiscal_year: number;
  period: string; // 'FY','1Q','2Q','3Q','4Q','2Q_cum','3Q_cum'
  statement: string; // 'IS','BS','CF','CIS','SCE'
  account_raw: string;
  account_std: string | null;
  value: number | null;
}

export interface MetricsRow {
  fiscal_year: number;
  period: string;
  per: number | null;
  pbr: number | null;
  div_yield: number | null;
  price_fcf: number | null;
  gross_margin: number | null;
  op_margin: number | null;
  net_margin: number | null;
  roe: number | null;
  roa: number | null;
  current_ratio: number | null;
  debt_equity: number | null;
  debt_assets: number | null;
  interest_cov: number | null;
  fcf_yield: number | null;
  ocf_margin: number | null;
  ocf_ni: number | null;
  payout: number | null;
  retention: number | null;
  capex_sales: number | null;
  rnd_intensity: number | null;
  sga_sales: number | null;
  asset_turn: number | null;
  ppe_turn: number | null;
  inv_turn: number | null;
  recv_turn: number | null;
  wc_turn: number | null;
}

export interface PriceRow {
  date: string;
  close: number | null;
  market_cap: number | null;
}

export interface Article {
  id: number;
  based_on: string | null;
  body: string;
  summary: string | null; // 상단 요약 5줄 — JSON 배열 문자열 '["…", …]'
  created_at: string;
}

// ── 차트용 데이터 ──────────────────────────────────────────────

export interface RevenueOpPoint {
  year: number;
  label: string;          // X축 표기 — 연도 또는 'TTM'(최근 4개 분기 합)
  revenue: number | null; // 억 원
  op: number | null;      // 억 원
}

export interface MarginPoint {
  year: number;
  label: string;
  gross: number | null;
  op: number | null;
  net: number | null;
}

export interface RoePoint {
  year: number;
  label: string;
  roe: number | null;
  roa: number | null; // 금융사 통합차트(ROE·ROA)용
}

export interface CashflowPoint {
  year: number;
  label: string;
  ocf: number | null;  // 억 원
  fcf: number | null;  // 억 원
}

export interface PerPoint {
  label: string; // '24.1Q' 형태
  per: number | null;
}

// 분기 시리즈 — x축은 '24.1Q' 형태 라벨
export interface RevenueOpQPoint {
  label: string;
  revenue: number | null; // 억 원 (단일 분기)
  op: number | null;
}

export interface MarginQPoint {
  label: string;
  gross: number | null; // TTM 기준
  op: number | null;
  net: number | null;
}

export interface RoeQPoint {
  label: string;
  roe: number | null; // TTM 기준
  roa: number | null;
}

export interface CashflowQPoint {
  label: string;
  ocf: number | null; // 억 원 (단일 분기)
  fcf: number | null;
}

export interface ChartData {
  revenueOp: RevenueOpPoint[];
  margins: MarginPoint[];
  roe: RoePoint[];
  cashflow: CashflowPoint[];
  per: PerPoint[];
  // 분기 보기 (연간/분기 토글) — 비어 있으면 토글을 숨긴다
  revenueOpQ: RevenueOpQPoint[];
  marginsQ: MarginQPoint[];
  roeQ: RoeQPoint[];
  cashflowQ: CashflowQPoint[];
}

import type { ScreenerRow } from "./screener-data";

// ── 뉴스룸 (공시 해설 기사) ──────────────────────────────────
export interface CompanyNews {
  id: number;
  stock_code: string;
  rcept_no: string;
  report_nm: string;
  category: string;      // 'earnings'|'contract'|'invest'|'capital'|'shareholder'|'structure'|'risk'|'governance'
  title: string;
  body: string;
  dart_url: string;
  is_fallback: boolean;
  published_at: string;
}

/** 타임라인용 리포트 발간 이벤트 (제목은 본문 첫 H1에서 추출) */
export interface ReportEvent {
  id: number;
  title: string | null;
  created_at: string;
}

export interface StockPageData {
  company: Company;
  price: PriceRow | null;
  prevPrice: PriceRow | null;
  article: Article | null;
  reports: ReportEvent[];         // 좌측 타임라인용 리포트 발간 이력 (최신순)
  news: CompanyNews[];            // 뉴스룸 탭 (최신순)
  latestMetrics: MetricsRow & { label: string };
  fyMetrics: MetricsRow[];
  charts: ChartData;
  // 재무제표(statements)는 여기 없음 — 탭을 열 때 /api/statements/[code]에서 받는다
  // (세부 계정 3,000행을 모든 방문에 미리 싣지 않기 위해 분리)
  screener: ScreenerRow | null;   // 종목 헤더 지표 줄용 (스크리너 스냅샷 1행)
  primaryGroup: string | null;    // 산업 그룹 분류의 primary 그룹명 (리포트 탭 카테고리 태그용)
  isFinancial: boolean;           // 금융업(은행·보험·증권) — 지표·차트를 다르게 표시
}

// ── 재무제표 탭 ────────────────────────────────────────────────

/** 표 한 행 — children이 있으면 펼침/접기 가능한 부모 행 */
export interface StmtItem {
  name: string;
  values: (number | null)[];
  emph?: boolean;                 // 합계류 강조
  children?: StmtItem[];          // 세부항목
}

export interface StmtTable {
  title: string;                  // 손익계산서 / 재무상태표 / 현금흐름표
  blocks: StmtItem[][];           // 블록 사이에 구분선 (현금흐름표: 본문 | FCF)
}

/** 한 뷰(연간 또는 분기)의 컬럼 라벨 + 3표 */
export interface StmtView {
  cols: string[];                 // ["TTM", "2025", ...] 또는 ["TTM", "26.1Q", ...]
  tables: StmtTable[];
}

export interface StatementsData {
  latestBasis?: "CFS" | "OFS";
  annual: StmtView;
  quarterly: StmtView;
}
