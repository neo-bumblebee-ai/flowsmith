# The stock image ships without a Postgres driver.
FROM apache/superset:6.1.0
USER root
RUN uv pip install --python /app/.venv/bin/python --no-cache psycopg2-binary==2.9.10
COPY superset_config.py /app/pythonpath/superset_config.py
COPY northwind.svg /app/superset/static/assets/images/northwind.svg
USER superset
