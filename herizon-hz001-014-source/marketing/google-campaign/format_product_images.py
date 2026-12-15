"""User-authorized deterministic formatting of copies. Never alters source art."""
import json,hashlib
from pathlib import Path
from PIL import Image,ImageOps,ImageDraw
HERE=Path(__file__).resolve().parent
OUT=HERE/'field-completion-20260914'/'images'
OUT.mkdir(exist_ok=True)
PUBLIC=Path('E:/jehorizon-llc/public')
sources=[]
for name in ['orbit','bloom','bolt','ember','jester','muse','nova','sage','scout','sentinel']:
    sources.append(('Wittlet',PUBLIC/f'wittlet/assets/{name}-glacier.png','square'))
for name in ['orbit','muse']:
    sources.append(('Wittlet',PUBLIC/f'wittlet/assets/{name}-glacier.png','landscape'))
for shape in ['square','landscape']:
    sources.append(('Wittlet',PUBLIC/'wittlet/assets/conversation.png',shape))
    sources.append(('PyRe',PUBLIC/'img/pyre-ui-preview.png',shape))
    for name in ['fileperch-search-preview','fileperch-storage-reclaim']:
        sources.append(('FilePerch',PUBLIC/f'img/fileperch/{name}.png',shape))
assert len(sources)==20
records=[]
for group,src,shape in sources:
    before=hashlib.sha256(src.read_bytes()).hexdigest()
    im=Image.open(src).convert('RGBA')
    size=(1200,1200) if shape=='square' else (1200,628)
    bg=(14,21,30,255) if group!='Wittlet' else (35,53,65,255)
    canvas=Image.new('RGBA',size,bg)
    # Fit without cropping, distorting, fabricating UI, adding labels or logos.
    character=src.name.endswith('-glacier.png')
    box=(int(size[0]*.86),int(size[1]*.90)) if character else size
    scaled=ImageOps.contain(im,box,Image.Resampling.LANCZOS)
    canvas.alpha_composite(scaled,((size[0]-scaled.width)//2,(size[1]-scaled.height)//2))
    target=OUT/f'{group.lower()}-{src.stem}-{shape}.png'
    canvas.convert('RGB').save(target,optimize=True)
    assert hashlib.sha256(src.read_bytes()).hexdigest()==before
    assert target.stat().st_size<5120000
    records.append({'group':group,'source':str(src),'source_sha256':before,'path':str(target),'shape':shape,'size':list(size),'sha256':hashlib.sha256(target.read_bytes()).hexdigest()})
(OUT/'manifest.json').write_text(json.dumps(records,indent=2))
sheet=Image.new('RGB',(1200,1400),'#eeeeee');draw=ImageDraw.Draw(sheet)
for i,r in enumerate(records):
    thumb=ImageOps.contain(Image.open(r['path']),(285,240))
    x=(i%4)*300;y=(i//4)*280
    sheet.paste(thumb,(x+(300-thumb.width)//2,y))
    draw.text((x+5,y+243),Path(r['path']).stem[:40],fill='black')
sheet.save(OUT/'contact-sheet.jpg')
print(json.dumps({'formatted':len(records),'sources_unchanged':True,'manifest':str(OUT/'manifest.json')}))
