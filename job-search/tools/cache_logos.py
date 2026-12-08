"""Cache only observed official logo URLs from the researched feed."""
import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def clean_svg(body):
    if b'<!ENTITY' in body.upper():
        raise ValueError('SVG entities are not supported')
    root = ET.fromstring(body)
    if root.tag.rsplit('}', 1)[-1] != 'svg':
        raise ValueError('Not an SVG logo')
    for parent in list(root.iter()):
        for child in list(parent):
            tag = child.tag.rsplit('}', 1)[-1]
            if tag in {'script', 'foreignObject', 'image', 'iframe', 'audio', 'video', 'animate', 'animateMotion', 'animateTransform', 'set'}:
                parent.remove(child)
            elif tag == 'style' and re.search(r'@import|url\(\s*[\'"]?(?!#)', child.text or '', re.I):
                parent.remove(child)
        for key, value in list(parent.attrib.items()):
            name = key.rsplit('}', 1)[-1].lower()
            if name.startswith('on') or (name == 'href' and not value.startswith('#')) or re.search(r'url\(\s*[\'"]?(?!#)', value, re.I):
                del parent.attrib[key]
    ET.register_namespace('', 'http://www.w3.org/2000/svg')
    # Official reversed wordmarks need contrast inside the light square badge.
    shapes = [el for el in root.iter() if el.tag.rsplit('}', 1)[-1] in {'path', 'polygon', 'polyline', 'circle', 'ellipse', 'rect', 'text'}]
    fills = [el.get('fill') or next(iter(re.findall(r'(?:^|;)\s*fill\s*:\s*([^;]+)', el.get('style', ''))), '') for el in shapes]
    if fills and all(fill.strip().lower() in {'#fff', '#ffffff', 'white'} for fill in fills):
        box = root.get('viewBox', '').split()
        if len(box) == 4:
            root.insert(0, ET.Element('{http://www.w3.org/2000/svg}rect', dict(zip(('x', 'y', 'width', 'height'), box), fill='#22394b')))
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, required=True)
    args = parser.parse_args()
    feed = json.loads(args.file.read_text())
    folder = ROOT / 'app' / 'logos'
    folder.mkdir(parents=True, exist_ok=True)
    records = []
    for job in feed['jobs']:
        company = job.get('company', {})
        url = company.get('logoUrl')
        if not url:
            continue
        record = dict(job=job['id'], source=url)
        try:
            parsed = urlsplit(url)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('Expected the observed public HTTPS asset')
            request = Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; local job-search logo cache)'})
            with urlopen(request, timeout=20) as response:
                body = response.read(2_000_001)
                mime = response.headers.get_content_type()
            if len(body) > 2_000_000:
                raise ValueError('Logo exceeds size limit')
            if body.startswith(b'\x89PNG\r\n\x1a\n'):
                extension = 'png'
            elif body.startswith((b'GIF87a', b'GIF89a')):
                extension = 'gif'
            elif body.startswith(b'\xff\xd8\xff'):
                extension = 'jpg'
            elif mime == 'image/svg+xml' or b'<svg' in body[:1000]:
                body = clean_svg(body)
                extension = 'svg'
            else:
                raise ValueError('Unsupported image format')
            name = job['id'] + '.' + extension
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,95}\.(svg|png|gif|jpg)', name):
                raise ValueError('Invalid logo filename')
            (folder / name).write_bytes(body)
            company['logoAsset'] = name
            record.update(asset=name, bytes=len(body), status='cached')
        except Exception as error:
            company.pop('logoAsset', None)
            record.update(status='monogram fallback', reason=str(error))
        records.append(record)
        print(job['id'] + ': ' + record['status'])
    args.file.write_text(json.dumps(feed, indent=2, ensure_ascii=False) + '\n')
    (ROOT / 'data' / 'logo-sources.json').write_text(json.dumps(records, indent=2) + '\n')


if __name__ == '__main__':
    main()
