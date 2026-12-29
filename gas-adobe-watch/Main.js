/**
 * Adobe Stock Moderation Watcher (Google Apps Script)
 * Runs twice daily (09:00 and 21:00 Europe/Kyiv) to catch Adobe Stock
 * moderation verdict emails in Gmail and send a prominent alert email.
 */

var LABEL_NAME = 'AdobeStock-Verdict';
var PROP_SEEN_IDS = 'SEEN_ADOBE_MSG_IDS';
var MAX_SEEN_IDS = 200;

var ADOBE_QUERY =
  'from:(adobe.com OR adobe-mail.com OR stock.adobe.com) ' +
  '-subject:"[ADOBE STOCK VERDICT]" ' +
  'newer_than:3d';

var VERDICT_RE = new RegExp(
  '(' +
    'not accepted|rejected|approved|accepted|reviewed|moderation|submission|' +
    'content\\s+review|files?\\s+(have\\s+been\\s+)?reviewed|' +
    'daily\\s+moderation\\s+update|ready\\s+for\\s+sale|' +
    'проверк|одобр|отклон|модерац' +
  ')',
  'i'
);

var IGNORE_RE = new RegExp(
  '(' +
    'w-8ben|tax\\s+form|payout|payoneer|password|verification\\s+code|' +
    'код\\s+подтверждения|welcome\\s+to\\s+adobe\\s+stock' +
  ')',
  'i'
);

/**
 * Main scheduled entry point (09:00 and 21:00 Europe/Kyiv).
 */
function checkAdobeModeration() {
  runCheck_({ dryRun: false, query: ADOBE_QUERY });
}

/**
 * Safe dry-run over the last 14 days: logs matches without modifying Gmail or sending mail.
 */
function testDryRun() {
  var dryQuery =
    'from:(adobe.com OR adobe-mail.com OR stock.adobe.com) ' +
    '-subject:"[ADOBE STOCK VERDICT]" ' +
    'newer_than:14d';
  runCheck_({ dryRun: true, query: dryQuery });
}

/**
 * Idempotently registers two daily triggers (09:00 and 21:00 Europe/Kyiv)
 * and ensures the Gmail label exists. Run once manually to grant OAuth scopes.
 */
function setupAutomation() {
  ensureLabel_(LABEL_NAME);

  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === 'checkAdobeModeration') {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }

  ScriptApp.newTrigger('checkAdobeModeration')
    .timeBased()
    .everyDays(1)
    .atHour(9)
    .nearMinute(0)
    .create();

  ScriptApp.newTrigger('checkAdobeModeration')
    .timeBased()
    .everyDays(1)
    .atHour(21)
    .nearMinute(0)
    .create();

  Logger.log('Triggers created: checkAdobeModeration at ~09:00 and ~21:00 Europe/Kyiv.');
}

function runCheck_(opts) {
  var dryRun = Boolean(opts && opts.dryRun);
  var query = (opts && opts.query) || ADOBE_QUERY;

  var props = PropertiesService.getScriptProperties();
  var seenMap = loadSeenMap_(props);
  var threads = GmailApp.search(query, 0, 25);

  var hits = [];
  var label = dryRun ? null : ensureLabel_(LABEL_NAME);

  for (var t = 0; t < threads.length; t++) {
    var thread = threads[t];
    var msgs = thread.getMessages();

    for (var m = 0; m < msgs.length; m++) {
      var msg = msgs[m];
      var msgId = msg.getId();
      if (!dryRun && seenMap[msgId]) {
        continue;
      }

      var subject = msg.getSubject() || '';
      var body = (msg.getPlainBody() || '').slice(0, 4000);
      var haystack = subject + '\n' + body;

      if (IGNORE_RE.test(subject) && !VERDICT_RE.test(subject)) {
        continue;
      }
      if (!VERDICT_RE.test(haystack)) {
        continue;
      }

      hits.push({
        id: msgId,
        threadId: thread.getId(),
        date: msg.getDate(),
        from: msg.getFrom(),
        subject: subject,
        snippet: body.replace(/\s+/g, ' ').trim().slice(0, 280),
        thread: thread,
        msg: msg
      });
    }
  }

  if (hits.length === 0) {
    Logger.log('No new Adobe Stock verdict emails found (query: ' + query + ').');
    return;
  }

  if (dryRun) {
    for (var d = 0; d < hits.length; d++) {
      Logger.log('[DRY RUN] Match: ' + hits[d].subject + ' | ' + hits[d].from + ' | ' + hits[d].date);
    }
    return;
  }

  for (var h = 0; h < hits.length; h++) {
    hits[h].msg.star();
    hits[h].thread.addLabel(label);
    seenMap[hits[h].id] = Date.now();
  }
  saveSeenMap_(props, seenMap);

  sendAlertEmail_(hits);
  Logger.log('Alert email sent for ' + hits.length + ' Adobe Stock verdict message(s).');
}

