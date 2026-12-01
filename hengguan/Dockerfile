ARG PYTHON_BASE=python:3.13-slim
FROM ${PYTHON_BASE}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -r -u 10001 hengguan
COPY hg ./hg
COPY web ./web
COPY skills ./skills
RUN chmod -R a=rX /app/hg /app/web /app/skills \
    && mkdir -p /app/runtime/config && chown -R hengguan /app/runtime
ARG HG_BUILD_REVISION=unknown
LABEL org.opencontainers.image.revision=$HG_BUILD_REVISION
USER hengguan
RUN python -B -c "import hg; from pathlib import Path; Path('web/index.html').read_bytes()"
EXPOSE 60287
CMD ["python","-m","uvicorn","hg.main:app","--host","0.0.0.0","--port","60287","--no-access-log"]

