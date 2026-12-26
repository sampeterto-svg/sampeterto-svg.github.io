const state = { dataset: 'carriers', data: [], filtered: [], selected: null };

const COLUMNS = {
  carriers: [
    { key: 'usdot', label: 'USDOT' },
    { key: 'mc_number', label: 'MC' },
    { key: 'list_date', label: 'Date' },
    { key: 'legal_name', label: 'Legal Name' },
    { key: 'city', label: 'City' },
    { key: 'state', label: 'ST' },
    { key: 'phone', label: 'Phone' },
    { key: 'email', label: 'Email' },
    { key: 'status', label: 'Status' },
  ],
  brokers: [
    { key: 'usdot', label: 'USDOT' },
    { key: 'mc_number', label: 'MC' },
    { key: 'list_date', label: 'Date' },
    { key: 'legal_name', label: 'Legal Name' },
    { key: 'list_type', label: 'Type' },
    { key: 'city', label: 'City' },
    { key: 'state', label: 'ST' },
    { key: 'phone', label: 'Phone' },
    { key: 'email', label: 'Email' },
  ],
  shippers: [
    { key: 'shipper_name', label: 'Shipper' },
    { key: 'city', label: 'City' },
    { key: 'state', label: 'ST' },
    { key: 'phone', label: 'Phone' },
    { key: 'email', label: 'Email' },
    { key: 'verified', label: 'Verified' },
    { key: 'commodity', label: 'Commodity' },
    { key: 'equipment', label: 'Equipment' },
  ],
};

function flattenValue(v) {
  if (v === null || v === undefined) return '';
  if (Array.isArray(v)) return v.map(flattenValue).join(' ');
  if (typeof v === 'object') return Object.values(v).map(flattenValue).join(' ');
  return String(v);
}

function rowMatches(row, q) {
  if (!q) return true;
  const hay = Object.values(row).map(flattenValue).join(' ').toLowerCase();
  return hay.includes(q.toLowerCase());
}

function sevenDaysAgoStr() {
  const d = new Date();
  d.setDate(d.getDate() - 7);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}${m}${day}`;
}

function recordDateStr(row) {
  if (row.add_date) return String(row.add_date).replace(/-/g, '');
  if (row.list_date) return String(row.list_date).replace(/-/g, '');
  return null;
}

function formatDateStr(d) {
  if (!d) return '';
  const s = String(d).replace(/-/g, '');
  if (s.length !== 8) return String(d);
  return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
}

function isRecentRow(row) {
  const d = recordDateStr(row);
  if (!d) return true;
  return d >= sevenDaysAgoStr();
}

function toCompactDate(s) {
  // convert YYYY-MM-DD to YYYYMMDD
  if (!s) return null;
  return s.replace(/-/g, '');
}

function cutoffForPreset(value) {
  const d = new Date();
  if (value === '1d') d.setDate(d.getDate() - 1);
  else if (value === '3d') d.setDate(d.getDate() - 3);
  else if (value === '7d') d.setDate(d.getDate() - 7);
  else if (value === '1m') d.setMonth(d.getMonth() - 1);
  else if (value === '2m') d.setMonth(d.getMonth() - 2);
  else if (value === '3m') d.setMonth(d.getMonth() - 3);
  else if (value === '4m') d.setMonth(d.getMonth() - 4);
  else return null;
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}${m}${day}`;
}

function sortRows(rows) {
  const sortBy = document.getElementById('sortBy').value;
  if (!sortBy || sortBy === 'default') return rows;
  const arr = rows.slice();
  const nameKey = state.dataset === 'shippers' ? 'shipper_name' : 'legal_name';
  if (sortBy === 'name_asc' || sortBy === 'name_desc') {
    const dir = sortBy === 'name_asc' ? 1 : -1;
    arr.sort((a, b) => dir * String(a[nameKey] || a.dba_name || '').localeCompare(String(b[nameKey] || b.dba_name || '')));
  } else if (sortBy === 'date_desc' || sortBy === 'date_asc') {
    const dir = sortBy === 'date_desc' ? -1 : 1;
    arr.sort((a, b) => dir * String(recordDateStr(a) || '').localeCompare(String(recordDateStr(b) || '')));
  } else if (sortBy === 'usdot_asc') {
    arr.sort((a, b) => String(a.usdot || '').localeCompare(String(b.usdot || ''), undefined, { numeric: true }));
  } else if (sortBy === 'mc_asc') {
    arr.sort((a, b) => String(a.mc_number || '').localeCompare(String(b.mc_number || ''), undefined, { numeric: true }));
  }
  return arr;
}

