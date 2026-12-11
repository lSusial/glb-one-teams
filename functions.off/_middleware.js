// functions/_middleware.js — 사이트 전체 앞에서 도는 간단 접속 관문 (Cloudflare Pages Functions)
//
// - @kbfg.com 이메일 + 공용 비밀번호(env.GATE_PASSWORD)가 맞으면 30일 쿠키 발급 후 원래 주소로 이동
// - 이메일은 형식(도메인)만 확인하고 어디에도 저장·기록하지 않는다
// - 비밀번호는 코드에 두지 않는다: wrangler pages secret put GATE_PASSWORD --project-name kb-global-daily
// - 비밀번호가 설정되지 않았으면 전부 503 (열린 채로 배포되지 않도록)
// - 쿠키 서명에 비밀번호를 쓰므로, 비밀번호를 바꾸면 전원 재로그인

const DAYS = 30;                       // 로그인 유지 기간(발급 시점 기준 고정 만료)
const COOKIE = '__Host-gate';
const DOMAIN = '@kbfg.com';

async function sign(secret, data) {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(data));
  return btoa(String.fromCharCode(...new Uint8Array(sig)));
}

async function hasValidCookie(cookie, secret) {
  const m = /(?:^|;\s*)__Host-gate=(\d+)\.([^;]+)/.exec(cookie || '');
  if (!m || Date.now() > Number(m[1])) return false;           // 없거나 만료
  return (await sign(secret, m[1])) === m[2];                   // 위조 여부
}

// 로그인 전에는 shared-tokens.css도 관문 뒤라 못 불러오므로 토큰 값을 인라인으로 둔다
const loginPage = (err = '') => new Response(`<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · KB Global One Team</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:#FBFCFE;color:#152048;
       font:15px/1.6 'Pretendard Variable',Pretendard,-apple-system,BlinkMacSystemFont,'Segoe UI','Apple SD Gothic Neo','Malgun Gothic',sans-serif}
  form{width:100%;max-width:360px;background:#fff;border-radius:22px;padding:32px 28px;
       box-shadow:0 2px 16px rgba(20,32,72,.055),0 1px 3px rgba(20,32,72,.04)}
  .brand{display:inline-block;background:#FFB300;color:#15294D;font-weight:700;font-size:12px;
         letter-spacing:.04em;border-radius:9px;padding:3px 10px}
  h1{font-size:20px;margin:12px 0 4px;color:#15294D}
  p.sub{margin:0 0 22px;color:#7A8699;font-size:13px}
  label{display:block;font-size:13px;font-weight:600;color:#33415C;margin:14px 0 6px}
  input{width:100%;font:inherit;padding:11px 14px;border:1px solid #E3E8F0;border-radius:12px;background:#fff;color:inherit}
  input:focus{outline:2px solid #FFB300;outline-offset:1px;border-color:transparent}
  button{width:100%;margin-top:22px;padding:12px;font:inherit;font-weight:700;border:0;border-radius:12px;
         background:#15294D;color:#fff;cursor:pointer}
  button:hover{background:#1E3565}
  .err{margin:14px 0 0;padding:9px 12px;border-radius:9px;background:#FDECEE;color:#E20817;font-size:13px}
</style></head><body>
<form method="post">
  <span class="brand">KB</span>
  <h1>Global One Team</h1>
  <p class="sub">Sign in with your @kbfg.com email.</p>
  <label for="email">Email</label>
  <input id="email" name="email" type="email" placeholder="name@kbfg.com" autocomplete="username" required autofocus>
  <label for="pw">Password</label>
  <input id="pw" name="pw" type="password" autocomplete="current-password" required>
  <button>Sign in</button>
  ${err ? `<p class="err">${err}</p>` : ''}
</form>
</body></html>`, {
  status: err ? 401 : 200,
  headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
});

export async function onRequest({ request, next, env }) {
  const secret = env.GATE_PASSWORD;
  if (!secret) return new Response('Not configured', { status: 503 });
  const url = new URL(request.url);

  if (url.pathname === '/login') {
    if (request.method !== 'POST') return loginPage();
    const f = await request.formData().catch(() => new FormData());
    const email = String(f.get('email') || '').trim().toLowerCase();
    if (!email.endsWith(DOMAIN) || f.get('pw') !== secret)
      return loginPage('Invalid email or password.');
    const exp = String(Date.now() + DAYS * 864e5);
    const back = url.searchParams.get('return') || '/';
    return new Response(null, { status: 302, headers: {
      Location: /^\/(?![\/\\])/.test(back) ? back : '/',       // 내부 경로만(오픈 리다이렉트 방지)
      'Set-Cookie': `${COOKIE}=${exp}.${await sign(secret, exp)}; Path=/; ` +
                    `Max-Age=${DAYS * 86400}; HttpOnly; Secure; SameSite=Lax`,
    }});
  }

  if (await hasValidCookie(request.headers.get('Cookie'), secret)) return next();
  return Response.redirect(`${url.origin}/login?return=` +
    encodeURIComponent(url.pathname + url.search), 302);
}
