"""Resolve public Open Medic download links afresh; do not archive expiry tokens."""
import re
from html import unescape
from urllib.parse import urlsplit,urljoin,parse_qs,urlencode,urlunsplit
import requests

HOST = 'open-data-assurance-maladie.ameli.fr'
COMPLETE = re.compile(r'Open_MEDIC_Base_Complete/OPEN_MEDIC_(20\d\d)\.zip')


def complete_archive_year(url):
    u=urlsplit(url)
    if u.scheme!='https' or u.hostname!=HOST or u.path!='/medicaments/download_file.php':
        return None
    q=parse_qs(u.query); files=q.get('file',[])
    match=COMPLETE.fullmatch(files[0]) if len(files)==1 else None
    return match[1] if match else None


def canonical_complete_link(url):
    u=urlsplit(url)
    if u.hostname!=HOST or u.username or u.password or u.port not in (None, 443):
        return url
    q=parse_qs(u.query)
    if u.path=='/medicaments/download.php' and q.get('Dir_Rep')==['Open_MEDIC_Base_Complete']:
        years=q.get('Annee',[])
        if len(years)==1 and re.fullmatch(r'20\d\d',years[0]):
            path=f'Open_MEDIC_Base_Complete/OPEN_MEDIC_{years[0]}.zip'
            return urlunsplit(('https',HOST,'/medicaments/download_file.php',urlencode({'file':path}),''))
    return stable_public_url(url)

def stable_public_url(url):
 u=urlsplit(url)
 if u.hostname!=HOST:return url
 q=parse_qs(u.query);q.pop('token',None);return urlunsplit(u._replace(query=urlencode(q,doseq=True)))

def fresh_download(url):
 u=urlsplit(url)
 if u.scheme!='https'or u.hostname!='open-data-assurance-maladie.ameli.fr':raise ValueError('openmedic_untrusted_host')
 year=complete_archive_year(url)
 if not year:raise ValueError('openmedic_unreviewed_file')
 path=f'Open_MEDIC_Base_Complete/OPEN_MEDIC_{year}.zip'
 landing='https://'+u.netloc+'/medicaments/download.php?'+urlencode({'Dir_Rep':'Open_MEDIC_Base_Complete','Annee':year})
 from constellation.shared_limits import admit
 admit(landing)
 r=requests.get(landing,timeout=(10,30),allow_redirects=False);r.raise_for_status()
 link=re.search(r'href=["\x27]([^"\x27]*download_file.php[^"\x27]*)',r.text)
 if not link:raise ValueError('openmedic_download_link_missing')
 target=urljoin(landing,unescape(link[1]));t=urlsplit(target)
 if t.scheme!='https'or t.netloc!=u.netloc or parse_qs(t.query).get('file')!=[path]:raise ValueError('openmedic_file_identity_mismatch')
 return target
