import csv
import json
from pathlib import Path
from ocr_missing_receipt_photos import ocr_image

root = Path('tmp/q3_photo_receipts')
out = Path('tmp/q3_photo_ocr.csv')
images = sorted(p for p in root.rglob('*') if p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.heic'})
with out.open('w', newline='') as stream:
    writer = csv.DictWriter(stream, fieldnames=['image', 'text', 'error'])
    writer.writeheader()
    for i, path in enumerate(images, 1):
        try:
            text = ocr_image(path)
            error = ''
        except Exception as exc:
            text, error = '', str(exc)
        writer.writerow({'image': str(path), 'text': text, 'error': error})
        stream.flush()
        print(json.dumps({'processed': i, 'total': len(images), 'image': path.name, 'text': text[:200], 'error': error}), flush=True)
