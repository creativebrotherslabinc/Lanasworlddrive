#!/usr/bin/env python3
"""Download the licensed city building datasets and cut them into small tiles for the game.
Usage: python tools/build_city3d.py toronto|luxembourg|all"""
import datetime, glob, hashlib, json, math, os, re, shutil, sys, tempfile, urllib.request, zipfile
from pyproj import CRS, Transformer

OUT, Z = 'city3d', 15
TORONTO_API = 'https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/package_show?id=3d-massing'
LUX_API = 'https://data.public.lu/api/1/datasets/inspire-annex-iii-theme-buildings-building-3d/'

def get_json(url):
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)

def download(url, path):
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=600) as r, open(path, 'wb') as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()

def unzip(path, work):
    if not zipfile.is_zipfile(path):
        return
    with zipfile.ZipFile(path) as z:
        z.extractall(work)

def metres(ring):
    kx = 111320 * math.cos(math.radians(ring[0][1]))
    return [((x - ring[0][0]) * kx, (y - ring[0][1]) * 110540) for x, y in ring]

def area(pts):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) / 2

def simplify(ring, tol=0.35):
    """Drop repeated points and points that lie almost on a straight line."""
    r = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else list(ring)
    i = 0
    while len(r) > 3 and i < len(r):
        a, p, b = metres([r[i - 1], r[i], r[(i + 1) % len(r)]])
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (length * length))) if length else 0
        if math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy) < tol:
            del r[i]
        else:
            i += 1
    return r

