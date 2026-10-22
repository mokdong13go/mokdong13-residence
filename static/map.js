// 실거주지 지도 — GPT 상담 주소 도로명변환 + Leaflet 지도 표시
let map, markerLayer;
let allPoints = [];

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function initMap() {
  // 목동신시가지 13단지 중심
  map = L.map('map').setView([37.5278, 126.8664], 13);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; OpenStreetMap',
  }).addTo(map);
  markerLayer = L.layerGroup().addTo(map);
}

function popupHtml(p) {
  const road = p.road
    ? `<div style="color:#1d4ed8">도로명: ${esc(p.road)}</div>` : '';
  return `
    <div style="font-size:.88rem; line-height:1.5">
      <strong>${esc(p.dong_ho || '(동-호 미상)')}</strong> ${esc(p.name)}<br>
      ${esc(p.raw_addr)}<br>
      ${road}
      ${p.bigo ? `<div style="color:#6b7684">${esc(p.bigo)}</div>` : ''}
    </div>`;
}

function renderMarkers(points) {
  markerLayer.clearLayers();
  const bounds = [];
  points.forEach(p => {
    if (p.lat == null || p.lng == null) return;
    const color = p.is_complex ? '#16a34a' : '#2563eb';
    const marker = L.circleMarker([p.lat, p.lng], {
      radius: 7, color: '#fff', weight: 2,
      fillColor: color, fillOpacity: 0.9,
    }).bindPopup(popupHtml(p));
    marker.addTo(markerLayer);
    bounds.push([p.lat, p.lng]);
  });
  if (bounds.length) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
}

function renderTable(points) {
  const q = (document.getElementById('f-q').value || '').trim();
  const failOnly = document.getElementById('f-fail').checked;
  const tbody = document.querySelector('#pt-table tbody');
  const rows = points.filter(p => {
    if (failOnly && p.geocoded) return false;
    if (q) {
      const hay = [p.dong_ho, p.name, p.raw_addr, p.road].join(' ');
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  tbody.innerHTML = rows.map(p => `
    <tr${p.geocoded ? '' : ' style="background:#fdeaea"'}>
      <td>${esc(p.dong_ho)}</td>
      <td>${esc(p.name)}</td>
      <td class="wrap-cell">${esc(p.raw_addr)}</td>
      <td class="wrap-cell">${p.road ? esc(p.road) : '<span class="muted">—</span>'}</td>
      <td>${p.geocoded ? `${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}`
                       : '<span class="warn-text">변환 실패</span>'}</td>
      <td class="wrap-cell">${esc(p.bigo)}</td>
      <td>${esc(p.investigator)}</td>
    </tr>`).join('');
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="muted">표시할 항목이 없습니다.</td></tr>';
  }
}

async function loadPoints() {
  const btn = document.getElementById('load-btn');
  const statsEl = document.getElementById('map-stats');
  btn.disabled = true;
  statsEl.textContent = '주소를 도로명으로 변환하는 중입니다... (최초 1회는 다소 걸릴 수 있습니다)';
  try {
    const res = await fetch('/api/map/points');
    const data = await res.json();
    if (!data.ok) throw new Error(data.message || '불러오기 실패');
    allPoints = data.points;
    const s = data.stats;
    statsEl.innerHTML =
      `총 <strong>${s.total}</strong>건 · ` +
      `변환 성공 <strong style="color:#16a34a">${s.geocoded}</strong> · ` +
      `실패 <strong style="color:#dc2626">${s.failed}</strong> · ` +
      `단지 내 <strong>${s.complex}</strong>건` +
      (s.has_key ? '' : ' · <span class="warn-text">(API 키 없음)</span>');
    renderMarkers(allPoints);
    renderTable(allPoints);
  } catch (err) {
    statsEl.innerHTML = `<span class="warn-text">오류: ${esc(err.message)}</span>`;
  } finally {
    btn.disabled = false;
  }
}

document.addEventListener('DOMContentLoaded', () => {
  initMap();
  document.getElementById('load-btn').addEventListener('click', loadPoints);
  document.getElementById('f-q').addEventListener('input', () => renderTable(allPoints));
  document.getElementById('f-fail').addEventListener('change', () => renderTable(allPoints));
});
