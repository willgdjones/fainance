
import os, json, base64, re, csv, argparse
from pathlib import Path
from email.utils import parsedate_to_datetime
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from google.auth.transport.requests import Request

def gmail_date(value):
    return value.replace("-", "/")


parser = argparse.ArgumentParser()
parser.add_argument("--start", default=os.getenv("VAT_PERIOD_START", "2025-12-22"))
parser.add_argument("--end", default=os.getenv("VAT_PERIOD_END", "2026-03-31"))
parser.add_argument("--tag", default=os.getenv("VAT_PERIOD_TAG"))
args = parser.parse_args()

period_tag = args.tag or f"{args.start}_to_{args.end}"
after = gmail_date(args.start)
before = gmail_date(args.end)

HOME=Path('/Users/willgdjones/.hermes/profiles/fainance')
TOKEN=HOME/'google_token.json'
OUT=Path('/Users/willgdjones/Documents/fainance') / f'gmail_invoices_{period_tag}'
OUT.mkdir(parents=True, exist_ok=True)
creds=Credentials.from_authorized_user_file(str(TOKEN))
if creds.expired and creds.refresh_token:
    creds.refresh(Request())
    TOKEN.write_text(creds.to_json())
svc=build('gmail','v1',credentials=creds)

date_filter = f"after:{after} before:{before}"
queries={
 'topcoding':f'TopCoding OR topcoding.bg {date_filter}',
 'period_pdf_invoices':f'has:attachment filename:pdf {date_filter} (invoice OR receipt OR VAT OR tax)',
 'hospitality':f'{date_filter} ("Side Quest" OR "Sole and Duck" OR "The Shack" OR "Stapleford Granary" OR "Ibis Cambridge" OR "The Grove" OR "Flavour Station")',
 'amazon_quickfile':f'{date_filter} (Amazon OR QuickFile OR "Quick File") (invoice OR receipt OR VAT)',
 'transport':f'{date_filter} (Uber OR Veezu OR Lime OR Trainline) (receipt OR invoice)',
}

def header(msg, name):
    for h in msg.get('payload',{}).get('headers',[]):
        if h.get('name','').lower()==name.lower(): return h.get('value','')
    return ''

def walk_parts(part):
    yield part
    for p in part.get('parts',[]) or []:
        yield from walk_parts(p)

def safe(s):
    return re.sub(r'[^A-Za-z0-9._-]+','_',s)[:120].strip('_') or 'file'

seen=set(); records=[]
for tag,q in queries.items():
    page=None
    while True:
        res=svc.users().messages().list(userId='me', q=q, maxResults=50, pageToken=page).execute()
        for m in res.get('messages',[]):
            if m['id'] in seen: continue
            seen.add(m['id'])
            msg=svc.users().messages().get(userId='me', id=m['id'], format='full').execute()
            subj=header(msg,'Subject'); frm=header(msg,'From'); date=header(msg,'Date')
            saved=[]
            for part in walk_parts(msg.get('payload',{})):
                fn=part.get('filename') or ''
                body=part.get('body',{}) or {}
                aid=body.get('attachmentId')
                mime=part.get('mimeType','')
                if fn and aid:
                    att=svc.users().messages().attachments().get(userId='me', messageId=m['id'], id=aid).execute()
                    data=base64.urlsafe_b64decode(att['data'].encode())
                    ext=Path(fn).suffix.lower()
                    # save all PDFs/images; skip tiny tracking cruft
                    if ext in ['.pdf','.png','.jpg','.jpeg','.heic','.webp'] or 'pdf' in mime or 'image' in mime:
                        path=OUT/f"{tag}__{m['id']}__{safe(fn)}"
                        path.write_bytes(data)
                        saved.append(str(path))
            records.append({'tag':tag,'id':m['id'],'date':date,'from':frm,'subject':subj,'snippet':msg.get('snippet',''),'attachments_saved':' | '.join(saved),'attachment_count':len(saved)})
        page=res.get('nextPageToken')
        if not page: break

with open(OUT/'gmail_invoice_search_results.csv','w',newline='') as f:
    w=csv.DictWriter(f, fieldnames=['tag','id','date','from','subject','snippet','attachment_count','attachments_saved'])
    w.writeheader(); w.writerows(records)
print(json.dumps({'messages':len(records),'attachments_saved':sum(r['attachment_count'] for r in records),'out':str(OUT),'records_csv':str(OUT/'gmail_invoice_search_results.csv')}, indent=2))
for r in records:
    if r['attachment_count'] or any(x.lower() in (r['subject']+' '+r['from']).lower() for x in ['topcoding','quickfile','amazon','side quest','sole','ibis','uber','veezu','trainline']):
        print('\n--', r['tag'], r['date'], r['from'], r['subject'], 'attachments', r['attachment_count'])
        if r['attachments_saved']: print(r['attachments_saved'])
