"""Explicitly authorized structured listing feed. No restricted marketplace data."""
from datetime import datetime, timezone
import re

def parse_rows(obj, max_age_hours=24, now=None):
    if not isinstance(obj,dict) or obj.get('schema')!='edh-listings-v1' or not isinstance(obj.get('listings'),list):
        raise ValueError('Expected edh-listings-v1')
    now=now or datetime.now(timezone.utc)
    if len(obj['listings'])>5000: raise ValueError('feed listing limit')
    for row in obj['listings']:
        if not isinstance(row,dict): continue
        if row.get('authorized') is not True or row.get('restricted') is not False or row.get('synthetic') is not False: continue
        if row.get('currency')!='USD' or row.get('availability')!='in_stock' or row.get('kind')!='fixed_price': continue
        if not isinstance(row.get('id'),str) or not row['id'].strip() or len(row['id'])>256: continue
        if not isinstance(row.get('title'),str) or not row['title'].strip() or len(row['title'])>500: continue
        if not isinstance(row.get('condition'),str) or len(row['condition'])>80: continue
        if not isinstance(row.get('evidence_ref'),str) or not row['evidence_ref'].strip(): continue
        if not isinstance(row.get('url'),str): continue
        try:
            dt=datetime.fromisoformat(row['observed_at'].replace('Z','+00:00'))
            if dt.tzinfo is None: continue
            age=(now-dt).total_seconds()
        except (ValueError,TypeError,KeyError,AttributeError): continue
        if not -300<=age<=max_age_hours*3600: continue
        desc=row.get('description','')
        if not isinstance(desc,str): continue
        yield dict(row,description=desc[:4000])
