import csv
import json
import mimetypes
import subprocess
import time
from pathlib import Path
from urllib.parse import quote
import requests

ROOT = Path('exports/q3_vat_audit_2026-10-13')
EVIDENCE = ROOT / 'xero_attachments'
EVIDENCE.mkdir(exist_ok=True)
token = json.loads(Path('xero_tokens.json').read_text())
headers = {'Authorization':'Bearer '+token['access_token'], 'Xero-tenant-id':token['tenant_id'], 'Accept':'application/json'}
BASE = 'https://api.xero.com/api.xro/2.0/'
def request(url, accept=None):
    h = dict(headers)
    if accept:
        h['Accept'] = accept
    for attempt in range(4):
        r = requests.get(url, headers=h, timeout=40)
        if r.status_code != 429:
            r.raise_for_status()
            time.sleep(1.1)
            return r
        time.sleep(float(r.headers.get('Retry-After', '65')))
    r.raise_for_status()

index = []
for endpoint, file, ident_key in [('BankTransactions','BankTransactions.json','BankTransactionID'), ('Invoices','Invoices.json','InvoiceID')]:
    for record in json.loads((ROOT / file).read_text()):
        if record.get('Status') not in ['AUTHORISED','PAID']:
            continue
        if not record.get('HasAttachments'):
            continue
        ident = record[ident_key]
        folder = EVIDENCE / ident
        folder.mkdir(exist_ok=True)
        listing = folder / 'attachments.json'
        if listing.exists():
            attachments = json.loads(listing.read_text())
        else:
            attachments = request(BASE+endpoint+'/'+ident+'/Attachments').json().get('Attachments', [])
            listing.write_text(json.dumps(attachments,indent=2))
        for attachment in attachments:
            name = attachment['FileName']
            path = folder / Path(name).name
            if not path.exists():
                content = request(BASE+endpoint+'/'+ident+'/Attachments/'+quote(name), attachment.get('MimeType') or '*/*').content
                path.write_bytes(content)
            extracted = path.with_name(path.name + '.extracted.txt')
            if path.suffix.lower() == '.pdf' and not extracted.exists():
                result = subprocess.run(['pdftotext', '-layout', str(path), '-'], capture_output=True, text=True)
                extracted.write_text(result.stdout if result.returncode == 0 else 'EXTRACTION ERROR: '+result.stderr)
            if path.suffix.lower() == '.txt' and not extracted.exists():
                extracted.write_text(path.read_text(errors='replace'))
            index.append({'record_id':ident,'date':record.get('DateString','')[:10], 'type':record.get('Type'),
                          'contact':record.get('Contact',{}).get('Name'), 'total':record.get('Total'),
                          'file':str(path),'extracted':str(extracted) if extracted.exists() else '',
                          'mime_type':attachment.get('MimeType')})
        with (ROOT / 'attachment_index.csv').open('w',newline='') as f:
            writer = csv.DictWriter(f,fieldnames=list(index[0]))
            writer.writeheader()
            writer.writerows(index)
        print(json.dumps({'date':record.get('DateString','')[:10], 'contact':record.get('Contact',{}).get('Name'), 'attachments':len(attachments)}),flush=True)
print(json.dumps({'attachment_files':len(index)}))
