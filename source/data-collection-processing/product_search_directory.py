"""Read named Constellation products using bounded, consistent RDS queries."""
import json
import time
import uuid
from pathlib import Path

from pymysql.err import OperationalError

from metadata_engine.runtime_db import Database

PAGE_SIZE = 16_000
MIN_PAGE_SIZE = 500
NAME_BATCH_SIZE = 128
DIRECTORY_TIMEOUT = 300

PAGE_BOUND = """
    SELECT MAX(page.name_id) AS high_id, COUNT(*) AS name_count
    FROM (
        SELECT name_id FROM entity_names FORCE INDEX (PRIMARY)
        WHERE name_id >= %s ORDER BY name_id LIMIT %s
    ) AS page
"""
PRODUCT_FILTER = """
    e.entity_type='product' AND e.lifecycle_status IN ('active','provisional')
    AND n.review_status<>'rejected' AND (n.valid_to IS NULL OR n.valid_to>%s)
"""
PRODUCT_IDS = f"""
    SELECT DISTINCT n.entity_id
    FROM entity_names n FORCE INDEX (PRIMARY) STRAIGHT_JOIN entities e USING(entity_id)
    WHERE n.name_id BETWEEN %s AND %s AND {PRODUCT_FILTER}
"""


def product_ids(cursor, as_of, check_deadline):
    """Page through the existing name index, joining at most one page at a time."""
    low = bytes(16)
    page_size = PAGE_SIZE
    found = set()
    while True:
        check_deadline()
        try:
            cursor.execute(PAGE_BOUND, (low, page_size))
            page = cursor.fetchone()
            high = page['high_id']
            if high is None:
                return sorted(found)
            cursor.execute(PRODUCT_IDS, (low, high, as_of))
            found.update(row['entity_id'] for row in cursor.fetchall())
        except OperationalError as exc:
            if not exc.args or exc.args[0] != 3024 or page_size <= MIN_PAGE_SIZE:
                raise
            page_size = max(page_size // 2, MIN_PAGE_SIZE)
            continue  # Retry from the same lower bound without dropping any rows.
        if page['name_count'] < page_size or high == b'\xff' * 16:
            return sorted(found)
        low = (int.from_bytes(high, 'big') + 1).to_bytes(16, 'big')


def read_products():
    config = json.loads((Path(__file__).resolve().parent / 'config/metadata-engine.json').read_text())
    db = Database(config)
    deadline = time.monotonic() + DIRECTORY_TIMEOUT

    def check_deadline():
        if time.monotonic() >= deadline:
            raise TimeoutError('Product directory read exceeded its time budget')

    # One snapshot and one validity cutoff keep the paginated results consistent.
    # RDS does the name ranking using its existing collation, only for eligible IDs.
    rows = []
    with db.tx() as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        c.execute('SELECT UTC_TIMESTAMP(6) AS as_of')
        as_of = c.fetchone()['as_of']
        ids = product_ids(c, as_of, check_deadline)
        for offset in range(0, len(ids), NAME_BATCH_SIZE):
            check_deadline()
            batch = ids[offset:offset + NAME_BATCH_SIZE]
            marks = ','.join(['%s'] * len(batch))
            c.execute(f"""
                SELECT HEX(e.entity_id) entity_hex,n.name_original,n.name_kind,n.review_status,n.known_at
                FROM entities e STRAIGHT_JOIN entity_names n USING(entity_id)
                WHERE e.entity_id IN ({marks}) AND {PRODUCT_FILTER}
                ORDER BY e.entity_id,(n.review_status='verified') DESC,
                         (n.name_kind='canonical') DESC,n.known_at DESC,n.name_original,n.name_id
            """, (*batch, as_of))
            rows.extend(c.fetchall())

    products = {}
    aliases = []
    for row in rows:
        identity = str(uuid.UUID(hex=row['entity_hex']))
        name = row['name_original'].strip()
        if not name:
            continue
        if identity not in products:
            products[identity] = {
                'product_id': identity, 'canonical_name': name, 'sector_id': None,
                'review_status': 'verified' if row['review_status'] == 'verified' else 'pending',
                'row_version': None, 'entity_id': identity, 'name_kind': row['name_kind'],
            }
        elif name != products[identity]['canonical_name']:
            aliases.append({'product_id': identity, 'alias': name, 'review_status': row['review_status']})
    return {'products': list(products.values()), 'aliases': aliases, 'companies': [],
            'identity_scope': ('All named Constellation product entities, including provisional; '
                               'no fuzzy merges or inferred ownership/sector.')}
