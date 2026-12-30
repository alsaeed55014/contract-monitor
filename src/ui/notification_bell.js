(function () {
  'use strict';

  var root = window.PLSBell = window.PLSBell || {};

  var LS_READ = 'pls_notif_read_v1';
  var LS_CLEARED = 'pls_notif_cleared_v1';

  function scopedKey(base) {
    var scope = '';
    try {
      scope = str(root.scope || (root.data && root.data.scope) || '').trim().toLowerCase();
    } catch (e) {
      scope = '';
    }
    return scope ? (base + '::' + encodeURIComponent(scope)) : base;
  }

  function readKey() {
    return scopedKey(LS_READ);
  }

  function clearedKey() {
    return scopedKey(LS_CLEARED);
  }

  function readLsMap(key) {
    try {
      var raw = window.localStorage.getItem(key);
      var arr = raw ? JSON.parse(raw) : [];
      var map = {};
      if (Array.isArray(arr)) {
        for (var i = 0; i < arr.length; i++) {
          if (arr[i]) map[String(arr[i])] = true;
        }
      }
      return map;
    } catch (e) {
      return {};
    }
  }

  function writeLsMap(key, map) {
    try {
      var arr = [];
      for (var k in map) {
        if (Object.prototype.hasOwnProperty.call(map, k) && map[k]) arr.push(k);
      }
      if (arr.length > 300) arr = arr.slice(arr.length - 300);
      window.localStorage.setItem(key, JSON.stringify(arr));
    } catch (e) {}
  }

  function asArray(v) {
    return Array.isArray(v) ? v : [];
  }

  function str(v) {
    if (v === null || v === undefined) return '';
    return String(v);
  }

  function normalizeDigits(text) {
    var raw = str(text);
    if (!raw) return '';
    return raw
      .replace(/[٠-٩]/g, function (ch) { return String(ch.charCodeAt(0) - 0x0660); })
      .replace(/[۰-۹]/g, function (ch) { return String(ch.charCodeAt(0) - 0x06F0); });
  }

  function normalizePhoneLabel(text) {
    var s = normalizeDigits(text).toLowerCase();
    s = s.replace(/[أإآ]/g, 'ا').replace(/ة/g, 'ه').replace(/ى/g, 'ي');
    return s.replace(/[\u064B-\u065F\u0670\u0640]/g, '');
  }

  function hasPhoneLabel(text) {
    var raw = str(text);
    if (!raw.replace(/^\s+|\s+$/g, '')) return false;
    var re = /(?:phone|mobile|telephone|whatsapp|contact\s*number|\btel\b|\bcell\b|جوال|موبايل|موبيل|هاتف|تليفون|تلفون|واتساب)/i;
    return re.test(raw) || re.test(normalizePhoneLabel(raw));
  }

  function getItemType(item) {
    var t = str(item && item.type).trim().toLowerCase();
    if (t === 'worker' || t === 'customer') return t;
    var id = str(item && item.id).trim().toLowerCase();
    if (id.indexOf('w_') === 0) return 'worker';
    if (id.indexOf('c_') === 0) return 'customer';
    return t;
  }

  // Viewers may see/copy the worker mobile number, but never customer numbers.
  function viewerAllowsPhone(item) {
    return !root.viewerMode || getItemType(item) === 'worker';
  }

  function cleanPhoneNumbers(raw) {
    var text = normalizeDigits(raw);
    if (!text.replace(/^\s+|\s+$/g, '')) return [];
    // Spreadsheet cells sometimes expose numeric mobile values as "050... .0".
    text = text.replace(/(\d)\.0(?!\d)/g, '$1');
    var re = /(?:\+|00)?\d(?:[\s().\-]{0,2}\d){6,14}(?!\d)/g;
    var dateRe = /^\d{4}[-\/.]\d{1,2}[-\/.]\d{1,2}$|^\d{1,2}[-\/.]\d{1,2}[-\/.]\d{2,4}$/;
    var out = [];
    var match;
    while ((match = re.exec(text))) {
      var token = match[0].replace(/^\s+|\s+$/g, '');
      if (dateRe.test(token)) continue;
      var digits = token.replace(/\D/g, '');
      if (digits.length < 7 || digits.length > 17) continue;
      if (/^0+$/.test(digits)) continue;
      if (token.charAt(0) === '+' || digits.indexOf('00') === 0) {
        var rest = digits.indexOf('00') === 0 ? digits.slice(2) : digits;
        if (rest.length < 7 || rest.length > 15) continue;
        out.push('+' + rest);
        continue;
      }
      if (digits.length > 15) continue;
      // Leading zero lost by a numeric spreadsheet cell (Saudi 5XXXXXXXX).
      if (digits.length === 9 && digits.charAt(0) === '5') {
        out.push('0' + digits);
        continue;
      }
      out.push(digits);
    }
    return out;
  }

  function cleanPhoneNumber(raw) {
    var list = cleanPhoneNumbers(raw);
    return list.length ? list[0] : '';
  }

  function strictMobilesFromText(text) {
    var normalized = normalizeDigits(text);
    if (!normalized) return [];
    var re = /(?:^|[^\d+])((?:\+|00)?966[\s\-]?5|05)[\s\-]?\d(?:[\s\-]?\d){7}(?!\d)/g;
    var out = [];
    var match;
    while ((match = re.exec(normalized))) {
      var phone = cleanPhoneNumber(match[0]);
      if (phone) out.push(phone);
    }
    return out;
  }

  function strictMobileFromText(text) {
    var list = strictMobilesFromText(text);
    return list.length ? list[0] : '';
  }

  function extractPhonesFromItem(item, bodyAr, bodyEn, details) {
    if (!viewerAllowsPhone(item)) return [];
    var out = [];
    var seen = {};
    function add(phone) {
      var value = cleanPhoneNumber(phone) || str(phone).replace(/^\s+|\s+$/g, '');
      if (!value) return;
      var key = normalizeWhatsAppPhone(value) || value;
      if (!key || seen[key]) return;
      seen[key] = true;
      out.push(value);
    }
    function addCandidates(raw) {
      var list = cleanPhoneNumbers(raw);
      for (var i = 0; i < list.length; i++) add(list[i]);
    }
    function addStrict(raw) {
      var list = strictMobilesFromText(raw);
      for (var i = 0; i < list.length; i++) add(list[i]);
    }

    // 1) Explicit phone field(s) — may itself contain more than one number.
    var rawPhones = item && item.phones;
    if (Array.isArray(rawPhones)) {
      for (var pi = 0; pi < rawPhones.length; pi++) addCandidates(rawPhones[pi]);
    } else if (rawPhones) {
      addCandidates(rawPhones);
    }
    addCandidates(item && item.phone);

    // 2) Explicitly labeled lines (or lines marked with 📱) in bodies/titles.
    var texts = [str(bodyAr), str(bodyEn)];
    var t, lines, line, li;
    for (t = 0; t < texts.length; t++) {
      lines = texts[t].split(/\r?\n/);
      for (li = 0; li < lines.length; li++) {
        line = lines[li];
        if (!line) continue;
        if (line.indexOf('📱') !== -1 || hasPhoneLabel(line)) {
          addStrict(line);
          addCandidates(line);
        }
      }
    }

    // 3) Detail cells whose label is a phone/mobile/WhatsApp field.
    var cells = asArray(details);
    var d;
    for (d = 0; d < cells.length; d++) {
      var cell = cells[d] || {};
      if (hasPhoneLabel(cell.label) || hasPhoneLabel(cell.label_en)) {
        addCandidates(cell.value);
        addCandidates(cell.value_en);
      }
    }

    // 4) Conservative fallbacks for recognizable mobiles in unlabeled values.
    for (t = 0; t < texts.length; t++) addStrict(texts[t]);
    for (d = 0; d < cells.length; d++) {
      var c2 = cells[d] || {};
      addStrict(c2.value);
      addStrict(c2.value_en);
    }
    return out;
  }

  function extractPhoneFromItem(item, bodyAr, bodyEn, details) {
    var list = extractPhonesFromItem(item, bodyAr, bodyEn, details);
    return list.length ? list[0] : '';
  }

  function normalizeWhatsAppPhone(phone) {
    var digits = normalizeDigits(phone).replace(/\D/g, '');
    if (digits.indexOf('00') === 0) digits = digits.slice(2);
    if (digits.length === 10 && digits.indexOf('05') === 0) {
      digits = '966' + digits.slice(1);
    } else if (digits.length === 9 && digits.charAt(0) === '5') {
      digits = '966' + digits;
    }
    return digits;
  }

  function getInstalledWhatsAppApps() {
    var br = window.AndroidBridge;
    if (
      !br
      || typeof br.getInstalledWhatsAppJson !== 'function'
      || typeof br.sendSingleWhatsApp !== 'function'
    ) return [];
    var raw = null;
    try {
      raw = br.getInstalledWhatsAppJson();
    } catch (e) {
      return [];
    }
    var list = raw;
    if (typeof list === 'string') {
      try { list = JSON.parse(list || '[]'); } catch (e2) { return []; }
    }
    if (!Array.isArray(list)) return [];
    var out = [];
    for (var i = 0; i < list.length; i++) {
      var app = list[i];
      if (!app || typeof app !== 'object') continue;
      var pkg = str(app.pkg || app.package || '').trim();
      if (!pkg) continue;
      var duplicate = false;
      for (var j = 0; j < out.length; j++) {
        if (out[j].pkg === pkg) { duplicate = true; break; }
      }
      if (duplicate) continue;
      out.push({
        pkg: pkg,
        code: str(app.code).trim().toLowerCase(),
        labelAr: str(app.label_ar || app.labelAr).trim(),
        labelEn: str(app.label_en || app.labelEn).trim()
      });
    }
    return out;
  }

  function whatsAppAppDisplayLabel(app, lang) {
    var isBusiness = app.code === 'w4b' || app.pkg === 'com.whatsapp.w4b';
    if (lang === 'en') {
      if (app.labelEn) return app.labelEn;
      if (app.labelAr) return app.labelAr;
      return isBusiness ? 'WhatsApp Business' : 'WhatsApp';
    }
    if (app.labelAr) return app.labelAr;
    if (app.labelEn) return app.labelEn;
    return isBusiness ? 'واتساب للأعمال (WhatsApp Business)' : 'واتساب العادي (WhatsApp)';
  }

  function cleanId(item, index) {
    var id = str(item && item.id).trim();
    if (id) return id;
    var t = str(item && (item.title || item.title_en)).trim();
    var b = str(item && (item.body || item.msg || item.body_en)).trim();
    return 'x_' + (t + '|' + b + '|' + str(item && item.time)).slice(0, 120) + '_' + index;
  }

  function redactViewerBody(text, allowPhone) {
    var raw = str(text);
    if (!raw) return '';
    var lines = raw.split(/\r?\n/);
    var kept = [];
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      var trimmed = line.replace(/^\s+|\s+$/g, '');
      if (!trimmed) continue;
      if (trimmed.indexOf('🏢') !== -1) continue;
      if (!allowPhone && (
        trimmed.indexOf('📱') !== -1
        || /^(?:الجوال|جوال|رقم الجوال|الموبايل|موبايل|الموبيل|هاتف|الهاتف|رقم الهاتف|تليفون|التليفون|تلفون|التلفون|واتساب|الواتساب|رقم الواتساب|phone|mobile|telephone|whatsapp|contact\s*number|\btel\b|\bcell\b)(?:\s|:|：|$)/i.test(trimmed)
      )) continue;
      if (/^(?:الشركة|المؤسسة|اسم المنشأة|company|institution|employer|establishment)(?:\s|:|：|$)/i.test(trimmed)) continue;
      kept.push(line);
    }
    return kept.join('\n').replace(/^\s+|\s+$/g, '');
  }

  function isRestrictedDetailLabel(label) {
    var raw = str(label).replace(/^\s+|\s+$/g, '');
    if (!raw) return false;
    var norm = raw.toLowerCase()
      .replace(/[أإآ]/g, 'ا')
      .replace(/ة/g, 'ه')
      .replace(/ى/g, 'ي');
    var re = /(?:company|institution|employer|establishment|sponsor|mobile|phone|telephone|whatsapp|contact number|\btel\b|شركه|شركة|مؤسسه|مؤسسة|منشاه|منشأة|كفيل|الكفيل|صاحب العمل|جوال|الجوال|موبايل|الموبايل|موبيل|الموبيل|هاتف|الهاتف|تليفون|التليفون|تلفون|التلفون|واتساب)/i;
    return re.test(raw) || re.test(norm);
  }

  function normalizeDetails(raw, allowPhone) {
    var source = raw;
    if (typeof source === 'string') {
      try { source = JSON.parse(source); } catch (e) { return []; }
    }
    var cells = [];
    if (Array.isArray(source)) {
      cells = source;
    } else if (source && typeof source === 'object') {
      for (var key in source) {
        if (Object.prototype.hasOwnProperty.call(source, key)) {
          cells.push({ label: key, value: source[key] });
        }
      }
    } else {
      return [];
    }
    var out = [];
    for (var i = 0; i < cells.length; i++) {
      var cell = cells[i];
      var label = '', labelEn = '', value = '', valueEn = '';
      if (Array.isArray(cell) && cell.length >= 2) {
        label = str(cell[0]).trim();
        labelEn = label;
        value = str(cell[1]).trim();
        valueEn = value;
      } else if (cell && typeof cell === 'object') {
        label = str(cell.label || cell.label_ar || cell.key).trim();
        labelEn = str(cell.label_en).trim() || label;
        value = str(cell.value).trim();
        valueEn = str(cell.value_en).trim() || value;
      } else {
        continue;
      }
      if (!label || !value) continue;
      if (root.viewerMode && (isRestrictedDetailLabel(label) || isRestrictedDetailLabel(labelEn))) {
        var isPhoneLabel = hasPhoneLabel(label) || hasPhoneLabel(labelEn);
        if (!(allowPhone && isPhoneLabel)) continue;
      }
      out.push({ label: label, label_en: labelEn, value: value, value_en: valueEn });
    }
    return out;
  }

  function normalizeItem(raw, index) {
    var item = raw && typeof raw === 'object' ? raw : {};
    var bodyAr = item.body;
    if (bodyAr === undefined || bodyAr === null) bodyAr = item.msg;
    if (bodyAr === undefined || bodyAr === null) bodyAr = item.body_ar;
    var bodyEn = item.body_en;
    if (bodyEn === undefined || bodyEn === null) bodyEn = item.msg_en;
    if (bodyEn === undefined || bodyEn === null) bodyEn = bodyAr;
    var titleAr = item.title || item.title_ar || '';
    var titleEn = item.title_en || titleAr;
    var allowViewerPhone = viewerAllowsPhone(item);
    if (root.viewerMode) {
      bodyAr = redactViewerBody(bodyAr, allowViewerPhone);
      bodyEn = redactViewerBody(bodyEn, allowViewerPhone);
    }
    var details = normalizeDetails(item.details, allowViewerPhone);
    var phones = viewerAllowsPhone(item)
      ? extractPhonesFromItem(item, bodyAr, bodyEn, details)
      : [];
    var normalized = {
      id: str(item.id).trim(),
      title: str(titleAr),
      body: str(bodyAr),
      title_en: str(titleEn),
      body_en: str(bodyEn),
      time: str(item.time),
      type: str(item.type),
      read: !!item.read,
      details: details,
      phone: phones.length ? phones[0] : '',
      phones: phones
    };
    if (!normalized.id) normalized.id = cleanId(normalized, index);
    return normalized;
  }

  function pickText(item, lang) {
    var isEn = lang === 'en';
    return {
      title: isEn ? (item.title_en || item.title || '') : (item.title || item.title_en || ''),
      body: isEn ? (item.body_en || item.body || '') : (item.body || item.body_en || '')
    };
  }

  function getLabels(lang) {
    var isEn = lang === 'en';
    return {
      header: isEn ? 'Notifications' : 'الإشعارات',
      view: isEn ? 'View Notifications' : 'عرض الإشعارات',
      empty: isEn ? 'No new notifications' : 'لا توجد إشعارات جديدة',
      emptyHint: isEn
        ? 'New worker and customer alerts will appear here.'
        : 'ستظهر هنا تنبيهات العمال الجدد وطلبات العملاء الجديدة.',
      clearAll: isEn ? '🗑️ Clear All' : '🗑️ مسح الكل',
      cleared: isEn ? 'All notifications cleared successfully' : 'تم مسح جميع الإشعارات بنجاح',
      testSound: isEn ? '⚙️ Test Alert Sound' : '⚙️ تجربة صوت التنبيه',
      enableBrowser: isEn ? '🔔 Enable Browser Notifications' : '🔔 تفعيل إشعارات المتصفح',
      close: isEn ? 'Close' : 'إغلاق',
      granted: isEn
        ? 'Browser notifications enabled successfully! ✅'
        : 'تم تفعيل إشعارات المتصفح بنجاح! ✅',
      denied: isEn
        ? 'Please enable notifications from your browser settings. ⚠️'
        : 'يرجى تفعيل الإشعارات من إعدادات المتصفح. ⚠️',
      unsupported: isEn
        ? 'Your browser does not support notifications. ❌'
        : 'متصفحك لا يدعم الإشعارات. ❌',
      viewDetails: isEn ? '📋 View Details' : '📋 عرض التفاصيل',
      hideDetails: isEn ? '📋 Hide Details' : '📋 إخفاء التفاصيل',
      detailsTitle: isEn ? '📋 Record Details' : '📋 تفاصيل السجل',
      workerDetailsTitle: isEn ? '👤 Worker Details (Staff Table)' : '👤 بيانات العامل (جدول العمال)',
      customerDetailsTitle: isEn ? '📋 Customer Request Details' : '📋 بيانات طلب العميل',
      noDetails: isEn
        ? 'No additional table details are available for this notification.'
        : 'لا توجد تفاصيل إضافية من الجدول متاحة لهذا الإشعار.',
      copyPhone: isEn ? '📋 Copy Number' : '📋 نسخ الرقم',
      callPhone: isEn ? '📞 Call' : '📞 اتصال',
      whatsappPhone: isEn ? '💬 WhatsApp' : '💬 واتساب',
      whatsappChooser: isEn ? 'Choose a WhatsApp number' : 'اختر رقم واتساب',
      whatsappAppChooser: isEn ? 'Choose the right WhatsApp app' : 'اختر الواتساب المناسب',
      phoneCopied: isEn ? 'Phone number copied' : 'تم نسخ رقم الجوال',
      phoneCopyFailed: isEn ? 'Could not copy phone number' : 'تعذّر نسخ رقم الجوال'
    };
  }

  function isBridgeInboxAvailable() {
    return !!(window.AndroidBridge && typeof window.AndroidBridge.getNotificationInbox === 'function');
  }

  function buildFallbackItems(data, skipIds) {
    var readMap = readLsMap(readKey());
    var clearedMap = readLsMap(clearedKey());
    var session = asArray(data && data.session);
    var recent = asArray(data && data.recent);
    var combined = [];
    for (var i = session.length - 1; i >= 0; i--) combined.push(session[i]);
    for (var j = 0; j < recent.length; j++) combined.push(recent[j]);

    var seenIds = {};
    var seenContent = {};
    var out = [];
    for (var k = 0; k < combined.length; k++) {
      var n = normalizeItem(combined[k], k);
      if (!n.id) n.id = 'f_' + k;
      if (clearedMap[n.id]) continue;
      if (skipIds && skipIds[n.id]) continue;
      var sig = (n.title + '|' + n.body).replace(/\s+/g, ' ').trim();
      if (seenIds[n.id]) continue;
      if (sig && seenContent[sig]) continue;
      seenIds[n.id] = true;
      if (sig) seenContent[sig] = true;
      n.read = !!readMap[n.id];
      out.push(n);
    }
    return out;
  }

  root.setData = function (newData) {
    if (typeof root._applyData === 'function') root._applyData(newData);
  };

  root.refreshFromBridge = function () {
    if (typeof root._refreshFromBridge === 'function') root._refreshFromBridge();
  };

  root._boot = function (rawData) {
    var DATA = rawData && typeof rawData === 'object' ? rawData : {};
    var lang = DATA.lang === 'en' ? 'en' : 'ar';
    var T = getLabels(lang);

    if (root._pollTimer) {
      clearInterval(root._pollTimer);
      root._pollTimer = null;
    }
    if (root._outsideHandler) {
      document.removeEventListener('click', root._outsideHandler, true);
      root._outsideHandler = null;
    }
    if (root._resizeHandler) {
      window.removeEventListener('resize', root._resizeHandler);
      root._resizeHandler = null;
    }
    if (root.panel && root.panel.parentNode) {
      root.panel.parentNode.removeChild(root.panel);
    }
    if (root.wrap && root.wrap.parentNode) {
      root.wrap.parentNode.removeChild(root.wrap);
    }

    root.data = DATA;
    root.lang = lang;
    root.viewerMode = !!DATA.viewer;
    root.scope = str(DATA.scope).trim().toLowerCase();
    root.previousScope = root.scope;
    root.labels = T;
    root.items = [];
    root.unreadCount = 0;
    root.expandedId = '';
    root.panelOpen = false;
    root.bridgeMode = isBridgeInboxAvailable();
    root.lastBridgeRaw = null;
    root.panel = null;
    root.wrap = null;
    root.btn = null;
    root.badge = null;
    root._refreshFromBridge = function () {
      if (root.bridgeMode) refreshItems(false);
    };

    var slot = null;
    var attempts = 0;

    function findSlot() {
      var slots = document.querySelectorAll('.pls-bell-slot');
      for (var i = slots.length - 1; i >= 0; i--) {
        var s = slots[i];
        if (s && s.getClientRects().length > 0) return s;
      }
      return slots.length ? slots[slots.length - 1] : null;
    }

    function makeEl(tag, cls, text) {
      var el = document.createElement(tag);
      if (cls) el.className = cls;
      if (text !== undefined && text !== null) el.textContent = text;
      return el;
    }

    function markReadLocally() {
      var changed = false;
      for (var i = 0; i < root.items.length; i++) {
        if (!root.items[i].read) {
          root.items[i].read = true;
          changed = true;
        }
      }
      return changed;
    }

    function markRead() {
      if (!root.items.length) return;
      if (root.bridgeMode && root.unreadCount > 0) {
        try {
          if (window.AndroidBridge && typeof window.AndroidBridge.markNotificationInboxRead === 'function') {
            window.AndroidBridge.markNotificationInboxRead();
          }
        } catch (e) {}
      }
      var rk = readKey();
      var readMap = readLsMap(rk);
      var changed = false;
      for (var i = 0; i < root.items.length; i++) {
        var id = root.items[i].id;
        if (!readMap[id]) {
          readMap[id] = true;
          changed = true;
        }
      }
      if (changed) writeLsMap(rk, readMap);
      markReadLocally();
      updateBadge();
    }

    function updateBadge() {
      if (!root.badge) return;
      var unread = 0;
      for (var i = 0; i < root.items.length; i++) {
        if (!root.items[i].read) unread += 1;
      }
      root.unreadCount = unread;
      if (unread > 0) {
        root.badge.textContent = unread > 99 ? '99+' : String(unread);
        root.badge.style.display = 'flex';
      } else {
        root.badge.textContent = '';
        root.badge.style.display = 'none';
      }
    }

    function isInsideClass(node, stopNode, cls) {
      var needle = ' ' + cls + ' ';
      while (node && node !== stopNode) {
        var cn = (node.className && typeof node.className === 'string') ? node.className : '';
        if ((' ' + cn + ' ').indexOf(needle) !== -1) return true;
        node = node.parentNode;
      }
      return false;
    }

    function toggleDetails(itemId) {
      if (!itemId) return;
      root.expandedId = (root.expandedId === itemId) ? '' : itemId;
      renderPanel();
    }

    function collectPayloadDetailsById(data) {
      var map = {};
      function addList(list) {
        for (var i = 0; i < list.length; i++) {
          var n = normalizeItem(list[i], i);
          if (n.id && n.details && n.details.length) map[n.id] = n.details;
        }
      }
      addList(asArray(data && data.session));
      addList(asArray(data && data.recent));
      return map;
    }

    function renderPanel() {
      if (!root.panel || !root.panelList) return;
      var items = root.items || [];
      if (root.panelTitleText) {
        root.panelTitleText.textContent = T.header + ' (' + String(items.length) + ')';
      }
      var list = root.panelList;
      var prevScroll = list.scrollTop || 0;
      list.innerHTML = '';
      if (!items.length) {
        var empty = makeEl('div', 'pls-notif-empty');
        empty.appendChild(makeEl('div', 'pls-notif-empty-icon', '🔔'));
        empty.appendChild(makeEl('div', 'pls-notif-empty-title', T.empty));
        empty.appendChild(makeEl('div', 'pls-notif-empty-hint', T.emptyHint));
        list.appendChild(empty);
      } else {
        for (var i = 0; i < items.length; i++) {
          var it = items[i];
          var texts = pickText(it, lang);
          var isExpanded = !!(root.expandedId && root.expandedId === it.id);
          var cardClass = 'pls-notif-item'
            + (it.read ? '' : ' pls-notif-item-unread')
            + (isExpanded ? ' pls-notif-item-expanded' : '');
          var card = makeEl('div', cardClass);
          var head = makeEl('div', 'pls-notif-item-head');
          head.appendChild(makeEl('div', 'pls-notif-item-title', texts.title || T.header));
          if (it.time) {
            head.appendChild(makeEl('span', 'pls-notif-item-time', '⏰ ' + it.time));
          }
          card.appendChild(head);
          if (texts.body) {
            card.appendChild(makeEl('div', 'pls-notif-item-body', texts.body));
          }
          // Extracted mobile number(s) (when present in the notification details/body).
          // Viewers see worker numbers only; customer numbers stay hidden.
          var phoneList = [];
          if (viewerAllowsPhone(it)) {
            var sourcePhones = Array.isArray(it.phones) ? it.phones : [];
            for (var sp = 0; sp < sourcePhones.length; sp++) {
              var spVal = cleanPhoneNumber(sourcePhones[sp]) || str(sourcePhones[sp]);
              if (spVal) phoneList.push(spVal);
            }
            if (!phoneList.length && it.phone) {
              var singlePhone = cleanPhoneNumber(it.phone) || str(it.phone);
              if (singlePhone) phoneList.push(singlePhone);
            }
          }
          if (phoneList.length) {
            var primaryPhone = phoneList[0];
            var phoneBox = makeEl('div', 'pls-notif-phone');
            phoneBox.dataset.phone = primaryPhone;
            phoneBox.appendChild(makeEl('span', 'pls-notif-phone-icon', '📱'));
            var phoneNum = makeEl('span', 'pls-notif-phone-number', primaryPhone);
            phoneNum.setAttribute('dir', 'ltr');
            phoneBox.appendChild(phoneNum);
            var phoneActions = makeEl('div', 'pls-notif-phone-actions');
            var copyPhoneBtn = makeEl('button', 'pls-notif-phone-btn pls-notif-phone-copy', T.copyPhone);
            copyPhoneBtn.type = 'button';
            copyPhoneBtn.title = T.copyPhone;
            copyPhoneBtn.setAttribute('aria-label', T.copyPhone + ' ' + primaryPhone);
            var callPhoneBtn = makeEl('button', 'pls-notif-phone-btn pls-notif-phone-call', T.callPhone);
            callPhoneBtn.type = 'button';
            callPhoneBtn.title = T.callPhone;
            callPhoneBtn.setAttribute('aria-label', T.callPhone + ' ' + primaryPhone);
            var waPhoneBtn = makeEl(
              'button',
              'pls-notif-phone-btn pls-notif-phone-wa',
              T.whatsappPhone + (phoneList.length > 1 ? ' ▾' : '')
            );
            waPhoneBtn.type = 'button';
            waPhoneBtn.title = phoneList.length > 1 ? T.whatsappChooser : T.whatsappPhone;
            waPhoneBtn.setAttribute('aria-label', phoneList.length > 1
              ? T.whatsappChooser
              : (T.whatsappPhone + ' ' + primaryPhone));
            if (phoneList.length > 1) {
              waPhoneBtn.setAttribute('aria-expanded', 'false');
              waPhoneBtn.setAttribute('aria-haspopup', 'true');
            }
            (function (phonesForCard, box, waBtn, copyBtn, callBtn) {
              var waChooser = null;

              function closeChooser() {
                if (waChooser && waChooser.parentNode) {
                  waChooser.parentNode.removeChild(waChooser);
                }
                waChooser = null;
                waBtn.setAttribute('aria-expanded', 'false');
              }

              function showChooser(title, entries, choiceClass, labelClass, onPick) {
                var chooser = makeEl('div', 'pls-notif-wa-choices');
                chooser.setAttribute('role', 'group');
                chooser.setAttribute('aria-label', title);
                chooser.appendChild(makeEl('div', 'pls-notif-wa-choices-title', title));
                for (var ci = 0; ci < entries.length; ci++) {
                  (function (entry) {
                    var btnClass = 'pls-notif-wa-choice' + (choiceClass ? ' ' + choiceClass : '');
                    var choiceBtn = makeEl('button', btnClass);
                    choiceBtn.type = 'button';
                    choiceBtn.title = entry.title || title;
                    choiceBtn.setAttribute('aria-label', entry.title || title);
                    if (entry.pkg) choiceBtn.dataset.pkg = entry.pkg;
                    choiceBtn.appendChild(makeEl('span', 'pls-notif-wa-choice-icon', entry.icon || '💬'));
                    var labelEl = makeEl('span', labelClass, entry.text);
                    if (labelClass === 'pls-notif-wa-choice-number') {
                      labelEl.setAttribute('dir', 'ltr');
                    }
                    choiceBtn.appendChild(labelEl);
                    choiceBtn.addEventListener('click', function (choiceEv) {
                      choiceEv.preventDefault();
                      choiceEv.stopPropagation();
                      onPick(entry.value);
                    });
                    chooser.appendChild(choiceBtn);
                  })(entries[ci]);
                }
                box.appendChild(chooser);
                waChooser = chooser;
                waBtn.setAttribute('aria-expanded', 'true');
              }

              function openWithAppChoice(phoneNumber) {
                var apps = getInstalledWhatsAppApps();
                if (apps.length <= 1) {
                  openWhatsAppNumber(phoneNumber);
                  return;
                }
                var appEntries = [];
                for (var ai = 0; ai < apps.length; ai++) {
                  var appInfo = apps[ai];
                  var appLabel = whatsAppAppDisplayLabel(appInfo, lang);
                  appEntries.push({
                    value: appInfo.pkg,
                    pkg: appInfo.pkg,
                    icon: (appInfo.code === 'w4b' || appInfo.pkg === 'com.whatsapp.w4b') ? '💼' : '💬',
                    text: appLabel,
                    title: T.whatsappAppChooser + ' - ' + appLabel
                  });
                }
                showChooser(
                  T.whatsappAppChooser,
                  appEntries,
                  'pls-notif-wa-app-choice',
                  'pls-notif-wa-choice-label',
                  function (chosenPkg) {
                    openWhatsAppNumber(phoneNumber, chosenPkg);
                    closeChooser();
                  }
                );
              }

              copyBtn.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                copyPhoneNumber(phonesForCard[0]);
              });
              callBtn.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                dialPhoneNumber(phonesForCard[0]);
              });
              waBtn.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                if (waChooser && waChooser.parentNode) {
                  closeChooser();
                  return;
                }
                if (phonesForCard.length > 1) {
                  var numberEntries = [];
                  for (var ni = 0; ni < phonesForCard.length; ni++) {
                    numberEntries.push({
                      value: phonesForCard[ni],
                      icon: '💬',
                      text: phonesForCard[ni],
                      title: T.whatsappPhone + ' ' + phonesForCard[ni]
                    });
                  }
                  showChooser(
                    T.whatsappChooser,
                    numberEntries,
                    '',
                    'pls-notif-wa-choice-number',
                    function (chosenPhone) {
                      closeChooser();
                      openWithAppChoice(chosenPhone);
                    }
                  );
                  return;
                }
                openWithAppChoice(phonesForCard[0]);
              });
            })(phoneList, phoneBox, waPhoneBtn, copyPhoneBtn, callPhoneBtn);
            phoneActions.appendChild(copyPhoneBtn);
            phoneActions.appendChild(callPhoneBtn);
            phoneActions.appendChild(waPhoneBtn);
            phoneBox.appendChild(phoneActions);
            card.appendChild(phoneBox);
          }
          // Action buttons: delete + view details
          var actions = makeEl('div', 'pls-notif-item-actions');
          // Delete button
          var delBtn = makeEl('button', 'pls-notif-action pls-notif-del', '🗑️');
          (function (itemId) {
            delBtn.dataset.id = itemId;
            delBtn.title = lang === 'ar' ? 'حذف هذا الإشعار' : 'Delete this notification';
            delBtn.addEventListener('click', function(ev) {
              ev.preventDefault();
              ev.stopPropagation();
              // Mark this notification as cleared (deleted) for this user so it
              // stays hidden even after the data is re-applied on the next refresh.
              var ck = clearedKey();
              var clearedMap = readLsMap(ck);
              if (!clearedMap[itemId]) {
                clearedMap[itemId] = true;
                writeLsMap(ck, clearedMap);
              }
              // Also delete from the native inbox (Android bridge mode)
              if (root.bridgeMode && window.AndroidBridge && typeof window.AndroidBridge.deleteNotificationFromInbox === 'function') {
                try { window.AndroidBridge.deleteNotificationFromInbox(itemId); } catch(e) {}
              }
              if (root.expandedId === itemId) root.expandedId = '';
              // Remove from root.items and re-render
              for (var i = 0; i < root.items.length; i++) {
                if (root.items[i].id === itemId) {
                  root.items.splice(i, 1);
                  break;
                }
              }
              updateBadge();
              renderPanel();
            });
          })(it.id);
          actions.appendChild(delBtn);
          // View details button: expands full record data INSIDE the panel.
          // Never navigates, reloads, or removes the notification.
          var viewBtn = makeEl(
            'button',
            'pls-notif-action pls-notif-view',
            isExpanded ? T.hideDetails : T.viewDetails
          );
          (function (itemId, expandedNow) {
            viewBtn.dataset.id = itemId;
            viewBtn.setAttribute('aria-expanded', expandedNow ? 'true' : 'false');
            viewBtn.addEventListener('click', function(ev) {
              ev.preventDefault();
              ev.stopPropagation();
              toggleDetails(itemId);
            });
          })(it.id, isExpanded);
          actions.appendChild(viewBtn);
          card.appendChild(actions);

          // Inline full-row details (worker staff table row / customer request row)
          if (isExpanded) {
            var detailsBox = makeEl('div', 'pls-notif-details');
            var detailsTitle = it.type === 'worker'
              ? T.workerDetailsTitle
              : (it.type === 'customer' ? T.customerDetailsTitle : T.detailsTitle);
            detailsBox.appendChild(makeEl('div', 'pls-notif-details-title', detailsTitle));
            var cells = it.details || [];
            if (cells.length) {
              var grid = makeEl('div', 'pls-notif-details-grid');
              for (var d = 0; d < cells.length; d++) {
                var cell = cells[d] || {};
                var dLabel = lang === 'en'
                  ? (cell.label_en || cell.label || '')
                  : (cell.label || cell.label_en || '');
                var dValue = lang === 'en'
                  ? (cell.value_en || cell.value || '')
                  : (cell.value || cell.value_en || '');
                var detailRow = makeEl('div', 'pls-notif-detail-row');
                detailRow.appendChild(makeEl('span', 'pls-notif-detail-label', dLabel));
                detailRow.appendChild(makeEl('span', 'pls-notif-detail-value', dValue));
                grid.appendChild(detailRow);
              }
              detailsBox.appendChild(grid);
            } else {
              detailsBox.appendChild(makeEl('div', 'pls-notif-detail-empty', T.noDetails));
            }
            card.appendChild(detailsBox);
          }

          // Clicking anywhere on the notification toggles its details too,
          // except buttons and the details area itself (so text can be copied).
          (function (itemId) {
            card.addEventListener('click', function(ev) {
              var target = ev && ev.target;
              if (isInsideClass(target, card, 'pls-notif-action')) return;
              if (isInsideClass(target, card, 'pls-notif-phone')) return;
              if (isInsideClass(target, card, 'pls-notif-details')) return;
              toggleDetails(itemId);
            });
          })(it.id);

          list.appendChild(card);
        }
      }
      if (root.panelClearBtn) {
        root.panelClearBtn.disabled = items.length === 0;
      }
      if (prevScroll > 0) list.scrollTop = prevScroll;
      if (root.panel) {
        root.panel.classList.toggle('pls-open', !!root.panelOpen);
      }
    }

    function refreshItems(initial, force) {
      var nativeItems = [];
      var nativeIds = null;
      var payloadDetailsById = {};
      if (root.bridgeMode) {
        var raw = null;
        try {
          raw = window.AndroidBridge.getNotificationInbox();
        } catch (e) {
          raw = null;
        }
        if (raw === null || raw === undefined) {
          root.bridgeMode = false;
        } else {
          if (!initial && !force && raw === root.lastBridgeRaw) {
            if (root.panelOpen && root.unreadCount > 0) {
              markRead();
              renderPanel();
            }
            return;
          }
          root.lastBridgeRaw = raw;
          var arr = [];
          try {
            arr = JSON.parse(raw || '[]');
            if (!Array.isArray(arr)) arr = [];
          } catch (e2) {
            arr = [];
          }
          // Older Android inbox items may lack full-row details: enrich them
          // from the snapshot payload sent by Python using the same id.
          payloadDetailsById = collectPayloadDetailsById(DATA);
          nativeIds = {};
          for (var nIdx = 0; nIdx < arr.length; nIdx++) {
            var nativeItem = normalizeItem(arr[nIdx], nIdx);
            nativeItem.read = !!(arr[nIdx] && arr[nIdx].read);
            var fromPayload = payloadDetailsById[nativeItem.id];
            if ((!nativeItem.details || !nativeItem.details.length) && fromPayload && fromPayload.length) {
              nativeItem.details = normalizeDetails(fromPayload, viewerAllowsPhone(nativeItem));
            }
            nativeItem.phones = viewerAllowsPhone(nativeItem)
              ? extractPhonesFromItem(
                  nativeItem,
                  nativeItem.body,
                  nativeItem.body_en,
                  nativeItem.details
                )
              : [];
            nativeItem.phone = nativeItem.phones.length ? nativeItem.phones[0] : '';
            nativeIds[nativeItem.id] = true;
            nativeItems.push(nativeItem);
          }
        }
      }
      var fallbackItems = buildFallbackItems(DATA, nativeIds);
      root.items = root.bridgeMode ? nativeItems.concat(fallbackItems) : fallbackItems;
      updateBadge();
      if (root.panelOpen) {
        if (root.unreadCount > 0) markRead();
        renderPanel();
      }
    }

    function positionPanel() {
      if (!root.panel || !root.btn) return;
      var rect = root.btn.getBoundingClientRect();
      var vw = window.innerWidth || document.documentElement.clientWidth || 390;
      var vh = window.innerHeight || document.documentElement.clientHeight || 700;
      var panelW = Math.min(400, Math.max(260, vw - 20));
      var left = Math.max(10, Math.min(rect.left, vw - panelW - 10));
      var spaceBelow = vh - rect.bottom - 16;
      var spaceAbove = rect.top - 16;
      var top;
      var maxH;
      if (spaceBelow >= 260 || spaceBelow >= spaceAbove) {
        top = rect.bottom + 10;
        maxH = Math.min(640, Math.max(180, spaceBelow));
      } else {
        maxH = Math.min(640, Math.max(180, spaceAbove));
        top = Math.max(8, rect.top - 10 - maxH);
      }
      root.panel.style.left = left + 'px';
      root.panel.style.right = 'auto';
      root.panel.style.top = top + 'px';
      root.panel.style.width = panelW + 'px';
      root.panel.style.maxHeight = maxH + 'px';
    }

    function setPanelOpen(open) {
      root.panelOpen = !!open;
      if (root.panel) root.panel.classList.toggle('pls-open', root.panelOpen);
      if (root.panelOpen) {
        positionPanel();
        if (root.bridgeMode) refreshItems(false);
        if (root.unreadCount > 0) markRead();
        renderPanel();
      }
    }

    function togglePanel() {
      setPanelOpen(!root.panelOpen);
    }

    function showToast(text, icon) {
      if (!text) return;
      try {
        var old = document.getElementById('pls-action-toast');
        if (old && old.parentNode) old.parentNode.removeChild(old);
        var toast = makeEl('div', 'pls-action-toast');
        toast.id = 'pls-action-toast';
        toast.setAttribute('role', 'status');
        toast.setAttribute('dir', lang === 'en' ? 'ltr' : 'rtl');
        toast.appendChild(makeEl('span', 'pls-action-toast-icon', icon || '✅'));
        toast.appendChild(makeEl('span', 'pls-action-toast-text', text));
        document.body.appendChild(toast);
        setTimeout(function () {
          if (toast.parentNode) toast.parentNode.removeChild(toast);
        }, 4200);
      } catch (e) {}
    }

    function legacyCopyText(text) {
      try {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        if (typeof ta.setSelectionRange === 'function') {
          try { ta.setSelectionRange(0, text.length); } catch (e) {}
        }
        var ok = false;
        try {
          ok = !!(document.execCommand && document.execCommand('copy'));
        } catch (e2) {
          ok = false;
        }
        if (ta.parentNode) ta.parentNode.removeChild(ta);
        return ok;
      } catch (e3) {
        return false;
      }
    }

    function copyTextToClipboard(text, done) {
      var value = str(text);
      var finished = false;
      function finish(ok) {
        if (finished) return;
        finished = true;
        if (typeof done === 'function') {
          try { done(!!ok); } catch (e) {}
        }
      }
      var br = window.AndroidBridge;
      if (br && typeof br.copyToClipboard === 'function') {
        try {
          br.copyToClipboard(value);
          finish(true);
          return;
        } catch (e) {}
      }
      var nav = window.navigator;
      if (nav && nav.clipboard && typeof nav.clipboard.writeText === 'function') {
        try {
          var promise = nav.clipboard.writeText(value);
          if (promise && typeof promise.then === 'function') {
            promise.then(function () { finish(true); }, function () { finish(legacyCopyText(value)); });
          } else {
            finish(true);
          }
          return;
        } catch (e2) {}
      }
      finish(legacyCopyText(value));
    }

    function copyPhoneNumber(phone) {
      var value = cleanPhoneNumber(phone) || str(phone);
      if (!value) return;
      copyTextToClipboard(value, function (ok) {
        if (ok) showToast(T.phoneCopied + ': ' + value);
        else showToast(T.phoneCopyFailed, '⚠️');
      });
    }

    function dialPhoneNumber(phone) {
      var value = cleanPhoneNumber(phone) || str(phone);
      var tel = value.replace(/[^\d+]/g, '');
      if (!tel) return;
      var br = window.AndroidBridge;
      if (br && typeof br.openDialer === 'function') {
        try {
          br.openDialer(tel);
          return;
        } catch (e) {}
      }
      try {
        var link = document.createElement('a');
        link.href = 'tel:' + tel;
        link.style.display = 'none';
        document.body.appendChild(link);
        if (typeof link.click === 'function') link.click();
        if (link.parentNode) link.parentNode.removeChild(link);
      } catch (e2) {
        try { window.location.href = 'tel:' + tel; } catch (e3) {}
      }
    }

    function openWhatsAppNumber(phone, pkgOverride) {
      var digits = normalizeWhatsAppPhone(phone);
      if (!digits) return;
      var br = window.AndroidBridge;
      if (br && typeof br.sendSingleWhatsApp === 'function') {
        try {
          br.sendSingleWhatsApp(digits, '', pkgOverride || '');
          return;
        } catch (e) {}
      }
      var url = 'https://wa.me/' + digits;
      try {
        var link = document.createElement('a');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.style.display = 'none';
        document.body.appendChild(link);
        if (typeof link.click === 'function') link.click();
        if (link.parentNode) link.parentNode.removeChild(link);
      } catch (e2) {
        try { window.open(url, '_blank'); } catch (e3) {}
      }
    }

    function clearAll() {
      var ck = clearedKey();
      var rk = readKey();
      var clearedMap = readLsMap(ck);
      var readMap = readLsMap(rk);
      for (var i = 0; i < root.items.length; i++) {
        clearedMap[root.items[i].id] = true;
        readMap[root.items[i].id] = true;
      }
      writeLsMap(ck, clearedMap);
      writeLsMap(rk, readMap);
      if (root.bridgeMode) {
        try {
          if (window.AndroidBridge && typeof window.AndroidBridge.clearNotificationInbox === 'function') {
            window.AndroidBridge.clearNotificationInbox();
          }
        } catch (e) {}
        root.lastBridgeRaw = null;
      }
      root.items = [];
      root.expandedId = '';
      updateBadge();
      setPanelOpen(false);
      showToast(T.cleared);
    }

    function playTestSound() {
      var br = window.AndroidBridge;
      if (br && typeof br.testNotificationSound === 'function') {
        try {
          br.testNotificationSound();
          return;
        } catch (e) {}
      }
      try {
        var AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        if (!window._audioCtx) window._audioCtx = new AudioCtx();
        var ctx = window._audioCtx;
        if (ctx.state === 'suspended') ctx.resume();
        function tone(freq, start, dur, vol) {
          var osc = ctx.createOscillator();
          var gain = ctx.createGain();
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.type = 'sine';
          osc.frequency.setValueAtTime(freq, ctx.currentTime + start);
          gain.gain.setValueAtTime(vol, ctx.currentTime + start);
          gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + start + dur);
          osc.start(ctx.currentTime + start);
          osc.stop(ctx.currentTime + start + dur);
        }
        tone(880, 0, 1.1, 0.35);
        tone(1318.51, 0.1, 0.9, 0.25);
      } catch (e3) {}
    }

    function requestBrowserPermission() {
      try {
        if (!('Notification' in window)) {
          window.alert(T.unsupported);
          return;
        }
        Notification.requestPermission().then(function (permission) {
          if (permission === 'granted') window.alert(T.granted);
          else window.alert(T.denied);
        }).catch(function () {
          window.alert(T.denied);
        });
      } catch (e) {
        window.alert(T.unsupported);
      }
    }

    function mount() {
      slot = findSlot();
      if (!slot) {
        attempts += 1;
        if (attempts < 120) setTimeout(mount, 50);
        return;
      }
      slot.innerHTML = '';

      var wrap = makeEl('div', 'pls-bell-wrap');
      var btn = makeEl('button', 'pls-bell-btn');
      btn.type = 'button';
      btn.setAttribute('aria-label', T.view);
      btn.setAttribute('title', T.view);
      btn.appendChild(makeEl('span', 'pls-bell-icon', '🔔'));
      var badge = makeEl('span', 'pls-bell-badge');
      btn.appendChild(badge);
      wrap.appendChild(btn);
      slot.appendChild(wrap);

      var panel = makeEl('div', 'pls-notif-panel');
      panel.setAttribute('dir', lang === 'en' ? 'ltr' : 'rtl');
      panel.setAttribute('lang', lang === 'en' ? 'en' : 'ar');
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-label', T.header);

      var header = makeEl('div', 'pls-notif-header');
      var heading = makeEl('div', 'pls-notif-heading');
      heading.appendChild(makeEl('span', 'pls-notif-heading-icon', '🔔'));
      var titleText = makeEl('span', 'pls-notif-heading-text', T.header);
      heading.appendChild(titleText);
      var closeBtn = makeEl('button', 'pls-notif-icon-btn', '✕');
      closeBtn.type = 'button';
      closeBtn.setAttribute('aria-label', T.close);
      header.appendChild(heading);
      header.appendChild(closeBtn);

      var list = makeEl('div', 'pls-notif-list');
      var footer = makeEl('div', 'pls-notif-footer');
      var clearBtn = makeEl('button', 'pls-notif-action pls-notif-clear', T.clearAll);
      clearBtn.type = 'button';
      var btnRow = makeEl('div', 'pls-notif-btn-row');
      var testBtn = makeEl('button', 'pls-notif-action', T.testSound);
      testBtn.type = 'button';
      var browserBtn = makeEl('button', 'pls-notif-action', T.enableBrowser);
      browserBtn.type = 'button';
      btnRow.appendChild(testBtn);
      btnRow.appendChild(browserBtn);
      footer.appendChild(clearBtn);
      footer.appendChild(btnRow);

      panel.appendChild(header);
      panel.appendChild(list);
      panel.appendChild(footer);
      document.body.appendChild(panel);

      root.wrap = wrap;
      root.btn = btn;
      root.badge = badge;
      root.panel = panel;
      root.panelTitleText = titleText;
      root.panelList = list;
      root.panelClearBtn = clearBtn;

      btn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        togglePanel();
      });
      closeBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        setPanelOpen(false);
      });
      clearBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        clearAll();
      });
      testBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        playTestSound();
      });
      browserBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        requestBrowserPermission();
      });

      root._outsideHandler = function (ev) {
        if (!root.panelOpen) return;
        var target = ev.target;
        if (!target) return;
        if (root.panel && root.panel.contains(target)) return;
        if (root.btn && root.btn.contains(target)) return;
        setPanelOpen(false);
      };
      document.addEventListener('click', root._outsideHandler, true);
      root._resizeHandler = function () {
        if (root.panelOpen) positionPanel();
      };
      window.addEventListener('resize', root._resizeHandler);

      refreshItems(true);
      if (root.bridgeMode) {
        root._pollTimer = setInterval(function () {
          if (!root.panel || !document.body.contains(root.panel)) return;
          refreshItems(false);
        }, 2500);
      }
    }

    root._applyData = function (newData) {
      DATA = newData && typeof newData === 'object' ? newData : {};
      root.data = DATA;
      root.viewerMode = !!DATA.viewer;
      var nextScope = str(DATA.scope).trim().toLowerCase();
      // Each username has its own localStorage keys for read/deleted ids.
      // Never delete another/new scope's keys when switching accounts — every
      // user must keep their own notifications and manual deletes intact.
      if (root.scope && root.scope !== nextScope) {
        root.expandedId = '';
      }
      root.scope = nextScope;
      root.previousScope = nextScope;
      refreshItems(root.bridgeMode, true);
    };

    mount();
  };
})();
