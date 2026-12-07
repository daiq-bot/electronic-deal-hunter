FROM python:3.12-slim
WORKDIR /app
RUN useradd --create-home --uid 10001 hunter && mkdir /app/data && chown hunter:hunter /app/data
COPY hunter.py valuation.py discovery.py risk_ai.py reporting.py catalog.py sources.py webui.py ingest.py email_collector.py visual_collector.py freshrss_bridge.py page_monitor.py market_research.py migrate_db.py backfill.py demo.json /app/
USER hunter
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python","/app/hunter.py","--config","/app/config.json","--db","/app/data/hunter.sqlite"]
CMD ["run"]
