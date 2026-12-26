FROM python:3.14-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PILOT_RUNTIME=/var/lib/pilot/runtime

WORKDIR /opt/pilot

RUN groupadd --system pilot \
    && useradd --system --gid pilot --no-create-home pilot \
    && install -d -m 0700 -o pilot -g pilot /var/lib/pilot/runtime

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY manage.py ./
COPY flow/ flow/
COPY siteconfig/ siteconfig/
COPY templates/ templates/
COPY static/ static/
COPY resources/trial-kit.zip resources/trial-kit.zip
COPY resources/application-kit.zip resources/application-kit.zip
COPY tools/serve_trial.py tools/serve_trial.py
COPY tools/snapshot.py tools/snapshot.py

USER pilot
EXPOSE 8000
CMD ["python", "tools/serve_trial.py", "--mode", "docker", "--port", "8000"]