class Tiles:
    def __init__(self):
        self.tiles, self.count = {}, 0

    def add(self, ring, height, pitched=-1):
        """ring: [(lon, lat)]; height in metres; pitched: 1 yes, 0 flat, -1 unknown."""
        ring = simplify(ring)
        if len(ring) < 3 or not 2 <= height <= 700 or abs(area(metres(ring))) < 12:
            return
        lon = sum(p[0] for p in ring) / len(ring)
        lat = sum(p[1] for p in ring) / len(ring)
        n = 2 ** Z
        key = '%d_%d' % ((lon + 180) / 360 * n, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
        q = [(round(x * 1e6), round(y * 1e6)) for x, y in ring]
        rec = [round(height * 10), pitched, q[0][0], q[0][1]]
        for a, b in zip(q, q[1:]):
            rec += [b[0] - a[0], b[1] - a[1]]
        self.tiles.setdefault(key, []).append(rec)
        self.count += 1

    def write(self, name, source):
        if not self.count:
            sys.exit(name + ': no buildings were read, so nothing was changed')
        folder = os.path.join(OUT, name)
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        for key, items in self.tiles.items():
            with open(os.path.join(folder, key + '.json'), 'w') as f:
                json.dump({'b': items}, f, separators=(',', ':'))
        source.update(retrieved=datetime.date.today().isoformat(), buildings=self.count,
                      changes='Converted to building outlines and heights, simplified and split into map tiles.')
        with open(os.path.join(folder, 'SOURCE.json'), 'w') as f:
            json.dump(source, f, indent=1)
        index_path = os.path.join(OUT, 'index.json')
        sets = json.load(open(index_path))['sets'] if os.path.exists(index_path) else []
        sets = [s for s in sets if s['id'] != name] + [{'id': name, 'tiles': sorted(self.tiles)}]
        with open(index_path, 'w') as f:
            json.dump({'sets': sets}, f, separators=(',', ':'))
        print(name, self.count, 'buildings in', len(self.tiles), 'tiles')

def toronto_shapefile(path, tiles):
    import shapefile
    prj = open(path[:-4] + '.prj').read()
    to_wgs = Transformer.from_crs(CRS.from_wkt(prj), 4326, always_xy=True)
    reader = shapefile.Reader(path, encodingErrors='replace')
    names = {f[0].lower(): f[0] for f in reader.fields[1:]}
    field = next((names[n] for n in ('bldgheight', 'avg_height', 'max_height') if n in names), None)
    if not field:
        sys.exit('toronto: no height field found. Fields: ' + ', '.join(names))
    for item in reader.iterShapeRecords():
        height = item.record[field]
        if not height or not item.shape.points:
            continue
        parts = list(item.shape.parts) + [len(item.shape.points)]
        for a, b in zip(parts, parts[1:]):
            pts = item.shape.points[a:b]
            # in shapefiles outer rings run clockwise; skip the holes
            if len(pts) < 4 or area([(p[0] - pts[0][0], p[1] - pts[0][1]) for p in pts]) > 0:
                continue
            xs, ys = to_wgs.transform([p[0] for p in pts], [p[1] for p in pts])
            tiles.add(list(zip(xs, ys)), float(height))

def toronto(work):
    package = get_json(TORONTO_API)['result']
    found = [r for r in package['resources']
             if re.search(r'massing.*shape|shape.*massing', r['name'], re.I)]
    if not found:
        sys.exit('toronto: no shapefile download found: ' + ', '.join(r['name'] for r in package['resources']))
    year = lambda r: max(map(int, re.findall(r'20\d\d', r['name'])), default=0)
    best = max(found, key=lambda r: (year(r), 'wgs84' in r['name'].lower()))
    path = os.path.join(work, 'toronto.zip')
    digest = download(best['url'], path)
    unzip(path, work)
    shapes = glob.glob(os.path.join(work, '**', '*.shp'), recursive=True)
    if not shapes:
        sys.exit('toronto: the download holds no .shp file')
    tiles = Tiles()
    for shp in shapes:
        toronto_shapefile(shp, tiles)
    tiles.write('toronto', {'dataset': 'City of Toronto - 3D Massing', 'file': best['name'], 'url': best['url'],
                            'sha256': digest, 'licence': 'Open Government Licence - Toronto',
                            'licence_url': 'https://www.toronto.ca/city-government/data-research-maps/open-data/open-data-licence/'})

def luxembourg_gml(path, tiles):
    from lxml import etree
    transformers, srs = {}, None
    local = lambda e: e.tag.rsplit('}', 1)[-1]
    for event, el in etree.iterparse(path, events=('start', 'end'), huge_tree=True):
        if not isinstance(el.tag, str):
            continue
        if event == 'start':
            srs = el.get('srsName') or srs
            continue
        if local(el) not in ('Building', 'BuildingPart'):
            continue
        rings = []
        for ring in el.iter('{*}exterior'):
            vals = []
            for pos in ring.iter('{*}posList', '{*}pos'):
                vals += [float(v) for v in pos.text.split()]
            if len(vals) >= 12 and len(vals) % 3 == 0:
                rings.append([vals[i:i + 3] for i in range(0, len(vals), 3)])
        el.clear()
        if not rings:
            continue
        if srs not in transformers:
            if not srs:
                sys.exit('luxembourg: the file does not name its coordinate system')
            code = re.findall(r'\d+', srs)[-1]
            transformers[srs] = Transformer.from_crs(int(code), 4326)  # axis order as the standard defines it
        t = transformers[srs]
        shaped = []
        for r in rings:
            lat, lon = t.transform([p[0] for p in r], [p[1] for p in r])
            shaped.append([(x, y, p[2]) for x, y, p in zip(lon, lat, r)])
        low = min(p[2] for r in shaped for p in r)
        high = max(p[2] for r in shaped for p in r)
        ground, sloped = [], 0
        for r in shaped:
            flat = metres([(p[0], p[1]) for p in r])
            pts = [(x, y, p[2]) for (x, y), p in zip(flat, r)]
            nx = ny = nz = 0
            for a, b in zip(pts, pts[1:] + pts[:1]):
                nx += (a[1] - b[1]) * (a[2] + b[2])
                ny += (a[2] - b[2]) * (a[0] + b[0])
                nz += (a[0] - b[0]) * (a[1] + b[1])
            size = math.sqrt(nx * nx + ny * ny + nz * nz)
            if not size:
                continue
            up = abs(nz) / size
            if up > .97 and max(p[2] for p in r) - low < .5:
                ground.append([(p[0], p[1]) for p in r])
            elif .25 < up < .95:
                sloped += size / 2
        base = sum(abs(area(metres(g))) for g in ground)
        for g in ground:
            tiles.add(g, high - low, 1 if sloped > base * .4 else 0)

def luxembourg(work):
    data = get_json(LUX_API)
    if data.get('license') != 'cc-zero':
        sys.exit('luxembourg: the licence is no longer CC0 (%s). Stopping.' % data.get('license'))
    res = next((r for r in data['resources']
                if r['title'].lower() in ('bu.building3d-luxembourg.gml', 'bu.building3d.zip')), None)
    if not res:
        sys.exit('luxembourg: the nationwide file was not found')
    path = os.path.join(work, res['title'])
    digest = download(res['url'], path)
    unzip(path, work)
    files = glob.glob(os.path.join(work, '**', '*.gml'), recursive=True)
    tiles = Tiles()
    for gml in files:
        luxembourg_gml(gml, tiles)
    tiles.write('luxembourg', {'dataset': 'INSPIRE Annex III Buildings - Building 3D', 'file': res['title'],
                               'url': res['url'], 'sha256': digest, 'licence': 'CC0 1.0',
                               'licence_url': 'https://creativecommons.org/publicdomain/zero/1.0/'})

if __name__ == '__main__':
    pick = sys.argv[1] if len(sys.argv) > 1 else 'all'
    jobs = {'toronto': toronto, 'luxembourg': luxembourg}
    os.makedirs(OUT, exist_ok=True)
    for name, job in jobs.items():
        if pick in (name, 'all'):
            with tempfile.TemporaryDirectory() as work:
                job(work)
