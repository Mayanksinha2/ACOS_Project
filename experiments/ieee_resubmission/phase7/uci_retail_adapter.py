"""External UCI Online Retail transaction adapter, transparent incomplete-state mapping.

Historical sales, invoice dates, product identifiers and unit prices are observed;
ACOS-required inventory, cost, advertising, visitor/conversion and competitors
are assumptions. No intervention outcomes are present. This module deliberately
DOES NOT claim causal policy improvement.

Supports original 2010–2011 UCI Online Retail XLSX, XLSX in the II version, or
an equivalent transaction-level CSV. XLSX is streamed from Office Open XML
using Python's standard library rather than loading a giant spreadsheet.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import statistics
import tempfile
import zipfile
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator
from xml.etree import ElementTree as ET

NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
BAD_STOCK = {'POST','DOT','M','D','BANK CHARGES','AMAZONFEE','B','CRUK','S','C2','PADS','ADJUST','TEST001'}
REQUIRED = {'InvoiceNo', 'StockCode', 'Quantity', 'InvoiceDate', 'UnitPrice'}


@dataclass(frozen=True)
class Assumptions:
    inventory_weeks: float = 1.5
    assumed_cost_fraction: float = 0.60
    assumed_ad_fraction: float = 0.04
    assumed_ad_budget_fraction: float = 0.08
    assumed_conversion: float = 0.03
    nominal_currency_scale: float = 1.0

    def validate(self):
        if not 0 < self.inventory_weeks <= 20: raise ValueError('inventory_weeks must be (0, 20]')
        if not 0 < self.assumed_cost_fraction < 1: raise ValueError('invalid cost fraction')
        if not 0 <= self.assumed_ad_fraction <= self.assumed_ad_budget_fraction < 1: raise ValueError('invalid advertising assumptions')
        if not 0 < self.assumed_conversion <= 1: raise ValueError('invalid conversion assumption')
        if not 0 < self.nominal_currency_scale <= 1000: raise ValueError('invalid nominal scale')


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for part in iter(lambda: stream.read(1024*1024), b''):
            h.update(part)
    return h.hexdigest()


def xlsx_rows(path: Path) -> Iterator[dict]:
    """Stream UCI source workbook (single or multiple worksheets)."""
    with zipfile.ZipFile(path) as archive:
        sst = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            with archive.open('xl/sharedStrings.xml') as stream:
                for _, element in ET.iterparse(stream, events=('end',)):
                    if element.tag == NS+'si':
                        sst.append(''.join(t.text or '' for t in element.iter(NS+'t')))
                        element.clear()
        sheet_names = sorted((n for n in archive.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n)),
                             key=lambda n: int(re.search(r'sheet(\d+)', n).group(1)))
        if not sheet_names: raise ValueError('XLSX has no worksheets')
        for sheet_name in sheet_names:
            with archive.open(sheet_name) as stream:
                headers = None
                for _, element in ET.iterparse(stream, events=('end',)):
                    if element.tag != NS+'row': continue
                    vals = {}
                    for cell in element.findall(NS+'c'):
                        addr = cell.attrib.get('r','')
                        col = 0
                        for char in re.match(r'[A-Z]+', addr).group(0) if re.match(r'[A-Z]+', addr) else '':
                            col = col*26 + ord(char)-64
                        value_node = cell.find(NS+'v')
                        val = value_node.text if value_node is not None else None
                        if cell.attrib.get('t') == 's' and val is not None:
                            val = sst[int(val)]
                        elif cell.attrib.get('t') == 'inlineStr':
                            val = ''.join(t.text or '' for t in cell.iter(NS+'t'))
                        vals[col-1] = val
                    if not vals:
                        element.clear(); continue
                    seq = [vals.get(i) for i in range(max(vals)+1)]
                    if headers is None:
                        headers = [str(x or '').strip() for x in seq]
                        if not REQUIRED.issubset(headers):
                            raise ValueError(f'UCI source schema mismatch in {sheet_name}: {headers}')
                    else:
                        data = dict(zip(headers,seq))
                        if any(data.get(k) is not None for k in REQUIRED):
                            yield data
                    element.clear()


def transaction_rows(path: Path) -> Iterator[dict]:
    if path.suffix.lower() == '.xlsx':
        yield from xlsx_rows(path)
    elif path.suffix.lower() == '.zip':
        # UCI's official download is also distributed as a ZIP containing XLSX.
        with zipfile.ZipFile(path) as outer:
            candidates=[n for n in outer.namelist() if n.lower().endswith('.xlsx') and not n.startswith('__MACOSX')]
            if len(candidates)!=1:
                raise ValueError('Expected one .xlsx workbook inside official UCI source ZIP')
            with tempfile.TemporaryDirectory(prefix='acos_phase7_uci_') as tempdir:
                target=Path(tempdir)/'source.xlsx'
                with outer.open(candidates[0]) as source, target.open('wb') as dest:
                    import shutil
                    shutil.copyfileobj(source,dest)
                yield from xlsx_rows(target)
    elif path.suffix.lower() == '.csv':
        with path.open(newline='', encoding='utf-8-sig') as stream:
            reader = csv.DictReader(stream)
            if not REQUIRED.issubset(reader.fieldnames or []):
                raise ValueError(f'UCI source schema mismatch; needs {sorted(REQUIRED)}')
            yield from reader
    else:
        raise ValueError('Provide original UCI .xlsx, source ZIP, or transaction-level .csv')


def parse_datetime(raw) -> datetime:
    if isinstance(raw,datetime): return raw
    if isinstance(raw,(int,float)) or (isinstance(raw,str) and raw.strip().replace('.','',1).isdigit()):
        return datetime(1899,12,30) + timedelta(days=float(raw))
    return datetime.fromisoformat(str(raw).strip().replace('T',' '))


def load_weekly(path: Path, country='United Kingdom'):
    quality = Counter()
    weekly = defaultdict(lambda: {'units':0,'gross_gbp':0.0,'invoices':set(),'observations':0})
    first_date,last_date = None,None
    for data in transaction_rows(path):
        quality['raw_rows'] += 1
        try:
            invoice = str(data.get('InvoiceNo') or '').strip()
            stock = str(data.get('StockCode') or '').strip().upper()
            origin = str(data.get('Country') or '').strip()
            qty = int(float(data['Quantity']))
            unitprice = float(data['UnitPrice'])
            timestamp = parse_datetime(data['InvoiceDate'])
            if not invoice or not stock or not math.isfinite(unitprice):
                quality['invalid_or_missing']+=1; continue
            if invoice.upper().startswith('C') or qty <= 0:
                quality['cancelled_or_returned']+=1;continue
            if unitprice <= 0:
                quality['nonpositive_price']+=1;continue
            if stock in BAD_STOCK or ' ' in stock:
                quality['service_or_fee_stockcode']+=1;continue
            if country and origin.lower() != country.lower():
                quality['excluded_other_country']+=1;continue
            wk = timestamp.date()-timedelta(days=timestamp.weekday())
            item=weekly[(stock,wk)]
            item['units']+=qty;item['gross_gbp']+=qty*unitprice
            item['invoices'].add(invoice);item['observations']+=1
            quality['accepted']+=1
            first_date = min(first_date,timestamp.date()) if first_date else timestamp.date()
            last_date = max(last_date,timestamp.date()) if last_date else timestamp.date()
        except (ValueError,OverflowError,TypeError,KeyError):
            quality['parse_errors']+=1
    out={}
    for (product,wk),v in weekly.items():
        out[(product,wk)]={'units':v['units'],'revenue_gbp':round(v['gross_gbp'],4),
                           'invoices':len(v['invoices']), 'lines':v['observations']}
    quality_report=dict(quality)
    quality_report.update({'unique_product_weeks':len(out),'unique_products':len({x[0] for x in out}),
                    'first_date':first_date.isoformat() if first_date else '',
                    'last_date':last_date.isoformat() if last_date else ''})
    return out, quality_report


def make_panel(weekly: dict, *, max_products=120, min_train_units=80, min_train_active_weeks=10):
    """Top-volume eligible products selected exclusively from first 60% of calendar weeks."""
    dates=sorted({wk for _,wk in weekly})
    if len(dates)<20: raise ValueError('Need at least 20 observed calendar weeks for a temporal holdout')
    cut_train=dates[max(0,math.ceil(0.60*len(dates))-1)]
    cut_val=dates[max(0,math.ceil(0.80*len(dates))-1)]
    train_units=Counter(); train_active=Counter()
    for (sku,wk),v in weekly.items():
        if wk <= cut_train:
            train_units[sku]+=v['units'];train_active[sku]+=1
    eligible=sorted((sku for sku in train_units if train_units[sku]>=min_train_units
                     and train_active[sku]>=min_train_active_weeks),
                    key=lambda sku:(-train_units[sku],sku))[:max_products]
    if not eligible: raise ValueError('No products pass train-only coverage thresholds')
    first,end=dates[0],dates[-1]
    full_weeks=[];w=first
    while w<=end:
        full_weeks.append(w);w+=timedelta(days=7)
    panel=[]
    for sku in eligible:
        for wk in full_weeks:
            cur=weekly.get((sku,wk),{'units':0,'revenue_gbp':0.0,'invoices':0,'lines':0})
            panel.append({'stockcode':sku,'week':wk,'units':cur['units'],
                          'revenue_gbp':cur['revenue_gbp'],'invoices':cur['invoices'],
                          'split':'train' if wk<=cut_train else 'validation' if wk<=cut_val else 'test'})
    return panel, {'selected_products':len(eligible),'weeks':len(full_weeks),
                   'train_until':cut_train.isoformat(),'validation_until':cut_val.isoformat(),
                   'test_through':end.isoformat(), 'selection_train_only':True,
                   'eligible_train_min_units':min_train_units,
                   'eligible_train_min_active_weeks':min_train_active_weeks}


def create_decision_rows(panel, *, history_weeks=8):
    by_product=defaultdict(list)
    for item in panel:by_product[item['stockcode']].append(item)
    decisions=[]
    for sku,group in by_product.items():
        group.sort(key=lambda x:x['week'])
        for i in range(history_weeks,len(group)):
            # All data used for decisions are from weeks strictly before this week's outcome.
            past=group[i-history_weeks:i]
            recent=past[-4:]
            past_units=sum(x['units'] for x in past)
            recent_units=sum(x['units'] for x in recent)
            recent_invoice=sum(x['invoices'] for x in recent)
            recent_gross=sum(x['revenue_gbp'] for x in recent)
            all_nonzero=[x for x in past if x['units']>0 and x['revenue_gbp']>0]
            if not all_nonzero or past_units==0: continue
            last = all_nonzero[-1]
            price=last['revenue_gbp']/last['units']
            if not math.isfinite(price) or price<=0:continue
            older_units=sum(x['units'] for x in past[:4])
            denom = max(1.0,older_units)
            relative=recent_units/denom
            demand_score=max(0.0,min(100.0,50.0*relative))
            now=group[i]
            decisions.append({
                'record_id':f'{sku}|{now["week"].isoformat()}', 'stockcode':sku,
                'decision_week':now['week'].isoformat(), 'split':now['split'],
                'historical_8wk_units_observed':past_units,
                'historical_4wk_units_observed':recent_units,
                'historical_4wk_invoice_counts_observed':recent_invoice,
                'historical_4wk_revenue_gbp_observed':round(recent_gross,4),
                'last_observed_unit_price_gbp':round(price,6),
                'past_only_demand_index_assumption':round(demand_score,4),
                'future_week_units_observed':now['units'],
                'future_week_revenue_gbp_observed':now['revenue_gbp'],
                'future_week_invoice_counts_observed':now['invoices'],
            })
    return decisions


def build_state(row:dict, settings:Assumptions):
    from application.business_state_builder import BusinessStateBuilder
    settings.validate()
    observed_sales=int(row['historical_4wk_units_observed'])
    observed_invoices=int(row['historical_4wk_invoice_counts_observed'])
    price=float(row['last_observed_unit_price_gbp'])*settings.nominal_currency_scale
    revenue=float(row['historical_4wk_revenue_gbp_observed'])*settings.nominal_currency_scale
    # None of these are actual UCI measured values: sensitivity assumptions ONLY.
    inventory=max(0,int(round(max(1,observed_sales/4)*settings.inventory_weeks)))
    cost=price*settings.assumed_cost_fraction
    ad_cost=revenue*settings.assumed_ad_fraction
    budget=revenue*settings.assumed_ad_budget_fraction
    visitors=max(observed_invoices,int(round(observed_invoices/settings.assumed_conversion)))
    return BusinessStateBuilder.build_from_manual_input(
        product_id=row['stockcode'],inventory=inventory,
        demand=float(row['past_only_demand_index_assumption']),
        conversion_rate=settings.assumed_conversion,
        advertising_cost=ad_cost,visitors=visitors,sales=observed_sales,
        revenue=revenue,profit=max(0.0,revenue-cost*observed_sales-ad_cost),
        season='NORMAL',demand_multiplier=1.0,competitor_price_factor=1.0,
        additional_metrics={'current_price':price,'unit_cost':cost,'marketing_budget':budget,
                            'external_source':'UCI_ONLINE_RETAIL_352','currency':'GBP',
                            'nominal_currency_scale':settings.nominal_currency_scale,
                            'record_id':row['record_id']})