function sendAlertEmail_(hits) {
  var recipient = Session.getEffectiveUser().getEmail();
  var subject = '[ADOBE STOCK VERDICT] Найдено писем: ' + hits.length + ' — проверь кабинет';

  var textLines = [
    'Найдены новые письма от Adobe Stock о модерации (' + hits.length + '):',
    'Кабинет: https://contributor.stock.adobe.com/en/uploads/review',
    ''
  ];

  var htmlItems = '';
  for (var i = 0; i < hits.length; i++) {
    var item = hits[i];
    var mailUrl = 'https://mail.google.com/mail/u/0/#inbox/' + item.threadId;
    var dateStr = Utilities.formatDate(item.date, 'Europe/Kyiv', 'yyyy-MM-dd HH:mm');

    textLines.push((i + 1) + '. ' + item.subject);
    textLines.push('   От: ' + item.from + ' | Дата: ' + dateStr);
    textLines.push('   Письмо: ' + mailUrl);
    textLines.push('   Фрагмент: ' + item.snippet);
    textLines.push('');

    htmlItems +=
      '<div style="border:1px solid #d0d7de;border-radius:8px;padding:12px 14px;margin-bottom:12px;background:#ffffff;">' +
        '<div style="font-size:15px;font-weight:700;color:#111827;margin-bottom:4px;">' + escHtml_(item.subject) + '</div>' +
        '<div style="font-size:12px;color:#4b5563;margin-bottom:8px;">' + escHtml_(item.from) + ' &bull; ' + escHtml_(dateStr) + '</div>' +
        '<div style="font-size:13px;color:#1f2937;line-height:1.45;margin-bottom:10px;">' + escHtml_(item.snippet) + '</div>' +
        '<a href="' + escHtml_(mailUrl) + '" style="display:inline-block;padding:6px 12px;background:#2563eb;color:#ffffff;text-decoration:none;border-radius:6px;font-size:12px;font-weight:600;">Открыть письмо в Gmail</a>' +
      '</div>';
  }

  var htmlBody =
    '<div style="font-family:Segoe UI,Arial,sans-serif;max-width:640px;margin:0 auto;padding:16px;background:#f8fafc;border-radius:10px;">' +
      '<h2 style="margin:0 0 8px;color:#0f172a;font-size:18px;">Adobe Stock: обновление модерации (' + hits.length + ')</h2>' +
      '<p style="margin:0 0 14px;color:#334155;font-size:13px;">Письма помечены звёздочкой и ярлыком <b>' + escHtml_(LABEL_NAME) + '</b>.</p>' +
      htmlItems +
      '<div style="margin-top:14px;">' +
        '<a href="https://contributor.stock.adobe.com/en/uploads/review" style="display:inline-block;padding:10px 16px;background:#0f172a;color:#ffffff;text-decoration:none;border-radius:6px;font-size:13px;font-weight:600;">Открыть Adobe Stock Contributor</a>' +
      '</div>' +
    '</div>';

  MailApp.sendEmail({
    to: recipient,
    subject: subject,
    body: textLines.join('\n'),
    htmlBody: htmlBody
  });
}

function ensureLabel_(name) {
  return GmailApp.getUserLabelByName(name) || GmailApp.createLabel(name);
}

function loadSeenMap_(props) {
  var raw = props.getProperty(PROP_SEEN_IDS);
  if (!raw) return {};
  try {
    return JSON.parse(raw) || {};
  } catch (e) {
    return {};
  }
}

function saveSeenMap_(props, map) {
  var keys = Object.keys(map);
  if (keys.length > MAX_SEEN_IDS) {
    keys.sort(function (a, b) { return map[b] - map[a]; });
    var trimmed = {};
    for (var i = 0; i < MAX_SEEN_IDS; i++) {
      trimmed[keys[i]] = map[keys[i]];
    }
    map = trimmed;
  }
  props.setProperty(PROP_SEEN_IDS, JSON.stringify(map));
}

function escHtml_(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
