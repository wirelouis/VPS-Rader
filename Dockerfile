FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir qrcode==8.2
WORKDIR /app
LABEL org.opencontainers.image.title="VPS Radar"
COPY delivery.py dmit_special.py vmrack_nuxt.py app.py radar_db.py radar_contract.py radar_config.py radar_time.py scheduler.py dashboard_cache.py db_gate.py inventory.py gap_review.py registry.py discovery.py catalog_quality.py catalog_display.py network_profiles.py brand_assets.py web_assets.py features.py subscriptions.py bot_link.py supplement.py spacevps.py akile.py cubecloud.py version.py /app/
COPY web /app/web
COPY tools /app/tools
COPY data/acceptance.json data/seed.json data/official-seed.json data/archive-extra.json data/monitor.json data/merchants.json data/sources.json data/brand-domains.json data/researched-specs.json data/reviewed-unavailable.json data/promotion-rules.json data/promotion-catalog.json data/promotion-research.json /app/data/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DB_PATH=/state/radar.db
RUN mkdir /state && useradd --create-home --uid 10001 --shell /usr/sbin/nologin radar && chown radar /state
ENV HOME=/tmp
ARG RADAR_COMMIT=local
ARG RADAR_BUILT_AT=unknown
ENV RADAR_COMMIT=$RADAR_COMMIT RADAR_BUILT_AT=$RADAR_BUILT_AT
USER radar
EXPOSE 8080
CMD ["python", "app.py"]
