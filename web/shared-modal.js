// web/shared-modal.js — 기사 상세 모달 공용 컴포넌트 (2026-08-27)
// 브리프(brief.html)·현지언론(countries.html)·모니터링(topics.html) 공통 사용.
// 각 페이지는 이 파일을 <script src="shared-modal.js"></script>로 불러온 뒤
// openArticleModal(article)을 호출하기만 하면 된다 — 모달 DOM·스타일은 최초
// 호출 시 이 스크립트가 알아서 만든다(페이지마다 중복 구현 금지).
//
// article 필드(전부 선택):
//   t                         제목
//   q / q_en                  요약(기본)
//   expanded_summary / _en    있으면 q보다 우선 사용(10~20줄 다출처 종합, llm_expand.py — 노출 기사만 생성)
//   rl / source_links         관련 기사 배열 [{t,u,src}] — 없으면 u 1건으로 폴백
//   u, src, d                 원문 링크·출처·날짜
//   c                         주제 배지(공백구분 ui키: economy/markets/tech/geopolitics/policy/society/reg/deal/incident)
//   category                  단일 카테고리 라벨(c가 없을 때, 브리프 핵심용)
(function () {
  const EN = new URLSearchParams(location.search).get('lang') === 'en';
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  const TAG_KO = { economy: '경제', markets: '금융시장', tech: '기술·디지털', geopolitics: '지정학', policy: '정책·규제', society: '사회·문화',
                    reg: '규제', deal: '거래·투자', incident: '사건사고' };
  const TAG_EN = { economy: 'Economy', markets: 'Financial Markets', tech: 'Technology', geopolitics: 'Geopolitics', policy: 'Policy', society: 'Society',
                    reg: 'Regulation', deal: 'Deals', incident: 'Incidents' };
  const TAG_COLOR = { economy: '#2b5f9e', markets: '#2f7d4f', tech: '#6a3fb5', geopolitics: '#7a5230', policy: '#b23b3b', society: '#4a5568',
                       reg: '#b23b3b', deal: '#2f7d4f', incident: '#7a5230',
                       // 브리프 "오늘의 글로벌 핵심"(daily_highlights.category, 단일값·한/영 라벨 그대로 표시)용
                       '금리': '#2b5f9e', 'FX': '#1f7a6c', '규제': '#b23b3b', '시장': '#2f7d4f', '디지털': '#6a3fb5', '지정학': '#7a5230',
                       'Rates': '#2b5f9e', 'Markets': '#2f7d4f', 'Regulation': '#b23b3b', 'Digital': '#6a3fb5', 'Geopolitics': '#7a5230' };

  function ensureDom() {
    if (!document.getElementById('sharedModalStyle')) {
      const style = document.createElement('style');
      style.id = 'sharedModalStyle';
      style.textContent = `
        #sharedArtOv{position:fixed;inset:0;background:rgba(20,18,15,.55);display:none;align-items:center;justify-content:center;padding:28px 20px;z-index:9999}
        #sharedArtOv.on{display:flex}
        .sh-modal{background:#fff;border-radius:14px;max-width:640px;width:100%;max-height:78vh;max-height:78dvh;overflow:auto;padding:22px 24px;position:relative;
          font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Malgun Gothic","Apple SD Gothic Neo",sans-serif;color:#2b2926;font-size:14px}
        .sh-modal .sh-x{position:sticky;top:-4px;float:right;z-index:2;width:40px;height:40px;margin:-8px -12px 0 0;display:grid;place-items:center;cursor:pointer;color:#8a857e;font-size:24px;line-height:1;border:none;background:rgba(255,255,255,.92);border-radius:50%;box-shadow:0 1px 6px rgba(20,18,15,.10)}
        .sh-modal .sh-hd{background:#f8f5f0;border-radius:10px;padding:14px 16px;margin:-2px 0 16px}
        .sh-modal .sh-meta{font-size:11px;color:#7a746c;margin-bottom:6px}
        .sh-modal .sh-cat{display:inline-block;font-size:10.5px;font-weight:800;color:#fff;border-radius:20px;padding:2px 9px;margin-right:5px}
        .sh-modal .sh-cat.sh-cat2{background:transparent;border:1px solid;font-weight:600;padding:1px 8px;opacity:.75}
        .sh-modal h2{font-size:17px;margin:8px 0 0;line-height:1.4}
        .sh-modal .sh-lb{font-size:11px;font-weight:800;color:#7a746c;margin:14px 0 6px}
        .sh-modal .sh-sum{font-size:13px;line-height:1.7;color:#2a2c32;white-space:pre-line}
        .sh-modal .sh-lk{display:block;border:1px solid #e8e4dd;border-radius:8px;padding:9px 11px;margin-top:7px;text-decoration:none;color:inherit}
        .sh-modal .sh-lk .sh-lks{font-size:10.5px;color:#7a746c}
        .sh-modal .sh-lk .sh-lkt{font-size:12.5px;font-weight:600;margin-top:1px;color:#2b2926}
        .sh-empty{color:#7a746c;font-size:12px}
        .sh-modal .sh-ai{font-size:11px;color:#8a857e;margin-top:8px;line-height:1.5}
        @media(max-width:520px){ .sh-modal{padding:16px} }
      `;
      document.head.appendChild(style);
    }
    if (document.getElementById('sharedArtOv')) return;
    const ov = document.createElement('div');
    ov.id = 'sharedArtOv';
    ov.innerHTML = '<div class="sh-modal" id="sharedArtModal"></div>';
    document.body.appendChild(ov);
    ov.addEventListener('click', e => { if (e.target === ov) window.closeArticleModal(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') window.closeArticleModal(); });
  }

  function tagBadges(cstr, secondary) {
    return (cstr || '').split(/\s+/).filter(Boolean).map(k => {
      const label = EN ? TAG_EN[k] : TAG_KO[k];
      if (!label) return '';
      const col = TAG_COLOR[k] || '#7a746c';
      return secondary
        ? `<span class="sh-cat sh-cat2" style="color:${col};border-color:${col}">${esc(label)}</span>`
        : `<span class="sh-cat" style="background:${col}">${esc(label)}</span>`;
    }).join('');
  }

  window.openArticleModal = function (article) {
    ensureDom();
    const a = article || {};
    const summary = EN ? (a.expanded_summary_en || a.expanded_summary || a.q_en || a.q)
                        : (a.expanded_summary || a.expanded_summary_en || a.q || a.q_en);
    const relRaw = (a.rl && a.rl.length) ? a.rl : ((a.source_links && a.source_links.length) ? a.source_links : null);
    const rel = relRaw || (a.u ? [{ t: a.t, t_en: a.t_en, u: a.u, src: a.src }] : []);
    const links = rel.map(r => `<a class="sh-lk" href="${esc(r.u)}" target="_blank" rel="noopener">
        ${r.src ? `<div class="sh-lks">${esc(r.src)}</div>` : ''}<div class="sh-lkt">${esc((EN && r.t_en) || r.t || r.title || r.u)}</div></a>`).join('');
    const catBadges = a.c ? tagBadges(a.c) + tagBadges(a.c2, true)
      : (a.category ? `<span class="sh-cat" style="background:${TAG_COLOR[a.category] || '#7a746c'}">${esc(a.category)}</span>` : '');
    const meta = [a.src, a.d].filter(Boolean).map(esc).join(' · ');

    document.getElementById('sharedArtModal').innerHTML = `
      <button class="sh-x" onclick="closeArticleModal()" aria-label="Close">×</button>
      <div class="sh-hd">
        ${meta ? `<div class="sh-meta">${meta}</div>` : ''}
        ${catBadges}
        <h2>${esc((EN ? (a.t_en || a.t) : (a.t || a.t_en)) || '')}</h2>
      </div>
      <div class="sh-lb">${EN ? 'Summary' : '요약'}</div>
      <div class="sh-sum">${summary ? (window.glossarize ? window.glossarize(esc(summary)) : esc(summary)) : `<span class="sh-empty">${EN ? '(No summary available.)' : '(요약 정보가 없습니다.)'}</span>`}</div>
      <div class="sh-ai">${EN ? 'AI-generated summary/translation of the source article for reference only — not an official KB view. Check the original for exact figures.'
                              : 'AI가 원문을 요약·번역한 참고 자료이며 KB의 공식 의견이 아닙니다. 정확한 수치는 원문을 확인하세요.'}</div>
      <div class="sh-lb">${EN ? 'Related Articles' : '관련 기사 링크'}</div>
      ${links || `<div class="sh-empty">${EN ? 'No related articles.' : '관련 기사가 없습니다.'}</div>`}
    `;
    document.getElementById('sharedArtOv').classList.add('on');
  };

  window.closeArticleModal = function () {
    const ov = document.getElementById('sharedArtOv');
    if (ov) ov.classList.remove('on');
  };
})();
