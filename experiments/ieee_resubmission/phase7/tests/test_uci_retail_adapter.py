"""Synthetic fixtures exercise parsing, chronology and state assumptions ONLY."""
from __future__ import annotations
import csv
import sys
from datetime import date,timedelta
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))  # Phase-8 consolidated layout: adapter colocated with runner
from uci_retail_adapter import (Assumptions,load_weekly,make_panel,create_decision_rows,parse_datetime)


def make_fixture(path, weeks=46, stock=4):
    with path.open('w',newline='',encoding='utf-8') as stream:
        w=csv.DictWriter(stream,fieldnames=['InvoiceNo','StockCode','Description','Quantity','InvoiceDate','UnitPrice','CustomerID','Country'])
        w.writeheader()
        for sku in range(stock):
            for i in range(weeks):
                wk=date(2010,12,6)+timedelta(weeks=i)
                w.writerow(dict(InvoiceNo=f'{sku}{i:06d}',StockCode=f'22{sku:03d}',Description='synthetic fixture',Quantity=12+sku,
                                InvoiceDate=wk.isoformat()+' 10:00:00',UnitPrice=3.5+sku,CustomerID=123,Country='United Kingdom'))
        w.writerow(dict(InvoiceNo='C9999',StockCode='22000',Description='return',Quantity=-99,
                        InvoiceDate='2011-03-01 10:00:00',UnitPrice=3.5,CustomerID=123,Country='United Kingdom'))
        w.writerow(dict(InvoiceNo='NOOUTSIDE',StockCode='22000',Description='outside country',Quantity=99999,
                        InvoiceDate='2011-04-01 10:00:00',UnitPrice=3.5,CustomerID=123,Country='France'))


def test_sales_cleanup_and_weekly(tmp_path):
    path=tmp_path/'fixture.csv';make_fixture(path)
    weeks,q=load_weekly(path)
    assert q['raw_rows']==4*46+2
    assert q['accepted']==4*46
    assert q['cancelled_or_returned']==1
    assert q['excluded_other_country']==1
    assert weeks[('22000',date(2010,12,6))]['units']==12


def test_chronological_future_does_not_enter_features(tmp_path):
    f=tmp_path/'fixture.csv';make_fixture(f)
    weeks,_=load_weekly(f)
    panel,meta=make_panel(weeks,max_products=4,min_train_units=80,min_train_active_weeks=10)
    rows=create_decision_rows(panel)
    assert rows
    assert {x['split'] for x in rows}=={'train','validation','test'}
    entry=rows[15]
    weeks[(entry['stockcode'],date.fromisoformat(entry['decision_week']))]['units']=10**8
    altered=create_decision_rows(make_panel(weeks,max_products=4,min_train_units=80,min_train_active_weeks=10)[0])
    same=next(x for x in altered if x['record_id']==entry['record_id'])
    assert same['historical_8wk_units_observed']==entry['historical_8wk_units_observed']
    assert same['historical_4wk_units_observed']==entry['historical_4wk_units_observed']
    assert same['past_only_demand_index_assumption']==entry['past_only_demand_index_assumption']
    assert same['future_week_units_observed']==10**8


def test_train_only_product_selection(tmp_path):
    f=tmp_path/'fixture.csv';make_fixture(f)
    weeks,_=load_weekly(f)
    panel,meta=make_panel(weeks,max_products=4,min_train_units=80,min_train_active_weeks=10)
    products={x['stockcode'] for x in panel}
    future=next(x['week'] for x in panel if x['split']=='test')
    weeks[('99999',future)]={'units':9999999,'revenue_gbp':99999999.,'invoices':1,'lines':1}
    panel2,_=make_panel(weeks,max_products=4,min_train_units=80,min_train_active_weeks=10)
    assert {x['stockcode'] for x in panel2}==products


def test_invalid_assumptions():
    import pytest
    with pytest.raises(ValueError):Assumptions(inventory_weeks=-1).validate()
    with pytest.raises(ValueError):Assumptions(assumed_ad_fraction=.4,assumed_ad_budget_fraction=.1).validate()
    assert parse_datetime('2011-03-15 11:10:00').year==2011


def test_state_assumptions_separate_from_observations(tmp_path):
    sys.path.insert(0,str(Path('/mnt/data/ACOS_Phase5_Work/src')))
    from uci_retail_adapter import build_state
    f=tmp_path/'fixture.csv';make_fixture(f)
    rows=create_decision_rows(make_panel(load_weekly(f)[0],max_products=4,min_train_units=80,min_train_active_weeks=10)[0])
    raw=dict(rows[0])
    low=build_state(raw,Assumptions(inventory_weeks=.5))
    high=build_state(raw,Assumptions(inventory_weeks=4.0))
    assert low.metrics['inventory']<high.metrics['inventory']
    assert low.metrics['sales']==high.metrics['sales']==raw['historical_4wk_units_observed']
    assert low.market['advertising_cost']>=0


def test_officexml_xlsx_reader_from_mini_fixture(tmp_path):
    """A tiny XLSX is made in-memory with standard-library XML; never real retail data."""
    import zipfile
    from uci_retail_adapter import transaction_rows
    path=tmp_path/'mini.xlsx'
    ns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    cols=['InvoiceNo','StockCode','Quantity','InvoiceDate','UnitPrice','Country']
    cells=[]
    for idx,c in enumerate(cols):
        letter=chr(ord('A')+idx)
        cells.append(f'<c r="{letter}1" t="inlineStr"><is><t>{c}</t></is></c>')
    row1=f'<row r="1">{"".join(cells)}</row>'
    row2='<row r="2"><c r="A2" t="inlineStr"><is><t>100001</t></is></c><c r="B2" t="inlineStr"><is><t>22445</t></is></c><c r="C2"><v>12</v></c><c r="D2"><v>40513.5</v></c><c r="E2"><v>5.50</v></c><c r="F2" t="inlineStr"><is><t>United Kingdom</t></is></c></row>'
    doc=f'<?xml version="1.0"?><worksheet xmlns="{ns}"><sheetData>{row1}{row2}</sheetData></worksheet>'
    with zipfile.ZipFile(path,'w') as f:
        f.writestr('xl/worksheets/sheet1.xml',doc)
    rows=list(transaction_rows(path))
    assert len(rows)==1
    assert rows[0]['StockCode']=='22445'
    assert rows[0]['Quantity']=='12'
    assert parse_datetime(rows[0]['InvoiceDate']).year==2010


def test_nonfixture_small_dataset_is_rejected(tmp_path):
    import subprocess
    f=tmp_path/'fixture.csv';make_fixture(f)
    run=ROOT/'run_external_validation.py'
    cmd=[sys.executable,str(run),'--project',str(ROOT.parents[2]),
         '--dataset',str(f),'--out-dir',str(tmp_path/'result')]
    result=subprocess.run(cmd,capture_output=True,text=True,timeout=45)
    assert result.returncode!=0
    assert '541,909' in result.stderr


def test_outer_uci_zip_with_xlsx(tmp_path):
    # Source ZIP transport wraps an Office XML workbook; test only the rejection
    # of a malformed archive here; the inner XLSX parser has separate coverage.
    import zipfile,pytest
    from uci_retail_adapter import transaction_rows
    p=tmp_path/'uci.zip'
    with zipfile.ZipFile(p,'w') as z:z.writestr('readme.txt','synthetic fixture')
    with pytest.raises(ValueError,match='one .xlsx'):
        list(transaction_rows(p))
