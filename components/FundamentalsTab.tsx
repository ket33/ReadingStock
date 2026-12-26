"use client";

// 펀더멘탈 탭 — 4개 챕터(성장동력·수익성·재무건전성·주주수익).
// 각 챕터: 서술(fundamentals 테이블) + 근거 차트(metrics/financials 실측, 피어 비교).
// 피어 = 같은 산업 그룹 시총상위 본인+3(최대 4). 색: 본인=초록 강조, 피어=남색/파랑/주황.
import { useEffect, useMemo, useState } from "react";
import {
  ResponsiveContainer, LineChart, Line, BarChart, Bar, Cell,
  XAxis, YAxis, CartesianGrid, Tooltip, Legend, LabelList,
} from "recharts";
import { supabaseBrowser } from "@/lib/supabase-browser";
import { loadFundamentals, type FundamentalsData, type FyPoint, type Peer } from "@/lib/fundamentals-data";
import ShareButton from "./ShareButton";
import Disclaimer from "./Disclaimer";
import WatchButton from "./auth/WatchButton";

const SELF = "#2f9e63";       // 본인 선(초록, 기존보다 연하게)
const SELF_FILL = "#8fd0aa";  // 본인 막대(더 연한 초록)
const NAVY = "#041627";
const BLUE = "#4a8eff";
const AMBER = "#e8710a";
const MUTE = "#d6d8dd";       // 피어 막대(연회색)
const GRID = "#eceded";
const AXIS = { fontSize: 11, fill: "#74777d" };
const PEER_COLORS = [NAVY, BLUE, AMBER];

function tip() {
  return { contentStyle: { background: "#fff", border: "1px solid #c4c6cd", borderRadius: 8, fontSize: 12 } };
}

function ChartCard({ title, caption, extra, tall, children }: {
  title: string; caption?: React.ReactNode; extra?: React.ReactNode;
  tall?: boolean; children: React.ReactNode;
}) {
  return (
    <figure className="bg-white border border-outline-variant rounded-xl p-4">
      {/* 차트 제목은 헤딩이 아니다 — figure 안의 헤딩은 문서 아웃라인에 '절'로 잡혀
          본문 소제목과 뒤섞인다. 시각 스타일은 그대로 둔다. */}
      <div className="flex items-center justify-between gap-2 mb-3">
        <p className="text-xs font-semibold tracking-wide uppercase text-primary">{title}</p>
        {extra}
      </div>
      <div className={tall ? "h-64 w-full" : "h-52 w-full"}>{children}</div>
      {caption && <figcaption className="text-[11px] text-on-surface-variant mt-2 text-center">{caption}</figcaption>}
    </figure>
  );
}

// 색상: 본인=연한 초록, 나머지는 순서대로 남색/파랑/주황
function colorMap(peers: Peer[]): Record<string, string> {
  const m: Record<string, string> = {};
  let i = 0;
  for (const p of peers) m[p.code] = p.isSelf ? SELF : PEER_COLORS[i++ % PEER_COLORS.length];
  return m;
}

// 차트에 실제로 그려지는 구간(최근 5년). 단위 선택과 PeerLine이 같은 창을 봐야
// 축 눈금과 데이터가 어긋나지 않는다.
function fyYears(peers: Peer[], fy: Record<string, FyPoint[]>): number[] {
  const ys = new Set<number>();
  for (const p of peers) for (const r of fy[p.code] ?? []) ys.add(r.year);
  return [...ys].sort((a, b) => a - b).slice(-5);
}

// 금액 축 단위 자동 선택 — 리포트 탭(charts.tsx pickUnit)과 같은 1조 경계.
// 원 단위 값을 받아 최댓값이 1조 이상이면 조, 아니면 억으로 그린다.
// 단위를 '조'로 고정하면 피어 전원이 1조 미만인 그룹에서 선이 전부 0.0조로 눌려
// 서로 구분되지 않는다(실측: 오픈엣지테크놀로지 그룹은 최대가 3,022억).
type AmountUnit = { scale: number; unit: string; dec: number; axisWidth: number };
function pickAmountUnit(values: (number | null | undefined)[]): AmountUnit {
  const max = values.reduce<number>((m, v) => (v == null ? m : Math.max(m, Math.abs(v))), 0);
  return max >= 1e12
    ? { scale: 1e12, unit: "조", dec: 1, axisWidth: 44 }
    : { scale: 1e8, unit: "억", dec: 0, axisWidth: 56 };
}