function applyFilters() {
  const q = document.getElementById('search').value.trim();
  const showAll = document.getElementById('showAll').checked;
  const timeVal = document.getElementById('timeFilter').value;
  let rows;
  if (q) {
    rows = state.data.filter(r => rowMatches(r, q));
  } else if (showAll || timeVal === 'all') {
    rows = state.data;
  } else {
    const cutoff = cutoffForPreset(timeVal);
    if (!cutoff) {
      rows = state.data;
    } else {
      rows = state.data.filter(r => {
        const d = recordDateStr(r);
        if (!d) return true;
        return d >= cutoff;
      });
    }
  }
  state.filtered = sortRows(rows);
  renderTable();
}

const CACHE_BUST = () => '?_=' + Date.now();

async function loadData(name) {
  if (name === 'carriers') {
    const r = await fetch('data/carriers.json' + CACHE_BUST(), { cache: 'no-store' });
    return r.json();
  }
  if (name === 'brokers') {
    const r = await fetch('data/brokers.json' + CACHE_BUST(), { cache: 'no-store' });
    return r.json();
  }
  if (name === 'shippers') {
    const files = ['shippers1.json', 'shippers2.json', 'shippers3.json', 'shippers4.json'];
    const parts = await Promise.all(files.map(f => fetch('data/' + f + CACHE_BUST(), { cache: 'no-store' }).then(x => x.json())));
    return parts.flat();
  }
  return [];
}

async function loadLastUpdated() {
  try {
    const r = await fetch('data/last-updated.json' + CACHE_BUST(), { cache: 'no-store' });
    if (!r.ok) return;
    const d = await r.json();
    const el = document.getElementById('lastUpdated');
    if (el) el.textContent = 'Last updated: ' + (d.updated || d.date || '');
  } catch (e) { /* ignore */ }
}

function renderTable() {
  const cols = COLUMNS[state.dataset];
  const thead = document.querySelector('#table thead');
  const tbody = document.querySelector('#table tbody');
  thead.innerHTML = '<tr>' + cols.map(c => `<th>${c.label}</th>`).join('') + '</tr>';
  tbody.innerHTML = '';
  const rows = state.filtered.slice(0, 500);
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i];
    const tr = document.createElement('tr');
    tr.innerHTML = cols.map(c => {
      const val = c.key === 'list_date' ? formatDateStr(recordDateStr(row)) : flattenValue(row[c.key]);
      return `<td>${escapeHtml(val)}</td>`;
    }).join('');
    tr.addEventListener('click', () => showDetail(row, tr));
    tbody.appendChild(tr);
  }
  document.getElementById('count').textContent = `${state.filtered.length} / ${state.data.length} rows` + (state.filtered.length > 500 ? ' (showing first 500)' : '');
}

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

const DETAIL_PRIORITY = [
  'usdot', 'mc_number', 'legal_name', 'dba_name', 'email', 'phone',
  'address', 'street_address', 'city', 'state', 'zip', 'country',
  'power_units', 'truck_units', 'bus_units', 'list_type',
  'add_date', 'list_date', 'status', 'mc_status', 'class',
  'carrier_operation', 'mcs150_date', 'cargo',
  'shipper_name', 'verified', 'paca_number', 'license_types', 'license_number',
  'license_expires', 'commodity', 'equipment', 'source', 'note'
];

