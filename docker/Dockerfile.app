# colibri with its chat page, for a server: this checkout's app, the approved release's signed engine, a login.
# Built and run by docker/compose.app.yml (docs/cloud.md). Models and projects live in the /data volume.
FROM debian:stable-slim
# git and python3 are for the threads' own commands; colibri carries its own Python
RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates curl git libgomp1 python3 && \
    rm -rf /var/lib/apt/lists/*
COPY . /src
RUN COLIBRI_HOME=/opt/colibri COLIBRI_NO_LAUNCH=1 sh /src/install.sh && \
    install -m 755 /src/docker/app.sh /usr/local/bin/colibri-app && rm -r /src && \
    if [ -f /opt/colibri/pack.zip ]; then chmod 644 /opt/colibri/pack.zip; fi && \
    useradd -m -u 1000 colibri && install -d -o colibri -g colibri /data
ENV COLIBRI_HOME=/opt/colibri COLI_SETUP_HOME=/data/home PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8790
USER colibri
HEALTHCHECK --interval=30s --timeout=5s --start-period=60m CMD curl -fsS -o /dev/null http://127.0.0.1:8790/login
ENTRYPOINT ["colibri-app"]
