"""Run a disposable synthetic valuation/report demo; no external network or notification."""
import json,tempfile,subprocess,sys
from pathlib import Path
from datetime import date

root=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as tmp:
    p=Path(tmp)
    model="macbook-pro-14-m4-16-512"
    samples=[dict(transaction_id=f"synthetic-{i}",model=model,condition="used_good",date=date.today().isoformat(),price=x,shipping=0,currency="USD",kind="completed_sale",authorized=True,restricted=False,tax_excluded=True,evidence_source="synthetic demo",evidence_ref=str(i),synthetic=True) for i,x in enumerate([850,880,900,920,950])]
    title="MacBook Pro 14-inch M4 16GB 512GB"
    rows=[dict(id="a",title=title,url="https://example.invalid/demo-a",price=600,shipping=0,condition="used_good",synthetic=True),dict(id="b",title=title,url="https://example.invalid/demo-a?utm_source=duplicate",price=600,shipping=0,condition="used_good",synthetic=True),dict(id="c",title=title+" for parts",url="https://example.invalid/demo-c",price=100,shipping=0,condition="used_good",synthetic=True),dict(id="d",title=title,url="https://example.invalid/demo-d",price=700,shipping=0,condition="used_good",synthetic=True)]
    (p/"sales.json").write_text(json.dumps(samples));(p/"listings.json").write_text(json.dumps(rows))
    cfg=dict(sources=[dict(type="manual",enabled=True,path=str(p/"listings.json"))],rules=[dict(include=["MacBook"],require_valuation=True,min_discount=15)],valuation=dict(enabled=True,catalog=str(root/"inputs/catalog.example.json"),sales=str(p/"sales.json"),allow_synthetic=True),report=dict(enabled=True,path=str(root/"demo-report-v04.html")))
    (p/"config.json").write_text(json.dumps(cfg))
    subprocess.run([sys.executable,str(root/"hunter.py"),"--config",str(p/"config.json"),"--db",str(p/"db.sqlite"),"check"],check=True)
    subprocess.run([sys.executable,str(root/"hunter.py"),"--config",str(p/"config.json"),"--db",str(p/"db.sqlite"),"once"],check=True)
    report=(root/"demo-report-v04.html").read_text()
    assert "2 candidates" in report and "demo-c" not in report and "duplicate" not in report and "DRY RUN" in report
    print("Synthetic end-to-end demo: PASS (2 candidates, duplicate and faulty listing excluded)")
