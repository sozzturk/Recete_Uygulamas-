/* Eczacı arayüzü. Hassas veriler yalnızca bellekte tutulur; tarayıcı depolamasına ve konsola
   yazılmaz, DOM'a yalnızca textContent ile eklenir (HTML enjeksiyonu yok). */
(function (root) {
  'use strict';

  var SEVERITIES = [['error', 'Error'], ['warning', 'Warning']];
  var SOURCES = [['sut_service', 'SUT servisi'], ['local', 'Yerel']];
  var MAX_BYTES = 5 * 1024 * 1024;
  var FORMATS = {
    standard: { extensions: ['json', 'csv'], label: '.json veya .csv' },
    'export': { extensions: ['csv', 'txt', 'tsv'], label: '.csv, .txt veya .tsv' }
  };

  function toggleFilter(selected, value) {
    // value === null -> "Tümü": filtreyi temizle. Aksi halde değeri aç/kapat.
    if (value === null) return [];
    return selected.indexOf(value) === -1
      ? selected.concat([value])
      : selected.filter(function (v) { return v !== value; });
  }

  function findingMatches(finding, filters) {
    var sevOk = filters.severity.length === 0 || filters.severity.indexOf(finding.severity) !== -1;
    var srcOk = filters.source.length === 0 || filters.source.indexOf(finding.source) !== -1;
    return sevOk && srcOk;
  }

  // Filtre yokken tüm reçeteler (temiz olanlar dahil) gelir; filtre varken yalnızca eşleşen bulgusu olanlar.
  function filterPrescriptions(prescriptions, filters) {
    var active = filters.severity.length > 0 || filters.source.length > 0;
    var out = [];
    prescriptions.forEach(function (rx) {
      var findings = rx.findings.filter(function (f) { return findingMatches(f, filters); });
      if (!active || findings.length > 0) out.push({ prescription: rx, findings: findings });
    });
    return out;
  }

  function formatOf(format) { return FORMATS[format] || FORMATS.standard; }

  function describeUploadError(status, format) {
    switch (status) {
      case 400: return 'Desteklenmeyen dosya türü. Bu biçim için yalnızca ' + formatOf(format).label + ' dosyası yükleyin.';
      case 413: return 'Dosya çok büyük. En fazla 5 MB yükleyebilirsiniz.';
      case 422: return 'Dosya okunamadı: biçim ya da alanlar geçersiz (boş dosya, eksik alan, hatalı tarih veya miktar olabilir).';
      case 503: return 'SUT servisine ulaşılamadı; denetim tamamlanamadı. Daha sonra tekrar deneyin.';
      default: return 'Beklenmeyen bir hata oluştu (kod ' + status + ').';
    }
  }

  function validateFile(file, format) {
    if (!file) return 'Lütfen bir dosya seçin.';
    var match = /\.([A-Za-z0-9]+)$/.exec(file.name);
    var extension = match ? match[1].toLowerCase() : '';
    if (formatOf(format).extensions.indexOf(extension) === -1) return describeUploadError(400, format);
    if (file.size > MAX_BYTES) return describeUploadError(413);
    return null;
  }

  var api = {
    toggleFilter: toggleFilter, findingMatches: findingMatches, filterPrescriptions: filterPrescriptions,
    describeUploadError: describeUploadError, validateFile: validateFile, formatOf: formatOf
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof document === 'undefined') return;

  // ---------------------------------------------------------------- DOM
  var state = { summary: null, filters: { severity: [], source: [] } };
  var $ = function (id) { return document.getElementById(id); };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function setStatus(message, kind) {
    var status = $('status');
    status.textContent = message || '';
    status.className = 'status' + (kind ? ' ' + kind : '');
  }

  function renderFilters() {
    [['severity', SEVERITIES], ['source', SOURCES]].forEach(function (entry) {
      var group = document.querySelector('[data-filter="' + entry[0] + '"]');
      Array.prototype.slice.call(group.querySelectorAll('button')).forEach(function (b) { b.remove(); });
      var selected = state.filters[entry[0]];
      var options = [[null, 'Tümü']].concat(entry[1]);
      options.forEach(function (option) {
        var pressed = option[0] === null ? selected.length === 0 : selected.indexOf(option[0]) !== -1;
        var button = el('button', 'chip', option[1]);
        button.type = 'button';
        button.setAttribute('aria-pressed', String(pressed));
        button.addEventListener('click', function () {
          state.filters[entry[0]] = toggleFilter(selected, option[0]);
          renderFilters();
          renderList();
        });
        group.appendChild(button);
      });
    });
  }

  function badge(kind, text) { return el('span', 'badge badge-' + kind, text); }

  function renderFinding(finding) {
    var item = el('li', 'finding sev-' + finding.severity);
    var head = el('div', 'finding-head');
    head.appendChild(badge(finding.severity, finding.severity.toUpperCase()));
    head.appendChild(badge(finding.source, finding.source === 'sut_service' ? 'SUT servisi' : 'Yerel'));
    head.appendChild(el('span', 'finding-rule', finding.rule_id));
    if (finding.item_code) head.appendChild(el('span', 'finding-rule', 'Kalem: ' + finding.item_code));
    item.appendChild(head);
    item.appendChild(el('p', 'finding-msg', finding.message));
    return item;
  }

  function renderList() {
    var list = $('prescription-list');
    list.replaceChildren();
    var rows = filterPrescriptions(state.summary.prescriptions, state.filters);
    var findingTotal = rows.reduce(function (n, r) { return n + r.findings.length; }, 0);
    $('result-count').textContent = rows.length + ' reçete, ' + findingTotal + ' bulgu gösteriliyor.';
    $('empty-message').classList.toggle('hidden', rows.length > 0);
    rows.forEach(function (row) {
      var details = el('details', 'rx');
      var summary = el('summary');
      summary.appendChild(el('span', 'rx-id', row.prescription.prescription_id));
      summary.appendChild(row.prescription.passed ? badge('ok', 'Hatasız') : badge('error', 'Hatalı'));
      summary.appendChild(el('span', 'rx-meta', row.findings.length + ' bulgu'));
      details.appendChild(summary);
      if (row.findings.length === 0) {
        details.appendChild(el('p', 'no-findings', 'Bu reçetede bulgu yok.'));
      } else {
        var ul = el('ul', 'findings');
        row.findings.forEach(function (f) { ul.appendChild(renderFinding(f)); });
        details.appendChild(ul);
      }
      list.appendChild(details);
    });
  }

  function renderSummary(summary) {
    state.summary = summary;
    state.filters = { severity: [], source: [] };
    $('count-total').textContent = summary.total_prescriptions;
    $('count-passed').textContent = summary.passed_prescriptions;
    $('count-error').textContent = summary.error_prescriptions;
    $('count-warning').textContent = summary.warning_prescriptions;
    $('results').classList.remove('hidden');
    renderFilters();
    renderList();
  }

  function clearResults() {
    state.summary = null;
    $('results').classList.add('hidden');
    $('prescription-list').replaceChildren();
  }

  async function onSubmit(event) {
    event.preventDefault();
    var file = $('file-input').files[0];
    var format = $('format-select').value;
    var problem = validateFile(file, format);
    if (problem) { clearResults(); setStatus(problem, 'error'); return; }
    var button = $('upload-button');
    button.disabled = true;
    clearResults();
    setStatus('Dosya denetleniyor…', 'info');
    try {
      var form = new FormData();
      form.append('file', file);
      var response = await fetch('/v1/prescriptions/upload?format=' + encodeURIComponent(format), { method: 'POST', body: form });
      if (!response.ok) { setStatus(describeUploadError(response.status, format), 'error'); return; }
      renderSummary(await response.json());
      setStatus('Denetim tamamlandı.', 'info');
    } catch (e) {
      setStatus('Sunucuya bağlanılamadı. Bağlantınızı kontrol edip tekrar deneyin.', 'error');
    } finally {
      button.disabled = false;
    }
  }

  $('format-select').addEventListener('change', function () {
    $('file-input').accept = formatOf($('format-select').value).extensions.map(function (e) { return '.' + e; }).join(',');
    $('file-input').value = '';
  });
  $('upload-form').addEventListener('submit', onSubmit);
})(typeof window !== 'undefined' ? window : this);
