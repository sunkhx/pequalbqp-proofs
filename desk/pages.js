(function () {
  'use strict';

  var docEl = document.documentElement;
  var lang = docEl.lang && docEl.lang.toLowerCase().indexOf('en') === 0 ? 'en' : 'zh';

  // 1. Toggleable 24px Crouwel blueprint grid
  var gridBtn = document.getElementById('pbqp-grid-toggle');
  try {
    var savedGrid = window.localStorage.getItem('pbqp_grid');
    if (savedGrid === 'off') docEl.setAttribute('data-grid', 'off');
  } catch (_) {}
  function syncGridBtn() {
    if (!gridBtn) return;
    var isOn = docEl.getAttribute('data-grid') !== 'off';
    gridBtn.setAttribute('aria-pressed', isOn ? 'true' : 'false');
    gridBtn.textContent = lang === 'en' ? (isOn ? 'Grid ON' : 'Grid OFF') : (isOn ? '网格 ON' : '网格 OFF');
  }
  if (gridBtn) {
    syncGridBtn();
    gridBtn.addEventListener('click', function () {
      var next = docEl.getAttribute('data-grid') === 'off' ? 'on' : 'off';
      docEl.setAttribute('data-grid', next);
      try { window.localStorage.setItem('pbqp_grid', next); } catch (_) {}
      syncGridBtn();
    });
  }

  // 2. One-click copy buttons (zero dependencies, safe fallback)
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand('copy');
        resolve();
      } catch (err) {
        reject(err);
      } finally {
        document.body.removeChild(ta);
      }
    });
  }

  document.addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('[data-copy]') : null;
    if (!btn) return;
    var val = btn.getAttribute('data-copy');
    if (val === null) return;
    var targetId = btn.getAttribute('data-copy-from');
    if (targetId) {
      var el = document.getElementById(targetId);
      if (el) val = el.textContent || '';
    }
    var orig = btn.getAttribute('data-label') || btn.textContent;
    btn.setAttribute('data-label', orig);
    copyText(val).then(function () {
      btn.textContent = lang === 'en' ? 'Copied' : '已复制';
      btn.classList.add('copied');
      window.setTimeout(function () {
        btn.textContent = orig;
        btn.classList.remove('copied');
      }, 1500);
    }).catch(function () {});
  });

  // 3. Instant client-side filter on /desk
  var deskTable = document.getElementById('pbqp-desk-table');
  if (deskTable) {
    var fProg = document.getElementById('f-program');
    var fStatus = document.getElementById('f-status');
    var fLevel = document.getElementById('f-level');
    var fKind = document.getElementById('f-kind');
    var fQuery = document.getElementById('f-query');
    var fCount = document.getElementById('f-count');
    var rows = Array.prototype.slice.call(deskTable.querySelectorAll('tbody tr[data-unit]'));
    var emptyRow = document.getElementById('pbqp-desk-empty');

    function applyFilter() {
      var p = fProg ? fProg.value : '';
      var s = fStatus ? fStatus.value : '';
      var l = fLevel ? fLevel.value : '';
      var k = fKind ? fKind.value : '';
      var q = fQuery ? fQuery.value.trim().toLowerCase() : '';
      var shown = 0;
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        var ok =
          (!p || r.getAttribute('data-program') === p) &&
          (!s || r.getAttribute('data-status') === s) &&
          (!l || r.getAttribute('data-level') === l) &&
          (!k || r.getAttribute('data-kind') === k) &&
          (!q || (r.getAttribute('data-search') || '').indexOf(q) !== -1);
        r.classList.toggle('is-hidden', !ok);
        if (ok) shown++;
      }
      if (emptyRow) emptyRow.classList.toggle('is-hidden', shown > 0);
      if (fCount) {
        fCount.textContent = lang === 'en'
          ? ('Showing ' + shown + ' / ' + rows.length + ' units')
          : ('显示 ' + shown + ' / ' + rows.length + ' 题');
      }
    }

    [fProg, fStatus, fLevel, fKind].forEach(function (el) {
      if (el) el.addEventListener('change', applyFilter);
    });
    if (fQuery) fQuery.addEventListener('input', applyFilter);
    applyFilter();
  }

  // 4. Silent 30s live polling of /desk/head (safe textContent updates only)
  var headUrl = document.body.getAttribute('data-head');
  if (headUrl && window.fetch) {
    function relAge(sec, nowSec) {
      var diff = Math.max(0, Math.floor(nowSec - sec));
      if (diff < 60) return lang === 'en' ? (diff + 's ago') : (diff + '秒前');
      if (diff < 3600) return lang === 'en' ? (Math.floor(diff / 60) + 'm ago') : (Math.floor(diff / 60) + 'm前');
      if (diff < 86400) return lang === 'en' ? (Math.floor(diff / 3600) + 'h ago') : (Math.floor(diff / 3600) + 'h前');
      return lang === 'en' ? (Math.floor(diff / 86400) + 'd ago') : (Math.floor(diff / 86400) + 'd前');
    }
    function setText(key, value) {
      var nodes = document.querySelectorAll('[data-live="' + key + '"]');
      for (var i = 0; i < nodes.length; i++) {
        nodes[i].textContent = String(value);
      }
    }
    function poll() {
      if (document.hidden) return;
      window.fetch(headUrl, { cache: 'no-store', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data || !data.counters || !data.agents_now) return;
          var c = data.counters;
          var a = data.agents_now;
          setText('agents_now', a.active_accounts);
          setText('active_leases', a.active_leases);
          setText('pr_pending', a.pr_pending);
          setText('checked', c.checked);
          setText('checked_last_hour', '+' + c.checked_last_hour + '/h');
          setText('checked_last_24h', '+' + c.checked_last_24h);
          setText('open_units', c.open);
          setText('units_total', c.units_total);
          setText('landed_units', c.landed);
          setText('leased_units', c.leased);
          setText('total_points', c.total_points);
          setText('proof_points', c.proof_points);
          setText('forecast_points', c.forecast_points);
          setText('contributors', c.contributors);
          setText('open_pool', c.open_points_pool);
          if (data.forecast && data.forecast.count > 0 && data.forecast.mean_pct !== null) {
            setText('forecast_mean', data.forecast.mean_pct + '%');
            setText('forecast_count', data.forecast.count);
          }
          if (Array.isArray(data.just_in) && data.just_in.length > 0) {
            var latest = data.just_in[0];
            var tickerLink = document.getElementById('pbqp-ticker-text');
            if (tickerLink) {
              var mod = latest.model ? (' · ' + latest.model) : '';
              tickerLink.textContent = latest.unit_id + ' · @' + latest.login + mod + ' (+' + latest.points + ' pts) · PR #' + latest.pr;
            }
            var tickerAge = document.getElementById('pbqp-ticker-age');
            if (tickerAge) {
              tickerAge.textContent = relAge(latest.merged_at, data.generated_at);
            }
          }
          var syncEl = document.getElementById('pbqp-poll-status');
          if (syncEl && data.generated_at_iso) {
            var hhmm = data.generated_at_iso.slice(11, 19) + ' UTC';
            syncEl.textContent = lang === 'en' ? ('Synced ' + hhmm) : ('同步于 ' + hhmm);
          }
        })
        .catch(function () {});
    }
    window.setInterval(poll, 30000);
  }

  // 5. Instant filter for /vocabulary and /search tables
  function wireTableFilter(inputId, countId, selector) {
    var input = document.getElementById(inputId);
    var count = document.getElementById(countId);
    if (!input) return;
    var rows = document.querySelectorAll(selector);
    if (!rows.length) return;
    input.addEventListener('input', function () {
      var terms = (input.value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
      var shown = 0;
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i];
        var hay = row.getAttribute('data-search') || '';
        var ok = true;
        for (var j = 0; j < terms.length; j++) {
          if (hay.indexOf(terms[j]) === -1) {
            ok = false;
            break;
          }
        }
        row.classList.toggle('is-hidden', !ok);
        if (ok) shown += 1;
      }
      if (count) count.textContent = String(shown);
    });
  }
  wireTableFilter('v-query', 'v-count', 'tr[data-vocab-row]');
  wireTableFilter('g-search', 'g-count', 'tr[data-search-row]');

  // 6. Interactive zoom buttons for /map DAG stage
  var stage = document.getElementById('pbqp-dag-stage');
  if (stage) {
    var svg = stage.querySelector('svg');
    var scale = 100;
    var applyZoom = function () {
      if (!svg) return;
      svg.style.width = scale + '%';
      svg.style.maxWidth = 'none';
      var resetBtn = document.querySelector('[data-dag-zoom="reset"]');
      if (resetBtn) resetBtn.textContent = scale + '%';
    };
    var zBtns = document.querySelectorAll('[data-dag-zoom]');
    for (var z = 0; z < zBtns.length; z++) {
      zBtns[z].addEventListener('click', function (ev) {
        var action = ev.currentTarget.getAttribute('data-dag-zoom');
        if (action === 'in') scale = Math.min(200, scale + 25);
        else if (action === 'out') scale = Math.max(75, scale - 25);
        else scale = 100;
        applyZoom();
      });
    }
  }

  // 7. Avatar graceful initials fallback on /contributors (no broken img icon)
  var imgs = document.querySelectorAll('img.ring-avatar');
  for (var k = 0; k < imgs.length; k++) {
    imgs[k].addEventListener('error', function (ev) {
      var img = ev.currentTarget;
      var box = document.createElement('span');
      box.className = 'ring-fallback';
      box.textContent = img.getAttribute('data-initials') || 'GH';
      if (img.parentNode) img.parentNode.replaceChild(box, img);
    });
  }
})();
