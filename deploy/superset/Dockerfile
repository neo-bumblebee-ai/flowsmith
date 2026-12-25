# The stock image ships without a Postgres driver, and its combined charts, heatmaps and bubble
# charts ignore clicks and it has no layout for phones. The web files come from a fork of the
# same version that adds both:
# https://github.com/neo-bumblebee-ai/superset/blob/click-to-filter/CLICK_TO_FILTER.md
FROM apache/superset:6.1.0
ARG ASSETS_URL=https://github.com/neo-bumblebee-ai/superset/releases/download/6.1.0-click.3/superset-6.1.0-click.3-assets.tar.gz
ARG ASSETS_SHA256=c78617ce9f3d6b9899ee8243738849c59b05ac0dd6367e76db5ac37ff1844355
USER root
RUN uv pip install --python /app/.venv/bin/python --no-cache psycopg2-binary==2.9.10
RUN curl -fsSL --retry 3 -o /tmp/assets.tar.gz "$ASSETS_URL" \
    && echo "$ASSETS_SHA256  /tmp/assets.tar.gz" | sha256sum -c - \
    && rm -rf /app/superset/static/assets \
    && tar -xzf /tmp/assets.tar.gz --no-same-owner -C /app/superset/static \
    && rm /tmp/assets.tar.gz
COPY superset_config.py /app/pythonpath/superset_config.py
COPY northwind.svg /app/superset/static/assets/images/northwind.svg
USER superset