// FY 시계열(원 단위 필드)에서 차트에 그려질 구간만 보고 단위를 고른다.
function pickFyAmountUnit(peers: Peer[], fy: Record<string, FyPoint[]>, field: keyof FyPoint): AmountUnit {
  const years = new Set(fyYears(peers, fy));
  const vals: (number | null | undefined)[] = [];
  for (const p of peers) {
    for (const r of fy[p.code] ?? []) if (years.has(r.year)) vals.push(r[field] as number | null | undefined);
  }
  return pickAmountUnit(vals);
}

const numFmt = (v: number, dec = 3) => v.toLocaleString(undefined, { maximumFractionDigits: dec });

// ── 피어 비교 선그래프 (연도별, 최대 4사) ──
function PeerLine({ peers, fy, field, unit, scale = 1, dec = 0, axisWidth = 40, colors }: {
  peers: Peer[]; fy: Record<string, FyPoint[]>; field: keyof FyPoint;
  unit: string; scale?: number; dec?: number; axisWidth?: number; colors: Record<string, string>;
}) {
  const years = useMemo(() => fyYears(peers, fy), [peers, fy]);
  // x축 라벨은 본인(첫 피어) 시계열의 label을 따른다 — 마지막 칸이 'TTM'이다
  const labelOf = (y: number) =>
    (fy[peers[0]?.code] ?? []).find(r => r.year === y)?.label ?? String(y);
  const data = years.map(y => {
    const row: Record<string, number | string | null> = { year: y, label: labelOf(y) };
    for (const p of peers) {
      const v = (fy[p.code] ?? []).find(r => r.year === y)?.[field] as number | null | undefined;
      row[p.code] = v == null ? null : Number((v / scale).toFixed(dec));
    }
    return row;
  });
  return (
    <ResponsiveContainer>
      <LineChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
        <CartesianGrid stroke={GRID} vertical={false} />
        <XAxis dataKey="label" tick={AXIS} tickLine={false} axisLine={{ stroke: MUTE }} />
        <YAxis tick={AXIS} tickFormatter={(v: number) => `${numFmt(v)}${unit}`} tickLine={false} axisLine={false} width={axisWidth} />
        <Tooltip {...tip()} formatter={(v, n) => [`${numFmt(Number(v))}${unit}`, peers.find(p => p.code === n)?.name ?? n]} />
        <Legend wrapperStyle={{ fontSize: 11 }} formatter={(v) => peers.find(p => p.code === v)?.name ?? v} />
        {peers.map(p => (
          <Line key={p.code} type="monotone" dataKey={p.code} name={p.code} stroke={colors[p.code]}
                strokeWidth={p.isSelf ? 3 : 1.6} dot={{ r: p.isSelf ? 3 : 2 }}
                activeDot={{ r: p.isSelf ? 5 : 4 }} connectNulls />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

// ── 수익성 moat 막대 (지표 하나, 기업을 값 순위로, 본인 강조) ──
function MoatBar({ peers, ttm, field, title }: {
  peers: Peer[]; ttm: FundamentalsData["ttm"]; field: string; title: string;
}) {
  const items = peers
    .map(p => ({ name: p.name, isSelf: p.isSelf, value: (ttm[p.code] as unknown as Record<string, number | null>)?.[field] ?? null }))
    .filter(x => x.value != null)
    .sort((a, b) => (b.value as number) - (a.value as number));
  return (
    <ChartCard title={title} caption="최근 TTM 기준, 단위: %">
      <ResponsiveContainer>
        <BarChart data={items} margin={{ top: 18, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey="name" tick={AXIS} tickLine={false} axisLine={{ stroke: MUTE }} interval={0} />
          <YAxis tick={AXIS} tickFormatter={(v: number) => `${v}%`} tickLine={false} axisLine={false} width={40} />
          <Tooltip {...tip()} formatter={(v) => [`${v}%`, title]} cursor={{ fill: "#f3f4f6" }} />
          <Bar dataKey="value" radius={[8, 8, 8, 8]} maxBarSize={54}>
            {items.map((x, i) => <Cell key={i} fill={x.isSelf ? SELF_FILL : MUTE} />)}
            <LabelList dataKey="value" position="top" formatter={(v) => `${v}%`}
                       style={{ fontSize: 10, fill: "#74777d" }} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </ChartCard>
  );
}

// ── ROE·ROCE 토글 선그래프 ──
function RoeRoce({ peers, fy, colors }: {
  peers: Peer[]; fy: Record<string, FyPoint[]>; colors: Record<string, string>;
}) {
  const [metric, setMetric] = useState<"roe" | "roce">("roe");
  return (
    <ChartCard title={metric === "roe" ? "ROE (자기자본이익률)" : "ROCE (사용자본이익률)"}
               caption={metric === "roe" ? "주주 돈 100으로 1년에 몇을 버는지, 단위: %" : "빌린 돈 포함 총자본 100으로 몇을 버는지, 단위: %"}
               extra={
                 <div className="flex gap-1">
                   {(["roe", "roce"] as const).map(m => (
                     <button key={m} onClick={() => setMetric(m)}
                             className={`text-[11px] font-medium px-2 py-0.5 rounded-full border transition-colors ${
                               metric === m ? "bg-primary-fixed text-on-primary-fixed border-transparent"
                                            : "text-on-surface-variant border-outline-variant hover:text-primary"}`}>
                       {m.toUpperCase()}
                     </button>
                   ))}
                 </div>
               }>
      <PeerLine peers={peers} fy={fy} field={metric} unit="%" colors={colors} />
    </ChartCard>
  );
}

// ── 주주환원 막대 (배당+자사주매입, 10년, 본인) ──
function ShareholderBar({ data }: { data: FundamentalsData["shareholder"] }) {
  // 데이터는 억 단위. 축을 '천억'으로 고정하면 환원액이 작은 회사는 전부 0천으로 눌린다.
  // 매출 차트와 같은 기준을 쓰도록 원으로 환산해 단위를 고른 뒤 다시 억으로 되돌린다.
  const u = pickAmountUnit(data.map(d => (d.div + d.buyback) * 1e8));
  const partials = data.filter(d => d.partial);
  const div = u.scale / 1e8; // 억 → 표시단위 환산 계수 (억이면 1, 조면 10,000)
  const fmt = (v: number) => `${numFmt(v / div, u.dec)}${u.unit}`;
  return (
    <ChartCard
      title="주주환원액 (배당 + 자사주매입)"
      caption={
        <>
          현금흐름표 실측, 최근 10년, 단위: {u.unit} 원
          {partials.map(d => <span key={d.year}><br />{d.year}년은 {d.partial} 누적</span>)}
        </>
      }
      tall
    >
      <ResponsiveContainer>
        <BarChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
          {/* 분기 누적만 확인된 해를 구분하는 빗금 — 연간 막대와 나란히 두면
              급감한 것처럼 보여서, 아직 한 해가 안 끝났다는 걸 무늬로 알린다 */}
          <defs>
            <pattern id="rs-partial-div" width={6} height={6}
                     patternTransform="rotate(45)" patternUnits="userSpaceOnUse">
              <rect width={6} height={6} fill={SELF_FILL} />
              <line x1={0} y1={0} x2={0} y2={6} stroke="#ffffff" strokeWidth={2.4} />
            </pattern>
            <pattern id="rs-partial-buyback" width={6} height={6}
                     patternTransform="rotate(45)" patternUnits="userSpaceOnUse">
              <rect width={6} height={6} fill={NAVY} fillOpacity={0.78} />
              <line x1={0} y1={0} x2={0} y2={6} stroke="#ffffff" strokeWidth={2.4} />
            </pattern>
          </defs>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey="year" tick={AXIS} tickLine={false} axisLine={{ stroke: MUTE }} />
          <YAxis tick={AXIS} tickFormatter={fmt} tickLine={false} axisLine={false} width={u.axisWidth} />
          <Tooltip {...tip()} formatter={(v, n) => [fmt(Number(v)), n === "div" ? "배당" : "자사주매입"]} />
          <Legend wrapperStyle={{ fontSize: 11 }} formatter={(v) => (v === "div" ? "배당" : "자사주매입")} />
          <Bar dataKey="div" name="div" stackId="a" fill={SELF_FILL} maxBarSize={40}>
            {data.map((d, i) => (
              <Cell key={i} fill={d.partial ? "url(#rs-partial-div)" : SELF_FILL} />
            ))}
          </Bar>
          <Bar dataKey="buyback" name="buyback" stackId="a" fill={NAVY} fillOpacity={0.78}
               radius={[8, 8, 0, 0]} maxBarSize={40}>
            {data.map((d, i) => (
              <Cell key={i} fill={d.partial ? "url(#rs-partial-buyback)" : NAVY}
                    fillOpacity={d.partial ? 1 : 0.78} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </ChartCard>
  );
}

function Paras({ text }: { text: string }) {
  return (
    <div className="space-y-4">
      {text.split(/\n\s*\n/).map((p, i) => (
        <p key={i} className="text-[14px] leading-[1.8] text-on-surface-variant">{p.trim()}</p>
      ))}
    </div>
  );
}

const SECTIONS = [
  { id: "growth", label: "성장 동력" },
  { id: "profitability", label: "수익성" },
  { id: "health", label: "재무 건전성" },
  { id: "shareholder", label: "주주환원" },
] as const;

function Section({ id, title, body, children }: {
  id: string; title: string; body?: string; children: React.ReactNode;
}) {
  return (
    <section id={id} className="mb-16 scroll-mt-20">
      <h3 className="font-sans text-[22px] font-extrabold tracking-tight text-primary mb-5">{title}</h3>
      {body ? <Paras text={body} /> : <p className="text-sm text-outline">서술 준비 중이에요.</p>}
      <div className="mt-6">{children}</div>
    </section>
  );
}

// 챕터 하위탭 — 클릭 시 해당 섹션으로 부드럽게 이동 (스크롤 위치 따라 활성 표시)
function ChapterNav({ active, onJump }: { active: string; onJump: (id: string) => void }) {
  return (
    <nav className="mb-8 flex flex-wrap gap-2 border-b border-outline-variant pb-4">
      {SECTIONS.map(s => (
        <button key={s.id} onClick={() => onJump(s.id)}
                className={`rounded-full px-3.5 py-1.5 text-xs font-medium transition-colors ${
                  active === s.id
                    ? "bg-primary text-on-primary"
                    : "bg-surface-container-low text-on-surface-variant hover:text-primary"}`}>
          {s.label}
        </button>
      ))}
    </nav>
  );
}

export default function FundamentalsTab({ stockCode, companyName }: {
  stockCode: string;
  companyName: string;
}) {
  const [d, setD] = useState<FundamentalsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [active, setActive] = useState<string>("growth");

  useEffect(() => {
    let alive = true;
    setLoading(true);
    loadFundamentals(supabaseBrowser(), stockCode)
      .then(res => { if (alive) setD(res); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [stockCode]);

  // 스크롤 위치에 따라 활성 챕터 추적 (하위탭 하이라이트)
  useEffect(() => {
    if (!d) return;
    const obs = new IntersectionObserver(
      entries => {
        const vis = entries.filter(e => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (vis[0]) setActive(vis[0].target.id);
      },
      { rootMargin: "-25% 0px -65% 0px" },
    );
    SECTIONS.forEach(s => { const el = document.getElementById(s.id); if (el) obs.observe(el); });
    return () => obs.disconnect();
  }, [d]);

  const jump = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });

  if (loading) return <div className="py-24 text-center text-sm text-outline">불러오는 중…</div>;
  if (!d || Object.keys(d.narratives).length === 0)
    return <div className="py-24 text-center text-on-surface-variant">아직 이 종목의 펀더멘탈 분석이 없어요.</div>;

  const { peers, fy, ttm, narratives, shareholder } = d;
  const colors = colorMap(peers);
  // 피어 규모에 맞춰 매출 축 단위를 조/억 중에 고른다(소형주 그룹이 0.0조로 뭉개지지 않게)
  const revUnit = pickFyAmountUnit(peers, fy, "revenue");
  const writtenAt = d.createdAt
    ? new Date(d.createdAt).toLocaleDateString("ko-KR", { timeZone: "Asia/Seoul", year: "numeric", month: "long", day: "numeric" })
    : null;

  return (
    <div className="article-canvas">
      <div className="flex items-center justify-between gap-3 mb-2">
        <h2 className="font-serif text-2xl md:text-[28px] font-bold tracking-tight text-primary">
          {companyName} 펀더멘탈
        </h2>
        {/* 펀더멘탈 탭이 바로 열리는 딥링크 복사 */}
        <ShareButton stockCode={stockCode} path={`/stock/${stockCode}?tab=fundamentals`} />
      </div>
      {writtenAt && (
        <p className="text-[13px] text-outline mb-5">
          by ReadingStock&apos;s Analyst&ensp;&ensp;{writtenAt}에 작성되었습니다.
        </p>
      )}

      <ChapterNav active={active} onJump={jump} />

      {/* 1. 성장동력 */}
      <Section id="growth" title="매출 성장, 성장 동력은?" body={narratives.growth}>
        <div className="grid gap-4 md:grid-cols-2">
          <ChartCard title="매출액" caption={`연간, 단위: ${revUnit.unit} 원`}>
            <PeerLine peers={peers} fy={fy} field="revenue" unit={revUnit.unit}
                      scale={revUnit.scale} dec={revUnit.dec} axisWidth={revUnit.axisWidth} colors={colors} />
          </ChartCard>
          <ChartCard title="매출 성장률 (YoY)" caption="전년 대비, 단위: %">
            <PeerLine peers={peers} fy={fy} field="revenue_growth" unit="%" colors={colors} />
          </ChartCard>
        </div>
      </Section>

      {/* 2. 수익성 */}
      <Section id="profitability" title="영업이익률과 마진, 얼마나 남기나?" body={narratives.profitability}>
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          <MoatBar peers={peers} ttm={ttm} field="gross_margin" title="매출총이익률" />
          <MoatBar peers={peers} ttm={ttm} field="op_margin" title="영업이익률" />
          <MoatBar peers={peers} ttm={ttm} field="net_margin" title="순이익률" />
          <MoatBar peers={peers} ttm={ttm} field="fcf_margin" title="FCF 마진" />
          <MoatBar peers={peers} ttm={ttm} field="capex_sales" title="Capex / 매출" />
          <RoeRoce peers={peers} fy={fy} colors={colors} />
        </div>
      </Section>

      {/* 3. 재무건전성 */}
      <Section id="health" title="부채비율과 재무 건전성" body={narratives.health}>
        <div className="grid gap-4 md:grid-cols-3">
          <ChartCard title="부채비율" caption="부채 / 자기자본, 단위: %">
            <PeerLine peers={peers} fy={fy} field="debt_equity" unit="%" colors={colors} />
          </ChartCard>
          <ChartCard title="이자보상배율" caption="영업이익 / 이자비용, 단위: 배">
            <PeerLine peers={peers} fy={fy} field="interest_cov" unit="배" dec={1} colors={colors} />
          </ChartCard>
          <ChartCard title="유동비율" caption="유동자산 / 유동부채, 단위: %">
            <PeerLine peers={peers} fy={fy} field="current_ratio" unit="%" colors={colors} />
          </ChartCard>
        </div>
      </Section>

      {/* 4. 주주환원 */}
      <Section id="shareholder" title="배당과 자사주, 주주환원은?" body={narratives.shareholder}>
        <div className="grid gap-4 md:grid-cols-2">
          <ChartCard title="FCF 수익률" caption={`${peers[0]?.name ?? ""} 단독, 시총 대비 FCF, 단위: %`}>
            <PeerLine peers={peers.slice(0, 1)} fy={fy} field="fcf_yield" unit="%" dec={1} colors={colors} />
          </ChartCard>
          {shareholder.length ? <ShareholderBar data={shareholder} /> : (
            <div className="p-5 text-sm text-on-surface-variant">
              현금흐름표에서 배당 지급이나 자사주 매입 금액을 따로 확인할 수 없어요.
            </div>
          )}
        </div>
      </Section>

      {/* 하단: 워칭 + 공유하기 (리포트 탭 하단과 동일 구성) + 디스클레이머 */}
      <div className="mt-12 flex justify-center items-center gap-2">
        <WatchButton stockCode={stockCode} />
        <ShareButton stockCode={stockCode} path={`/stock/${stockCode}?tab=fundamentals`} />
      </div>
      {/* 하단 고지 — 리포트 탭과 같은 문구 (components/Disclaimer.tsx) */}
      <Disclaimer className="mt-8" />
    </div>
  );
}
