"""Versioned source inventory loader. Catalogue ID and feed key form the lookup key."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from semiotic_sectors import ISIC

INVENTORY = Path(__file__).resolve().parent.parent / 'data-source-overview.txt'
HEAD = re.compile(r'^((?:\d{3}|D\d{2})) (.+?) \[([^\]\n]+)\][ \t]*$', re.M)


@dataclass(frozen=True)
class SourceBinding:
    catalog_id: str
    source_key: str
    primary_profile: int
    secondary_profiles: tuple
    code: str
    basis: str
    version: str
    inventory_sha256: str
    reference: str


@lru_cache(maxsize=4)
def load_inventory(path=INVENTORY):
    raw = path.read_bytes()
    checksum = sha256(raw).hexdigest()
    doc = raw.decode('utf-8')
    versions = re.findall(r'^ISIC REV\. 5 SOURCE FALLBACK KEY \| (source-isic-fallbacks@\d+\.\d+\.\d+)$',doc,re.M)
    if len(versions)!=1:
        raise ValueError('source ISIC inventory must declare exactly one mapping version')
    version = versions[0]
    by_id = {}
    heads = list(HEAD.finditer(doc))
    if not heads:
        raise ValueError('source ISIC inventory is empty')
    for index, heading in enumerate(heads):
        catalog_id, _, source_key = heading.groups()
        body = doc[heading.end():heads[index+1].start() if index+1<len(heads) else len(doc)]
        profiles = re.findall(r'^    Metadata version +(ME-\d{2})@[^\n]+',body,re.M)
        lines = re.findall(r'^    ISIC fallback +([A-V]) — (.*?) \| basis=(dedicated_feed_subject|source_function)$',body,re.M)
        if catalog_id in by_id or len(lines)!=1 or len(profiles)!=1:
            raise ValueError(f'missing or ambiguous source inventory entry {catalog_id}')
        code,title,basis = lines[0]
        if ISIC.get(code,{}).get('level')!='section' or ISIC[code]['name']!=title:
            raise ValueError(f'invalid ISIC fallback for source {catalog_id}')
        raw_profile = next(line for line in body.splitlines() if line.startswith('    Metadata version '))
        secondary = tuple(dict.fromkeys(int(n) for n in re.findall(r'ME-(\d{2})\b(?!@)',raw_profile)))
        ref = f'{path.name}#catalog_id={catalog_id}&source_key={source_key}&version={version}'
        by_id[catalog_id] = SourceBinding(catalog_id,source_key,int(profiles[0][-2:]),secondary,
                                           code,basis,version,checksum,ref)
    return by_id,frozenset(x.source_key for x in by_id.values())


def resolve(catalog_id, source_key):
    entries, keys = load_inventory()
    row = entries.get(catalog_id)
    if row is not None and row.source_key==source_key:
        return row
    if row is not None or source_key in keys:
        raise ValueError(f'catalogue ID and source key do not match: {catalog_id}, {source_key}')
    return None
