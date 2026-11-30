import os, json, requests, collections
from decimal import Decimal
from dotenv import load_dotenv

load_dotenv('.env')
BASE='https://api.xero.com/api.xro/2.0'
FROM='2025-12-22'
TO='2026-03-31'
WHERE='Date>=DateTime(2025,12,22) && Date<=DateTime(2026,03,31)'

def refresh():
    t=json.load(open('xero_tokens.json'))
    r=requests.post('https://identity.xero.com/connect/token', data={
        'grant_type':'refresh_token',
        'client_id':os.getenv('XERO_CLIENT_ID'),
        'refresh_token':t['refresh_token'],
    }, auth=(os.getenv('XERO_CLIENT_ID'), os.getenv('XERO_CLIENT_SECRET')), headers={'Content-Type':'application/x-www-form-urlencoded'}, timeout=20)
    r.raise_for_status()
    nt=r.json(); nt['tenant_id']=t['tenant_id']; nt['tenant_name']=t.get('tenant_name')
    json.dump(nt, open('xero_tokens.json','w'), indent=2)
    return nt

def get_all(ep, key):
    out=[]; page=1
    while True:
        r=requests.get(f'{BASE}/{ep}', headers=H, params={'where':WHERE,'page':page}, timeout=30)
        r.raise_for_status()
        batch=r.json().get(key, [])
        out.extend(batch)
        if len(batch) < 100: break
        page += 1
    return out

def D(x): return Decimal(str(x or 0))

t=refresh()
H={'Authorization':'Bearer '+t['access_token'],'Xero-tenant-id':t['tenant_id'],'Accept':'application/json'}

summary=collections.defaultdict(lambda: {'count':0,'subtotal':Decimal('0'),'tax':Decimal('0'),'total':Decimal('0')})
line_tax=collections.defaultdict(lambda: {'count':0,'tax':Decimal('0'),'line':Decimal('0')})
records=[]

for ep,key in [('Invoices','Invoices'),('BankTransactions','BankTransactions')]:
    items=get_all(ep,key)
    print(ep, len(items))
    for it in items:
        typ=it.get('Type')
        status=it.get('Status')
        k=(ep,typ,status)
        summary[k]['count']+=1
        summary[k]['subtotal']+=D(it.get('SubTotal'))
        summary[k]['tax']+=D(it.get('TotalTax'))
        summary[k]['total']+=D(it.get('Total'))
        for li in it.get('LineItems',[]):
            tax_type=li.get('TaxType') or 'NONE'
            lk=(ep,typ,status,tax_type)
            line_tax[lk]['count']+=1
            line_tax[lk]['tax']+=D(li.get('TaxAmount'))
            line_tax[lk]['line']+=D(li.get('LineAmount'))

print('\nSUMMARY')
for k,v in sorted(summary.items()):
    print(k, 'count', v['count'], 'subtotal', f"{v['subtotal']:.2f}", 'tax', f"{v['tax']:.2f}", 'total', f"{v['total']:.2f}")

print('\nLINE TAX TYPES')
for k,v in sorted(line_tax.items()):
    print(k, 'count', v['count'], 'line', f"{v['line']:.2f}", 'tax', f"{v['tax']:.2f}")
