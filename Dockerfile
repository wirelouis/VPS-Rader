FROM python:3.12-alpine
WORKDIR /app
LABEL org.opencontainers.image.title="VPS Radar"
COPY app.py radar_db.py radar_contract.py radar_config.py radar_time.py scheduler.py dashboard_cache.py db_gate.py inventory.py gap_review.py registry.py discovery.py catalog_quality.py catalog_display.py network_profiles.py brand_assets.py features.py subscriptions.py bot_link.py supplement.py spacevps.py akile.py cubecloud.py version.py /app/
COPY web /app/web
COPY tools /app/tools
COPY data/seed.json data/official-seed.json data/archive-extra.json data/monitor.json data/merchants.json data/sources.json data/brand-domains.json data/researched-specs.json data/reviewed-unavailable.json /app/data/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DB_PATH=/state/radar.db
RUN mkdir /state && adduser -D -u 10001 radar && chown radar /state
USER radar
EXPOSE 8080
CMD ["python", "app.py"]
