# The public demo (demo_web.py): the scanner, a headless Chromium and the web page.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright

# One task per step, so a failed build names the step that broke. pip and Playwright run
# through `python -m`, which does not depend on their launcher scripts being on PATH.
RUN python -m pip install fastapi==0.168.4 uvicorn==0.58.0 playwright==1.66.0
# Playwright's bundled Node needs libatomic.so.1, which the slim image lacks; without it every
# `playwright` command fails with exit code 127 before it can install anything.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/*
RUN python -m playwright install-deps chromium
RUN python -m playwright install chromium
RUN useradd --create-home --uid 10001 scanner

WORKDIR /app
COPY site_inspect.py consent.py dpdp.py policy.py html_report.py demo_web.py ./
COPY data/ data/
COPY demo_site/ demo_site/

# The browser loads other people's pages, so it runs without root.
USER scanner
ENV HOST=0.0.0.0 PORT=10000
EXPOSE 10000
CMD ["python", "demo_web.py"]
