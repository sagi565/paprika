/**
 * Paprika Gmail relay. Runs in the owner's Gmail (script.google.com) and sends the site's mail,
 * since the site's server can't send email itself:
 *   - print: emails an invoice PDF to the Brother printer, which prints it (Brother Email Print).
 *   - email: emails an invoice PDF to one kindergarten's address.
 *
 * Setup: DEPLOY.md, section 7. Paste this whole file into a new Apps Script project, set SECRET to
 * the value of PRINT_RELAY_SECRET from Render, and deploy it as a web app
 * (Execute as: Me, Who has access: Anyone). After changing it: Deploy → Manage deployments →
 * Edit → Version: New version, or the web app keeps running the old version.
 *
 * A print is an email with only the PDF: no subject and no text, since the printer prints the
 * email's text too. Prints go only to the printer's address below. An email goes to exactly one
 * address per request; only the site knows the secret, so nobody else can send mail through
 * this script.
 */

const VERSION = 3;
const PRINTER = 'gil9526@print.brother.com';
const SECRET = 'paste PRINT_RELAY_SECRET from Render here';
// One plain address: no lists, no names.
const ADDRESS = /^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/;

function doPost(e) {
  try {
    const req = JSON.parse(e.postData.contents);
    if (!SECRET || SECRET.indexOf(' ') !== -1 || req.secret !== SECRET) {
      return reply({ ok: false, error: 'הסוד לא תואם ל-PRINT_RELAY_SECRET' });
    }
    if (MailApp.getRemainingDailyQuota() < 1) {
      return reply({ ok: false, error: 'נגמרה המכסה היומית של Gmail לשליחת מיילים. אפשר לנסות שוב מחר.' });
    }
    if (req.action === 'email') return reply(emailInvoice(req));

    printPdf(pdfBlob(req.pdf, req.filename));
    return reply({ ok: true });
  } catch (err) {
    return reply({ ok: false, error: String(err && err.message ? err.message : err) });
  }
}

function emailInvoice(req) {
  const to = String(req.to || '').trim();
  if (!ADDRESS.test(to)) return { ok: false, error: 'כתובת מייל לא תקינה' };
  const mail = {
    to: to,
    subject: String(req.subject || 'חשבונית'),
    body: String(req.text || ' '),
    attachments: [pdfBlob(req.attachment, req.filename)],
  };
  if (req.html) mail.htmlBody = String(req.html);
  if (req.sender) mail.name = String(req.sender);
  MailApp.sendEmail(mail);
  return { ok: true };
}

function pdfBlob(base64, filename) {
  const name = String(filename || 'invoice.pdf').replace(/[^\w.-]/g, '_');
  return Utilities.newBlob(Utilities.base64Decode(base64), 'application/pdf', name);
}

/** The printer prints the email's subject and text as well, so a print carries only the PDF. */
function printPdf(pdf) {
  MailApp.sendEmail({ to: PRINTER, subject: '', body: '', attachments: [pdf] });
}

/** Run once from the editor (choose testPrint, then Run) to grant permission and print a test page. */
function testPrint() {
  const html = '<h1 style="font-family:sans-serif">Paprika – test print</h1>';
  printPdf(Utilities.newBlob(html, 'text/html', 'test.html').getAs('application/pdf').setName('test.pdf'));
}

function reply(obj) {
  obj.version = VERSION;
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
