"""BCPOL. Sincronización incremental. --local recibe instantáneas de solo lectura."""
import hashlib, copy, datetime, io, json, os, re, sys, unicodedata, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from collections import defaultdict

SUBJECTS = ['trafico','administrativa','seguridad']
NOTICE = 'Audio anterior a la revisión actual del PDF. Prioriza el documento actualizado.'
COLS = 'materia,tema_id,titulo,pdf_url,audio_url,pdf_fecha,audio_fecha,aviso_audio,video_fuente_bloque,video_fuente_titulo,videos_youtube'
TABLE = 'public.bcpol_apuntes_catalogo'
def norm(s):
    return ' '.join(''.join(c for c in unicodedata.normalize('NFD',s.upper())
                            if not unicodedata.combining(c)).split())

def name(s):
    return re.sub('[^A-Z0-9]','',re.split('ACTUALIZ|ACTULIZ|ACTUALIS',norm(s))[0])

def date(s):
    m = re.search(r'(?<!\d)(\d{1,2})[-./](\d{1,2})[-./](\d{4}|\d{2})(?!\d)',s)
    if m:
        d,b,y = map(int,m.groups())
        try:
            return datetime.date(y+2000 if y<100 else y,b,d).strftime('%Y%m%d')
        except ValueError:
            pass

def index(files,ext):
    out = defaultdict(list)
    for title,uid,mime in files:
        if not title.lower().endswith(ext) or mime not in (['application/pdf'] if ext=='.pdf' else ['audio/mpeg','audio/mp3']): continue
        if not re.fullmatch(r'[-\w]+',uid): raise ValueError('Drive ID')
        title = unicodedata.normalize('NFC',title[:-4].strip())
        m = re.match(r'^(\d+(?:\.\d+)?)(?!\d)',title)
        if m:
            out[m[1]].append((date(title) or '',title,uid))
    if not out: raise ValueError('Carpeta sin documentos numerados')
    return out

def link(uid):
    return 'https://drive.google.com/file/d/'+uid+'/view?usp=drivesdk'

