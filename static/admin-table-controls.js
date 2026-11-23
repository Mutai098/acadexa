/* Acadexa admin-only table controls: collapsible tables, live new-row counters and navigation dots. */
(function () {
  'use strict';
  if (!document.body.classList.contains('admin-theme')) return;

  const POLL_MS = 15000;
  const PAGE_KEY = 'acadexa-admin-table-snapshot:';
  const currentUrl = new URL(window.location.href);
  const pendingByTable = new Map();
  const tableRecords = [];
  let pollBusy = false;

  function readStore(key) {
    try { return JSON.parse(localStorage.getItem(key) || 'null'); } catch (_) { return null; }
  }
  function writeStore(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) {}
  }
  function rowKey(row) {
    const first = row.querySelector('td');
    const text = (first ? first.innerText : row.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 180);
    const action = row.querySelector('form[action],a[href]');
    const actionKey = action ? (action.getAttribute('action') || action.getAttribute('href') || '') : '';
    return (actionKey + '|' + text).slice(0, 260);
  }
  function rowsFor(table) {
    return Array.from(table.querySelectorAll('tbody tr')).filter(row => row.querySelector('td') && !row.classList.contains('admin-empty-row')).map(rowKey);
  }
  function tableSnapshot(doc) {
    return Array.from(doc.querySelectorAll('body.admin-theme table, table')).map(table => rowsFor(table));
  }
  function snapshotKey(url) { return PAGE_KEY + url.pathname + url.search; }
  function panelFor(table) { return table.closest('.panel, section') || table.parentElement; }
  function headingFor(panel) {
    return panel && (panel.querySelector(':scope > .panel-heading') || panel.querySelector('.panel-heading') || panel.querySelector('h2, h3'));
  }
  function titleFor(panel, table, index) {
    const heading = headingFor(panel);
    const title = heading ? heading.querySelector('h2,h3') || heading : null;
    const text = title ? title.textContent.replace(/\s+/g, ' ').trim() : '';
    return text || ('Table ' + (index + 1));
  }
  function ensureTableControl(table, index) {
    const panel = panelFor(table);
    if (!panel) return;
    const body = table.closest('.table-wrap') || table;
    if (body.dataset.adminCollapseReady === '1') return;
    body.dataset.adminCollapseReady = '1';
    const heading = headingFor(panel);
    if (!heading) return;

    const control = document.createElement('button');
    control.type = 'button';
    control.className = 'admin-table-toggle';
    control.setAttribute('aria-expanded', 'false');
    control.innerHTML = '<span class="admin-table-chevron" aria-hidden="true">⌄</span><span class="admin-table-new-count" hidden>0</span>';
    control.setAttribute('aria-label', 'Collapse ' + titleFor(panel, table, index));
    heading.classList.add('admin-table-heading');
    heading.appendChild(control);
    body.classList.add('admin-table-collapsed');

    control.addEventListener('click', function () {
      const willCollapse = control.getAttribute('aria-expanded') === 'true';
      control.setAttribute('aria-expanded', willCollapse ? 'false' : 'true');
      body.classList.toggle('admin-table-collapsed', willCollapse);
      control.setAttribute('aria-label', (willCollapse ? 'Expand ' : 'Collapse ') + titleFor(panel, table, index));
    });

    tableRecords.push({ table, body, panel, control, known: new Set(rowsFor(table)), unread: new Set(), index });
  }
  function clearUnread(record) {
    if (!record) return;
    record.unread.clear();
    record.table.querySelectorAll('tr.admin-new-record').forEach(row => row.classList.remove('admin-new-record'));
    const badge = record.control.querySelector('.admin-table-new-count');
    if (badge) { badge.hidden = true; badge.textContent = '0'; }
  }
  function showUnread(record) {
    const badge = record.control.querySelector('.admin-table-new-count');
    if (!badge) return;
    const count = record.unread.size;
    badge.textContent = String(count);
    badge.hidden = count < 1;
  }
  function initTables() {
    document.querySelectorAll('body.admin-theme table').forEach((table, index) => ensureTableControl(table, index));
  }
  function markPageSeen(url, snapshots) {
    writeStore(snapshotKey(url), snapshots);
  }
  function addNewRows(record, incomingTable) {
    const incomingRows = Array.from(incomingTable.querySelectorAll('tbody tr')).filter(row => row.querySelector('td'));
    incomingRows.forEach(incomingRow => {
      const key = rowKey(incomingRow);
      if (!key || record.known.has(key)) return;
      record.known.add(key);
      record.unread.add(key);
      const existing = Array.from(record.table.querySelectorAll('tbody tr')).find(row => rowKey(row) === key);
      if (existing) {
        existing.classList.add('admin-new-record');
        existing.dataset.adminRowKey = key;
      } else {
        // Insert a genuinely new row once. The stable row key and known-set check
        // make repeated polling idempotent and prevent duplicate actionable clones.
        const clone = incomingRow.cloneNode(true);
        clone.classList.add('admin-new-record');
        clone.dataset.adminRowKey = key;
        const tbody = record.table.querySelector('tbody');
        if (tbody) tbody.insertBefore(clone, tbody.firstChild);
      }
    });
    showUnread(record);
  }
  async function pollCurrentPage() {
    if (pollBusy) return;
    pollBusy = true;
    try {
      const response = await fetch(window.location.href, { credentials: 'same-origin', cache: 'no-store', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
      if (!response.ok) return;
      const html = await response.text();
      const doc = new DOMParser().parseFromString(html, 'text/html');
      const incomingTables = Array.from(doc.querySelectorAll('table'));
      tableRecords.forEach(record => {
        const incoming = incomingTables[record.index];
        if (incoming) addNewRows(record, incoming);
      });
      const snapshots = tableSnapshot(doc);
      markPageSeen(currentUrl, snapshots);
    } catch (_) {
      // Keep the current page usable if background refresh is unavailable.
    } finally { pollBusy = false; }
  }
  function addDot(link) {
    if (link.querySelector('.admin-link-new-dot')) return;
    const dot = document.createElement('span');
    dot.className = 'admin-link-new-dot';
    dot.setAttribute('aria-label', 'New records');
    dot.title = 'New records available';
    link.appendChild(dot);
  }
  function clearDot(link) {
    const dot = link.querySelector('.admin-link-new-dot');
    if (dot) dot.remove();
  }
  function eligibleAdminLinks() {
    const found = new Map();
    document.querySelectorAll('body.admin-theme .site-nav a[href^="/admin/"], body.admin-theme .admin-shortcuts a[href^="/admin/"], body.admin-theme .admin-tabs a[href^="/admin/"]').forEach(link => {
      try {
        const url = new URL(link.href, window.location.origin);
        if (url.origin === window.location.origin && url.pathname !== '/admin/logout') found.set(url.pathname + url.search, url);
      } catch (_) {}
    });
    return Array.from(found.values());
  }
  async function pollLinkedPages() {
    const links = eligibleAdminLinks();
    for (const url of links) {
      if (url.pathname === currentUrl.pathname && url.search === currentUrl.search) continue;
      try {
        const response = await fetch(url.href, { credentials: 'same-origin', cache: 'no-store', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
        if (!response.ok || !response.headers.get('content-type')?.includes('text/html')) continue;
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const tables = tableSnapshot(doc);
        if (!tables.length) continue;
        const key = snapshotKey(url);
        const previous = readStore(key);
        const currentKeys = tables.map(rows => rows);
        const clearOnNextCheck = readStore(key + ':clear-on-next-check');
        if (previous === null || clearOnNextCheck) {
          writeStore(key, currentKeys);
          writeStore(key + ':clear-on-next-check', false);
          document.querySelectorAll('.site-nav a[href], .admin-shortcuts a[href], .admin-tabs a[href]').forEach(link => {
            try { const target = new URL(link.href, window.location.origin); if (target.pathname === url.pathname && target.search === url.search) clearDot(link); } catch (_) {}
          });
        } else {
          const old = new Set(previous.flat());
          const hasNew = currentKeys.some(rows => rows.some(item => !old.has(item)));
          document.querySelectorAll('body.admin-theme a[href]').forEach(link => {
            try {
              const target = new URL(link.href, window.location.origin);
              if (target.pathname === url.pathname && target.search === url.search) {
                if (hasNew) addDot(link); else clearDot(link);
              }
            } catch (_) {}
          });
        }
      } catch (_) {}
    }
  }
  function bindLinkSeen() {
    // Guard admin POST forms against rapid repeat clicks while the first request is in flight.
    document.addEventListener('submit', function (event) {
      const form = event.target;
      if (!(form instanceof HTMLFormElement) || form.dataset.adminSubmitting === '1') {
        if (form instanceof HTMLFormElement && form.dataset.adminSubmitting === '1') event.preventDefault();
        return;
      }
      if (!document.body.classList.contains('admin-theme')) return;
      form.dataset.adminSubmitting = '1';
      form.querySelectorAll('button[type="submit"],input[type="submit"]').forEach(button => {
        if (button.disabled) return;
        button.dataset.adminOriginalLabel = button.tagName === 'INPUT' ? button.value : button.textContent;
        button.disabled = true;
        if (button.tagName === 'INPUT') button.value = 'Processing…';
        else button.textContent = 'Processing…';
      });
    }, true);
    document.addEventListener('click', function (event) {
      const rowAction = event.target.closest('tr a, tr button');
      if (rowAction) {
        const row = rowAction.closest('tr');
        const record = tableRecords.find(item => item.table.contains(row));
        if (record) {
          const key = row.dataset.adminRowKey || rowKey(row);
          record.unread.delete(key);
          row.classList.remove('admin-new-record');
          showUnread(record);
        }
      }
      const link = event.target.closest('.site-nav a[href^="/admin/"], .admin-shortcuts a[href^="/admin/"], .admin-tabs a[href^="/admin/"]');
      if (!link) return;
      try { const target = new URL(link.href, window.location.origin); writeStore(snapshotKey(target) + ':clear-on-next-check', true); } catch (_) {}
      clearDot(link);
    });
    document.addEventListener('submit', function (event) {
      const row = event.target.closest('tr');
      if (!row) return;
      row.classList.remove('admin-new-record');
      const record = tableRecords.find(item => item.table.contains(row));
      if (record) {
        const key = row.dataset.adminRowKey || rowKey(row);
        record.unread.delete(key);
        showUnread(record);
      }
    }, true);
  }

  initTables();
  bindLinkSeen();
  // Compare against the last visit so records added while the admin was elsewhere are surfaced.
  const priorCurrentSnapshot = readStore(snapshotKey(currentUrl));
  if (priorCurrentSnapshot !== null) {
    tableRecords.forEach(record => {
      const priorRows = new Set(priorCurrentSnapshot[record.index] || []);
      record.table.querySelectorAll('tbody tr').forEach(row => {
        if (!row.querySelector('td')) return;
        const key = rowKey(row);
        if (key && !priorRows.has(key)) { record.unread.add(key); row.classList.add('admin-new-record'); }
      });
      showUnread(record);
    });
  }
  markPageSeen(currentUrl, tableSnapshot(document));
  pollCurrentPage();
  pollLinkedPages();
  window.setInterval(pollCurrentPage, POLL_MS);
  window.setInterval(pollLinkedPages, POLL_MS * 2);
})();
