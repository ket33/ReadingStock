import { NextResponse } from "next/server";
import { revalidatePath } from "next/cache";
import { createClient } from "@supabase/supabase-js";
import { SITE_URL, SITE_NAME } from "@/lib/seo";

export const maxDuration = 300;

function configured(request: Request) {
  const secret = process.env.CRON_SECRET;
  if (!secret || request.headers.get("authorization") !== "Bearer " + secret)
    return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  if (!process.env.NEXT_PUBLIC_SUPABASE_URL || !process.env.SUPABASE_SERVICE_KEY || !process.env.RESEND_API_KEY)
    return NextResponse.json({ error: "server not configured" }, { status: 503 });
  return null;
}

// 발송 기능이 없는 사전 확인. 구버전 일괄 발송 API에는 POST하지 않는다.
export async function GET(request: Request) {
  return configured(request) ?? NextResponse.json({ mode: "approved-one-v1" }, {
    headers: { "Cache-Control": "private, no-store" },
  });
}

export async function POST(request: Request) {
  const failure = configured(request);
  if (failure) return failure;
  const input = await request.json().catch(() => null);
  if (input?.mode !== "approved-one-v1" || !Number.isSafeInteger(input.id) || input.id <= 0 ||
      typeof input.rcept_no !== "string" || !/^\d{14}$/.test(input.rcept_no) ||
      typeof input.stock_code !== "string" || !/^[0-9A-Z]{6}$/.test(input.stock_code) ||
      typeof input.title !== "string" || !input.title || typeof input.body !== "string" || !input.body)
    return NextResponse.json({ error: "one approved article required" }, { status: 400 });

  const db = createClient(process.env.NEXT_PUBLIC_SUPABASE_URL!, process.env.SUPABASE_SERVICE_KEY!, {
    auth: { autoRefreshToken: false, persistSession: false },
  });
  const unavailable = () => NextResponse.json({ error: "incomplete" }, { status: 503 });
  const { data: article, error } = await db.from("company_news")
    .select("id,stock_code,title,body,created_at,published_at,notified_at")
    .eq("id", input.id).eq("stock_code", input.stock_code).eq("rcept_no", input.rcept_no)
    .eq("is_fallback", false).lte("published_at", new Date().toISOString()).maybeSingle();
  if (error) return unavailable();
  if (!article || input.title !== article.title || input.body !== article.body)
    return NextResponse.json({ error: "publication mismatch" }, { status: 409 });
  if (article.notified_at) return NextResponse.json({ alreadyProcessed: true, sent: 0 });
  // 재시도는 Resend 중복 방지 기간 안에서만 허용한다.
  if (!(Date.now() - Date.parse(article.created_at) < 23 * 3600000))
    return NextResponse.json({ error: "review delivery log first" }, { status: 409 });

  const code = article.stock_code;
  revalidatePath("/stock/" + code);
  revalidatePath("/");
  const ids = new Set<string>();
  for (let from = 0; ; from += 500) {
    const page = await db.from("watchlist").select("user_id").eq("stock_code", code)
      .order("user_id").range(from, from + 499);
    if (page.error || !page.data) return unavailable();
    for (const w of page.data) ids.add(w.user_id);
    if (page.data.length < 500) break;
  }
  const addresses = new Set<string>();
  let sent = 0, failed = 0;
  for (const uid of ids) {
    try {
      const { data, error } = await db.auth.admin.getUserById(uid);
      if (error) { failed++; continue; }
      const user = data.user;
      const email = user?.email?.toLowerCase().trim();
      if (!email || !user?.email_confirmed_at || user.user_metadata?.marketing_opt_in !== true ||
          addresses.has(email)) continue;
      const current = await db.from("watchlist").select("user_id")
        .eq("stock_code", code).eq("user_id", uid).limit(1);
      if (current.error || !current.data) { failed++; continue; }
      if (!current.data.length) continue;
      addresses.add(email);
      const link = SITE_URL + "/stock/" + code + "?tab=news&news=" + article.id;
      const result = await fetch("https://api.resend.com/emails", {
        method: "POST",
        headers: {
          Authorization: "Bearer " + process.env.RESEND_API_KEY,
          "Content-Type": "application/json",
          "Idempotency-Key": "news/" + article.id + "/" + uid,
        },
        body: JSON.stringify({
          from: process.env.RESEND_FROM ?? SITE_NAME + " <no-reply@readingstock.com>",
          to: [email],
          subject: "[Reading Stock] " + article.title.replace(/[\r\n]/g, " "),
          text: article.title + "\n\n" + article.body + "\n\n사이트에서 원문 보기\n" + link +
            "\n\n관심종목에 등록하고 이메일 수신에 동의한 회원에게 보내는 공시 소식입니다.\n수신 설정 변경 " + SITE_URL + "/settings",
        }),
        signal: AbortSignal.timeout(12000),
      });
      if (result.ok) sent++;
      else failed++;
      await new Promise(resolve => setTimeout(resolve, 550));
    } catch { failed++; }
  }
  if (failed) return NextResponse.json({ sent, failed }, { status: 503 });
  const stamp = await db.from("company_news").update({ notified_at: new Date().toISOString() })
    .eq("id", article.id).is("notified_at", null).select("id").maybeSingle();
  if (stamp.error || !stamp.data) return unavailable();
  return NextResponse.json({ sent, failed });
}
