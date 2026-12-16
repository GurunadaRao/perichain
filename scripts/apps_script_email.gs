// Email sender for PeriChain verification codes. Setup steps: README, "Staging and production".
function doPost(e) {
  try {
    var data = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('EMAIL_SCRIPT_SECRET');
    if (!secret || data.secret !== secret) return reply({ ok: false, error: 'forbidden' });
    MailApp.sendEmail({ to: data.to, subject: data.subject, body: data.text, name: 'PeriChain' });
    return reply({ ok: true });
  } catch (err) {
    console.error(err);
    return reply({ ok: false, error: 'send_failed' });
  }
}

function reply(body) {
  return ContentService.createTextOutput(JSON.stringify(body)).setMimeType(ContentService.MimeType.JSON);
}
