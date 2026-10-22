// 관리자 페이지 — 업로드 & 데이터 열람
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ---- 업로드 ----
const uploadForm = document.getElementById('upload-form');
const uploadResult = document.getElementById('upload-result');

uploadForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const fileInput = document.getElementById('file');
  if (!fileInput.files.length) {
    uploadResult.innerHTML = '<div class="notice warn">파일을 선택해 주세요.</div>';
    return;
  }
  const fd = new FormData();
  fd.append('file', fileInput.files[0]);
  uploadResult.innerHTML = '<div class="notice">업로드 중...</div>';
  try {
    const res = await fetch('/admin/upload', { method: 'POST', body: fd });
    const data = await res.json();
    if (!data.ok) {
      uploadResult.innerHTML = `<div class="notice warn">${esc(data.message)}</div>`;
      return;
    }
    let warnHtml = '';
    if (data.warnings && data.warnings.length) {
      warnHtml = `<div class="warnings">컬럼 형식 경고 (데이터는 등록됨):
        <ul>${data.warnings.map(w => `<li>${esc(w)}</li>`).join('')}</ul></div>`;
    }
    uploadResult.innerHTML = `<div class="notice">${esc(data.message)}</div>${warnHtml}`;
    state.page = 1;
    loadData();
  } catch (err) {
    uploadResult.innerHTML = '<div class="notice warn">업로드 중 오류가 발생했습니다.</div>';
  }
});

// ---- 데이터 열람 ----
const state = { page: 1 };
const tbody = document.querySelector('#data-table tbody');
const dataInfo = document.getElementById('data-info');
const pageLabel = document.getElementById('page-label');
const dongSel = document.getElementById('f-dong');

let dongLoaded = false;

function params() {
  const p = new URLSearchParams();
  p.set('page', state.page);
  const q = document.getElementById('f-q').value.trim();
  if (q) p.set('q', q);
  if (dongSel.value) p.set('dong', dongSel.value);
  const si = document.getElementById('f-si').value;
  if (si) p.set('시행자지정', si);
  const dae = document.getElementById('f-dae').value;
  if (dae) p.set('조합원대표', dae);
  return p.toString();
}

async function loadData() {
  const res = await fetch('/admin/data?' + params());
  const data = await res.json();
  if (!data.ok) {
    dataInfo.textContent = data.message || '불러오기 실패';
    return;
  }

  if (!dongLoaded && data.dong_list) {
    for (const d of data.dong_list) {
      const opt = document.createElement('option');
      opt.value = d; opt.textContent = d + '동';
      dongSel.appendChild(opt);
    }
    dongLoaded = true;
  }

  tbody.innerHTML = data.rows.map(r => {
    const cls = [];
    if (r.조합원대표 === 'O') cls.push('rep-row');
    // 검색 시, 검색어에 직접 매칭된 행을 강조
    if (r._직접매칭) cls.push('hit-row');
    return `
    <tr class="${cls.join(' ')}">
      <td>${esc(r.시행자지정)}</td>
      <td>${esc(r.조합원대표)}</td>
      <td>${esc(r.조합원연번)}</td>
      <td>${esc(r.동)}</td>
      <td>${esc(r.호)}</td>
      <td>${esc(r.이름)}</td>
      <td>${esc(r.소유형태)}</td>
      <td>${esc(r.다물권자)}</td>
      <td>${esc(r.대표자)}</td>
      <td class="wrap-cell">${esc(r.실거주지)}</td>
      <td>${esc(r.우편번호)}</td>
      <td class="wrap-cell">${esc(r.등기상주소)}</td>
    </tr>`;
  }).join('');

  const totalPages = Math.max(1, Math.ceil(data.total / data.per));
  const q = document.getElementById('f-q').value.trim();
  if (q) {
    dataInfo.innerHTML =
      `검색 결과 ${data.total}건 (검색어 직접 매칭 + 같은 조합원연번 그룹 포함) / 전체 ${data.all_total}건` +
      ` <span class="hit-legend">■ 검색어 직접 매칭 행</span>`;
  } else {
    dataInfo.textContent = `필터 결과 ${data.total}건 / 전체 ${data.all_total}건`;
  }
  pageLabel.textContent = `${data.page} / ${totalPages} 페이지`;
  document.getElementById('prev-page').disabled = data.page <= 1;
  document.getElementById('next-page').disabled = data.page >= totalPages;
  state.totalPages = totalPages;
}

// 이벤트
['f-q', 'f-dong', 'f-si', 'f-dae'].forEach(id => {
  const el = document.getElementById(id);
  const evt = el.tagName === 'SELECT' ? 'change' : 'input';
  let t;
  el.addEventListener(evt, () => {
    clearTimeout(t);
    t = setTimeout(() => { state.page = 1; loadData(); }, 250);
  });
});
document.getElementById('f-reset').addEventListener('click', () => {
  document.getElementById('f-q').value = '';
  dongSel.value = ''; document.getElementById('f-si').value = '';
  document.getElementById('f-dae').value = '';
  state.page = 1; loadData();
});
document.getElementById('prev-page').addEventListener('click', () => {
  if (state.page > 1) { state.page--; loadData(); }
});
document.getElementById('next-page').addEventListener('click', () => {
  if (state.page < state.totalPages) { state.page++; loadData(); }
});

loadData();

// ---- 접속/조회 로그 ----
const logTbody = document.querySelector('#log-table tbody');
const logInfo = document.getElementById('log-info');
const logEvent = document.getElementById('log-event');
const logEnc = document.getElementById('log-enc');

async function loadLogs() {
  const p = new URLSearchParams();
  if (logEvent.value) p.set('event', logEvent.value);
  let data;
  try {
    const res = await fetch('/admin/logs?' + p.toString());
    data = await res.json();
  } catch (err) {
    logInfo.textContent = '로그 불러오기 실패';
    return;
  }
  if (!data.ok) { logInfo.textContent = data.message || '로그 불러오기 실패'; return; }

  logEnc.textContent = data.encrypted
    ? '· 소스 데이터 암호화 저장 중'
    : '· ⚠ 평문 저장(DATA_KEY 미설정)';

  logTbody.innerHTML = data.logs.map(l => {
    const okTxt = l.ok === false
      ? '<span style="color:#b42318">실패</span>'
      : '<span style="color:#1a7f4b">성공</span>';
    const note = l.accuracy || l.message
      || (l.filename ? `${esc(l.filename)} (${l.count}건)` : '')
      || (l.count != null ? `${l.count}건` : '');
    return `
    <tr>
      <td>${esc(l.ts)}</td>
      <td>${esc(l.event_label || l.event)}</td>
      <td>${okTxt}</td>
      <td>${esc(l.dong)}</td>
      <td>${esc(l.ho)}</td>
      <td>${esc(l.name)}</td>
      <td class="wrap-cell">${esc(note)}</td>
      <td class="mono">${esc(l.birth6_hash)}</td>
      <td class="mono">${esc(l.ip)}</td>
    </tr>`;
  }).join('');

  logInfo.textContent = `로그 ${data.total}건 (최신순, 최대 1000건)`;
}

logEvent.addEventListener('change', loadLogs);
document.getElementById('log-refresh').addEventListener('click', loadLogs);
loadLogs();
