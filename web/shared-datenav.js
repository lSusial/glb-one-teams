// web/shared-datenav.js — 날짜(전일자) 선택기 (공용)
// 백엔드는 archive/YYYY-MM-DD/*.json + archive/dates.json 로 날짜별 스냅샷을 보관하고,
// 각 화면은 ?date= 쿼리를 읽어 해당 아카이브를 불러온다. 이 스크립트는 헤더의
// #datenav 컨테이너에 날짜 드롭다운을 그려서, 화면에서 직접 과거 날짜로 전환하게 한다.
// (2026-09 UI 리디자인 때 빠졌던 날짜 선택 UI 복구 — 백엔드는 그대로였음)
(function () {
  var MIN_DATE = '2026-10-01';   // 날짜 선택기에 보여줄 가장 이른 날짜
  function init() {
    var host = document.getElementById('datenav');
    if (!host) return;
    var P = new URLSearchParams(location.search);
    var EN = P.get('lang') === 'en';
    var cur = P.get('date'); // 없으면 최신
    fetch('archive/dates.json')
      .then(function (r) { return r.json(); })
      .then(function (dates) {
        if (!Array.isArray(dates)) return;
        // 10월 이전 아카이브는 빠진 날짜가 많아 선택지에서 뺀다(2026-12-17 — 아카이브 파일은 그대로 둠)
        dates = dates.filter(function (d) { return d >= MIN_DATE; });
        if (!dates.length) return;
        var latest = dates[0]; // dates.json은 최신순
        if (!cur) staleBanner(latest, EN);
        var sel = document.createElement('select');
        sel.className = 'dnav-sel';
        sel.setAttribute('aria-label', EN ? 'Select date' : '날짜 선택');
        dates.forEach(function (d, i) {
          var o = document.createElement('option');
          o.value = d;
          o.textContent = d + (i === 0 ? (EN ? '  (latest)' : '  (최신)') : '');
          if ((cur || latest) === d) o.selected = true;
          sel.appendChild(o);
        });
        sel.addEventListener('change', function () {
          var np = new URLSearchParams(location.search);
          if (sel.value === latest) np.delete('date'); else np.set('date', sel.value);
          location.search = np.toString(); // 리로드
        });
        host.appendChild(sel);
      })
      .catch(function () { /* 아카이브 미제공(오프라인 등) → 선택기 미표시 */ });
  }
  // 새벽 정기 실행이 실패하면 화면이 전날 데이터로 남는다(2026-12-13) — 최신 화면에서 오늘(KST) 06시가
  // 지났는데 최신 스냅샷이 오늘이 아니면 안내한다.
  function staleBanner(latest, EN) {
    var kst = new Date(Date.now() + 9 * 3600 * 1000);
    var today = kst.toISOString().slice(0, 10);
    if (latest >= today || kst.getUTCHours() < 6) return;
    var hd = document.querySelector('.hd');
    if (!hd) return;
    var b = document.createElement('div');
    b.setAttribute('role', 'status');
    b.style.cssText = 'margin:8px 0 4px;padding:9px 12px;border-radius:10px;background:#FFF4D6;color:#7A5200;font-size:12.5px;line-height:1.5';
    b.textContent = EN
      ? '⚠ Today\'s update is delayed. This page shows data as of ' + latest + '.'
      : '⚠ 오늘 데이터 갱신이 지연되고 있습니다. 현재 화면은 ' + latest + ' 기준입니다.';
    hd.insertAdjacentElement('afterend', b);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