const DETAIL_LABELS = {
  usdot: 'USDOT', mc_number: 'MC Number', legal_name: 'Legal Name (Official)',
  dba_name: 'DBA Name', email: 'Email', phone: 'Phone',
  address: 'Address', street_address: 'Address', city: 'City', state: 'State',
  zip: 'ZIP', country: 'Country', power_units: 'Power Units',
  truck_units: 'Truck Units', bus_units: 'Bus Units', list_type: 'Type',
  add_date: 'FMCSA Date', list_date: 'List Date', status: 'Status',
  mc_status: 'MC Status', class: 'Class', carrier_operation: 'Operation',
  mcs150_date: 'MCS-150 Date', cargo: 'Cargo', shipper_name: 'Shipper Name',
  paca_number: 'PACA Number', commodity: 'Commodity', equipment: 'Equipment',
  source: 'Source', note: 'Note', verified: 'Verified',
  license_types: 'License Types', license_number: 'License Number',
  license_expires: 'License Expires'
};

function showDetail(row, tr) {
  state.selected = row;
  document.querySelectorAll('#table tbody tr').forEach(r => r.classList.remove('selected'));
  if (tr) tr.classList.add('selected');
  const detail = document.getElementById('detail');
  const title = row.legal_name || row.shipper_name || row.dba_name || 'Record';
  let html = `<h3>${escapeHtml(title)} <button class="copyBtn" onclick="copyRecord()">Copy record</button></h3><div class="kv">`;
  const seen = new Set();
  const orderedKeys = [];
  for (const k of DETAIL_PRIORITY) {
    if (k in row) { orderedKeys.push(k); seen.add(k); }
  }
  for (const k of Object.keys(row)) {
    if (!seen.has(k)) orderedKeys.push(k);
  }
  for (const k of orderedKeys) {
    let v;
    if (Array.isArray(row[k])) v = row[k].map(flattenValue).filter(Boolean).join(', ');
    else v = flattenValue(row[k]);
    if (v === '') continue;
    const label = DETAIL_LABELS[k] || k;
    html += `<div class="k">${escapeHtml(label)}</div><div class="v">${escapeHtml(v)}</div>`;
  }
  html += '</div>';
  detail.innerHTML = html;
}

function copyRecord() {
  if (!state.selected) return;
  const text = Object.keys(state.selected).map(k => `${k}: ${flattenValue(state.selected[k])}`).join('\n');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => {
      document.getElementById('lookupStatus').textContent = 'Record copied.';
    }).catch(() => {
      window.prompt('Copy this record:', text);
    });
  } else {
    window.prompt('Copy this record:', text);
  }
}

async function initDataset(name) {
  state.dataset = name;
  state.data = await loadData(name);
  loadLastUpdated();
  applyFilters();
  document.getElementById('detail').innerHTML = 'Select a row to see full details.';
}

document.getElementById('dataset').addEventListener('change', e => initDataset(e.target.value));
document.getElementById('search').addEventListener('input', () => applyFilters());
document.getElementById('clear').addEventListener('click', () => {
  document.getElementById('search').value = '';
  applyFilters();
});
document.getElementById('showAll').addEventListener('change', () => applyFilters());
document.getElementById('timeFilter').addEventListener('change', () => applyFilters());
document.getElementById('sortBy').addEventListener('change', () => applyFilters());


document.getElementById('lookupBtn').addEventListener('click', async () => {
  const usdot = document.getElementById('usdotLookup').value.trim();
  const status = document.getElementById('lookupStatus');
  if (!usdot) { status.textContent = 'Enter a USDOT number.'; return; }
  status.textContent = 'Fetching...';
  try {
    const url = 'https://data.transportation.gov/resource/az4n-8mr2.json?$where=dot_number=%27' + encodeURIComponent(usdot) + '%27';
    const r = await fetch(url);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const data = await r.json();
    if (!data || !data.length) { status.textContent = 'No record found.'; return; }
    showDetail(data[0], null);
    status.textContent = 'Loaded from FMCSA Census.';
  } catch (e) {
    status.textContent = 'Lookup failed: ' + e.message;
  }
});

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    initDataset(state.dataset);
  }
});

initDataset('carriers');
