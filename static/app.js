// 소유자 페이지 — 실거주지 확인
const form = document.getElementById('lookup-form');
const resultEl = document.getElementById('result');

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function renderError(message) {
  resultEl.innerHTML = `
    <div class="result-card result-error">
      <div class="result-body">${esc(message)}</div>
    </div>`;
}

function renderGroup(group) {
  if (!group || !group.length) return '';
  const rows = group.map(r => `
    <tr class="${r.대표자 === 'O' ? 'rep-row' : ''}">
      <td>${esc(r.dong_ho)}</td>
      <td>${esc(r.이름)}</td>
      <td>${esc(r.소유형태)}</td>
      <td>${esc(r.다물권자)}</td>
      <td>${esc(r.대표자)}</td>
      <td class="wrap-cell">${esc(r.실거주지)}</td>
      <td>${esc(r.우편번호)}</td>
    </tr>`).join('');
  return `
    <div class="group-title">동일 조합원연번(B) 전체 소유자 목록</div>
    <div class="table-scroll">
      <table class="group-table">
        <thead>
          <tr>
            <th>소유지 동-호</th><th>이름</th><th>소유형태</th>
            <th>다물권자</th><th>대표자</th><th>실거주지</th><th>우편번호</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}

function renderResult(d) {
  if (!d.ok) { renderError(d.message); return; }

  const sharedNote = d.shared_name
    ? `<dt>실거주지 출처</dt><dd>공유자 ${esc(d.shared_name)} 기준</dd>` : '';
  const residence = d.residence || '<span style="color:var(--muted);font-weight:400">등록된 실거주지 정보가 없습니다</span>';

  const mailNote = d.residence
    ? '<p class="mail-note">표시된 실거주지 주소로 우편물이 발송될 예정입니다.<br>실거주지 주소 변경이 필요하면 얼마집 앱에 업데이트 부탁드립니다.</p>'
    : '';

  resultEl.innerHTML = `
    <div class="result-card">
      <div class="result-head">
        <h2>확인 결과</h2>
        <span class="badge ${d.accuracy_class}">${esc(d.accuracy)}</span>
      </div>
      <div class="result-body">
        ${mailNote}
        <dl class="kv">
          <dt>소유지 동-호수</dt><dd>${esc(d.dong_ho)}</dd>
          <dt>대표자명</dt><dd>${esc(d.rep_name)}</dd>
          <dt>실거주지 주소</dt><dd>${residence}</dd>
          <dt>우편번호</dt><dd>${esc(d.postal) || '-'}</dd>
          ${sharedNote}
        </dl>
        ${renderGroup(d.group)}
      </div>
    </div>`;
}

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const dong = document.getElementById('dong').value.trim();
  const ho = document.getElementById('ho').value.trim();
  const name = document.getElementById('name').value.trim();
  const birth6 = document.getElementById('birth6').value.trim();

  if (!dong || !ho || !name) {
    renderError('동, 호, 소유주명을 모두 입력해 주세요.');
    return;
  }
  if (!birth6) {
    renderError('본인 확인을 위해 생년월일 / 사업자등록번호 앞 6자리를 입력해 주세요.');
    return;
  }
  if (!/^\d{6}$/.test(birth6)) {
    renderError('생년월일 / 사업자등록번호 앞 6자리는 숫자 6자리로 입력해 주세요.');
    return;
  }

  resultEl.innerHTML = '<div class="result-card"><div class="result-body muted">확인 중...</div></div>';
  try {
    const res = await fetch('/api/lookup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dong, ho, name, birth6 }),
    });
    const data = await res.json();
    renderResult(data);
  } catch (err) {
    renderError('조회 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.');
  }
});