def videos(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        root=ET.fromstring(z.read('word/document.xml'))
    groups={}
    block=key=None
    sections={'TRAFICO':'trafico','SEGURIDAD CIUDADANA':'seguridad','POLICIA ADMINISTRATIVA':'administrativa'}
    seen=set()
    for p in root.findall('.//{*}p'):
        line=' '.join(''.join(t.text or '' for t in p.findall('.//{*}t')).split())
        if not line or line=='.': continue
        if norm(line).startswith('SUPUESTO CURSO 2026/27'): break
        if norm(line) in sections:
            block=sections[norm(line)]
            seen.add(block)
            key=None
            continue
        el=p.find('./{*}pPr/{*}numPr/{*}ilvl')
        level=next(iter(el.attrib.values())) if el is not None else None
        if line.startswith('31 BIS. MENORES (8). FUGA'): level='0'
        if level not in ('0','1'):
            if 'youtu' in line and not line.startswith('*NUEVAS INFRACCIONES CODIFICADO TRAFICO 2025'): raise ValueError('Nivel sin clasificar')
            continue
        label=line.split('http')[0].strip()
        if level=='0':
            key=(block,norm(label))
            if key in groups: raise ValueError('Encabezado duplicado')
            groups[key]=(label,[])
        if key is None: raise ValueError('Falta encabezado')
        items=groups[key][1]
        for url in re.findall(r'https://(?:www\.youtube\.com/watch\?v=|youtu\.be/)[\w-]{11}(?:[?&][^\s]*)?(?=\s|$)',line):
            if not any(v['url']==url for v in items):
                items.append(dict(titulo=label,url=url,tipo='principal' if level=='0' else 'actualizacion'))
    else: raise ValueError('Word incompleto')
    if seen!=set(SUBJECTS): raise ValueError('Faltan bloques')
    return groups

def compare(folders,rows,raw):
    if len(folders)!=6 or not rows: raise ValueError('Faltan datos')
    original={(r['materia'],r['tema_id']):r for r in rows}
    data=copy.deepcopy(original)
    issues=[]
    for i,subject in enumerate(SUBJECTS):
        pdf=index(folders[2*i],'.pdf')
        audio=index(folders[2*i+1],'.mp3')
        for s,n in original:
            if s==subject and n not in pdf: issues.append(['ausente',s,n])
        for n,files in pdf.items():
            k=(subject,n)
            if len(files)!=1:
                issues.append(['PDF ambiguo',*k])
                continue
            dt,title,uid=files[0]
            prev=original.get(k,{})
            if prev and name(title)!=name(prev['titulo']) and uid not in prev['pdf_url']:
                issues.append(['revisar nombre',*k])
                continue
            r=data.setdefault(k,dict.fromkeys(COLS.split(',')))
            if not prev: r.update(materia=subject,tema_id=n,videos_youtube=[])
            r.update(titulo=title,pdf_url=link(uid),pdf_fecha=dt or None)
            matches=sorted((a for a in audio[n] if name(a[1])==name(title)),reverse=True)
            if matches and (len(matches)==1 or matches[0][0]>matches[1][0]):
                ad,_,aid=matches[0]
                r.update(audio_url=link(aid),audio_fecha=ad or None)
            elif prev.get('audio_url') and not any(a[2] in prev['audio_url'] for a in audio[n]):
                issues.append(['audio ausente',*k])
            elif matches or (audio[n] and not prev.get('audio_url')):
                issues.append(['audio ambiguo',*k])
            if r['audio_url'] and r['audio_fecha'] and dt:
                r['aviso_audio']=NOTICE if dt>r['audio_fecha'] else None
    try:
        groups=videos(raw)
    except Exception:
        issues.append(['Word no procesado'])
        groups={}
    mapped=defaultdict(list)
    for k,r in data.items():
        if r['video_fuente_titulo']:
            pair=(r['video_fuente_bloque'],norm(r['video_fuente_titulo']))
            mapped[pair].append(k)
            if groups and pair not in groups: issues.append(['encabezado ausente',*k])
    for pair,(label,items) in groups.items():
        keys=mapped.get(pair) or [k for k,r in data.items() if k[0]==pair[0] and not r['video_fuente_titulo']
            and norm(re.sub(r'\s*\(actualiz.*','',re.sub(r'^\d+(?:\.\d+)?[. -]*','',r['titulo']),flags=re.I))==pair[1]]
        if len(keys)!=1:
            if items: issues.append(['sin correspondencia',pair[0],label])
            continue
        k=keys[0]
        r=data[k]
        old=r['videos_youtube']
        if not {v['url'] for v in old}.issubset({v['url'] for v in items}):
            issues.append(['revisar retirada',*k])
            continue
        if items and [v['url'] for v in items]!=[v['url'] for v in old]:
            r.update(videos_youtube=items,video_fuente_titulo=label,video_fuente_bloque=pair[0])
    # Los nueve encabezados pendientes de revisión ya se informaron el 13/12.
    # Si cambia un título o un vídeo del grupo, volver a avisar.
    unmapped=[groups[i[1],norm(i[2])] for i in issues if i[0]=='sin correspondencia']
    if hashlib.sha256(json.dumps(unmapped,sort_keys=True).encode()).hexdigest()=='f7929f647c179023f650be6be8161ff1a528fda13def54bc549c5ba88513113e':
        issues=[i for i in issues if i[0]!='sin correspondencia']
    return [r for k,r in data.items() if r!=original.get(k)],issues

def sources():
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import AuthorizedSession
    cfg=json.loads(os.environ['BCPOL_SOURCES'])
    if len(cfg)!=7 or len(set(cfg))!=7 or not all(re.fullmatch(r'[\w-]+',s) for s in cfg):
        raise ValueError('Revisar fuentes')
    session=AuthorizedSession(Credentials.from_service_account_info(
        json.loads(os.environ['BCPOL_GOOGLE_JSON']),scopes=['https://www.googleapis.com/auth/drive.readonly']))
    url='https://www.googleapis.com/drive/v3/files'
    folders=[]
    for uid in cfg[:6]:
        params=dict(q=f"'{uid}' in parents and trashed=false",pageSize=1000,
                    fields='nextPageToken,incompleteSearch,files(name,id,mimeType)')
        files=[]
        while True:
            result=session.get(url,params=params,timeout=40)
            result.raise_for_status()
            page=result.json()
            if page.get('incompleteSearch'): raise ValueError('Lectura parcial')
            files.extend([f['name'],f['id'],f['mimeType']] for f in page['files'])
            if not page.get('nextPageToken'): break
            params['pageToken']=page['nextPageToken']
        folders.append(files)
    try:
        doc=session.get(url+'/'+cfg[-1],params={'alt':'media'},timeout=60)
        doc.raise_for_status()
        return folders,doc.content
    except Exception:
        return folders,b''

def live():
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
    folders,raw=sources()
    apply=os.environ.get('APPLY')=='true'
    with psycopg.connect(os.environ['BCPOL_POSTGRES'],sslmode='require',connect_timeout=20,row_factory=dict_row) as db:
        db.execute('set transaction isolation level serializable')
        db.execute("set local statement_timeout='30s'")
        select='select '+COLS+' from '+TABLE
        rows=db.execute(select).fetchall()
        changes,issues=compare(folders,rows,raw)
        print('Cambios',len(changes),'Revisar',len(issues),'Aplicar',apply)
        for issue in issues: print('Revisión',issue[0],issue[1:2])
        if apply:
            cols=COLS.split(',')
            upsert=f'insert into {TABLE} ({COLS}) values ('+','.join(['%s']*len(cols))+') on conflict(materia,tema_id) do update set '
            upsert+=','.join(f'{c}=excluded.{c}' for c in cols[2:])+',sincronizado_en=now()'
            for r in changes:
                db.execute(upsert,[Jsonb(r[c]) if c=='videos_youtube' else r[c] for c in cols])
            check=db.execute(select).fetchall()
            if any(r not in check for r in changes) or compare(folders,check,raw)[0]:
                raise ValueError('Verificación fallida')
        print(db.execute('select materia,count(*) pdf,count(audio_url) mp3,sum(jsonb_array_length(videos_youtube)) videos from '+TABLE+' group by materia').fetchall())
    if issues: sys.exit('Hay incidencias de correspondencia. Se conservaron las entradas dudosas.')

if __name__=='__main__':
    if sys.argv[1:]==['--local']:
        word=Path('videos.docx')
        changes,issues=compare(json.loads(Path('folders.json').read_text()),json.loads(Path('catalog.json').read_text()),word.read_bytes() if word.exists() else b'')
        print(json.dumps(dict(changes=changes,issues=issues),ensure_ascii=False))
    else:
        try: live()
        except Exception as exc:
            sys.exit('Error al sincronizar biblioteca: '+type(exc).__name__)
