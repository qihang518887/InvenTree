"""Run with manage.py shell -c "exec(open('/proof/verify_stockroom_labels.py').read())" in the disposable midpdf32 test stack only."""
import io
import time
import uuid
from pathlib import Path

from django.db import connection
from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from rest_framework.test import APIClient
from part.models import Part
from report.models import LabelTemplate
from stock.models import StockItem, StockLocation
from users.models import ApiToken, UserProfile
from pypdf import PdfReader
import qrcode

if connection.settings_dict['HOST'] != 'midpdf32-db' or connection.settings_dict['NAME'] != 'midpdf32':
    raise RuntimeError('Not the isolated midpdf32 database')

api = APIClient(HTTP_HOST='localhost')
run = uuid.uuid4().hex[:5]
part = Part.objects.create(name='QA'+run, IPN=f'yj_cl_{run}_ar_500', trackable=True)
shelf = StockLocation.objects.create(name='QA'+run)
template, _ = LabelTemplate.objects.update_or_create(
    name='库房瓶签 30x30', model_type='stockitem', defaults=dict(enabled=True,
    width=30, height=30, template=ContentFile(Path('/proof/stockroom_bottle_label.html').read_bytes(), name=f'qa{run}.html')))

def get(url):
    r = api.get('/api/' + url)
    assert r.status_code == 200, (url, r.status_code, r.content[:150])
    return r.json()

def post(url, body):
    r = api.post('/api/' + url, body, format='json')
    assert r.status_code == 201, (url, r.status_code, r.content[:300])
    return r.json()

receipts = {}
for i, (role, endpoint) in enumerate([('库房维护员', 'stock/'), ('库房领用员', 'stock/receive-bottles/')]):
    user = User.objects.create(username=f'test{run}_{i}')
    UserProfile.objects.get_or_create(user=user)
    user.groups.add(Group.objects.get(name=role))
    token = ApiToken.objects.create(user=user, issued_by=user, name='midpdf32')
    api.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    rows = post(endpoint, dict(part=part.pk, location=shelf.pk, batch='QA', quantity=100, serial_numbers=f'{part.IPN}_{i*100+1:04d}'))
    ids = [r['pk'] for r in rows]
    print(endpoint, len(ids), rows[0]['serial'], flush=True)
    assert any(t['pk']==template.pk for t in get('label/template/?model_type=stockitem'))
    query = 'audit/?model_type=stock.stockitem&action=0&event_type=1'
    record = get(query+'&limit=1')['results'][0]
    assert record['actor_username']==user.username and record['cid']
    assert record['cid'] not in receipts
    receipts[record['cid']] = set(ids)
    group = get(query+'&limit=150&cid='+record['cid'])
    assert len(set(ids))==100 and set(ids)=={int(x['object_pk']) for x in group['results']}
    print('cid OK',group['count'], flush=True)
    start = time.monotonic()
    out = post('label/print/',dict(template=template.pk,items=ids))
    print('print request seconds',round(time.monotonic()-start, 2), flush=True)
    for _ in range(120):
        out = get(f"data-output/{out['pk']}/")
        if out['complete']:
            break
        time.sleep(1)
    assert out['complete'] and out['progress']==out['total']==100 and not out['errors'], out
    pdf = api.get(out['output'])
    assert pdf.status_code==200, pdf.status_code
    raw = b''.join(pdf.streaming_content) if pdf.streaming else pdf.content
    pages = PdfReader(io.BytesIO(raw)).pages
    assert len(pages)==100
    bottles = StockItem.objects.in_bulk(ids)
    for row,page in zip(rows,pages):
        assert abs(float(page.mediabox.width)*25.4/72-30)<0.01 and abs(float(page.mediabox.height)*25.4/72-30)<0.01
        assert ''.join(page.extract_text().split())==row['serial'], page.extract_text()
        qr=qrcode.QRCode(box_size=10,border=4)
        qr.add_data(bottles[row['pk']].barcode,optimize=0)
        image=qr.make_image().convert('1')
        assert len(page.images)==1 and page.images[0].image.convert('1').tobytes()==image.tobytes(), row
    if i == 0:
        Path('/tmp/labels30.pdf').write_bytes(raw)
    print('Verified 100 pages, dimensions, serials and QR pixels',flush=True)

for cid, expected in receipts.items():
    history = get(query+'&limit=150&cid='+cid)
    assert {int(e['object_pk']) for e in history['results']} == expected
print('Recovered both receipts after second print', flush=True)

from plugin import registry
plugin = registry.get_plugin('inventreelabel', active=True)
sample = bottles[ids[0]]
for n in (23, 24, 42, 43, 75, 76, 100):
    sample.serial = 'a' * (n - 5) + '_0001'
    data = plugin.render_to_pdf(template, sample, None, user=user)
    pages = PdfReader(io.BytesIO(data)).pages
    assert len(pages)==1 and ''.join(pages[0].extract_text().split()) == sample.serial, n
    print('Single page, full serial length', n, flush=True)
